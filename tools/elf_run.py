#!/usr/bin/env python3
"""Pure-Python ELF64 dynamic loader & runner backed by the single process-wide
LibPy FlatMemory and crt0.py intrinsics, with dlopen/dlsym/dlclose and
on-disk marshal bytecode caching for .pycode sections."""

import hashlib
import importlib.util
import contextlib
import errno
import inspect
import io as pyio
import posixpath
import marshal
import math
import os
import re
import struct
import sys

if sys.version_info < (3, 13):
    sys.stderr.write(
        f"error: elf_run requires Python 3.13+ (py313-cpython-libpy), "
        f"got {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}\n"
    )
    sys.exit(1)
import tempfile
import time
import types
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.setrecursionlimit(max(sys.getrecursionlimit(), 100000))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crt0
from elf_ir import read_elf64_sections, read_elf64_stack_size

DT_NULL = 0
DT_NEEDED = 1
FAST_STACK_BYTES = 16384

_PYC_CACHE_MAGIC = b"ELFPYC01"
_TRUTHY = ("1", "true", "yes", "on")


def _env_truthy(var: str) -> bool:
    return os.environ.get(var, "").strip().lower() in _TRUTHY


def _get_cache_dir() -> str:
    custom = os.environ.get("ELF_RUN_CACHE_DIR", "").strip()
    if custom:
        return custom
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        return os.path.join(xdg, "tcc_elf_run")
    home = os.environ.get("HOME", "").strip()
    if home:
        return os.path.join(home, ".cache", "tcc_elf_run")
    uid = str(os.getuid()) if hasattr(os, "getuid") else "user"
    return os.path.join(tempfile.gettempdir(), f"tcc_elf_run_{uid}")


def load_or_compile_pycode(pycode: bytes, name: str) -> Tuple[types.CodeType, str, float]:
    """Load compiled CodeType for a .pycode section from marshal cache or compile it.

    Cache key includes CPython bytecode MAGIC_NUMBER, sys.flags.optimize, module
    filename (for traceback/co_filename fidelity), and raw .pycode bytes.
    Respects ELF_RUN_NO_CACHE=1 (bypass read/write) and sys.dont_write_bytecode
    / PYTHONDONTWRITEBYTECODE (skip write).
    """
    t0 = time.perf_counter()
    if _env_truthy("ELF_RUN_NO_CACHE"):
        code_obj = crt0.compile_c_py(pycode.decode("utf-8"), name)
        return code_obj, "OFF", (time.perf_counter() - t0) * 1000.0

    py_magic = importlib.util.MAGIC_NUMBER
    name_bytes = name.encode("utf-8", "surrogatepass")
    h = hashlib.sha256()
    h.update(_PYC_CACHE_MAGIC)
    h.update(py_magic)
    h.update(struct.pack("<II", sys.flags.optimize, len(name_bytes)))
    h.update(name_bytes)
    h.update(pycode)
    digest = h.digest()
    header = _PYC_CACHE_MAGIC + py_magic + struct.pack("<I", len(pycode)) + digest
    hdr_len = len(header)

    cache_dir = _get_cache_dir()
    cache_path = os.path.join(cache_dir, f"{digest.hex()[:32]}.pyc")

    try:
        with open(cache_path, "rb") as f:
            blob = f.read()
        if len(blob) > hdr_len and blob[:hdr_len] == header:
            code_obj = marshal.loads(blob[hdr_len:])
            if isinstance(code_obj, types.CodeType):
                return code_obj, "HIT", (time.perf_counter() - t0) * 1000.0
    except (OSError, ValueError, EOFError, TypeError):
        pass

    code_obj = crt0.compile_c_py(pycode.decode("utf-8"), name)
    status = "MISS"

    if sys.dont_write_bytecode:
        status = "MISS(nowrite)"
    else:
        tmp_path = f"{cache_path}.{os.getpid()}.tmp"
        try:
            os.makedirs(cache_dir, exist_ok=True)
            payload = header + marshal.dumps(code_obj)
            with open(tmp_path, "wb") as f:
                f.write(payload)
            os.replace(tmp_path, cache_path)
        except (OSError, ValueError, TypeError):
            status = "MISS(nowrite)"
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass

    return code_obj, status, (time.perf_counter() - t0) * 1000.0


