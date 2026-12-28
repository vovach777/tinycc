#!/usr/bin/env python3
"""wasmmat.py -- materialize a pygen ELF (py-tcc IR) as a WebAssembly module.

The wasm twin of pymat.py: the same input (the ELF that py-tcc links from
py-gen.c's IR), the same IR parser (pymat.parse_ir), the same C semantics.
The output is a wasm32 module (MVP + sign extension + bulk memory) with one
exported wasm function per IR function (the same names pymat gives them),
an export `_start` that runs the ELF entry point and returns its exit code,
and a custom section `wasmgen` with the metadata the Python harness uses.

Decisions and divergences from pymat/PYGEN.md: docs/WASMGEN.md.
Usage: wasmmat.py <elf> -o <out.py|out.wasm>
"""
import json
import keyword
import os
import struct
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import pymat
from pymat import INT_TYPES, FLOAT_TYPES, parse_ir, read_elf

# ---------------------------------------------------------------- wasm encoding

I32 = 0x7F
I64 = 0x7E
F32 = 0x7D
F64 = 0x7C
VOID = 0x40
FUNCREF = 0x70

# control
UNREACHABLE = 0x00
NOP = 0x01
BLOCK = 0x02
LOOP = 0x03
IF = 0x04
ELSE = 0x05
END = 0x0B
BR = 0x0C
BR_IF = 0x0D
BR_TABLE = 0x0E
RETURN = 0x0F
CALL = 0x10
CALL_INDIRECT = 0x11
DROP = 0x1A
SELECT = 0x1B
LOCAL_GET = 0x20
LOCAL_SET = 0x21
LOCAL_TEE = 0x22
GLOBAL_GET = 0x23
GLOBAL_SET = 0x24

# memory
I64_LOAD = 0x29
F32_LOAD = 0x2A
F64_LOAD = 0x2B
I64_LOAD8_S = 0x30
I64_LOAD8_U = 0x31
I64_LOAD16_S = 0x32
I64_LOAD16_U = 0x33
I64_LOAD32_S = 0x34
I64_LOAD32_U = 0x35
I64_STORE = 0x37
F32_STORE = 0x38
F64_STORE = 0x39
I64_STORE8 = 0x3C
I64_STORE16 = 0x3D
I64_STORE32 = 0x3E

# constants
I32_CONST = 0x41
I64_CONST = 0x42
F32_CONST = 0x43
F64_CONST = 0x44

# i64 comparisons
I64_EQZ = 0x50
I64_EQ = 0x51
I64_NE = 0x52
I64_LT_S = 0x53
I64_LT_U = 0x54
I64_GT_S = 0x55
I64_GT_U = 0x56
I64_LE_S = 0x57
I64_LE_U = 0x58
I64_GE_S = 0x59
I64_GE_U = 0x5A

# f32 comparisons
F32_EQ = 0x5B
F32_NE = 0x5C
F32_LT = 0x5D
F32_GT = 0x5E
F32_LE = 0x5F
F32_GE = 0x60

# f64 comparisons
F64_EQ = 0x61
F64_NE = 0x62
F64_LT = 0x63
F64_GT = 0x64
F64_LE = 0x65
F64_GE = 0x66

# i32 arithmetic (only used by the harness-side helpers)
I32_EQ = 0x46
I32_AND = 0x71

# i64 arithmetic
I64_ADD = 0x7C
I64_SUB = 0x7D
I64_MUL = 0x7E
I64_DIV_S = 0x7F
I64_DIV_U = 0x80
I64_REM_S = 0x81
I64_REM_U = 0x82
I64_AND = 0x83
I64_OR = 0x84
I64_XOR = 0x85
I64_SHL = 0x86
I64_SHR_S = 0x87
I64_SHR_U = 0x88

# f32 arithmetic
F32_NEG = 0x8C
F32_ADD = 0x92
F32_SUB = 0x93
F32_MUL = 0x94
F32_DIV = 0x95

# f64 arithmetic
F64_NEG = 0x9A
F64_ADD = 0xA0
F64_SUB = 0xA1
F64_MUL = 0xA2
F64_DIV = 0xA3

# conversions
I32_WRAP_I64 = 0xA7
I32_TRUNC_F32_S = 0xA8
I32_TRUNC_F32_U = 0xA9
I32_TRUNC_F64_S = 0xAA
I32_TRUNC_F64_U = 0xAB
I64_EXTEND_I32_S = 0xAC
I64_EXTEND_I32_U = 0xAD
I64_TRUNC_F32_S = 0xAE
I64_TRUNC_F32_U = 0xAF
I64_TRUNC_F64_S = 0xB0
I64_TRUNC_F64_U = 0xB1
F32_CONVERT_I32_S = 0xB2
F32_CONVERT_I32_U = 0xB3
F32_CONVERT_I64_S = 0xB4
F32_CONVERT_I64_U = 0xB5
F32_DEMOTE_F64 = 0xB6
F64_CONVERT_I32_S = 0xB7
F64_CONVERT_I32_U = 0xB8
F64_CONVERT_I64_S = 0xB9
F64_CONVERT_I64_U = 0xBA
F64_PROMOTE_F32 = 0xBB
I32_REINTERPRET_F32 = 0xBC
I64_REINTERPRET_F64 = 0xBD
F32_REINTERPRET_I32 = 0xBE
F64_REINTERPRET_I64 = 0xBF
I32_EXTEND8_S = 0xC0
I32_EXTEND16_S = 0xC1
I64_EXTEND8_S = 0xC2
I64_EXTEND16_S = 0xC3
I64_EXTEND32_S = 0xC4

# 0xFC prefixed instructions
FC_TRUNC_SAT_F64_S = (0xFC, 0x02)
FC_TRUNC_SAT_F64_U = (0xFC, 0x03)
FC_MEMORY_COPY = (0xFC, 0x0A, 0x00, 0x00)

# globals
G_SP = 0
G_SL = 1

MASK64 = (1 << 64) - 1
STACK_SIZE = 1 << 20        # 1 MiB of frames (pymat: 16 KiB and a heap fallback)
PAGE = 65536


class WasmError(Exception):
    pass


