#!/usr/bin/env python3
"""Process-wide C runtime (crt0) for Python-targeted TinyCC (ASTIR & PCCIR).

Provides:
  1. Process-wide linear memory (backed by LibPy when available, or built-in
     FlatMemory fallback for standalone ASTIR / elf_run execution).
  2. Process-wide function-pointer registry `_FN` with two-representation helpers
     (Python callable <-> integer `id(f)`), `CInvalidFnPtrError` on miss, and
     module cleanup on `dlclose`.
  3. All compiler intrinsics as regular Python functions decorated with
     `@intrinsic(op, mode="inline"|"call", pure=..., const=...)`, `@pure`,
     and `@const`. Materializers inspect these decorators statically (via AST)
     to decide whether to inline the body or emit a call into `crt0`.
  4. External C symbol binding tables `CRT0_SYMS` / `CRT0_FNS`. Together with
     `CRT0_ABI_VERSION`, `CRT0_INIT`, and the decorators above, they form the
     single contract source inspected statically (via AST) by materializers
     (tools/pccir_to_py.py); no separate ABI header is involved.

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


# ---------- External C symbol binding tables (single contract source) ----------
# Materializers read these statically via AST and emit them into generated modules:
#   CRT0_SYMS: c_name -> single-line Python expression, emitted as `c_name = <expr>`.
#   CRT0_FNS:  c_name -> single-line Python `def`, emitted verbatim.
CRT0_SYMS = {
    "_malloc": "_heap.malloc",
    "_calloc": "_heap.calloc",
    "_realloc": "_heap.realloc",
    "_free": "_heap.free",
    "_putchar": "_io.putchar",
    "_getchar": "_io.getchar",
    "_putc": "_io.fputc",
    "_fputc": "_io.fputc",
    "_getc": "_io.fgetc",
    "_fgetc": "_io.fgetc",
    "_ungetc": "_io.ungetc",
    "_puts": "_io.puts",
    "_fputs": "_io.fputs",
    "_fgets": "_io.fgets",
    "_fread": "_io.fread",
    "_fwrite": "_io.fwrite",
    "_fopen": "_io.fopen",
    "_fclose": "_io.fclose",
    "_fflush": "_io.fflush",
    "_feof": "_io.feof",
    "_ferror": "_io.ferror",
    "_clearerr": "_io.clearerr",
    "_fseek": "_io.fseek",
    "_ftell": "_io.ftell",
    "_rewind": "_io.rewind",
    "_setvbuf": "_io.setvbuf",
    "_setbuf": "_io.setbuf",
    "_setlinebuf": "_io.setlinebuf",
    "_printf": "_io.printf",
    "_fprintf": "_io.fprintf",
    "_sprintf": "_io.sprintf",
    "_snprintf": "_io.snprintf",
    "_vprintf": "_io.vprintf",
    "_vfprintf": "_io.vfprintf",
    "_vsprintf": "_io.vsprintf",
    "_vsnprintf": "_io.vsnprintf",
    "_sscanf": "_lc.sscanf",
    "_scanf": "_lc.scanf",
    "_fscanf": "_lc.fscanf",
    "_gets": "_lc.gets",
    "_time": "_lc.time",
    "_clock": "_lc.clock",
    "_difftime": "_lc.difftime",
    "_localtime": "_lc.localtime",
    "_gmtime": "_lc.gmtime",
    "_localtime_r": "_lc.localtime_r",
    "_gmtime_r": "_lc.gmtime_r",
    "_mktime": "_lc.mktime",
    "_strftime": "_lc.strftime",
    "_asctime": "_lc.asctime",
    "_ctime": "_lc.ctime",
    "_gettimeofday": "_lc.gettimeofday",
    "_clock_gettime": "_lc.clock_gettime",
    "_nanosleep": "_lc.nanosleep",
    "_write": "_lc.write",
    "_read": "_lc.read",
    "_usleep": "_lc.usleep",
    "_sleep": "_lc.sleep",
    "_getpid": "_lc.getpid",
    "_getppid": "_lc.getppid",
    "_getuid": "_lc.getuid",
    "_geteuid": "_lc.geteuid",
    "_getgid": "_lc.getgid",
    "_isatty": "_lc.isatty",
    "_open": "_lc.open",
    "_creat": "_lc.creat",
    "_close": "_lc.close",
    "_lseek": "_lc.lseek",
    "_unlink": "_lc.unlink",
    "_access": "_lc.access",
    "__exit": "_lc._exit",
    "_system": "_lc.system",
    "_strtok": "_lc.strtok",
    "_strtok_r": "_lc.strtok_r",
    "_strcasecmp": "_lc.strcasecmp",
    "_strncasecmp": "_lc.strncasecmp",
    "_strndup": "_lc.strndup",
    "_longjmp": "_lc.longjmp",
    "__longjmp": "_lc.longjmp",
    "_siglongjmp": "_lc.longjmp",
    "___errno_location": "_lc.errno_location",
    "_strtod": "_lc.strtod",
    "_strtof": "_lc.strtof",
    "_strtold": "_lc.strtold",
    "_strtol": "_lc.strtol",
    "_strtoll": "_lc.strtoll",
    "_strtoul": "_lc.strtoul",
    "_strtoull": "_lc.strtoull",
    "_getenv": "_lc.getenv",
    "_getcwd": "_lc.getcwd",
    "_realpath": "_lc.realpath",
    "_remove": "_lc.remove",
    "_fdopen": "_lc.fdopen",
    "_strcpy": "_lc.strcpy",
    "_strncpy": "_lc.strncpy",
    "_strcat": "_lc.strcat",
    "_strrchr": "_lc.strrchr",
    "_strdup": "_lc.strdup",
    "_memcmp": "_lc.memcmp",
    "_memchr": "_lc.memchr",
    "_memmove": "_lc.memmove",
    "_strpbrk": "_lc.strpbrk",
    "_strerror": "_lc.strerror",
    "_isalnum": "_lc.isalnum",
    "_signal": "_lc.signal",
    "_sigemptyset": "_lc.sigemptyset",
    "_sigaction": "_lc.sigaction",
    "_sem_init": "_lc.sem_init",
    "_sem_wait": "_lc.sem_wait",
    "_sem_post": "_lc.sem_post",
    "_sem_destroy": "_lc.sem_destroy",
    "_sin": "_lm.sin",
    "_cos": "_lm.cos",
    "_tan": "_lm.tan",
    "_asin": "_lm.asin",
    "_acos": "_lm.acos",
    "_atan": "_lm.atan",
    "_atan2": "_lm.atan2",
    "_sinh": "_lm.sinh",
    "_cosh": "_lm.cosh",
    "_tanh": "_lm.tanh",
    "_exp": "_lm.exp",
    "_exp2": "_lm.exp2",
    "_expm1": "_lm.expm1",
    "_log": "_lm.log",
    "_log10": "_lm.log10",
    "_log2": "_lm.log2",
    "_log1p": "_lm.log1p",
    "_pow": "_lm.pow",
    "_sqrt": "_lm.sqrt",
    "_cbrt": "_lm.cbrt",
    "_hypot": "_lm.hypot",
    "_fabs": "_lm.fabs",
    "_copysign": "_lm.copysign",
    "_floor": "_lm.floor",
    "_ceil": "_lm.ceil",
    "_trunc": "_lm.trunc",
    "_round": "_lm.round",
    "_fmod": "_lm.fmod",
    "_remainder": "_lm.remainder",
    "_ldexp": "_lm.ldexp",
    "_ldexpl": "_lm.ldexp",
    "_frexp": "_lm.frexp",
    "_modf": "_lm.modf",
    "_fmin": "_lm.fmin",
    "_fmax": "_lm.fmax",
    "_isnan": "_lm.isnan",
    "_isinf": "_lm.isinf",
    "_isfinite": "_lm.isfinite",
    "_signbit": "_lm.signbit",
    "___fixunsdfdi": "_crt0.fixunsdfdi",
    "___fixunssfdi": "_crt0.fixunsdfdi",
    "___cpyast_assert_fail": "_crt0.cpyast_assert_fail",
    "_readlink": "_crt0.c_readlink",
    "_execvp": "_crt0.c_execvp",
}


CRT0_FNS = {
    "_exit": "def _exit(n): _io.close_files(); _sys.exit(n)",
    "_qsort": "def _qsort(base, nmemb, size, cmp_id): _lc.qsort(base, nmemb, size, _crt0.fn_resolve(cmp_id))",
    "_memcpy": "def _memcpy(d, s, k): M.buf[d:d+k] = M.buf[s:s+k]; return d",
    "_memset": "def _memset(d, c, k): M.buf[d:d+k] = bytes([c & 0xff]) * k; return d",
    "_strlen": "def _strlen(p): e = M.buf.find(b'\\0', p); return (e if e >= 0 else len(M.buf)) - p",
    "_strcmp": "def _strcmp(a, b): x, y = M.read_cstr(a), M.read_cstr(b); return (x > y) - (x < y)",
    "_strncmp": "def _strncmp(a, b, n): x, y = M.buf[a:a+n].split(b'\\0', 1)[0], M.buf[b:b+n].split(b'\\0', 1)[0]; return (x > y) - (x < y)",
    "_strchr": "def _strchr(p, c): s = M.read_cstr(p); i = s.find(c & 0xff) if (c & 0xff) else len(s); return (p + i) if i >= 0 else 0",
    "_strstr": "def _strstr(h, n): i = M.read_cstr(h).find(M.read_cstr(n)); return (h + i) if i >= 0 else 0",
    "_strcspn": "def _strcspn(p, q): s, t = M.read_cstr(p), set(M.read_cstr(q)); return next((i for i, b in enumerate(s) if b in t), len(s))",
    "_atoi": "def _atoi(p): m = _re.match(r'\\s*([+-]?\\d+)', M.read_cstr(p).decode('latin1')); return int(m.group(1)) if m else 0",
    "_isalpha": "def _isalpha(c): return 97 <= (c | 32) <= 122",
    "_isdigit": "def _isdigit(c): return 48 <= c <= 57",
    "_isspace": "def _isspace(c): return c in (32, 9, 10, 11, 12, 13)",
    "_isupper": "def _isupper(c): return 65 <= c <= 90",
    "_islower": "def _islower(c): return 97 <= c <= 122",
    "_toupper": "def _toupper(c): return c - 32 if 97 <= c <= 122 else c",
    "_tolower": "def _tolower(c): return c + 32 if 65 <= c <= 90 else c",
    "_abs": "def _abs(x): return -x if x < 0 else x",
    "_labs": "def _labs(x): return -x if x < 0 else x",
    "_llabs": "def _llabs(x): return -x if x < 0 else x",
}

# ---------- Intrinsic metadata decorators ----------


def intrinsic(
    op: str,
    *,
    mode: str = "inline",
    pure: bool = False,
    const: bool = False,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Declare a crt0 function as a compiler intrinsic.

    Args:
        op: Canonical compiler intrinsic key (e.g. 'ld.i32', 'st.i32', 'int.tdiv').
        mode: 'inline' to substitute the function body at the call site, or
              'call' to emit a call to `_crt0.<func_name>(...)`.
        pure: Like GCC `__attribute__((pure))` (reads memory, no side effects).
        const: Like GCC `__attribute__((const))` (depends only on arguments).
    """
    if mode not in ("inline", "call"):
        raise ValueError(f"Unsupported intrinsic mode {mode!r} for {op!r}")

    def _wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
        meta = getattr(fn, "__intrinsic__", {})
        meta.update({"op": op, "mode": mode, "pure": bool(pure or const), "const": bool(const)})
        fn.__intrinsic__ = meta
        return fn

    return _wrap