_PYABI_RE = re.compile(rb"^__pyabi__ = '([0-9a-f]+)'$", re.M)


def read_dt_needed(secs: Dict[str, bytes]) -> List[str]:
    dyn = secs.get(".dynamic")
    dynstr = secs.get(".dynstr")
    if not dyn or not dynstr:
        return []
    needed: List[str] = []
    for off in range(0, len(dyn) - 15, 16):
        tag, val = struct.unpack_from("<qQ", dyn, off)
        if tag == DT_NULL:
            break
        if tag == DT_NEEDED:
            nul = dynstr.find(b"\x00", val)
            name = dynstr[val : nul if nul != -1 else len(dynstr)].decode("utf-8", "replace")
            needed.append(name)
    return needed


def find_so(name: str, search_dirs: List[str]) -> str:
    if os.path.isabs(name) and os.path.exists(name):
        return name
    for d in search_dirs:
        cand = os.path.join(d, name)
        if os.path.exists(cand):
            return cand
    raise FileNotFoundError(f"Shared library not found: {name} (searched: {search_dirs})")


class ElfLoader:
    def __init__(self, search_dirs: List[str]) -> None:
        self.search_dirs = list(search_dirs)
        _repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if _repo_root not in self.search_dirs:
            self.search_dirs.append(_repo_root)
        self.loaded: Dict[str, int] = {}  # realpath -> handle
        # handle -> (realpath, mod_exports, fini_fn, refcnt, mod_ns)
        self.handles: Dict[int, Tuple[str, Dict[str, Any], Optional[Callable[[], Any]], int, Dict[str, Any]]] = {}
        self.load_order: List[int] = []
        self.load_stats: List[Dict[str, Any]] = []
        self.next_handle = 1
        self.last_error: Optional[str] = None

        _f32_mv = memoryview(bytearray(4)).cast('f')
        def _f32(v: Any, _mv=_f32_mv) -> float:
            _mv[0] = v
            return _mv[0]
        def _fdiv(a: float, b: float) -> float:
            try:
                return a / b
            except ZeroDivisionError:
                if a == 0.0 or a != a:
                    return float('nan')
                return math.copysign(math.inf, math.copysign(1.0, a) * math.copysign(1.0, b))
        def _signed(v: Any, bits: int) -> int:
            iv = int(v) & ((1 << bits) - 1)
            return iv - (1 << bits) if iv >= (1 << (bits - 1)) else iv

        self.ns: Dict[str, Any] = {
            "__name__": "__elf_main__",
            # C primitive casts
            "i8": lambda v: _signed(v, 8),
            "u8": lambda v: int(v) & 0xFF,
            "i16": lambda v: _signed(v, 16),
            "u16": lambda v: int(v) & 0xFFFF,
            "i32": lambda v: _signed(v, 32),
            "u32": lambda v: int(v) & 0xFFFFFFFF,
            "i64": lambda v: _signed(v, 64),
            "u64": lambda v: int(v) & 0xFFFFFFFFFFFFFFFF,
            "ptr": lambda v: int(v) & 0xFFFFFFFFFFFFFFFF,
            "f32": _f32,
            "f64": float,
            "_fdiv": _fdiv,
            "_c_div": lambda a, b: (lambda q: -q if (a < 0) ^ (b < 0) else q)((-a if a < 0 else a) // (-b if b < 0 else b)),
            "_c_mod": lambda a, b: (lambda r: -r if a < 0 else r)((-a if a < 0 else a) % (-b if b < 0 else b)),
            # Single process-wide LibPy FlatMemory & TLSFHeap via crt0
            "M": crt0.M,
            "_heap": crt0._heap,
            "builtin_mem": crt0.M.buf,
            "builtin_malloc": crt0._heap.malloc,
            "builtin_memalign": crt0._heap.memalign,
            "builtin_free": crt0._heap.free,
            "builtin_realloc": crt0._heap.realloc,
            # Dynamic linker API
            "dlopen": self.dlopen,
            "dlsym": self.dlsym,
            "dlclose": self.dlclose,
            "dlerror": self.dlerror,
            # crt0 process-wide function-pointer registry & memory intrinsics
            "_crt0": crt0,
            "_LongJmp": crt0.LongJmp,
            "_FN": crt0._FN,
            "CInvalidFnPtrError": crt0.CInvalidFnPtrError,
            "CAlignError": crt0.CAlignError,
            "__tcc_align_check": crt0.align_check,
            "__tcc_align_cast": crt0.align_cast,
            "_fn_to_addr": crt0.fn_to_addr,
            "_addr_to_fn": crt0.addr_to_fn,
            "_fn_call": crt0.fn_call,
            "_fn_eq": crt0.fn_eq,
            "ld_bool": crt0.ld_bool,
            "ld_i8": crt0.ld_i8,
            "ld_u8": crt0.ld_u8,
            "ld_i16": crt0.ld_i16,
            "ld_u16": crt0.ld_u16,
            "ld_i32": crt0.ld_i32,
            "ld_u32": crt0.ld_u32,
            "ld_i64": crt0.ld_i64,
            "ld_u64": crt0.ld_u64,
            "ld_ptr": crt0.ld_u64,
            "ld_f32": crt0.ld_f32,
            "ld_f64": crt0.ld_f64,
            "st_bool": crt0.st_bool,
            "st_i8": crt0.st_i8,
            "st_u8": crt0.st_u8,
            "st_i16": crt0.st_i16,
            "st_u16": crt0.st_u16,
            "st_i32": crt0.st_i32,
            "st_u32": crt0.st_u32,
            "st_i64": crt0.st_i64,
            "st_u64": crt0.st_u64,
            "st_ptr": crt0.st_u64,
            "st_f32": crt0.st_f32,
            "st_f64": crt0.st_f64,
            "ldu_bool": crt0.ldu_bool,
            "ldu_i8": crt0.ldu_i8,
            "ldu_u8": crt0.ldu_u8,
            "ldu_i16": crt0.ldu_i16,
            "ldu_u16": crt0.ldu_u16,
            "ldu_i32": crt0.ldu_i32,
            "ldu_u32": crt0.ldu_u32,
            "ldu_i64": crt0.ldu_i64,
            "ldu_u64": crt0.ldu_u64,
            "ldu_ptr": crt0.ldu_u64,
            "ldu_f32": crt0.ldu_f32,
            "ldu_f64": crt0.ldu_f64,
            "stu_bool": crt0.stu_bool,
            "stu_i8": crt0.stu_i8,
            "stu_u8": crt0.stu_u8,
            "stu_i16": crt0.stu_i16,
            "stu_u16": crt0.stu_u16,
            "stu_i32": crt0.stu_i32,
            "stu_u32": crt0.stu_u32,
            "stu_i64": crt0.stu_i64,
            "stu_u64": crt0.stu_u64,
            "stu_ptr": crt0.stu_u64,
            "stu_f32": crt0.stu_f32,
            "stu_f64": crt0.stu_f64,
            "load_i8": crt0.ld_i8,
            "load_u8": crt0.ld_u8,
            "load_i16": crt0.ld_i16,
            "load_u16": crt0.ld_u16,
            "load_i32": crt0.ld_i32,
            "load_u32": crt0.ld_u32,
            "load_i64": crt0.ld_i64,
            "load_u64": crt0.ld_u64,
            "load_ptr": crt0.ld_u64,
            "load_f32": crt0.ld_f32,
            "load_f64": crt0.ld_f64,
        }

    def dlopen(self, path: str, flags: int = 0) -> int:
        try:
            resolved = find_so(path, self.search_dirs) if not os.path.exists(path) else path
            return self.load_elf(resolved)
        except Exception as exc:
            self.last_error = str(exc)
            return 0

    def dlsym(self, handle: int, name: str) -> Any:
        if handle == 0:
            return self.ns.get(name)
        entry = self.handles.get(handle)
        if not entry:
            self.last_error = f"invalid handle {handle}"
            return None
        return entry[1].get(name, self.ns.get(name))

    def dlclose(self, handle: int) -> int:
        entry = self.handles.get(handle)
        if not entry:
            return -1
        real, mod_exports, fini_fn, refcnt, mod_ns = entry
        refcnt -= 1
        if refcnt <= 0:
            if callable(fini_fn):
                fini_fn()
            crt0.fn_unregister_module(mod_ns)
            _sb = mod_ns.get("_STACK_BASE")
            if isinstance(_sb, int) and _sb > 0:
                crt0._heap.free(_sb)
            del self.handles[handle]
            self.loaded.pop(real, None)
            if handle in self.load_order:
                self.load_order.remove(handle)
            # Remove this module's exports from global ns (restoring earlier module's symbol if any)
            for k, v in mod_exports.items():
                if self.ns.get(k) is v:
                    del self.ns[k]
                    for prev_h in reversed(self.load_order):
                        prev_exp = self.handles[prev_h][1]
                        if k in prev_exp:
                            self.ns[k] = prev_exp[k]
                            break
        else:
            self.handles[handle] = (real, mod_exports, fini_fn, refcnt, mod_ns)
        return 0

    def dlerror(self) -> Optional[str]:
        err = self.last_error
        self.last_error = None
        return err

    def finalize_all(self) -> None:
        """Run __elf_fini__ hooks in reverse load order (ELF .fini_array semantics)."""
        for h in reversed(list(self.load_order)):
            entry = self.handles.get(h)
            if entry and callable(entry[2]):
                entry[2]()
        self.load_order.clear()

    def load_elf_bytes(self, raw: bytes, name: str = "<memory>", *, read_dep=None) -> int:
        if name in self.loaded:
            h = self.loaded[name]
            r, mex, fini, cnt, mns = self.handles[h]
            self.handles[h] = (r, mex, fini, cnt + 1, mns)
            return h

        t_total0 = time.perf_counter()
        secs = read_elf64_sections(raw)

        # 1. Recursively load DT_NEEDED dependencies first
        for dep in read_dt_needed(secs):
            dep_raw = read_dep(dep) if read_dep is not None else None
            if dep_raw is not None:
                self.load_elf_bytes(dep_raw, dep, read_dep=read_dep)
            else:
                dep_path = find_so(dep, self.search_dirs)
                self.load_elf(dep_path)

        # 2. Execute materialized .pycode section in its own module namespace
        #    seeded with the current global dynamic symbol table (self.ns).
        pycode = secs.get(".pycode")
        if not pycode:
            raise ValueError(f"ELF file {name} has no materialized .pycode section")

        # Inline LibPy intrinsics were substituted at link time from the .pyabi of the
        # LibPy linked against; refuse to run them on a runtime with different intrinsics.
        m_abi = _PYABI_RE.search(pycode)
        if m_abi is not None:
            want = m_abi.group(1).decode("ascii")
            have = crt0._memops.abi_hash()
            if want != have:
                raise RuntimeError(
                    f"{name}: materialized against LibPy ABI {want}, but the runtime LibPy "
                    f"is {have} ({crt0._memops.__file__}); relink the program"
                )

        stack_sz = read_elf64_stack_size(raw) or FAST_STACK_BYTES
        mod_ns: Dict[str, Any] = dict(self.ns)
        mod_ns["_STACK_SIZE"] = stack_sz
        before_keys = set(mod_ns.keys())
        code_obj, cache_status, load_ms = load_or_compile_pycode(pycode, name)
        t_exec0 = time.perf_counter()
        exec(code_obj, mod_ns)
        exec_ms = (time.perf_counter() - t_exec0) * 1000.0
        total_ms = (time.perf_counter() - t_total0) * 1000.0

        stat_rec = {
            "name": name,
            "cache": cache_status,
            "pycode_bytes": len(pycode),
            "load_ms": load_ms,
            "exec_ms": exec_ms,
            "total_ms": total_ms,
        }
        self.load_stats.append(stat_rec)
        if _env_truthy("ELF_RUN_STATS"):
            sys.stderr.write(
                f"[elf_run] {os.path.basename(name)}: cache={cache_status} "
                f"pycode={len(pycode)}B load={load_ms:.2f}ms "
                f"exec={exec_ms:.2f}ms total={total_ms:.2f}ms\n"
            )

        # Run optional module constructor
        init_fn = mod_ns.get("__elf_init__")
        if callable(init_fn) and "__elf_init__" not in before_keys:
            init_fn()

        fini_fn = mod_ns.get("__elf_fini__")
        if not (callable(fini_fn) and "__elf_fini__" not in before_keys):
            fini_fn = None

        # If the module provides explicit __elf_exports__, publish only those into global ns
        # (prevents internal Python helpers/builtins like open/pow/round from colliding).
        explicit_exports = mod_ns.get("__elf_exports__")
        if isinstance(explicit_exports, dict) and "__elf_exports__" not in before_keys:
            mod_exports = dict(explicit_exports)
        else:
            mod_exports = {
                k: mod_ns[k]
                for k in (set(mod_ns.keys()) - before_keys)
                if k not in ("__elf_init__", "__elf_fini__", "__elf_exports__", "SP", "HP", "_STACK_BASE", "_STACK_SIZE", "_STACK_SZ")
            }

        self.ns.update(mod_exports)

        h = self.next_handle
        self.next_handle += 1
        self.loaded[name] = h
        self.handles[h] = (name, mod_exports, fini_fn, 1, mod_ns)
        self.load_order.append(h)
        return h

    def load_elf(self, path: str) -> int:
        real = os.path.realpath(path)
        if real in self.loaded:
            h = self.loaded[real]
            r, mex, fini, cnt, mns = self.handles[h]
            self.handles[h] = (r, mex, fini, cnt + 1, mns)
            return h
        raw = open(real, "rb").read()
        return self.load_elf_bytes(raw, real)


@contextlib.contextmanager
def _pyz_vfs(vfs: Optional[Dict[str, bytes]]):
    """Install a read-only in-memory VFS overlay under /__pyz__/ on libpy libc/stdio."""
    if not vfs:
        yield
        return
    rt = getattr(crt0, "_lrt", None)
    if rt is None:
        yield
        return
    lc, io = rt.libc, rt.stdio
    norm_vfs = {posixpath.normpath(k): v for k, v in vfs.items()}
    v_fds: Dict[int, List[Any]] = {}
    next_vfd = 100000

    orig_raw_open = io.raw_open
    orig_raw_read = io.raw_read
    orig_raw_close = io.raw_close
    orig_lseek = lc.lseek
    orig_access = lc.access
    orig_fopen = io.fopen
    _FileObj = type(io._files[1])

    def _is_vfs(path_s: str) -> bool:
        return path_s == "/__pyz__" or path_s.startswith("/__pyz__/")

    def vfs_raw_open(path_s, flags, mode):
        if _is_vfs(path_s):
            np = posixpath.normpath(path_s)
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
                raise PermissionError(errno.EROFS, "Read-only file system", np)
            data = norm_vfs.get(np)
            if data is None:
                raise FileNotFoundError(errno.ENOENT, "No such file or directory", np)
            nonlocal next_vfd
            fd = next_vfd
            next_vfd += 1
            v_fds[fd] = [data, 0]
            return fd
        return orig_raw_open(path_s, flags, mode)

    def vfs_raw_read(fd, n):
        ent = v_fds.get(fd)
        if ent is not None:
            data, pos = ent
            chunk = data[pos:pos + n]
            ent[1] = pos + len(chunk)
            return chunk
        return orig_raw_read(fd, n)

    def vfs_raw_close(fd):
        if fd in v_fds:
            del v_fds[fd]
            return 0
        return orig_raw_close(fd)

    def vfs_lseek(fd, off, whence):
        fd_i = int(fd)
        ent = v_fds.get(fd_i)
        if ent is not None:
            data, pos = ent
            off_i, wh = int(off), int(whence)
            if wh == 0:
                npos = off_i
            elif wh == 1:
                npos = pos + off_i
            elif wh == 2:
                npos = len(data) + off_i
            else:
                return lc._err(OSError(errno.EINVAL, "Invalid whence"))
            if npos < 0:
                return lc._err(OSError(errno.EINVAL, "Negative seek"))
            ent[1] = npos
            return npos
        return orig_lseek(fd, off, whence)

    def vfs_access(path_p, mode):
        path_s = lc._rc(path_p).decode("latin1")
        if _is_vfs(path_s):
            np = posixpath.normpath(path_s)
            if int(mode) & os.W_OK:
                return -1
            return 0 if np in norm_vfs else -1
        return orig_access(path_p, mode)

    def vfs_fopen(path_p, mode_p):
        path_s = lc._rc(path_p).decode("latin1")
        if _is_vfs(path_s):
            mode_s = lc._rc(mode_p).decode("latin1")
            if any(ch in mode_s for ch in ("w", "a", "+", "x")):
                io._set_errno(errno.EROFS)
                return 0
            np = posixpath.normpath(path_s)
            data = norm_vfs.get(np)
            if data is None:
                io._set_errno(errno.ENOENT)
                return 0
            fid = io._next_fid
            io._next_fid += 1
            io._files[fid] = _FileObj("file", pyio.BytesIO(data))
            return fid
        return orig_fopen(path_p, mode_p)

    io.raw_open = vfs_raw_open
    io.raw_read = vfs_raw_read
    io.raw_close = vfs_raw_close
    io.fopen = vfs_fopen
    lc.lseek = vfs_lseek
    lc.access = vfs_access
    try:
        yield
    finally:
        io.raw_open = orig_raw_open
        io.raw_read = orig_raw_read
        io.raw_close = orig_raw_close
        io.fopen = orig_fopen
        lc.lseek = orig_lseek
        lc.access = orig_access


def run_elf_bytes(
    raw: bytes,
    name: str,
    argv: List[str],
    *,
    read_dep=None,
    search_dirs: Optional[List[str]] = None,
    vfs: Optional[Dict[str, bytes]] = None,
) -> int:
    loader = ElfLoader(search_dirs if search_dirs is not None else [os.getcwd()])
    loader.load_elf_bytes(raw, name, read_dep=read_dep)
    entry = loader.ns.get("main")
    if entry is None:
        sys.stderr.write(f"No main() symbol found in {name}\n")
        return 1
    try:
        with _pyz_vfs(vfs):
            sig = inspect.signature(entry)
            nparams = sum(
                1 for p in sig.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            )
            if nparams <= 0:
                rc = entry()
            else:
                argc, argvp = crt0.mem_mkargv(argv)
                call_args = [argc if i == 0 else (argvp if i == 1 else 0) for i in range(nparams)]
                rc = entry(*call_args)
    finally:
        loader.finalize_all()
    return (rc or 0) & 0xFF


def main() -> None:
    if len(sys.argv) < 2:
        sys.stderr.write("Usage: elf_run.py <app.elf> [args...]\n")
        sys.exit(2)

    exe_path = sys.argv[1]
    search_dirs = [os.path.dirname(os.path.abspath(exe_path))]
    env_ld = os.environ.get("LD_LIBRARY_PATH", "")
    if env_ld:
        search_dirs.extend(p for p in env_ld.split(":") if p)
    search_dirs.append(".")
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if repo_root not in search_dirs:
        search_dirs.append(repo_root)

    loader = ElfLoader(search_dirs)
    loader.load_elf(exe_path)

    entry = loader.ns.get("main")
    if entry is None:
        sys.stderr.write(f"No main() symbol found in {exe_path}\n")
        sys.exit(1)
    try:
        sig = inspect.signature(entry)
        nparams = sum(
            1 for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
        if nparams <= 0:
            rc = entry()
        else:
            argc, argvp = crt0.mem_mkargv(sys.argv[1:])
            call_args = [argc if i == 0 else (argvp if i == 1 else 0) for i in range(nparams)]
            rc = entry(*call_args)
    finally:
        loader.finalize_all()
    sys.exit((rc or 0) & 0xFF)


if __name__ == "__main__":
    main()
