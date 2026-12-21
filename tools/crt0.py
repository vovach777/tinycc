#!/usr/bin/env python3
"""Process-wide C runtime (crt0) for Python-targeted TinyCC (ASTIR & PCCIR).

Provides:
  1. Binding to the process-wide LibPy runtime (`crt0._lrt`): memory `M`, heap, stdio,
     libc, libm. LibPy is required: crt0 keeps no private memory of its own.
  2. Process-wide function-pointer registry `_FN` with two-representation helpers
     (Python callable <-> integer `id(f)`), `CInvalidFnPtrError` on miss, and
     module cleanup on `dlclose`.
  3. Compiler intrinsics (fn.*, flt.*, int.*, align.*, mem.alloc/free/...) as regular
     Python functions decorated with `@intrinsic(op, mode="inline"|"call", ...)`.
     Memory access intrinsics (ld/st/ldu/stu/asg and raw byte ranges) belong to the
     memory owner and are re-exported from `libpy.memops`; the decorators themselves
     come from `libpy.abi`. Materializers inspect the decorators statically (via AST).

Store-range contract: NO masking in `st_*`, `stu_*`, or `asg_*`; the compiler
wraps/converts values to the target C type range at the store site.
"""
from __future__ import annotations

import ast as _ast
import os as _os
import re as _re
import struct as _struct
import types as _types
from math import copysign as _copysign, inf as _inf, nan as _nan
from typing import Any, Callable, Dict, List, Optional, Tuple

CRT0_ABI_VERSION = 3

# Module-level prologue lines read statically (via AST) by the materializer.
CRT0_INIT = [
    "import os as _os, sys as _sys, re as _re",
    "import crt0 as _crt0",
    "M = _crt0.M",
    "_heap = _crt0._heap",
    "_io, _lc, _lm = _crt0._io, _crt0._lc, _crt0._lm",
    "_LongJmp = _crt0.LongJmp",
]

_lrt = None
_lc = None
_lm = None


def _import_libpy():
    """Import the LibPy *package*. A file named libpy.so (the target's C library, an
    ASTIR ELF) in a directory on sys.path must never be taken for it: CPython would try
    to load it as an extension module. Search order: sys.path, then $LIBPY_ROOT and the
    sibling checkouts ../../libpy_repo, ../../libpy."""
    import importlib.machinery as _ilm
    import importlib.util as _ilu
    import sys as _sys
    mod = _sys.modules.get("libpy")
    if mod is not None and getattr(mod, "__path__", None) is not None:
        return mod
    here = _os.path.dirname(_os.path.abspath(__file__))
    extra = []
    if _os.environ.get("LIBPY_ROOT"):
        extra.append(_os.path.abspath(_os.environ["LIBPY_ROOT"]))
    extra += [_os.path.abspath(_os.path.join(here, "..", "..", "libpy_repo")),
              _os.path.abspath(_os.path.join(here, "..", "..", "libpy"))]
    for entry in list(_sys.path) + extra:
        spec = _ilm.PathFinder.find_spec("libpy", [entry or _os.getcwd()])
        if spec is None or spec.submodule_search_locations is None:
            continue  # not found here, or a non-package (e.g. libpy.so) -> skip
        mod = _ilu.module_from_spec(spec)
        _sys.modules["libpy"] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            _sys.modules.pop("libpy", None)
            raise
        return mod
    raise ImportError("libpy package not found")


try:
    _libpy = _import_libpy()
    _lrt = _libpy.get_runtime(
        line_buffered=True if _os.environ.get("PCC_LINE_BUFFERED") else None
    )
    M = _lrt.mem
    _heap = _lrt.heap
    _io, _lc, _lm = _lrt.stdio, _lrt.libc, _lrt.libm
    LongJmp = _libpy.LongJmp
except ImportError as _e:  # no second, private memory: LibPy owns memory, views and heap
    raise ImportError(
        "crt0: the LibPy runtime is not importable (put the libpy package on PYTHONPATH "
        "or set LIBPY_ROOT)"
    ) from _e