def pure(fn: Callable[..., Any]) -> Callable[..., Any]:
    """GCC-style __attribute__((pure)) marker."""
    meta = getattr(fn, "__intrinsic__", {})
    meta["pure"] = True
    fn.__intrinsic__ = meta
    return fn


def const(fn: Callable[..., Any]) -> Callable[..., Any]:
    """GCC-style __attribute__((const)) marker (implies pure)."""
    meta = getattr(fn, "__intrinsic__", {})
    meta["pure"] = True
    meta["const"] = True
    fn.__intrinsic__ = meta
    return fn


# ---------- Fallback flat memory (when LibPy is not installed) ----------


class _FallbackMem:
    """Minimal bytearray-backed memory matching the LibPy M.* interface."""

    def __init__(self, initial_size: int = 1 << 20) -> None:
        self.buf = bytearray(initial_size)
        self._views()

    def _views(self) -> None:
        mv = memoryview(self.buf)
        self.i8 = mv.cast("b")
        self.u8 = mv.cast("B")
        self.i16 = mv.cast("h")
        self.u16 = mv.cast("H")
        self.i32 = mv.cast("i")
        self.u32 = mv.cast("I")
        self.i64 = mv.cast("q")
        self.u64 = mv.cast("Q")
        self.f32 = mv.cast("f")
        self.f64 = mv.cast("d")

    def reserve(self, n: int) -> None:
        if n > len(self.buf):
            new_len = max(len(self.buf), 65536)
            while new_len < n:
                new_len *= 2
            # Release views before resizing bytearray
            self.i8 = self.u8 = self.i16 = self.u16 = None
            self.i32 = self.u32 = self.i64 = self.u64 = None
            self.f32 = self.f64 = None
            self.buf.extend(b"\x00" * (new_len - len(self.buf)))
            self._views()

    def write_bytes(self, addr: int, data: bytes) -> None:
        self.reserve(addr + len(data))
        self.buf[addr : addr + len(data)] = data

    def rd_u_i8(self, a: int) -> int: return _struct.unpack_from("<b", self.buf, a)[0]
    def rd_u_u8(self, a: int) -> int: return self.buf[a]
    def rd_u_i16(self, a: int) -> int: return _struct.unpack_from("<h", self.buf, a)[0]
    def rd_u_u16(self, a: int) -> int: return _struct.unpack_from("<H", self.buf, a)[0]
    def rd_u_i32(self, a: int) -> int: return _struct.unpack_from("<i", self.buf, a)[0]
    def rd_u_u32(self, a: int) -> int: return _struct.unpack_from("<I", self.buf, a)[0]
    def rd_u_i64(self, a: int) -> int: return _struct.unpack_from("<q", self.buf, a)[0]
    def rd_u_u64(self, a: int) -> int: return _struct.unpack_from("<Q", self.buf, a)[0]
    def rd_u_f32(self, a: int) -> float: return _struct.unpack_from("<f", self.buf, a)[0]
    def rd_u_f64(self, a: int) -> float: return _struct.unpack_from("<d", self.buf, a)[0]

    def wr_u_i8(self, a: int, v: int) -> None: _struct.pack_into("<b", self.buf, a, v)
    def wr_u_u8(self, a: int, v: int) -> None: self.buf[a] = v
    def wr_u_i16(self, a: int, v: int) -> None: _struct.pack_into("<h", self.buf, a, v)
    def wr_u_u16(self, a: int, v: int) -> None: _struct.pack_into("<H", self.buf, a, v)
    def wr_u_i32(self, a: int, v: int) -> None: _struct.pack_into("<i", self.buf, a, v)
    def wr_u_u32(self, a: int, v: int) -> None: _struct.pack_into("<I", self.buf, a, v)
    def wr_u_i64(self, a: int, v: int) -> None: _struct.pack_into("<q", self.buf, a, v)
    def wr_u_u64(self, a: int, v: int) -> None: _struct.pack_into("<Q", self.buf, a, v)
    def wr_u_f32(self, a: int, v: float) -> None: _struct.pack_into("<f", self.buf, a, v)
    def wr_u_f64(self, a: int, v: float) -> None: _struct.pack_into("<d", self.buf, a, v)