def uleb(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def sleb(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if (n == 0 and not (b & 0x40)) or (n == -1 and (b & 0x40)):
            out.append(b)
            return bytes(out)
        out.append(b | 0x80)


def to_i64(v):
    v &= MASK64
    return v - (1 << 64) if v >> 63 else v


def to_i32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v >> 31 else v


def wstr(s):
    b = s.encode("utf-8")
    return uleb(len(b)) + b


def align16(n):
    return (n + 15) & -16


def log2(n):
    return {1: 0, 2: 1, 4: 2, 8: 3}[n]


class Code:
    """Bytes of a wasm function body with the encoders it needs."""

    def __init__(self):
        self.b = bytearray()

    def __bytes__(self):
        return bytes(self.b)

    def op(self, *ops):
        self.b += bytes(ops)

    def u(self, n):
        self.b += uleb(n)

    def s(self, n):
        self.b += sleb(n)

    def i32c(self, v):
        self.b.append(I32_CONST)
        self.b += sleb(to_i32(v))

    def i64c(self, v):
        self.b.append(I64_CONST)
        self.b += sleb(to_i64(v))

    def f64c(self, x):
        self.b.append(F64_CONST)
        self.b += struct.pack("<d", x)

    def get(self, i):
        self.b.append(LOCAL_GET)
        self.b += uleb(i)

    def set(self, i):
        self.b.append(LOCAL_SET)
        self.b += uleb(i)

    def tee(self, i):
        self.b.append(LOCAL_TEE)
        self.b += uleb(i)

    def gget(self, i):
        self.b.append(GLOBAL_GET)
        self.b += uleb(i)

    def gset(self, i):
        self.b.append(GLOBAL_SET)
        self.b += uleb(i)

    def mem(self, op, align, offset=0):
        self.b.append(op)
        self.b += uleb(align)
        self.b += uleb(offset)


def norm_const(v, ty):
    bits, signed = INT_TYPES[ty]
    v &= (1 << bits) - 1
    if signed and v >> (bits - 1):
        v -= 1 << bits
    return v


def float_const_value(hexbits):
    b = int(hexbits, 16)
    if len(hexbits) == 8:
        return struct.unpack("<f", b.to_bytes(4, "little"))[0]
    return struct.unpack("<d", b.to_bytes(8, "little"))[0]


def jump_target(ins):
    at = ins.text.index("@")
    rel = int(ins.text[at + 1:at + 9], 16)
    if rel >= 0x80000000:
        rel -= 1 << 32
    return ins.addr + at + 1 + rel


def func_result(f):
    """The IR type of a function's return: from its ret instructions."""
    tys = {ins.ty for ins in f.body if ins.op == "ret"}
    tys.discard("")
    if len(tys) > 1:
        raise WasmError(f"{f.name}: functions returning several types "
                         f"({sorted(tys)}) are not supported in wasm")
    return tys.pop() if tys else None


CMP_I64 = {
    ("eq", True): I64_EQ, ("eq", False): I64_EQ,
    ("ne", True): I64_NE, ("ne", False): I64_NE,
    ("lt", True): I64_LT_S, ("lt", False): I64_LT_U,
    ("gt", True): I64_GT_S, ("gt", False): I64_GT_U,
    ("le", True): I64_LE_S, ("le", False): I64_LE_U,
    ("ge", True): I64_GE_S, ("ge", False): I64_GE_U,
}

CMP_F32 = {"eq": F32_EQ, "ne": F32_NE, "lt": F32_LT, "le": F32_LE,
            "gt": F32_GT, "ge": F32_GE}
CMP_F64 = {"eq": F64_EQ, "ne": F64_NE, "lt": F64_LT, "le": F64_LE,
            "gt": F64_GT, "ge": F64_GE}


class FInfo:
    """What the module and the harness know about one IR function."""

    def __init__(self, f, idx, result_ir, wparams, res_vt, tidx):
        self.f = f
        self.idx = idx              # wasm function index
        self.pyname = f.pyname
        self.result_ir = result_ir
        self.wparams = wparams      # wasm param value types
        self.res_vt = res_vt        # wasm result value type or None
        self.tidx = tidx


class Import:
    """One wasm import: a LibPy C function called through a host callback.

    The wasm signature is the call-site signature (ints -> i64, floats -> f64);
    `params` are the IR types of the arguments so the host can decode them, and
    `cfunc` is the LibPy name."""

    def __init__(self, idx, name, cfunc, params, result, wparams, wres, tidx):
        self.idx = idx
        self.name = name
        self.cfunc = cfunc
        self.params = params
        self.result = result
        self.wparams = wparams
        self.wres = wres
        self.tidx = tidx


# ---------------------------------------------------------------- one function

class FuncGen:
    def __init__(self, gen, fi):
        self.gen = gen
        self.fi = fi
        self.f = fi.f
        self.c = Code()
        self.local_types = []
        self.nparams = len(fi.wparams)
        self.by_key = {}
        self.fb = self.new_local(I64)
        self.sp0 = self.new_local(I64)
        self.pc = self.new_local(I32)
        self.insn_index = 0
        self.va_blocks = {}
        self.total = 0
        self.blocks = []

    # ---- locals
    def new_local(self, vt):
        self.local_types.append(vt)
        return self.nparams + len(self.local_types) - 1

    def _key(self, key, vt):
        if key not in self.by_key:
            self.by_key[key] = self.new_local(vt)
        return self.by_key[key]

    def ilocal(self, r):
        # One i64 local per IR register, for both integers and floats: a float
        # value is kept as its f64 bit pattern (f64.reinterpret_i64 on read,
        # i64.reinterpret_f64 on write).  pymat's registers are typeless, so
        # `mov.u64 r4, r1` may move a float -- a shared local makes that work.
        return self._key(("r", r), I64)

    def get_f(self, r):
        self.c.get(self.ilocal(r))
        self.c.op(F64_REINTERPRET_I64)

    def set_f(self, r):
        self.c.op(I64_REINTERPRET_F64)
        self.c.set(self.ilocal(r))

    def arg_i(self, k):
        return self._key(("a", k), I64)

    def get_arg_f(self, k):
        self.c.get(self.arg_i(k))
        self.c.op(F64_REINTERPRET_I64)

    def set_arg_f(self, k):
        self.c.op(I64_REINTERPRET_F64)
        self.c.set(self.arg_i(k))

    def tmp_i64(self, n=0):
        return self._key(("t", n), I64)

    def tmp_f64(self):
        return self._key(("tf", 0), F64)

    # ---- block structure
    def build_blocks(self):
        f = self.f
        body = f.body
        addrs = [ins.addr for ins in body]
        by_addr = {ins.addr: i for i, ins in enumerate(body)}
        import bisect
        leaders = {0} if body else set()
        for i, ins in enumerate(body):
            if ins.op in ("jmp", "bnz", "bz"):
                t = jump_target(ins)
                tgt = by_addr.get(t)
                if tgt is None:
                    tgt = bisect.bisect_left(addrs, t)
                if tgt >= len(body):
                    raise WasmError(f"{f.name}: jump to 0x{t:x} outside the function")
                leaders.add(tgt)
                if i + 1 < len(body):
                    leaders.add(i + 1)
            elif ins.op in ("ret", ".noreturn"):
                if i + 1 < len(body):
                    leaders.add(i + 1)
            elif ins.op in (".switch", ".swdisp", ".endswitch"):
                leaders.add(i)
        starts = sorted(x for x in leaders if x < len(body))
        blocks = []
        for k, st in enumerate(starts):
            en = starts[k + 1] if k + 1 < len(starts) else len(body)
            blocks.append([st, en, []])
        idx_of = {}
        for k, blk in enumerate(blocks):
            for i in range(blk[0], blk[1]):
                idx_of[i] = k

        def block_of_addr(a):
            tgt = by_addr.get(a)
            if tgt is None:
                tgt = bisect.bisect_left(addrs, a)
            return idx_of[tgt]

        for k, blk in enumerate(blocks):
            st, en = blk[0], blk[1]
            last = body[en - 1] if en > st else None
            if last is not None and last.op == "jmp":
                blk[2] = [block_of_addr(jump_target(last))]
            elif last is not None and last.op in ("bnz", "bz"):
                blk[2] = [block_of_addr(jump_target(last)),
                           k + 1 if k + 1 < len(blocks) else None]
            elif last is not None and last.op in ("ret", ".noreturn"):
                blk[2] = []
            else:
                blk[2] = [k + 1 if k + 1 < len(blocks) else None]
        return blocks

    def scan_args(self):
        """The `arg` instructions of every `call`, by call index in f.body.

        Blocks are emitted out of address order, so the call's arguments are
        collected in one pass over the body beforehand."""
        out = {}
        cur = {}
        for i, ins in enumerate(self.f.body):
            if ins.op == "arg":
                cur[int(ins.args[0][1:])] = ins
            elif ins.op == "call":
                out[i] = cur
                cur = {}
        return out

    def scan_varargs(self):
        """Va blocks of vararg calls: call index -> (size, {arg k: (off, size)})."""
        blocks = {}
        for i, args in self.call_args_map.items():
            ins = self.f.body[i]
            tgt = ins.args[1]
            callee = self.gen.by_addr.get(int(tgt[1:], 16)) if tgt.startswith("$") else None
            if callee is not None and callee.vararg:
                nfixed = len(callee.params)
                slots = {}
                off = 0
                for k in sorted(args):
                    if k < nfixed:
                        continue
                    ty = args[k].ty
                    size = (int(ty[1:]) + 7) & -8 if ty.startswith("b") else 8
                    slots[k] = (off, size)
                    off += size
                blocks[i] = (max(off, 8), slots)
        return blocks

    def frame_ir(self):
        f = self.f
        need = f.frame
        for slot, _ in f.params:
            need = max(need, -int(slot[1:]))
        for off, size in f.locals:
            if off < 0:
                need = max(need, -off)
            else:
                need = max(need, off + size)
        return align16(need)

    # ---- emitting operands
    def norm_int(self, ty):
        if ty not in INT_TYPES:
            return
        bits, signed = INT_TYPES[ty]
        if bits == 64:
            return
        c = self.c
        if signed:
            c.op({8: I64_EXTEND8_S, 16: I64_EXTEND16_S, 32: I64_EXTEND32_S}[bits])
        else:
            c.i64c((1 << bits) - 1)
            c.op(I64_AND)

    def round_f32(self):
        self.c.op(F32_DEMOTE_F64)
        self.c.op(F64_PROMOTE_F32)

    def push_int(self, arg, norm=None):
        c = self.c
        if arg.startswith("r"):
            c.get(self.ilocal(arg))
            if norm is not None:
                self.norm_int(norm)
        elif arg.startswith("#"):
            v = int(arg[1:])
            if norm is not None and norm in INT_TYPES:
                v = norm_const(v, norm)
            c.i64c(v)
        elif arg.startswith("$"):
            c.i64c(int(arg[1:], 16))
        else:
            raise WasmError(f"{self.f.name}: bad integer operand {arg!r}")

    def push_float(self, arg):
        c = self.c
        if arg.startswith("r"):
            self.get_f(arg)
        elif arg.startswith("#f:"):
            c.f64c(float_const_value(arg[3:]))
        elif arg.startswith("#"):
            c.f64c(float(int(arg[1:])))
        else:
            raise WasmError(f"{self.f.name}: bad float operand {arg!r}")

    def push_frame_addr(self, off):
        """i32 address of frame + off."""
        c = self.c
        c.get(self.fb)
        c.i64c(off)
        c.op(I64_ADD)
        c.op(I32_WRAP_I64)

    def push_frame_ptr(self, off):
        """i64 address of frame + off."""
        c = self.c
        c.get(self.fb)
        c.i64c(off)
        c.op(I64_ADD)

    def push_float_typed(self, ty, arg):
        """Push a float operand ready for a ty operation (f32 values on the f32 stack)."""
        self.push_float(arg)
        if ty == "f32":
            self.c.op(F32_DEMOTE_F64)

    def push_operand(self, ty, arg):
        if ty in FLOAT_TYPES:
            self.push_float(arg)
        else:
            self.push_int(arg)

    def push_arg_local(self, ty, k):
        if ty in FLOAT_TYPES:
            self.get_arg_f(k)
        else:
            self.c.get(self.arg_i(k))

    # ---- prologue / epilogue
    def prologue(self):
        c = self.c
        c.gget(G_SP)
        c.set(self.fb)
        if self.total > 0:
            c.get(self.fb)
            c.i64c(self.total)
            c.op(I64_SUB)
            c.set(self.sp0)
            c.get(self.sp0)
            c.gget(G_SL)
            c.op(I64_LT_S)
            c.op(IF, VOID, UNREACHABLE, END)
            c.get(self.sp0)
            c.gset(G_SP)
            for off in range(0, self.total, 8):
                c.get(self.sp0)
                c.op(I32_WRAP_I64)
                c.i64c(0)
                c.mem(I64_STORE, 3, off)
        for k, (slot, ty) in enumerate(self.f.params):
            off = int(slot[1:])
            self.push_frame_addr(off)
            c.get(k)
            if ty in FLOAT_TYPES:
                if ty == "f32":
                    c.op(F32_DEMOTE_F64)
                    c.mem(F32_STORE, 2, 0)
                else:
                    c.mem(F64_STORE, 3, 0)
            else:
                self.norm_int(ty)
                bits, _ = INT_TYPES[ty]
                store = {8: I64_STORE8, 16: I64_STORE16, 32: I64_STORE32,
                         64: I64_STORE}[bits]
                c.mem(store, log2(bits // 8), 0)

    def emit_epilogue(self):
        if self.total > 0:
            c = self.c
            c.get(self.fb)
            c.gset(G_SP)

    def emit_return_default(self):
        self.emit_epilogue()
        c = self.c
        if self.fi.res_vt is None:
            c.op(RETURN)
        elif self.fi.res_vt == F64:
            c.f64c(0.0)
            c.op(RETURN)
        else:
            c.i64c(0)
            c.op(RETURN)

    # ---- compiling
    def compile(self):
        f = self.f
        self.blocks = self.build_blocks()
        self.call_args_map = self.scan_args()
        va = self.scan_varargs()
        frame_ir = self.frame_ir()
        off = frame_ir
        for i in sorted(va):
            size, slots = va[i]
            off += size
            self.va_blocks[i] = (-off, slots)     # below the IR frame
        self.total = align16(off)
        self.prologue()
        c = self.c
        K = len(self.blocks)
        simple = K == 1 and (not f.body or f.body[-1].op not in ("jmp", "bnz", "bz"))
        if simple:
            self.emit_block(0)
        else:
            # block $exit; loop $dispatch; block $b0; ...; block $b(K-1);
            # local.get $pc; br_table K-1..0 0;
            # end; <code of block K-1>; end; <code of block K-2>; ...; end; <code of block 0>;
            # end; end
            # Branching to the label of block i lands right after its `end`,
            # i.e. at the start of block i's code; `br` to $dispatch from the code
            # of block i has depth i (i + 1 inside an `if`).
            c.op(BLOCK, VOID)
            c.op(LOOP, VOID)
            for _ in range(K):
                c.op(BLOCK, VOID)
            c.get(self.pc)
            c.op(BR_TABLE)
            c.u(K)
            for i in range(K):
                c.u(K - 1 - i)
            c.u(0)
            for i in reversed(range(K)):
                c.op(END)
                self.emit_block(i)
            c.op(END)   # loop
            c.op(END)   # exit
            if self.fi.res_vt is not None:
                # the dispatch loop never exits by falling out; satisfy validation
                c.op(UNREACHABLE)
        c.op(END)

    def emit_block(self, i):
        blk = self.blocks[i]
        body = self.f.body
        c = self.c
        for j in range(blk[0], blk[1]):
            self.insn_index = j
            self.emit_insn(body[j])
        last = body[blk[1] - 1] if blk[1] > blk[0] else None
        op = last.op if last is not None else None
        if op == "jmp":
            c.i32c(blk[2][0])
            c.set(self.pc)
            c.op(BR)
            c.u(i)
        elif op in ("bnz", "bz"):
            self.push_int(last.args[0])
            c.op(I64_EQZ)
            c.op(IF, VOID)
            if op == "bz":
                c.i32c(blk[2][0])
                c.set(self.pc)
            else:
                self.emit_fall(blk[2][1], i + 1)
            c.op(ELSE)
            if op == "bz":
                self.emit_fall(blk[2][1], i + 1)
            else:
                c.i32c(blk[2][0])
                c.set(self.pc)
            c.op(END)
            c.op(BR)
            c.u(i)
        elif op in ("ret", ".noreturn"):
            pass
        else:
            self.emit_fall(blk[2][0] if blk[2] else None, i)

    def emit_fall(self, nxt, depth):
        if nxt is None:
            self.emit_return_default()
        else:
            c = self.c
            c.i32c(nxt)
            c.set(self.pc)
            c.op(BR)
            c.u(depth)

    def emit_insn(self, ins):
        op, ty, a = ins.op, ins.ty, ins.args
        c = self.c
        if op in (".switch", ".swdisp", ".endswitch", ".goto"):
            return
        if op == ".noreturn":
            c.op(UNREACHABLE)
            return
        if op in ("jmp", "bnz", "bz"):
            return
        if op == "mov":
            if ty in FLOAT_TYPES:
                self.push_float(a[1])
                self.set_f(a[0])
            else:
                if a[1].startswith("#") or a[1].startswith("$"):
                    self.push_int(a[1], ty)
                else:
                    self.push_int(a[1])
                c.set(self.ilocal(a[0]))
            return
        if op == "ld":
            if a[0] == "sp":
                raise WasmError(f"{self.f.name}: VLA (ld sp) is not supported in wasm")
            base = a[1].strip("[]")
            self.push_addr(base)
            if ty in FLOAT_TYPES:
                if ty == "f32":
                    c.mem(F32_LOAD, 2, 0)
                    c.op(F64_PROMOTE_F32)
                else:
                    c.mem(F64_LOAD, 3, 0)
                self.set_f(a[0])
            else:
                bits, signed = INT_TYPES[ty]
                opc = {(8, True): I64_LOAD8_S, (8, False): I64_LOAD8_U,
                       (16, True): I64_LOAD16_S, (16, False): I64_LOAD16_U,
                       (32, True): I64_LOAD32_S, (32, False): I64_LOAD32_U,
                       (64, True): I64_LOAD, (64, False): I64_LOAD}[(bits, signed)]
                c.mem(opc, log2(bits // 8), 0)
                c.set(self.ilocal(a[0]))
            return
        if op == "st":
            if a[1] == "sp":
                raise WasmError(f"{self.f.name}: VLA (st sp) is not supported in wasm")
            base = a[0].strip("[]")
            self.push_addr(base)
            if ty in FLOAT_TYPES:
                self.push_float(a[1])
                if ty == "f32":
                    c.op(F32_DEMOTE_F64)
                    c.mem(F32_STORE, 2, 0)
                else:
                    c.mem(F64_STORE, 3, 0)
            else:
                bits, _ = INT_TYPES[ty]
                self.push_int(a[1])
                self.norm_int(ty)
                store = {8: I64_STORE8, 16: I64_STORE16, 32: I64_STORE32,
                         64: I64_STORE}[bits]
                c.mem(store, log2(bits // 8), 0)
            return
        if op == "addr":
            ref = a[1]
            if ref.startswith("L"):
                c.get(self.fb)
                c.i64c(int(ref[1:]))
                c.op(I64_ADD)
            elif ref.startswith("$"):
                c.i64c(int(ref[1:], 16))
            else:
                raise WasmError(f"{self.f.name}: bad address operand {ref!r}")
            c.set(self.ilocal(a[0]))
            return
        if op == "copy":
            n = int(a[2][1:])
            self.push_int(a[0])
            c.op(I32_WRAP_I64)
            self.push_int(a[1])
            c.op(I32_WRAP_I64)
            c.i32c(n)
            c.op(*FC_MEMORY_COPY)
            return
        if op == "claim":
            return
        if op == "vastart":
            # the hidden va pointer is the last wasm parameter
            c.get(self.nparams - 1)
            c.set(self.ilocal(a[0]))
            return
        if op == "arg":
            k = int(a[0][1:])
            if ty.startswith("b"):
                self.push_int(a[1])
                c.set(self.arg_i(k))
            elif ty in FLOAT_TYPES:
                self.push_float(a[1])
                if ty == "f32":
                    self.round_f32()
                self.set_arg_f(k)
            else:
                self.push_int(a[1], ty)
                c.set(self.arg_i(k))
            return
        if op == "call":
            self.emit_call(ins)
            return
        if op == "ret":
            self.emit_epilogue()
            if a:
                if ty in FLOAT_TYPES:
                    self.push_float(a[0])
                    if ty == "f32":
                        self.round_f32()
                else:
                    self.push_int(a[0], ty if ty else None)
            c.op(RETURN)
            return
        if ty in FLOAT_TYPE_LIST and op in ("add", "sub", "mul", "div"):
            if ty == "f32":
                self.push_float_typed(ty, a[1])
                self.push_float_typed(ty, a[2])
                c.op({"add": F32_ADD, "sub": F32_SUB,
                      "mul": F32_MUL, "div": F32_DIV}[op])
                c.op(F64_PROMOTE_F32)
            else:
                self.push_float(a[1])
                self.push_float(a[2])
                c.op({"add": F64_ADD, "sub": F64_SUB,
                      "mul": F64_MUL, "div": F64_DIV}[op])
            self.set_f(a[0])
            return
        if op in ("add", "sub", "mul", "and", "or", "xor", "shl"):
            w = int(ty)
            if op == "shl":
                self.push_int(a[1])
                self.push_int(a[2])
                c.i64c(w - 1)
                c.op(I64_AND)
                c.op(I64_SHL)
            else:
                self.push_int(a[1])
                self.push_int(a[2])
                c.op({"add": I64_ADD, "sub": I64_SUB, "mul": I64_MUL,
                      "and": I64_AND, "or": I64_OR, "xor": I64_XOR}[op])
            c.set(self.ilocal(a[0]))
            return
        if op in ("sar", "shr"):
            w = int(ty)
            t = ("i" if op == "sar" else "u") + str(w)
            self.push_int(a[1], t)
            self.push_int(a[2])
            c.i64c(w - 1)
            c.op(I64_AND)
            c.op(I64_SHR_S if op == "sar" else I64_SHR_U)
            self.norm_int(t)
            c.set(self.ilocal(a[0]))
            return
        if op in ("div", "udiv", "mod", "umod"):
            w = int(ty)
            signed = op in ("div", "mod")
            t = ("i" if signed else "u") + str(w)
            if signed and w == 64:
                t0, t1 = self.tmp_i64(0), self.tmp_i64(1)
                self.push_int(a[1], t)
                c.set(t0)
                self.push_int(a[2], t)
                c.set(t1)
                c.get(t1)
                c.i64c(-1)
                c.op(I64_EQ)
                c.op(IF, I64)
                if op == "div":
                    c.i64c(0)
                    c.get(t0)
                    c.op(I64_SUB)
                else:
                    c.i64c(0)
                c.op(ELSE)
                c.get(t0)
                c.get(t1)
                c.op(I64_DIV_S if op == "div" else I64_REM_S)
                c.op(END)
            else:
                self.push_int(a[1], t)
                self.push_int(a[2], t)
                c.op({"div": I64_DIV_S, "udiv": I64_DIV_U,
                      "mod": I64_REM_S, "umod": I64_REM_U}[op])
                if not signed:
                    self.norm_int(t)
            c.set(self.ilocal(a[0]))
            return
        if op in ("eq", "ne", "lt", "le", "gt", "ge", "ult", "ule", "ugt", "uge"):
            if ty in FLOAT_TYPE_LIST:
                if ty == "f32":
                    self.push_float(a[1])
                    c.op(F32_DEMOTE_F64)
                    self.push_float(a[2])
                    c.op(F32_DEMOTE_F64)
                    c.op(CMP_F32[op])
                else:
                    self.push_float(a[1])
                    self.push_float(a[2])
                    c.op(CMP_F64[op])
            else:
                w = int(ty)
                signed = pymat.SIGNED_OPS.get(op, True)
                t = ("i" if signed else "u") + str(w)
                self.push_int(a[1], t)
                self.push_int(a[2], t)
                cmp = op[1:] if op.startswith("u") else op
                c.op(CMP_I64[(cmp, signed)])
            c.op(I64_EXTEND_I32_U)
            c.set(self.ilocal(a[0]))
            return
        if op == "neg":
            self.push_float(a[1])
            c.op(F64_NEG)
            self.set_f(a[0])
            return
        if op in ("cvt", "cvtsat"):
            self.emit_cvt(ins)
            return
        raise WasmError(f"{self.f.name}: unknown IR at 0x{ins.addr:x}: {ins.text}")

    def push_addr(self, base):
        c = self.c
        if base.startswith("L"):
            self.push_frame_addr(int(base[1:]))
        elif base.startswith("$"):
            c.i32c(int(base[1:], 16))
        elif base.startswith("#"):
            c.i32c(int(base[1:]))
        elif base.startswith("r"):
            c.get(self.ilocal(base))
            c.op(I32_WRAP_I64)
        else:
            raise WasmError(f"{self.f.name}: bad memory operand {base!r}")

    def emit_cvt(self, ins):
        op, ty, a = ins.op, ins.ty, ins.args
        s, d = ty.split(".")
        c = self.c
        if s in FLOAT_TYPE_LIST and d in FLOAT_TYPE_LIST:
            self.push_float(a[1])
            if d == "f32":
                self.round_f32()
            self.set_f(a[0])
            return
        if s in FLOAT_TYPE_LIST:
            self.emit_f2i(op, s, d, a[1], a[0])
            return
        if d not in FLOAT_TYPE_LIST:
            # int -> int: pymat normalizes to the source type, then to the target
            self.push_int(a[1], s)
            self.norm_int(d)
            c.set(self.ilocal(a[0]))
            return
        # int -> float
        self.push_int(a[1], s)
        if d == "f64":
            c.op(F64_CONVERT_I64_U if s == "u64" else F64_CONVERT_I64_S)
        else:
            c.op(F32_CONVERT_I64_U if s == "u64" else F32_CONVERT_I64_S)
            c.op(F64_PROMOTE_F32)
        self.set_f(a[0])

    def emit_f2i(self, op, s, d, src, dst):
        c = self.c
        self.push_float(src)
        if s == "f32":
            c.op(F32_DEMOTE_F64)
            c.op(F64_PROMOTE_F32)
        x = self.tmp_f64()
        c.set(x)
        bits, signed = INT_TYPES[d]
        lo = -(1 << (bits - 1)) if signed else 0
        hi = (1 << (bits - 1)) - 1 if signed else (1 << bits) - 1
        if op == "cvtsat":
            if bits == 64:
                c.get(x)
                c.op(*(FC_TRUNC_SAT_F64_S if signed else FC_TRUNC_SAT_F64_U))
            else:
                c.get(x)
                c.f64c(float(hi))
                c.op(F64_GT)
                c.op(IF, I64)
                c.i64c(hi)
                c.op(ELSE)
                c.get(x)
                c.f64c(float(lo))
                c.op(F64_LT)
                c.op(IF, I64)
                c.i64c(lo)
                c.op(ELSE)
                c.get(x)
                c.get(x)
                c.op(F64_NE)
                c.op(IF, I64)
                c.i64c(0)
                c.op(ELSE)
                c.get(x)
                c.op(I64_TRUNC_F64_S)
                self.norm_int(d)
                c.op(END)
                c.op(END)
                c.op(END)
        else:
            if bits == 64:
                # wasm traps exactly where pymat's open bounds trap: trunc(x) out of range
                c.get(x)
                c.op(I64_TRUNC_F64_S if signed else I64_TRUNC_F64_U)
            else:
                c.get(x)
                c.f64c(float(lo - 1))
                c.op(F64_GT)
                c.get(x)
                c.f64c(float(hi + 1))
                c.op(F64_LT)
                c.op(I32_AND)
                c.op(IF, I64)
                c.get(x)
                c.op(I64_TRUNC_F64_S)
                self.norm_int(d)
                c.op(ELSE)
                c.op(UNREACHABLE)
                c.op(END)
        c.set(self.ilocal(dst))

    def emit_call(self, ins):
        c = self.c
        ty, a = ins.ty, ins.args
        dst, tgt = a[0], a[1]
        args = self.call_args_map.get(self.insn_index, {})
        keys = sorted(args)
        if tgt.startswith("$"):
            addr = int(tgt[1:], 16)
            callee_fi = self.gen.fi_by_addr.get(addr)
            if callee_fi is None:
                # a LibPy C function: a wasm import with the call site's signature
                key = (addr, tuple(args[k].ty for k in keys), ty)
                imp = self.gen.import_of.get(key)
                if imp is None:
                    raise WasmError(f"{self.f.name}: call to 0x{addr:x} has no import")
                for k in keys:
                    aty = args[k].ty
                    if aty in FLOAT_TYPE_LIST:
                        self.get_arg_f(k)
                    else:
                        c.get(self.arg_i(k))
                c.op(CALL)
                c.u(imp.idx)
                res_ir = ty
                if ty in ("void", ""):
                    return
                if ty in FLOAT_TYPE_LIST:
                    self.set_f(dst)
                else:
                    self.norm_int(ty)
                    c.set(self.ilocal(dst))
                return
            callee = callee_fi.f
            nfixed = len(callee.params)
            for k in range(nfixed):
                ai = args.get(k)
                if ai is None:
                    raise WasmError(f"{self.f.name}: call to {callee.name} without arg #{k}")
                self.push_arg_local(callee.params[k][1], k)
            if callee.vararg:
                neg_off, slots = self.va_blocks[self.insn_index]
                for k in keys:
                    if k < nfixed:
                        continue
                    ai = args[k]
                    aty = ai.ty
                    slot_off, _ = slots[k]
                    self.push_frame_addr(neg_off + slot_off)
                    if aty in FLOAT_TYPE_LIST:
                        self.get_arg_f(k)
                        if aty == "f32":
                            self.round_f32()
                        c.mem(F64_STORE, 3, 0)
                    elif aty.startswith("b"):
                        n = int(aty[1:])
                        c.get(self.arg_i(k))
                        c.op(I32_WRAP_I64)
                        c.i32c(n)
                        c.op(*FC_MEMORY_COPY)
                    else:
                        c.get(self.arg_i(k))
                        c.mem(I64_STORE, 3, 0)
                self.push_frame_ptr(neg_off)
            c.op(CALL)
            c.u(callee_fi.idx)
            res_ir = callee_fi.result_ir
        else:
            for k in keys:
                self.push_arg_local(args[k].ty, k)
            params = [F64 if args[k].ty in FLOAT_TYPE_LIST else I64 for k in keys]
            results = [] if ty in ("void", "") else \
                [F64 if ty in FLOAT_TYPE_LIST else I64]
            tidx = self.gen.intern_type(params, results)
            self.push_int(tgt)
            c.op(CALL)
            c.u(self.gen.fidx_index)
            c.op(CALL_INDIRECT)
            c.u(tidx)
            c.u(0)
            res_ir = ty
        if ty in ("void", ""):
            if res_ir not in (None, "void"):
                c.op(DROP)
            return
        if res_ir in (None, "void"):
            raise WasmError(f"{self.f.name}: call at 0x{ins.addr:x} returns {ty} "
                             f"but the callee returns nothing")
        if ty in FLOAT_TYPE_LIST:
            self.set_f(dst)
        else:
            self.norm_int(ty)
            c.set(self.ilocal(dst))

    def local_decls(self):
        runs = []
        for vt in self.local_types:
            if runs and runs[-1][1] == vt:
                runs[-1][0] += 1
            else:
                runs.append([1, vt])
        out = bytearray(uleb(len(runs)))
        for cnt, vt in runs:
            out += uleb(cnt)
            out.append(vt)
        return bytes(out)


FLOAT_TYPE_LIST = FLOAT_TYPES


# ---------------------------------------------------------------- the module

class WasmGen:
    def __init__(self, elf_bytes, opts=None):
        self.elf_bytes = elf_bytes
        self.opts = opts or {}
        self.elf = read_elf(elf_bytes)
        self.funcs = []
        for s in self.elf["sections"]:
            if s["flags"] & pymat.SHF_EXECINSTR and s["type"] == 1:
                self.funcs += parse_ir(elf_bytes[s["off"]:s["off"] + s["size"]], s["addr"])
        # the same names as pymat's py_name (pymat.analyze)
        import builtins
        names_bad = set(dir(builtins)) | {"M", "sys"}
        seen = {}
        for f in self.funcs:
            n = f.name if f.name.isidentifier() else "f"
            if n in seen or n.startswith("_") or n in names_bad or keyword.iskeyword(n) or \
                    (len(n) > 1 and n[0] in "vp" and n[1:].isdigit()):
                n = f"{n}__{f.addr:x}"
            seen[n] = f
            f.pyname = n
        self.by_addr = {f.addr: f for f in self.funcs}
        self.by_name = {f.pyname: f for f in self.funcs}
        # LibPy C ABI names (for error messages)
        self.cabi = {}
        for sec in self.elf["sections"]:
            if sec["name"] == ".pycabi":
                raw = elf_bytes[sec["off"]:sec["off"] + sec["size"]]
                pos = 0
                for nm in raw.split(b"\0"):
                    if nm:
                        self.cabi[sec["addr"] + pos] = nm.decode()
                    pos += len(nm) + 1
        self.types = []
        self.type_map = {}
        self.fis = []
        self.imports = []
        self.import_of = {}
        self.fidx_index = None
        self.has_indirect = any(ins.op == "call" and not ins.args[1].startswith("$")
                                 for f in self.funcs for ins in f.body)
        self.entry = self.by_addr.get(self.elf["entry"])
        self.meta = {}

    def intern_type(self, params, results):
        key = (tuple(params), tuple(results))
        if key not in self.type_map:
            self.type_map[key] = len(self.types)
            self.types.append(key)
        return self.type_map[key]

    def build_data(self):
        elf = self.elf
        end = 0
        chunks = []
        for s in elf["sections"]:
            if s["flags"] & 0x2 and not s["flags"] & pymat.SHF_EXECINSTR and s["addr"] \
                    and not s["name"].startswith((".interp", ".dyn", ".hash", ".gnu", ".rela")):
                end = max(end, s["addr"] + s["size"])
                if s["type"] == 1 and s["size"]:
                    chunks.append((s["addr"], self.elf_bytes[s["off"]:s["off"] + s["size"]]))
        return chunks, end

    def collect_imports(self):
        """Imports of the LibPy C functions the program calls directly.

        Each distinct (address, argument types, result type) call site shape gets its
        own wasm import with the same name as the C function (a second shape of the
        same function gets the suffix `$1`, `$2`, ...), so the wasm type of the import
        is exactly the call site's type."""
        imports, import_of, taken = [], {}, {}
        for f in self.funcs:
            cur = {}
            for ins in f.body:
                if ins.op == "arg":
                    cur[int(ins.args[0][1:])] = ins
                elif ins.op == "call":
                    tgt = ins.args[1]
                    if tgt.startswith("$"):
                        addr = int(tgt[1:], 16)
                        if addr not in self.by_addr:
                            nm = self.cabi.get(addr)
                            if nm is None:
                                raise WasmError(
                                    f"{f.name}: call to 0x{addr:x}, neither a function "
                                    f"of the program nor a LibPy C function")
                            keys = sorted(cur)
                            if keys != list(range(len(keys))):
                                raise WasmError(
                                    f"{f.name}: call to LibPy C function {nm} at "
                                    f"0x{ins.addr:x} has non-contiguous arguments {keys}")
                            argtypes = tuple(cur[k].ty for k in keys)
                            ty = ins.ty
                            key = (addr, argtypes, ty)
                            if key not in import_of:
                                wparams = [F64 if t in FLOAT_TYPES else I64
                                            for t in argtypes]
                                wres = [] if ty in ("void", "") else [
                                    F64 if ty in FLOAT_TYPES else I64]
                                tidx = self.intern_type(wparams, wres)
                                n = taken.get(nm, 0)
                                taken[nm] = n + 1
                                name = nm if n == 0 else f"{nm}${n}"
                                imp = Import(len(imports), name, nm, list(argtypes), ty,
                                              wparams, wres, tidx)
                                imports.append(imp)
                                import_of[key] = imp
                    cur = {}
        self.imports, self.import_of = imports, import_of

    def build(self):
        # imports of LibPy C functions first: they take the first function indices
        self.collect_imports()
        nimports = len(self.imports)
        # function signatures
        for idx, f in enumerate(self.funcs):
            result_ir = func_result(f)
            wparams = [F64 if ty in FLOAT_TYPES else I64 for _, ty in f.params]
            if f.vararg:
                wparams.append(I64)
            res_vt = None if result_ir is None else (
                F64 if result_ir in FLOAT_TYPES else I64)
            tidx = self.intern_type(wparams, [res_vt] if res_vt is not None else [])
            self.fis.append(FInfo(f, nimports + idx, result_ir, wparams, res_vt, tidx))
        self.fi_by_addr = {fi.f.addr: fi for fi in self.fis}
        nfuncs = len(self.funcs)
        # helper type indices
        if self.has_indirect:
            self.fidx_index = nimports + nfuncs
            fidx_tidx = self.intern_type([I64], [I32])
        start_idx = nimports + nfuncs + (1 if self.has_indirect else 0)
        entry_fi = None
        for fi in self.fis:
            if fi.f is self.entry:
                entry_fi = fi
        start_tidx = self.intern_type([], [I32])
        start_code = Code()
        if entry_fi is None:
            start_code.i32c(1)
        else:
            for vt in entry_fi.wparams:
                if vt == F64:
                    start_code.f64c(0.0)
                else:
                    start_code.i64c(0)
            start_code.op(CALL)
            start_code.u(entry_fi.idx)
            if entry_fi.res_vt == I64:
                start_code.op(I32_WRAP_I64)
                start_code.i32c(0xFF)
                start_code.op(I32_AND)
            elif entry_fi.res_vt == F64:
                start_code.op(DROP)
                start_code.i32c(0)
            else:
                start_code.i32c(0)
        start_code.op(END)
        fidx_code = None
        if self.has_indirect:
            fidx_code = Code()
            for slot, fi in enumerate(self.fis):
                fidx_code.get(0)
                fidx_code.i64c(fi.f.addr)
                fidx_code.op(I64_EQ)
                fidx_code.op(IF, VOID)
                fidx_code.i32c(slot)
                fidx_code.op(RETURN)
                fidx_code.op(END)
            fidx_code.op(UNREACHABLE)
            fidx_code.op(END)
        # compile all IR functions
        compiled = []
        for fi in self.fis:
            fg = FuncGen(self, fi)
            fg.compile()
            compiled.append((fg, bytes(fg.c), fg.local_decls()))
        # module types: append start type after all interned types
        # (interned in the order they were first needed; the start type may be new)
        type_list = list(self.types)
        # ---- data and memory
        chunks, data_end = self.build_data()
        base = (data_end + 0xFFFF) & -0x10000
        stack_size = self.opts.get("stack_size", STACK_SIZE)
        stack_top = base + stack_size
        stack_limit = base
        pages = (stack_top + PAGE - 1) // PAGE
        # ---- metadata
        meta = {
            "generator": "wasmmat",
            "format": 1,
            "entry": self.entry.pyname if self.entry else None,
            "memory_pages": pages,
            "stack_top": stack_top,
            "stack_limit": stack_limit,
            "data_end": data_end,
            "imports": [{"name": im.name, "cfunc": im.cfunc,
                          "params": list(im.params), "result": im.result}
                         for im in self.imports],
            "pyvars": [s["addr"] for s in self.elf["sections"] if s["name"] == ".pyvars"],
            "functions": {
                fi.pyname: {
                    "addr": fi.f.addr,
                    "params": [ty for _, ty in fi.f.params],
                    "result": fi.result_ir or "void",
                    "vararg": fi.f.vararg,
                    "wasm_params": list(fi.wparams),
                    "wasm_result": fi.res_vt,
                } for fi in self.fis
            },
        }
        self.meta = meta
        # ---- sections
        out = bytearray(b"\0asm\x01\x00\x00\x00")

        def section(sid, payload):
            out.extend(uleb(sid))
            out.extend(uleb(len(payload)))
            out.extend(payload)

        # 1: type
        p = bytearray(uleb(len(type_list)))
        for params, results in type_list:
            p.append(0x60)
            p += uleb(len(params))
            p += bytes(params)
            p += uleb(len(results))
            p += bytes(results)
        section(1, p)
        # 2: import
        if self.imports:
            p = bytearray(uleb(len(self.imports)))
            for im in self.imports:
                p += wstr("env")
                p += wstr(im.name)
                p.append(0x00)
                p += uleb(im.tidx)
            section(2, p)
        # 3: function
        ftypes = [fi.tidx for fi in self.fis]
        if self.has_indirect:
            ftypes.append(fidx_tidx)
        ftypes.append(start_tidx)
        p = bytearray(uleb(len(ftypes)))
        for t in ftypes:
            p += uleb(t)
        section(3, p)
        # 4: table
        if self.has_indirect:
            p = bytearray(uleb(1))
            p.append(FUNCREF)
            p.append(0x00)
            p += uleb(nfuncs)
            section(4, p)
        # 5: memory
        p = bytearray(uleb(1))
        p.append(0x00)
        p += uleb(pages)
        section(5, p)
        # 6: globals
        p = bytearray(uleb(2))
        for init in (stack_top, stack_limit):
            p.append(I64)
            p.append(0x01)
            p.append(I64_CONST)
            p += sleb(to_i64(init))
            p.append(END)
        section(6, p)
        # 7: exports
        exps = [(fi.pyname, 0x00, fi.idx) for fi in self.fis]
        exps.append(("_start", 0x00, start_idx))
        exps.append(("memory", 0x02, 0))
        p = bytearray(uleb(len(exps)))
        for nm, kind, idx in exps:
            p += wstr(nm)
            p.append(kind)
            p += uleb(idx)
        section(7, p)
        # 9: element
        if self.has_indirect:
            p = bytearray(uleb(1))
            p += uleb(0)
            p.append(I32_CONST)
            p += sleb(0)
            p.append(END)
            p += uleb(nfuncs)
            for i in range(nfuncs):
                p += uleb(len(self.imports) + i)
            section(9, p)
        # 10: code
        bodies = [(code, decls) for _, code, decls in compiled]
        if self.has_indirect:
            bodies.append((bytes(fidx_code), bytes(uleb(0))))
        bodies.append((bytes(start_code), bytes(uleb(0))))
        p = bytearray(uleb(len(bodies)))
        for code, decls in bodies:
            body = decls + code
            p += uleb(len(body))
            p += body
        section(10, p)
        # 11: data
        if chunks:
            p = bytearray(uleb(len(chunks)))
            for addr, data in chunks:
                p += uleb(0)
                p.append(I32_CONST)
                p += sleb(to_i32(addr))
                p.append(END)
                p += uleb(len(data))
                p += data
            section(11, p)
        # 0: custom metadata
        p = wstr("wasmgen") + json.dumps(meta, sort_keys=True).encode("utf-8")
        section(0, p)
        return bytes(out)


def materialize(elf_bytes, opts=None):
    """ELF bytes -> (wasm bytes, metadata dict)."""
    gen = WasmGen(elf_bytes, opts)
    wasm = gen.build()
    return wasm, gen.meta


WRAPPER = """# materialized by wasmmat (pygen IR -> wasm)
# the wasm module and its metadata: {wasm_name}
import os as _os
import sys as _sys
_TOOLS = {tools!r}
if _TOOLS not in _sys.path:
    _sys.path.insert(0, _TOOLS)
from wasmpy import WasmModule as _WasmModule
_m = _WasmModule(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), {wasm_name!r}))


def __getattr__(name):
    return getattr(_m, name)


if __name__ == "__main__":
    _sys.exit(_m.start() & 0xff)
"""


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\\n")[0])
    ap.add_argument("elf")
    ap.add_argument("-o", dest="out", required=True)
    ap.add_argument("--stack", type=int, default=STACK_SIZE)
    ns = ap.parse_args(argv)
    data = open(ns.elf, "rb").read()
    try:
        wasm, meta = materialize(data, {"stack_size": ns.stack})
    except WasmError as e:
        sys.exit(f"wasmmat: {ns.elf}: {e}")
    if ns.out.endswith(".wasm"):
        with open(ns.out, "wb") as fp:
            fp.write(wasm)
        return
    wasm_path = os.path.splitext(ns.out)[0] + ".wasm"
    with open(wasm_path, "wb") as fp:
        fp.write(wasm)
    with open(ns.out, "w") as fp:
        fp.write(WRAPPER.format(tools=_HERE, wasm_name=os.path.basename(wasm_path)))


if __name__ == "__main__":
    main(sys.argv[1:])
