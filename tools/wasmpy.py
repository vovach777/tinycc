"""wasmpy.py -- run a wasmmat wasm module in Python via wasmtime.

The wasm twin of the Python code pymat.py emits: a module object whose
attributes are the program's functions.  Calling one converts the Python
arguments to the wasm ABI (every C integer / pointer is an i64, every float
an f64) and converts the result back to the C type of the IR function.

Needs the `wasmtime` Python package (tools/py in this workspace);
run with PYTHONPATH=tools/py.
"""
import ctypes
import json
import os
import sys
import struct
import types

_HERE = os.path.dirname(os.path.abspath(__file__))

INT_TYPES = {}
for _n, _b in (("i8", 8), ("u8", 8), ("i16", 16), ("u16", 16),
                ("i32", 32), ("u32", 32), ("i64", 64), ("u64", 64)):
    INT_TYPES[_n] = (_b, _n[0] == "i")
FLOAT_TYPES = ("f32", "f64")
MASK64 = (1 << 64) - 1
SETJMP_NAMES = ("setjmp", "_setjmp", "sigsetjmp", "__sigsetjmp")


def _import_wasmtime():
    try:
        import wasmtime
        return wasmtime
    except ImportError:
        pass
    for cand in (os.environ.get("WASMTIME_PY"),
                 os.path.join(_HERE, "..", "..", "tools", "py")):
        if cand and os.path.isdir(cand):
            if cand not in sys.path:
                sys.path.insert(0, cand)
            try:
                import wasmtime
                return wasmtime
            except ImportError:
                continue
    raise ImportError("wasmtime is needed to run wasmmat output "
                       "(set PYTHONPATH to the directory containing wasmtime)")


def _read_meta(data):
    """Find the `wasmgen` custom section in a wasm binary."""
    def uleb(buf, pos):
        n = 0
        shift = 0
        while True:
            b = buf[pos]
            pos += 1
            n |= (b & 0x7F) << shift
            if not b & 0x80:
                return n, pos
            shift += 7
    pos = 8
    while pos < len(data):
        sid = data[pos]
        pos += 1
        size, pos = uleb(data, pos)
        end = pos + size
        if sid == 0:
            nlen, p = uleb(data, pos)
            name = data[p:p + nlen].decode("utf-8", "replace")
            if name == "wasmgen":
                return json.loads(data[p + nlen:end].decode("utf-8"))
        pos = end
    raise ValueError("no wasmgen metadata section in the wasm module")


def _arg(ir_ty, v):
    if ir_ty in FLOAT_TYPES:
        return float(v)
    v = int(v) & MASK64
    if v >= 1 << 63:
        v -= 1 << 64
    return v


def _ret(ir_ty, v):
    if ir_ty in ("void", "", None):
        return None
    if ir_ty in FLOAT_TYPES:
        return float(v)
    bits, signed = INT_TYPES[ir_ty]
    v = int(v) & MASK64
    if signed:
        v &= (1 << bits) - 1
        if v >> (bits - 1):
            v -= 1 << bits
    else:
        v &= (1 << bits) - 1
    return v


def _import_libpy():
    """libpy of this tree (tinycc/lib/py), the library the ELF was linked against."""
    root = os.path.abspath(os.path.join(_HERE, os.pardir, "lib", "py"))
    if root not in sys.path:
        sys.path.insert(0, root)
    from libpy import cabi, process
    return cabi, process


def _flat_memory_class():
    from libpy.process import FlatMemory

    class WasmFlatMemory(FlatMemory):
        """LibPy's FlatMemory over the wasm module's linear memory.

        LibPy (printf, malloc, files, posix, ...) reads and writes the very bytes the
        wasm code sees, so pointers, strings and structures cross the host boundary
        unchanged.  Growing the heap grows the wasm memory."""

        __slots__ = ("memory", "store", "_raw")

        def __init__(self, memory, store):
            self.memory = memory
            self.store = store
            self._on_error = None
            self.backend = "wasm"
            self._raw = None
            self._attach()

        def _attach(self):
            self._raw = self.memory.get_buffer_ptr(self.store)
            self.buf = memoryview(self._raw).cast("B")
            self._build_views()

        def _build_views(self):
            base = self.buf
            self._base = base
            self.i8 = base.cast("b")
            self.i16 = base.cast("h")
            self.u16 = base.cast("H")
            self.i32 = base.cast("i")
            self.u32 = base.cast("I")
            self.i64 = base.cast("q")
            self.u64 = base.cast("Q")
            self.f32 = base.cast("f")
            self.f64 = base.cast("d")

        def read_cstr(self, p):
            # memoryview has no .find: scan in chunks of the C string (flat memory's
            # read_cstr does buf.find(b"\0", p))
            p = int(p)
            buf = self.buf
            n = len(buf)
            if p <= 0 or p >= n:
                self._segfault("read_cstr", p, 1)
            pos = p
            while pos < n:
                chunk = buf[pos:pos + 4096].tobytes()
                i = chunk.find(b"\0")
                if i >= 0:
                    return buf[p:pos + i].tobytes()
                pos += len(chunk)
            self._segfault("read_cstr(unterminated)", p, n - p)

        def get_buf(self):
            return self.buf

        def reserve(self, need):
            if need <= len(self.buf):
                return True
            self._release_views()
            self.buf = None
            self._raw = None
            pages = (need + 0xFFFF) // 0x10000
            have = self.memory.size(self.store)
            if pages > have:
                if self.memory.grow(self.store, pages - have) < 0:
                    self._attach()
                    return False
            self._attach()
            return True

        def close(self):
            self._release_views()

    return WasmFlatMemory