class _FallbackHeap:
    def __init__(self, mem: _FallbackMem) -> None:
        self.mem = mem
        self.brk = 64
        self.blocks: Dict[int, int] = {}

    def set_brk(self, n: int) -> None:
        self.brk = max(self.brk, int(n))

    def malloc(self, size: int) -> int:
        n = max(16, (int(size) + 15) & ~15)
        ptr = (self.brk + 15) & ~15
        self.mem.reserve(ptr + n)
        self.brk = ptr + n
        self.blocks[ptr] = n
        return ptr

    def free(self, ptr: int) -> None:
        self.blocks.pop(int(ptr), None)

    def realloc(self, ptr: int, new_size: int) -> int:
        ptr = int(ptr)
        if ptr == 0:
            return self.malloc(new_size)
        if new_size <= 0:
            self.free(ptr)
            return 0
        old_sz = self.blocks.get(ptr, 0)
        if new_size <= old_sz:
            return ptr
        new_ptr = self.malloc(new_size)
        self.mem.buf[new_ptr : new_ptr + old_sz] = self.mem.buf[ptr : ptr + old_sz]
        self.free(ptr)
        return new_ptr


class _FallbackIO:
    def close_files(self) -> None:
        pass


class LongJmp(Exception):
    def __init__(self, buf: int, val: int) -> None:
        self.buf = buf
        self.val = val


