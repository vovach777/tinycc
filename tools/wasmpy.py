"""wasmpy.py -- run a wasmmat wasm module in Python via wasmtime.

The wasm twin of the Python code pymat.py emits: a module object whose
attributes are the program's functions.  Calling one converts the Python
arguments to the wasm ABI (every C integer / pointer is an i64, every float
an f64) and converts the result back to the C type of the IR function.

Needs the `wasmtime` Python package (tools/py in this workspace);
run with PYTHONPATH=tools/py.
"""
import json
import os
import sys
import struct

_HERE = os.path.dirname(os.path.abspath(__file__))

INT_TYPES = {}
for _n, _b in (("i8", 8), ("u8", 8), ("i16", 16), ("u16", 16),
                ("i32", 32), ("u32", 32), ("i64", 64), ("u64", 64)):
    INT_TYPES[_n] = (_b, _n[0] == "i")
FLOAT_TYPES = ("f32", "f64")
MASK64 = (1 << 64) - 1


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
        self.instance = wasmtime.Instance(self.store, self.module, [])
        self.exports = self.instance.exports(self.store)
        self.memory = self.exports["memory"]
        self.functions = self.meta.get("functions", {})

    def __getattr__(self, name):
        funcs = self.functions
        if name not in funcs:
            raise AttributeError(name)
        info = funcs[name]
        raw = self.exports[name]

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
        return int(self.exports["_start"](self.store))

    def read_memory(self, addr, size):
        return bytes(self.memory.read(self.store, addr, addr + size))

    def write_memory(self, addr, data):
        self.memory.write(self.store, data, addr)