def _decode_arg(caller, ir_ty, v):
    if ir_ty in FLOAT_TYPES:
        return float(v)
    if ir_ty.startswith("b"):
        n = int(ir_ty[1:])
        addr = int(v) & 0xFFFFFFFF
        return bytes(caller.get("memory").read(caller, addr, addr + n))
    bits, signed = INT_TYPES[ir_ty]
    u = int(v) & MASK64
    u &= (1 << bits) - 1
    if signed and u >> (bits - 1):
        u -= 1 << bits
    return u


def _encode_result(ir_ty, res):
    if ir_ty in ("void", "", None):
        return None
    if ir_ty in FLOAT_TYPES:
        return float(res)
    v = int(res if res is not None else 0) & MASK64
    return v - (1 << 64) if v >= 1 << 63 else v


class _WasmLongJmp(Exception):
    """A longjmp happened while running a wasm callback invoked by LibPy: the
    pending jump is in the module globals, unwind the host code back to the
    wasm caller and let its check resume."""


class WasmModule:
    def __init__(self, path):
        wasmtime = _import_wasmtime()
        self.path = path
        with open(path, "rb") as fp:
            data = fp.read()
        self.meta = _read_meta(data)
        self.engine = wasmtime.Engine()
        self.module = wasmtime.Module(self.engine, data)
        self.store = wasmtime.Store(self.engine)
        self.imports = self.meta.get("imports", [])
        self._cabi = None
        if self.imports:
            linker = wasmtime.Linker(self.engine)
            for imp in self.imports:
                wparams = [wasmtime.ValType.f64() if t in FLOAT_TYPES
                            else wasmtime.ValType.i64() for t in imp["params"]]
                res = imp["result"]
                wres = [] if res in ("void", "", None) else [
                    wasmtime.ValType.f64() if res in FLOAT_TYPES
                    else wasmtime.ValType.i64()]
                ftype = wasmtime.FuncType(wparams, wres)
                func = wasmtime.Func(self.store, ftype, self._host(imp),
                                      access_caller=True)
                linker.define(self.store, "env", imp["name"], func)
            self.instance = linker.instantiate(self.store, self.module)
        else:
            self.instance = wasmtime.Instance(self.store, self.module, [])
        self.exports = self.instance.exports(self.store)
        self.memory = self.exports["memory"]
        self.functions = self.meta.get("functions", {})
        self._lj_env = None
        self._lj_val = None
        self._LongJmp = None
        if self.meta.get("setjmp"):
            self._lj_env = self.exports[self.meta["setjmp"]["env"]]
            self._lj_val = self.exports[self.meta["setjmp"]["val"]]

    def __getattr__(self, name):
        funcs = self.functions
        if name not in funcs:
            raise AttributeError(name)
        info = funcs[name]

        def call(*args):
            return self.call(name, *args)
        call.__name__ = name
        call.info = info
        return call

    def call(self, name, *args):
        info = self.functions[name]
        params = info["params"]
        if len(args) != len(params):
            raise TypeError(f"{name}() takes {len(params)} arguments "
                            f"({len(args)} given)")
        wargs = [_arg(ty, v) for ty, v in zip(params, args)]
        res = self.exports[name](self.store, *wargs)
        return _ret(info["result"], res)

    def start(self):
        if self.imports:
            return self._start_libpy()
        return int(self.exports["_start"](self.store))

    def _start_libpy(self):
        """Run the entry point with the C library: LibPy's `start` lays out argv,
        catches exit()/atexit and flushes the streams, as pymat does."""
        cabi = self._ensure_libpy()
        entry = self.meta.get("entry")
        info = self.functions[entry]

        def main_fn(*args):
            res = self.call(entry, *args)
            if self._lj_env is not None and self._lj_env.value(self.store) != 0:
                self._lj_env.set_value(self.store, 0)
                raise RuntimeError("longjmp to a setjmp outside any active call")
            hook = self.meta.get("atexit")
            if hook and hook in self.functions:
                self.call(hook)
            return res
        return cabi.start(main_fn, len(info["params"]), sys.argv)

    def _ensure_libpy(self, caller=None):
        if self._cabi is not None:
            return self._cabi
        cabi, process = _import_libpy()
        from libpy.libc import LongJmp
        self._LongJmp = LongJmp
        store = self.store
        proxy = _flat_memory_class()(self.memory, store)
        top = int(self.meta.get("stack_top", 0))
        rt = process.ProcessRuntime(mem=proxy, brk=top)
        holder = types.ModuleType("libpy._process")
        holder.runtime = rt
        sys.modules["libpy._process"] = holder
        cabi.memory(top)
        for addr in self.meta.get("pyvars", []):
            cabi.vars_at(addr)
        self._proxy = proxy
        self._cabi = cabi
        self._register_fn(cabi)
        return cabi

    def _register_fn(self, cabi):
        """Let LibPy call back into the wasm program (atexit, qsort, signal handlers)."""
        for name, info in self.functions.items():
            def cb(*args, _name=name):
                res = self.call(_name, *args)
                if self._lj_env is not None and self._lj_env.value(self.store) != 0:
                    # a longjmp out of this callback: unwind the host code
                    # (qsort, signal handler, ...) back to the wasm caller
                    raise _WasmLongJmp()
                return res
            cabi.FN[info["addr"]] = cb

    def _host(self, imp):
        params, result = imp["params"], imp["result"]

        def host(caller, *wargs):
            if imp["cfunc"] == "__wasmgen_die":
                a = [_decode_arg(caller, ty, v) for ty, v in zip(params, wargs)]
                raise SystemExit(self._wasmgen_message(a))
            cabi = self._ensure_libpy(caller)
            pyargs = [_decode_arg(caller, ty, v) for ty, v in zip(params, wargs)]
            if imp["cfunc"] == "__fidx_unknown":
                # an indirect call whose address is not a function of the program
                name = self.meta.get("cabi", {}).get(hex(pyargs[0] & MASK64))
                if name in SETJMP_NAMES:
                    cabi.setjmp(0)     # the exact UB message of LibPy
                cabi._trap(f"call to {name or hex(pyargs[0] & MASK64)} through a "
                            f"pointer is not supported in wasm")
            fn = getattr(cabi, imp["cfunc"])
            try:
                return _encode_result(result, fn(*pyargs))
            except _WasmLongJmp:
                # a callback raised a longjmp: the pending jump is in the
                # module globals, return to wasm right after this call
                return _encode_result(result, 0)
            except self._LongJmp as e:
                if self._lj_env is None:
                    raise
                self._lj_env.set_value(self.store, e.buf)
                self._lj_val.set_value(self.store, e.val)
                return _encode_result(result, 0)
        return host

    def _wasmgen_message(self, a):
        kind, x, y, wid = a
        wh = self.meta.get("where", [])
        where = wh[wid] if 0 <= wid < len(wh) else "?"
        if kind == 1:
            return (f"pygen: variable length array of {x} elements at {where} "
                    f"(UB, C11 6.7.6.2p5)")
        if kind == 2:
            return (f"pygen: variable length array of {x} * {y} bytes at {where}: "
                    f"the size does not fit")
        if kind == 3:
            return f"pygen: out of memory: a variable length array of {x} bytes at {where}"
        if kind == 4:
            return ("pygen: longjmp to a setjmp in the scope of a variable length "
                    "array that has been left (UB, ISO C 7.13.2.1p2)")
        if kind == 5:
            return f"pygen: out of memory: {x} bytes on the stack at {where}"
        if kind == 6:
            return f"pygen: stack overflow: no memory for a frame of {x} bytes ({where})"
        return f"pygen: runtime diagnostic {kind} at {where}"

    def read_memory(self, addr, size):
        return bytes(self.memory.read(self.store, addr, addr + size))

    def write_memory(self, addr, data):
        self.memory.write(self.store, data, addr)