# Initialize process-wide LibPy runtime if available, otherwise fallback
_libpy = None
_lrt = None
_lc = None
_lm = None
try:
    try:
        import libpy as _libpy  # type: ignore
    except ImportError:
        import sys as _sys
        _here = _os.path.dirname(_os.path.abspath(__file__))
        _cands = []
        if _os.environ.get("LIBPY_ROOT"):
            _cands.append(_os.path.abspath(_os.environ["LIBPY_ROOT"]))
        _cands.extend([
            _os.path.abspath(_os.path.join(_here, "..", "..", "libpy_repo")),
            _os.path.abspath(_os.path.join(_here, "..", "..", "libpy")),
        ])
        for _c in _cands:
            if _os.path.isdir(_os.path.join(_c, "libpy")) and _c not in _sys.path:
                _sys.path.insert(0, _c)
                break
        import libpy as _libpy  # type: ignore

    _lrt = _libpy.get_runtime(
        line_buffered=True if _os.environ.get("PCC_LINE_BUFFERED") else None
    )
    M = _lrt.mem
    _heap = _lrt.heap
    _io, _lc, _lm = _lrt.stdio, _lrt.libc, _lrt.libm
    LongJmp = _libpy.LongJmp
except Exception:
    M = _FallbackMem()
    _heap = _FallbackHeap(M)
    _io = _FallbackIO()