# ABI vocabulary and memory intrinsics belong to the memory owner (LibPy).
from libpy.abi import cfunc, const, intrinsic, pure  # noqa: E402
from libpy import memops as _memops  # noqa: E402
from libpy.memops import (  # noqa: E402,F401
    ld_bool, ld_i8, ld_u8, ld_i16, ld_u16, ld_i32, ld_u32, ld_i64, ld_u64, ld_ptr, ld_f32, ld_f64,
    st_bool, st_i8, st_u8, st_i16, st_u16, st_i32, st_u32, st_i64, st_u64, st_ptr, st_f32, st_f64,
    ldu_bool, ldu_i8, ldu_u8, ldu_i16, ldu_u16, ldu_i32, ldu_u32, ldu_i64, ldu_u64, ldu_ptr,
    ldu_f32, ldu_f64,
    stu_bool, stu_i8, stu_u8, stu_i16, stu_u16, stu_i32, stu_u32, stu_i64, stu_u64, stu_ptr,
    stu_f32, stu_f64,
    asg_i8, asg_u8, asg_i16, asg_u16, asg_i32, asg_u32, asg_i64, asg_u64, asg_f32, asg_f64,
    mem_copy, mem_slice, mem_put_bytes, mem_put_raw,
)


def bind_memory(mem_obj: Any, heap_obj: Any = None) -> None:
    """Attach an external memory/heap backend (e.g. from elf_run.ElfLoader)."""
    global M, _heap
    M = mem_obj
    _memops.bind(mem_obj)
    if heap_obj is not None:
        _heap = heap_obj


# ---------- Process-wide Function Pointer Registry (_FN) ----------


class CInvalidFnPtrError(RuntimeError):
    """Raised when dereferencing or calling a NULL or unregistered function address (SIGSEGV analog)."""

    def __init__(self, addr: Any) -> None:
        self.addr = addr
        if isinstance(addr, int):
            super().__init__(f"Invalid function pointer address: 0x{addr:x}")
        else:
            super().__init__(f"Invalid function pointer value: {addr!r}")


_FN: Dict[int, Callable[..., Any]] = {}


def fn_unregister_module(mod_ns: Dict[str, Any]) -> int:
    """Remove all registered functions whose __globals__ is `mod_ns` (called on dlclose)."""
    dead = [k for k, fn in _FN.items() if getattr(fn, "__globals__", None) is mod_ns]
    for k in dead:
        del _FN[k]
    return len(dead)


@intrinsic("fn.to_addr", mode="call")
def fn_to_addr(f: Any) -> int:
    """Convert Python function object -> integer address id(f), registering in _FN. None/0 -> 0."""
    if f is None or f == 0:
        return 0
    if callable(f):
        a = id(f)
        _FN[a] = f
        return a
    if isinstance(f, int):
        return f
    raise CInvalidFnPtrError(f)


@intrinsic("fn.from_addr", mode="call", pure=True)
def addr_to_fn(a: Any) -> Optional[Callable[..., Any]]:
    """Convert integer address -> Python function object via _FN. 0/None -> None; miss -> CInvalidFnPtrError."""
    if a is None or a == 0:
        return None
    if callable(a):
        return a
    if isinstance(a, int):
        fn = _FN.get(a)
        if fn is None:
            raise CInvalidFnPtrError(a)
        return fn
    raise CInvalidFnPtrError(a)


@pure
@intrinsic("fn.resolve", mode="call")
def fn_resolve(a: Any) -> Callable[..., Any]:
    """Resolve a function pointer for invocation: 0/None or miss -> CInvalidFnPtrError."""
    if a is None or a == 0:
        raise CInvalidFnPtrError(0)
    if callable(a):
        return a
    if isinstance(a, int):
        fn = _FN.get(a)
        if fn is None:
            raise CInvalidFnPtrError(a)
        return fn
    raise CInvalidFnPtrError(a)


@intrinsic("fn.call", mode="call")
def fn_call(f: Any, *args: Any) -> Any:
    """Invoke a function pointer in either representation (callable or integer address)."""
    if f is None or f == 0:
        raise CInvalidFnPtrError(0)
    if callable(f):
        return f(*args)
    if isinstance(f, int):
        fn = _FN.get(f)
        if fn is None:
            raise CInvalidFnPtrError(f)
        return fn(*args)
    raise CInvalidFnPtrError(f)


@intrinsic("fn.eq", mode="call", const=True)
def fn_eq(a: Any, b: Any) -> int:
    """Compare two function pointers regardless of representation (callable vs int address vs None/0)."""
    na = 0 if (a is None or a == 0) else (id(a) if callable(a) else int(a))
    nb = 0 if (b is None or b == 0) else (id(b) if callable(b) else int(b))
    return 1 if na == nb else 0


# ---------- Float / Int arithmetic helpers ----------

_S4U = _struct.Struct("<I")
_SF = _struct.Struct("<f")
_SD = _struct.Struct("<d")
_pkf, _upf = _SF.pack, _SF.unpack
_pkd, _upd = _SD.pack, _SD.unpack


@const
@intrinsic("flt.f32", mode="call")
def flt_f32(v: Any) -> float:
    x = float(v)
    if abs(x) > 3.4028234663852886e+38:
        return _copysign(_inf, x)
    return _upf(_pkf(x))[0]