def bind_memory(mem_obj: Any, heap_obj: Any = None) -> None:
    """Attach an external memory/heap backend (e.g. from elf_run.ElfLoader)."""
    global M, _heap
    M = mem_obj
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


# ---------- Aligned memory loads & stores (NO masking in stores) ----------


@pure
@intrinsic("ld.i8", mode="inline")
def ld_i8(a: int) -> int:
    return M.i8[a]


@pure
@intrinsic("ld.u8", mode="inline")
def ld_u8(a: int) -> int:
    return M.buf[a]


@pure
@intrinsic("ld.i16", mode="inline")
def ld_i16(a: int) -> int:
    return M.i16[a >> 1]


@pure
@intrinsic("ld.u16", mode="inline")
def ld_u16(a: int) -> int:
    return M.u16[a >> 1]


@pure
@intrinsic("ld.i32", mode="inline")
def ld_i32(a: int) -> int:
    return M.i32[a >> 2]


@pure
@intrinsic("ld.u32", mode="inline")
def ld_u32(a: int) -> int:
    return M.u32[a >> 2]


@pure
@intrinsic("ld.i64", mode="inline")
def ld_i64(a: int) -> int:
    return M.i64[a >> 3]


@pure
@intrinsic("ld.u64", mode="inline")
def ld_u64(a: int) -> int:
    return M.u64[a >> 3]


@pure
@intrinsic("ld.f32", mode="inline")
def ld_f32(a: int) -> float:
    return M.f32[a >> 2]


@pure
@intrinsic("ld.f64", mode="inline")
def ld_f64(a: int) -> float:
    return M.f64[a >> 3]


@intrinsic("st.i8", mode="inline")
def st_i8(a: int, v: int) -> None:
    M.i8[a] = ((v + 0x80) & 0xFF) - 0x80


@intrinsic("st.u8", mode="inline")
def st_u8(a: int, v: int) -> None:
    M.buf[a] = v & 0xFF


@intrinsic("st.i16", mode="inline")
def st_i16(a: int, v: int) -> None:
    M.i16[a >> 1] = ((v + 0x8000) & 0xFFFF) - 0x8000


@intrinsic("st.u16", mode="inline")
def st_u16(a: int, v: int) -> None:
    M.u16[a >> 1] = v & 0xFFFF


@intrinsic("st.i32", mode="inline")
def st_i32(a: int, v: int) -> None:
    M.i32[a >> 2] = ((v + 0x80000000) & 0xFFFFFFFF) - 0x80000000


@intrinsic("st.u32", mode="inline")
def st_u32(a: int, v: int) -> None:
    M.u32[a >> 2] = v & 0xFFFFFFFF


@intrinsic("st.i64", mode="inline")
def st_i64(a: int, v: int) -> None:
    M.i64[a >> 3] = ((v + 0x8000000000000000) & 0xFFFFFFFFFFFFFFFF) - 0x8000000000000000


@intrinsic("st.u64", mode="inline")
def st_u64(a: int, v: int) -> None:
    M.u64[a >> 3] = v & 0xFFFFFFFFFFFFFFFF


@intrinsic("st.f32", mode="inline")
def st_f32(a: int, v: float) -> None:
    M.f32[a >> 2] = v


@intrinsic("st.f64", mode="inline")
def st_f64(a: int, v: float) -> None:
    M.f64[a >> 3] = v


# ---------- Unaligned memory loads & stores (NO masking in stores) ----------


@pure
@intrinsic("ldu.i8", mode="inline")
def ldu_i8(a: int) -> int:
    return M.rd_u_i8(a)


@pure
@intrinsic("ldu.u8", mode="inline")
def ldu_u8(a: int) -> int:
    return M.rd_u_u8(a)


@pure
@intrinsic("ldu.i16", mode="inline")
def ldu_i16(a: int) -> int:
    return M.rd_u_i16(a)


@pure
@intrinsic("ldu.u16", mode="inline")
def ldu_u16(a: int) -> int:
    return M.rd_u_u16(a)


@pure
@intrinsic("ldu.i32", mode="inline")
def ldu_i32(a: int) -> int:
    return M.rd_u_i32(a)


@pure
@intrinsic("ldu.u32", mode="inline")
def ldu_u32(a: int) -> int:
    return M.rd_u_u32(a)


@pure
@intrinsic("ldu.i64", mode="inline")
def ldu_i64(a: int) -> int:
    return M.rd_u_i64(a)


@pure
@intrinsic("ldu.u64", mode="inline")
def ldu_u64(a: int) -> int:
    return M.rd_u_u64(a)


@pure
@intrinsic("ldu.f32", mode="inline")
def ldu_f32(a: int) -> float:
    return M.rd_u_f32(a)


@pure
@intrinsic("ldu.f64", mode="inline")
def ldu_f64(a: int) -> float:
    return M.rd_u_f64(a)


@intrinsic("stu.i8", mode="inline")
def stu_i8(a: int, v: int) -> None:
    M.wr_u_i8(a, ((v + 0x80) & 0xFF) - 0x80)