@const
@intrinsic("flt.fadd", mode="inline")
def flt_fadd(a: float, b: float) -> float:
    return _crt0.flt_f32(a + b)


@const
@intrinsic("flt.fsub", mode="inline")
def flt_fsub(a: float, b: float) -> float:
    return _crt0.flt_f32(a - b)


@const
@intrinsic("flt.fmul", mode="inline")
def flt_fmul(a: float, b: float) -> float:
    return _crt0.flt_f32(a * b)


@const
@intrinsic("flt.fdiv", mode="call")
def flt_fdiv(a: float, b: float) -> float:
    if b == 0.0:
        return _nan if a == 0.0 else _copysign(_inf, a * _copysign(1.0, b))
    return flt_f32(a / b)


@const
@intrinsic("flt.ddiv", mode="call")
def flt_ddiv(a: float, b: float) -> float:
    if b == 0.0:
        return _nan if a == 0.0 else _copysign(_inf, a * _copysign(1.0, b))
    return a / b


@const
@intrinsic("flt.dec", mode="call")
def flt_dec(f: str, w0: int, w1: int) -> float:
    if f == "f":
        return _upf(_S4U.pack(w0))[0]
    return _upd(_S4U.pack(w0) + _S4U.pack(w1))[0]


@const
@intrinsic("flt.num", mode="call")
def flt_num(s: str) -> float:
    return float.fromhex(s) if ("x" in s or "X" in s) else float(s)