@intrinsic("stu.u8", mode="inline")
def stu_u8(a: int, v: int) -> None:
    M.wr_u_u8(a, v & 0xFF)


@intrinsic("stu.i16", mode="inline")
def stu_i16(a: int, v: int) -> None:
    M.wr_u_i16(a, ((v + 0x8000) & 0xFFFF) - 0x8000)


@intrinsic("stu.u16", mode="inline")
def stu_u16(a: int, v: int) -> None:
    M.wr_u_u16(a, v & 0xFFFF)


@intrinsic("stu.i32", mode="inline")
def stu_i32(a: int, v: int) -> None:
    M.wr_u_i32(a, ((v + 0x80000000) & 0xFFFFFFFF) - 0x80000000)


@intrinsic("stu.u32", mode="inline")
def stu_u32(a: int, v: int) -> None:
    M.wr_u_u32(a, v & 0xFFFFFFFF)


@intrinsic("stu.i64", mode="inline")
def stu_i64(a: int, v: int) -> None:
    M.wr_u_i64(a, ((v + 0x8000000000000000) & 0xFFFFFFFFFFFFFFFF) - 0x8000000000000000)


@intrinsic("stu.u64", mode="inline")
def stu_u64(a: int, v: int) -> None:
    M.wr_u_u64(a, v & 0xFFFFFFFFFFFFFFFF)


@intrinsic("stu.f32", mode="inline")
def stu_f32(a: int, v: float) -> None:
    M.wr_u_f32(a, v)


@intrinsic("stu.f64", mode="inline")
def stu_f64(a: int, v: float) -> None:
    M.wr_u_f64(a, v)


# ---------- Assignment-as-expression (returns wrapped value, NO masking) ----------


@intrinsic("asg.i8", mode="call")
def asg_i8(a: int, v: int) -> int:
    M.wr_u_i8(a, v)
    return v


@intrinsic("asg.u8", mode="call")
def asg_u8(a: int, v: int) -> int:
    M.wr_u_u8(a, v)
    return v


@intrinsic("asg.i16", mode="call")
def asg_i16(a: int, v: int) -> int:
    M.wr_u_i16(a, v)
    return v


@intrinsic("asg.u16", mode="call")
def asg_u16(a: int, v: int) -> int:
    M.wr_u_u16(a, v)
    return v


@intrinsic("asg.i32", mode="call")
def asg_i32(a: int, v: int) -> int:
    M.wr_u_i32(a, v)
    return v


@intrinsic("asg.u32", mode="call")
def asg_u32(a: int, v: int) -> int:
    M.wr_u_u32(a, v)
    return v


@intrinsic("asg.i64", mode="call")
def asg_i64(a: int, v: int) -> int:
    M.wr_u_i64(a, v)
    return v


@intrinsic("asg.u64", mode="call")
def asg_u64(a: int, v: int) -> int:
    M.wr_u_u64(a, v)
    return v


@intrinsic("asg.f32", mode="call")
def asg_f32(a: int, v: float) -> float:
    M.wr_u_f32(a, v)
    return v


@intrinsic("asg.f64", mode="call")
def asg_f64(a: int, v: float) -> float:
    M.wr_u_f64(a, v)
    return v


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


@intrinsic("mem.copy", mode="call")
def mem_copy(d: int, s: int, k: int) -> int:
    M.buf[d : d + k] = M.buf[s : s + k]
    return d


@pure
@intrinsic("mem.slice", mode="inline")
def mem_slice(a: int, k: int) -> bytes:
    return bytes(M.buf[a : a + k])


@intrinsic("mem.put_bytes", mode="inline")
def mem_put_bytes(a: int, b: int, v: bytes) -> None:
    M.buf[a:b] = v


@intrinsic("mem.put_raw", mode="inline")
def mem_put_raw(a: int, b: int, v: Any) -> None:
    M.buf[a:b] = bytes(v)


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