@const
@intrinsic("int.tdiv", mode="call")
def int_tdiv(a: int, b: int) -> int:
    return -(abs(a) // abs(b)) if (a < 0) != (b < 0) else abs(a) // abs(b)


@const
@intrinsic("int.tmod", mode="call")
def int_tmod(a: int, b: int) -> int:
    return -(abs(a) % abs(b)) if a < 0 else (abs(a) % abs(b))


# ---------- Memory, heap, static init, and process lifecycle ----------


@intrinsic("mem.reserve", mode="inline")
def mem_reserve(n: int) -> None:
    M.reserve(n)


@intrinsic("mem.set_brk", mode="inline")
def mem_set_brk(n: int) -> None:
    _heap.set_brk(n)


@intrinsic("mem.alloc", mode="inline")
def mem_alloc(n: int) -> int:
    return _heap.malloc(n)


@intrinsic("mem.free", mode="inline")
def mem_free(a: int) -> None:
    _heap.free(a)










@intrinsic("mem.close", mode="inline")
def mem_close() -> None:
    _io.close_files()


@intrinsic("mem.mkargv", mode="call")
def mem_mkargv(v: List[str]) -> Tuple[int, int]:
    ps = []
    for s in v:
        b = s.encode("utf-8") + b"\x00"
        a = _heap.malloc(len(b))
        M.write_bytes(a, b)
        ps.append(a)
    arr = _heap.malloc((len(ps) + 1) * 8)
    for i, p in enumerate(ps):
        M.wr_u_u64(arr + i * 8, p)
    M.wr_u_u64(arr + len(ps) * 8, 0)
    return len(ps), arr


# ---------- Explicit Alignment Intrinsics ----------


class CAlignError(RuntimeError):
    """Raised when __builtin_require_aligned fails a runtime alignment check."""

    def __init__(self, addr: int, align: int) -> None:
        self.addr = addr
        self.align = align
        super().__init__(
            f"Unaligned pointer in __builtin_require_aligned: addr=0x{addr:x} is not aligned to {align}"
        )


@const
@intrinsic("align.check", mode="inline")
def align_check(a: int, align: int) -> int:
    return 1 if (a & (align - 1)) == 0 else 0


@intrinsic("align.cast", mode="call")
def align_cast(a: int, align: int) -> int:
    if (a & (align - 1)) != 0:
        raise CAlignError(a, align)
    return a


# ---------- C Debug Line Compilation (0 ns runtime overhead) ----------


def compile_c_py(src: str, default_filename: str = "<c>") -> _types.CodeType:
    """Compile materialized Python source honoring `#@line <file>:<line>` markers.

    Fast path: if no `#@line ` marker is present, delegates directly to `compile()`.
    When markers are present:
      1. Sets every AST node's `lineno` / `end_lineno` to the active C line number.
      2. Compiles the AST into a Python code object (populating `co_linetable`).
      3. Recursively updates each function's `CodeType.co_filename` via `.replace()`
         so functions from included headers report `<header.h>:<line>` while functions
         from `.c` files report `<file.c>:<line>`.
    """
    if "#@line " not in src:
        return compile(src, default_filename, "exec")

    line_map: Dict[int, Tuple[str, int]] = {}
    cur_file = default_filename
    cur_line = 1
    for py_lineno, raw_line in enumerate(src.splitlines(), 1):
        stripped = raw_line.strip()
        if stripped.startswith("#@line "):
            payload = stripped[7:].strip()
            if ":" in payload:
                f_part, l_part = payload.rsplit(":", 1)
                try:
                    cur_line = int(l_part)
                    if f_part:
                        cur_file = f_part
                except ValueError:
                    pass
        line_map[py_lineno] = (cur_file, cur_line)

    tree = _ast.parse(src, filename=default_filename, mode="exec")
    func_files: Dict[Tuple[str, int], str] = {}
    func_files_by_name: Dict[str, str] = {}

    for node in _ast.walk(tree):
        orig_ln = getattr(node, "lineno", None)
        if orig_ln is not None:
            mapped_file, mapped_line = line_map.get(orig_ln, (default_filename, orig_ln))
            if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                func_files[(node.name, mapped_line)] = mapped_file
                func_files_by_name[node.name] = mapped_file
            node.lineno = mapped_line
            node.end_lineno = mapped_line

    _ast.fix_missing_locations(tree)
    code = compile(tree, default_filename, "exec")

    def _patch_code(c: _types.CodeType, parent_file: str) -> _types.CodeType:
        if c.co_name == "<module>":
            fn_file = parent_file
        else:
            fn_file = func_files.get(
                (c.co_name, c.co_firstlineno),
                func_files_by_name.get(c.co_name, parent_file),
            )
        new_consts = []
        changed = False
        for item in c.co_consts:
            if isinstance(item, _types.CodeType):
                patched = _patch_code(item, fn_file)
                if patched is not item:
                    changed = True
                new_consts.append(patched)
            else:
                new_consts.append(item)
        if fn_file != c.co_filename or changed:
            return c.replace(co_filename=fn_file, co_consts=tuple(new_consts))
        return c

    return _patch_code(code, default_filename)


def va_bytes(p: int, sz: int) -> bytes:
    return bytes(M.buf[p : p + sz])


def va_pack(va_tuple) -> int:
    if not va_tuple:
        return 0
    total = 0
    for v in va_tuple:
        if isinstance(v, (bytes, bytearray)):
            total += (len(v) + 7) & ~7
        else:
            total += 8
    p = _heap.malloc(total)
    if not p:
        raise MemoryError("out of memory")
    off = p
    for v in va_tuple:
        if isinstance(v, (bytes, bytearray)):
            M.buf[off : off + len(v)] = v
            off += (len(v) + 7) & ~7
        elif isinstance(v, float):
            M.buf[off : off + 8] = _struct.pack("<d", v)
            off += 8
        else:
            M.buf[off : off + 8] = _struct.pack("<Q", int(v) & 0xFFFFFFFFFFFFFFFF)
            off += 8
    return p


# ---------- Convenience alias for self-referencing inline templates ----------
_crt0 = __import__(__name__)


def fixunsdfdi(x: float) -> int:
    return int(x) & 0xFFFFFFFFFFFFFFFF


def cpyast_assert_fail(file_p: int, line: int, expr_p: int) -> None:
    b = M.buf
    ef = b.find(b"\x00", file_p)
    ee = b.find(b"\x00", expr_p)
    sf = bytes(b[file_p:ef]).decode("latin1") if ef >= 0 else ""
    se = bytes(b[expr_p:ee]).decode("latin1") if ee >= 0 else ""
    _sys.stderr.write(f"Assertion failed: {se} at {sf}:{line}\n")
    raise SystemExit(1)


def c_readlink(path_p: int, buf_p: int, bufsiz: int) -> int:
    b = M.buf
    ep = b.find(b"\x00", path_p)
    ps = bytes(b[path_p:ep]).decode("latin1") if ep >= 0 else ""
    try:
        tgt = _os.readlink(ps).encode("latin1")
        n = min(len(tgt), int(bufsiz))
        b[buf_p:buf_p + n] = tgt[:n]
        return n
    except OSError:
        return -1


def c_execvp(file_p: int, argv_p: int) -> int:
    b = M.buf
    ef = b.find(b"\x00", file_p)
    fn = bytes(b[file_p:ef]).decode("latin1") if ef >= 0 else ""
    args = []
    p = argv_p
    while True:
        ap = ld_ptr(p)
        if not ap:
            break
        ea = b.find(b"\x00", ap)
        args.append(bytes(b[ap:ea]).decode("latin1") if ea >= 0 else "")
        p += 8
    _os.execvp(fn, args)
    return -1
