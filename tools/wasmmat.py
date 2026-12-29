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
I32_EQZ = 0x45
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
G_LJ = 2                     # pending longjmp: address of the jmp_buf, or 0
G_LJV = 3                    # the value passed to longjmp
G_VLA_SEQ = 4               # monotonically increasing VLA record id
# optional copyable-stack instrumentation (--copy-stack): the address of the
# next shadow frame, the resume cursor, the saved top and the pending-unwind flag
G_CS_TOP = 5
G_CS_CUR = 6
G_CS_SAVED_TOP = 7
G_CS_SUSP = 8
# optional loop budget (--yield-loops N): counts loop back edges and asks the
# host to yield when it reaches zero (scheduler slice / Ctrl-C between slices)
G_LOOP_BUDGET = 9

# setjmp / longjmp (LibPy C ABI names)
SETJMP_NAMES = ("setjmp", "_setjmp", "sigsetjmp", "__sigsetjmp")
LONGJMP_NAMES = ("longjmp", "_longjmp", "siglongjmp", "__siglongjmp")

MARKERS = (".switch", ".swdisp", ".endswitch", ".goto", ".noreturn")
CMP_OPS = {"eq", "ne", "lt", "le", "gt", "ge"}

MASK64 = (1 << 64) - 1
STACK_SIZE = 1 << 20        # 1 MiB of frames (pymat: 16 KiB and a heap fallback)
CS_SIZE = 1 << 20           # --copy-stack: shadow frames above the C stack
STACK_RESERVE = 1 << 16     # kept for malloc/free below a large frame
# The allocator and its helpers are the fallback itself: their frames must
# never be moved to the heap, or a nearly full stack makes malloc_impl call
# malloc for its own frame forever.
ALLOC_INTERNAL_FUNCS = ("malloc", "malloc_impl", "free", "heap_init",
                          "free_insert", "free_remove", "trim_tail",
                          "heap_mark", "heap_check_ptr")
FRAME_LIMIT = 256           # pymat's small stack array limit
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


class SjSite:
    """One setjmp call site: its instruction, result register and resume block."""

    def __init__(self, sid, f, insn, dst):
        self.id = sid
        self.f = f
        self.insn = insn          # instruction index in f.body
        self.dst = dst            # IR register receiving the setjmp result
        self.block = None        # block after the call (None: end of function)


# ---------------------------------------------------------------- one function

class FuncGen:
    def __init__(self, gen, fi, resume=None):
        self.gen = gen
        self.fi = fi
        self.f = fi.f
        self.c = Code()
        self.local_types = []
        self.resume = resume      # resume export: params (act, fb, val)
        self.nparams = len(fi.wparams) if resume is None else 3
        self.by_key = {}
        self.fb = self.new_local(I64)
        self.sp0 = self.new_local(I64)
        self.pc = self.new_local(I32)
        self.insn_index = 0
        self.va_blocks = {}
        self.total = 0
        self.blocks = []
        self.cur_block = 0
        self.sj_site_list = gen.sj_by_func.get(fi.f.addr, [])
        self.sj_map = {s.insn: s for s in self.sj_site_list}
        self.sj_act = None
        if self.sj_site_list:
            self.sj_act = self.new_local(I64)
        # a local to hold a pending longjmp while cleanup calls free() with
        # G_LJ cleared (otherwise free() itself sees the pending longjmp and
        # unwinds after its first call to free_remove/free_insert)
        self.lj_save = None
        if gen.has_sj and (gen.needs_vla or gen.has_alloca):
            self.lj_save = self.new_local(I64)
        # wasm VLA/alloca/heap-frame state (see docs/WASMGEN.md)
        self.vla_sites = [i for i, ins in enumerate(fi.f.body)
                           if ins.op in ("vla", "vlasize", "ld", "st")
                           and ((ins.op in ("vla", "vlasize"))
                                or (ins.op == "ld" and ins.args[0] == "sp")
                                or (ins.op == "st" and len(ins.args) > 1
                                    and ins.args[1] == "sp"))]
        self.alloca_sites = []
        if gen.cabi:
            for i, ins in enumerate(fi.f.body):
                if ins.op == "call" and len(ins.args) > 1 and ins.args[1].startswith("$"):
                    if gen.cabi.get(int(ins.args[1][1:], 16)) == "alloca":
                        self.alloca_sites.append(i)
        self.entry_sp = None
        self.heap_frame = None
        self.vla_hs = None
        self.vla_vp = None
        self.vla_tmp = None
        self.vla_rec = None
        self.vla_level = None
        self.vla_found = None
        self.vla_cur = None
        self.vla_marker = None
        self.vla_mark_token = None
        self.alloc_head = None
        if gen.has_alloc:
            self.entry_sp = self.new_local(I64)
            self.heap_frame = self.new_local(I64)
        if gen.needs_vla:
            self.vla_hs = self.new_local(I64)
            self.vla_vp = self.new_local(I64)
            self.vla_tmp = self.new_local(I64)
            self.vla_rec = self.new_local(I64)
            self.vla_level = self.new_local(I64)
            self.vla_found = self.new_local(I32)
            self.vla_cur = self.new_local(I64)
            self.vla_marker = self.new_local(I32)
            self.vla_mark_token = self.new_local(I64)
        if self.alloca_sites:
            self.alloc_head = self.new_local(I64)
            self.alloc_cur = self.new_local(I64)
        # arrays alive across setjmp must be tracked even when they fit on the stack
        self.track_vla = (bool(self.sj_site_list)
                           and any(ins.op == "vla" for ins in self.f.body))
        # optional copyable-stack instrumentation: every call site gets a
        # spill of the wasm locals into a shadow frame in linear memory
        self.cs_mode = bool(gen.opts.get("copy_stack")) and resume is None
        # --yield-loops inserts a call on every loop back edge, so even a
        # function that originally had no calls can suspend there and needs
        # the shadow frame.
        self.cs_active = self.cs_mode and (
            any(ins.op == "call" for ins in self.f.body)
            or int(gen.opts.get("yield_loops", 0) or 0) > 0)
        self.cs_fp = self.new_local(I64) if self.cs_active else None
        self.cs_resumed = self.new_local(I32) if self.cs_active else None
        self.cs_sites = []
        self.cs_local_list = []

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
            if i in self.sj_map and i + 1 < len(body):
                leaders.add(i + 1)    # a longjmp resumes right after the call
            if self.cs_mode and ins.op == "call":
                leaders.add(i)        # a copyable-stack resume re-executes the call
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

    def check_vla_jumps(self):
        """A jump into the scope of a variable length array (C11 6.8.6.1p1,
        6.8.4.2p2), the same check as pymat's FuncGen.check_vla_jumps: tcc
        accepts it, so the IR has to show that every use of an array is
        reached after the array's slot was filled."""
        body = self.f.body
        vla = {f"[{slot}]" for slot in self.f.vlas}
        if not vla:
            return

        def step(st, k):
            st_, en, _ = self.blocks[k]
            for i in range(st_, en):
                ins = body[i]
                if ins.op == "st" and ins.args[1] == "sp":
                    slot = ins.args[0]
                    st = (st[:st.index(slot)] if slot in st else st) + (slot,)
                elif ins.op == "ld" and (ins.args[1] in vla or ins.args[0] == "sp"):
                    slot = ins.args[1]
                    if slot not in st:
                        return ins
                    # before a goto everything is given back, its label takes it again
                    if ins.args[0] == "sp" and not (i and body[i - 1].op == ".goto"):
                        st = st[:st.index(slot) + 1]
            return st

        entry, work = {0: ()}, [0]
        while work:
            k = work.pop()
            out = step(entry[k], k)
            if not isinstance(out, tuple):
                continue                        # reported below
            for t in self.blocks[k][2]:
                if t is None:
                    continue
                old = entry.get(t)
                # what is filled on every way (in the order of filling)
                new = out if old is None else tuple(x for x in old if x in out)
                if new != old:
                    entry[t] = new
                    work.append(t)
        for k in sorted(entry):
            bad = step(entry[k], k)
            if not isinstance(bad, tuple):
                raise WasmError(
                    f"{self.f.file or '?'}:{bad.line or '?'}: jump into the scope of a variable "
                    f"length array ({self.f.name}; C11 6.8.6.1p1, 6.8.4.2p2)")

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
        """Va blocks of vararg calls: call index -> (size, {arg k: (off, size)}, sentinel off).

        The word after the last vararg is zeroed by the caller and acts as a
        sentinel for the varargs readers (scanf) that have no other way to
        know how many arguments were actually passed."""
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
                sentinel = off
                off += 8
                blocks[i] = (off, slots, sentinel)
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
        if self.total > 0 and self.gen.has_alloc:
            # a frame that does not fit above the stack reserve goes to the
            # heap: the program stack stays where the caller left it, so the
            # C stack limit of wasm does not decide how deep C recursion goes
            c.gget(G_SP)
            c.set(self.entry_sp)
            c.get(self.fb)
            c.i64c(self.total)
            c.op(I64_SUB)
            c.set(self.sp0)
            if self.f.name not in ALLOC_INTERNAL_FUNCS:
                # keep STACK_RESERVE bytes of stack above the data segment for
                # libc helpers (malloc/free and friends) called from this frame
                c.get(self.sp0)
                c.gget(G_SL)
                c.i64c(STACK_RESERVE)
                c.op(I64_ADD)
                c.op(I64_LT_S)
                c.op(IF, VOID)
                c.i64c(self.total)
                c.op(CALL)
                c.u(self.gen.malloc_idx)
                c.set(self.heap_frame)
                c.get(self.heap_frame)
                c.i64c(self.total)
                c.op(I64_ADD)
                c.set(self.fb)
                c.get(self.heap_frame)
                c.set(self.sp0)
                c.op(ELSE)
                c.get(self.sp0)
                c.gset(G_SP)
                c.op(END)
            else:
                c.get(self.sp0)
                c.gset(G_SP)
            for off in range(0, self.total, 8):
                c.get(self.sp0)
                c.op(I32_WRAP_I64)
                c.i64c(0)
                c.mem(I64_STORE, 3, off)
        elif self.total > 0:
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
        if self.sj_act is not None:
            # register this setjmp activation so a longjmp can be told apart
            # from a longjmp to a dead frame
            c.op(CALL)
            c.u(self.gen.sj_enter_idx)
            c.set(self.sj_act)

    def _lj_save_clear(self):
        if self.lj_save is None:
            return
        c = self.c
        c.gget(G_LJ)
        c.set(self.lj_save)
        c.i64c(0)
        c.gset(G_LJ)

    def _lj_restore(self):
        if self.lj_save is None:
            return
        c = self.c
        c.get(self.lj_save)
        c.gset(G_LJ)

    def _free_vla_list(self):
        if self.gen.free_idx is None:
            return
        c = self.c
        c.op(BLOCK, VOID)
        c.op(LOOP, VOID)
        c.get(self.vla_hs)
        c.op(I64_EQZ)
        c.op(BR_IF)
        c.u(1)
        c.get(self.vla_hs)
        c.set(self.vla_cur)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 0)
        c.set(self.vla_hs)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 24)
        c.op(CALL)
        c.u(self.gen.free_idx)
        c.get(self.vla_cur)
        c.op(CALL)
        c.u(self.gen.free_idx)
        c.op(BR)
        c.u(0)
        c.op(END)
        c.op(END)

    def _free_alloca_list(self):
        if self.gen.free_idx is None:
            return
        c = self.c
        c.op(BLOCK, VOID)
        c.op(LOOP, VOID)
        c.get(self.alloc_head)
        c.op(I64_EQZ)
        c.op(BR_IF)
        c.u(1)
        c.get(self.alloc_head)
        c.set(self.alloc_cur)
        c.get(self.alloc_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 0)
        c.set(self.alloc_head)
        c.get(self.alloc_cur)
        c.op(CALL)
        c.u(self.gen.free_idx)
        c.op(BR)
        c.u(0)
        c.op(END)
        c.op(END)

    def emit_epilogue(self):
        c = self.c
        if self.sj_act is not None:
            # sj_leave in the epilogue: every exit path (including an unwinding
            # return) drops this activation
            c.get(self.sj_act)
            c.op(CALL)
            c.u(self.gen.sj_leave_idx)
        if self.vla_hs is not None or self.alloc_head is not None or \
                (self.total > 0 and self.gen.has_alloc):
            self._lj_save_clear()
        if self.vla_hs is not None:
            self._free_vla_list()
        if self.alloc_head is not None:
            self._free_alloca_list()
        if self.total > 0 and self.gen.has_alloc:
            c.get(self.heap_frame)
            c.op(I64_EQZ)
            c.op(I32_EQZ)
            c.op(IF, VOID)
            c.get(self.heap_frame)
            c.op(CALL)
            c.u(self.gen.free_idx)
            c.op(END)
        if self.vla_hs is not None or self.alloc_head is not None or \
                (self.total > 0 and self.gen.has_alloc):
            self._lj_restore()
        if self.total > 0:
            if self.gen.has_alloc:
                c.get(self.entry_sp)
            else:
                c.get(self.fb)
            c.gset(G_SP)
        if self.cs_active:
            c.get(self.cs_fp)
            c.gset(G_CS_TOP)

    def emit_return_default(self):
        self.emit_epilogue()
        self.emit_default_value()

    def emit_default_value(self):
        c = self.c
        if self.fi.res_vt is None:
            c.op(RETURN)
        elif self.fi.res_vt == F64:
            c.f64c(0.0)
            c.op(RETURN)
        else:
            c.i64c(0)
            c.op(RETURN)

    # ---- optional copyable-stack instrumentation (--copy-stack)
    def cs_preallocate_locals(self):
        """Create every wasm local the body can use before any code is emitted.

        Blocks are emitted in reverse order and a shadow frame is written just
        before a call; a local first created while emitting a later block (in
        code order) would otherwise be missing from the spills of the blocks
        emitted earlier, and a resumed frame would restore stale bytes."""
        maxarg = -1
        for ins in self.f.body:
            work = list(ins.args)
            while work:
                a = work.pop()
                if isinstance(a, (list, tuple)):
                    work.extend(a)
                elif isinstance(a, str):
                    if len(a) > 1 and a[0] == "r" and a[1:].isdigit():
                        self.ilocal(a)
                    elif ins.op == "arg" and a.startswith("#") and a[1:].isdigit():
                        maxarg = max(maxarg, int(a[1:]))
        for k in range(maxarg + 1):
            self.arg_i(k)
        self.tmp_i64(0)
        self.tmp_i64(1)
        self.tmp_f64()

    def cs_frame_locals(self):
        """Wasm locals spilled into the shadow frame, in a stable order."""
        out = [(k, self.fi.wparams[k]) for k in range(self.nparams)]
        for j, vt in enumerate(self.local_types):
            idx = self.nparams + j
            if idx in (self.cs_fp, self.cs_resumed):
                continue
            out.append((idx, vt))
        return out

    def cs_frame_size(self):
        return 16 + 8 * len(self.cs_frame_locals())

    def _emit_cs_store_locals(self):
        c = self.c
        c.get(self.cs_fp)
        c.op(I32_WRAP_I64)
        c.gget(G_SP)
        c.mem(I64_STORE, 3, 8)
        for k, (idx, ty) in enumerate(self.cs_frame_locals()):
            c.get(self.cs_fp)
            c.op(I32_WRAP_I64)
            c.get(idx)
            if ty == F64:
                c.op(I64_REINTERPRET_F64)
            elif ty == F32:
                c.op(I64_EXTEND_I32_U)
            elif ty == I32:
                c.op(I64_EXTEND_I32_U)
            c.mem(I64_STORE, 3, 16 + 8 * k)

    def emit_cs_entry(self):
        """Restore a saved frame when resuming, otherwise run the normal
        prologue and reserve this call's shadow frame."""
        c = self.c
        fsize = self.cs_frame_size()
        fid = self.fi.idx
        # G_CS_CUR != 0 and the frame at it belongs to this function
        c.gget(G_CS_CUR)
        c.op(I64_EQZ)
        c.op(I32_EQZ)
        c.op(IF, VOID)
        c.gget(G_CS_CUR)
        c.set(self.cs_fp)
        c.get(self.cs_fp)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 0)
        c.i64c(fid)
        c.op(I64_EQ)
        c.op(IF, VOID)
        # restore G_SP and every local from the shadow frame
        c.get(self.cs_fp)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 8)
        c.gset(G_SP)
        for k, (idx, ty) in enumerate(self.cs_frame_locals()):
            c.get(self.cs_fp)
            c.op(I32_WRAP_I64)
            c.mem(I64_LOAD, 3, 16 + 8 * k)
            if ty == F64:
                c.op(F64_REINTERPRET_I64)
            elif ty == I32:
                c.op(I32_WRAP_I64)
            c.set(idx)
        c.get(self.cs_fp)
        c.i64c(fsize)
        c.op(I64_ADD)
        c.gset(G_CS_CUR)
        c.gget(G_CS_CUR)
        c.gget(G_CS_TOP)
        c.op(I64_EQ)
        c.op(IF, VOID)
        c.i64c(0)
        c.gset(G_CS_CUR)
        c.op(END)
        c.i32c(1)
        c.set(self.cs_resumed)
        c.op(END)
        c.op(END)
        # normal entry: build the C frame, then reserve a shadow frame
        c.get(self.cs_resumed)
        c.op(I32_EQZ)
        c.op(IF, VOID)
        self.prologue()
        c.gget(G_CS_TOP)
        c.set(self.cs_fp)
        c.get(self.cs_fp)
        c.op(I32_WRAP_I64)
        c.i64c(fid)
        c.mem(I64_STORE, 3, 0)
        c.gget(G_CS_TOP)
        c.i64c(fsize)
        c.op(I64_ADD)
        c.gset(G_CS_TOP)
        c.op(END)

    def emit_cs_check(self, block_idx):
        """If suspension was requested, spill this frame and return a default
        value; the resumed execution re-enters this call instruction."""
        c = self.c
        c.gget(G_CS_SUSP)
        c.op(I64_EQZ)
        c.op(I32_EQZ)
        c.op(IF, VOID)
        c.i32c(block_idx)
        c.set(self.pc)
        self._emit_cs_store_locals()
        self.emit_default_value()
        c.op(END)

    def emit_cs_save(self, block_idx):
        """Spill the frame before a call: the call instruction writes its
        result into a local, and that local may be one of the call's inputs
        (tinycc reuses the argument register for the result), so the state to
        re-execute the call on resume must be the state before it, not after."""
        c = self.c
        c.i32c(block_idx)
        c.set(self.pc)
        self._emit_cs_store_locals()

    def emit_cs_after_call(self):
        """If the call suspended, return a default value; the frame was
        already spilled by emit_cs_save before the call."""
        c = self.c
        c.gget(G_CS_SUSP)
        c.op(I64_EQZ)
        c.op(I32_EQZ)
        c.op(IF, VOID)
        self.emit_default_value()
        c.op(END)

    def emit_loop_yield(self, target_block):
        """--yield-loops N: decrement the global loop budget on a backward
        branch and, when it reaches zero, save this frame (pc = loop target)
        and ask the host to yield.  The host suspends the process, the
        scheduler returns to the event loop and resumes it at the loop
        header.  The code after the call is the normal (not suspended) path."""
        c = self.c
        budget = int(self.gen.opts.get("yield_loops", 0) or 0)
        c.gget(G_LOOP_BUDGET)
        c.i64c(1)
        c.op(I64_SUB)
        c.gset(G_LOOP_BUDGET)
        c.gget(G_LOOP_BUDGET)
        c.op(I64_EQZ)
        c.op(IF, VOID)
        c.i64c(budget)
        c.gset(G_LOOP_BUDGET)
        c.i32c(target_block)
        c.set(self.pc)
        self._emit_cs_store_locals()
        c.op(CALL)
        c.u(self.gen.yield_loop_idx)
        c.gget(G_CS_SUSP)
        c.op(I64_EQZ)
        c.op(I32_EQZ)
        c.op(IF, VOID)
        self.emit_default_value()
        c.op(END)
        c.op(END)

    # ---- compiling
    def compile(self):
        f = self.f
        self.blocks = self.build_blocks()
        self.check_vla_jumps()
        self.block_of = {}
        for k, blk in enumerate(self.blocks):
            for i in range(blk[0], blk[1]):
                self.block_of[i] = k
        for site in self.sj_site_list:
            site.block = self.block_of.get(site.insn + 1)
        if self.sj_site_list:
            self.check_setjmp()
        self.call_args_map = self.scan_args()
        va = self.scan_varargs()
        frame_ir = self.frame_ir()
        off = frame_ir
        for i in sorted(va):
            size, slots, sentinel = va[i]
            off += size
            self.va_blocks[i] = (-off, slots, sentinel)     # below the IR frame
        self.total = align16(off)
        c = self.c
        K = len(self.blocks)
        if self.resume is not None:
            self.resume_prologue()
            if self.resume.block is None:
                self.emit_epilogue()
                self.emit_default_value()
            else:
                self.emit_machine()
            c.op(END)
            return
        if self.cs_active:
            # emit the body first, then prepend the restore/normal entry code
            self.cs_preallocate_locals()
            self.c = Code()
            self.emit_machine()
            body = bytes(self.c.b)
            self.c = c
            self.emit_cs_entry()
            self.c.b += body
            c.op(END)
            return
        self.prologue()
        simple = (K == 1 and not self.gen.has_sj
                  and (not f.body or f.body[-1].op not in ("jmp", "bnz", "bz")))
        if simple:
            self.emit_block(0)
        else:
            self.emit_machine()
        c.op(END)

    def emit_machine(self):
        c = self.c
        K = len(self.blocks)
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

    def resume_prologue(self):
        """Entry used after a longjmp that crossed a host callback (a Python
        exception): the caller restores this activation's frame from the jmp_buf."""
        c = self.c
        site = self.resume
        c.get(0)                                # the setjmp activation id
        c.set(self.sj_act)
        c.get(1)                                # the frame base saved at setjmp
        c.set(self.fb)
        c.get(self.fb)
        if self.total > 0:
            c.i64c(self.total)
            c.op(I64_SUB)
        c.gset(G_SP)                            # this frame's bottom
        c.get(2)                                # the longjmp value
        c.set(self.ilocal(site.dst))
        c.i64c(0)
        c.gset(G_LJ)
        c.i32c(site.block)
        c.set(self.pc)

    def emit_block(self, i):
        blk = self.blocks[i]
        body = self.f.body
        c = self.c
        for j in range(blk[0], blk[1]):
            self.insn_index = j
            if self.cs_active and body[j].op == "call":
                self.emit_cs_save(i)
            self.emit_insn(body[j])
            if self.cs_active and body[j].op == "call":
                self.emit_cs_after_call()
            if self.gen.has_sj and body[j].op == "call":
                # a longjmp may have been delivered by this call
                self.emit_lj_check(i)
        last = body[blk[1] - 1] if blk[1] > blk[0] else None
        op = last.op if last is not None else None
        if op == "jmp":
            if self.gen.yield_loop_idx is not None and self.cs_active and blk[2][0] <= i:
                self.emit_loop_yield(blk[2][0])
            c.i32c(blk[2][0])
            c.set(self.pc)
            c.op(BR)
            c.u(i)
        elif op in ("bnz", "bz"):
            self.push_int(last.args[0])
            c.op(I64_EQZ)
            c.op(IF, VOID)
            if op == "bz":
                if self.gen.yield_loop_idx is not None and self.cs_active and blk[2][0] <= i:
                    self.emit_loop_yield(blk[2][0])
                c.i32c(blk[2][0])
                c.set(self.pc)
            else:
                self.emit_fall(blk[2][1], i + 1)
            c.op(ELSE)
            if op == "bz":
                self.emit_fall(blk[2][1], i + 1)
            else:
                if self.gen.yield_loop_idx is not None and self.cs_active and blk[2][0] <= i:
                    self.emit_loop_yield(blk[2][0])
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

    # ---- setjmp validation (ISO C 7.13.1.1, same rules as pymat)
    @staticmethod
    def _ins_dst(ins):
        if ins.op in ("st", "ret", "jmp", "bnz", "bz", "copy", "arg") or ins.op in MARKERS:
            return None
        return ins.args[0] if ins.args and ins.args[0] != "sp" else None

    @staticmethod
    def _regs_in(arg):
        arg = arg.strip("[]")
        return [arg] if arg.startswith("r") else []

    def _src_operands(self, ins):
        out = []
        if ins.op == "st":
            out += self._regs_in(ins.args[0]) + self._regs_in(ins.args[1])
        elif ins.op == "ret":
            out += self._regs_in(ins.args[0]) if ins.args else []
        elif ins.op in ("bnz", "bz"):
            out += self._regs_in(ins.args[0])
        elif ins.op == "jmp" or ins.op in MARKERS:
            pass
        elif ins.op == "copy":
            out += self._regs_in(ins.args[0]) + self._regs_in(ins.args[1])
        elif ins.op == "claim":
            out += self._regs_in(ins.args[0])
        else:
            for a in ins.args[1:]:
                out += self._regs_in(a)
        return out

    def check_setjmp(self):
        """ISO C 7.13.1.1: setjmp may only be a whole expression statement, or the
        controlling expression of if/switch/while/do/for, alone, under `!`, or compared
        with an integer constant.  Anything else is UB and a compile error here: values
        computed before the setjmp would be live across it, or its value would be stored,
        computed with or passed on."""
        body = self.f.body
        n = len(self.blocks)
        succs = [[t for t in blk[2] if t is not None] for blk in self.blocks]
        use = [set() for _ in range(n)]
        defs = [set() for _ in range(n)]
        for k, blk in enumerate(self.blocks):
            for i in range(blk[0], blk[1]):
                ins = body[i]
                for r in self._src_operands(ins):
                    if r not in defs[k]:
                        use[k].add(r)
                d = self._ins_dst(ins)
                if d and d.startswith("r"):
                    defs[k].add(d)
        live_in = [set() for _ in range(n)]
        live_out = [set() for _ in range(n)]
        changed = True
        while changed:
            changed = False
            for k in reversed(range(n)):
                out = set()
                for t in succs[k]:
                    out |= live_in[t]
                inn = use[k] | (out - defs[k])
                if out != live_out[k] or inn != live_in[k]:
                    live_out[k], live_in[k] = out, inn
                    changed = True
        leader_set = {blk[0] for blk in self.blocks}
        for site in self.sj_site_list:
            i = site.insn
            ins = body[i]
            line = getattr(ins, "line", None)
            where = f"{line}: setjmp" if line else f"0x{ins.addr:x}: setjmp"
            k = self.block_of.get(i + 1)
            live = (live_in[k] if k is not None else set()) - {ins.args[0]}
            if live:
                raise WasmError(
                    f"{where} inside an expression ({self.f.name}): ISO C 7.13.1.1 "
                    f"allows it only as a whole controlling expression or statement "
                    f"(UB)")
            # follow the value: copies, compares with a constant, branches
            work, seen = [(i + 1, frozenset([ins.args[0]]), frozenset())], set()
            while work:
                j, val, flag = work.pop()
                if (j, val, flag) in seen or j >= len(body):
                    continue
                seen.add((j, val, flag))
                while val or flag:
                    x = body[j]
                    srcs = self._src_operands(x)
                    d = self._ins_dst(x)
                    used = [r for r in srcs if r in val or r in flag]
                    nval, nflag = set(val), set(flag)
                    if d:
                        nval.discard(d)
                        nflag.discard(d)
                    if used:
                        other = [a for a in x.args[1:] if a not in used]
                        if x.op == "mov" and len(srcs) == 1 and srcs[0] in val:
                            nval.add(d)
                        elif x.op in CMP_OPS and x.ty not in FLOAT_TYPES and len(used) == 1 \
                                and other and other[0].startswith("#") \
                                and not other[0].startswith("#f"):
                            nflag.add(d)
                        elif x.op in ("bz", "bnz"):
                            pass
                        else:
                            text = getattr(x, "text", x.op)
                            raise WasmError(
                                f"{where} whose value is used by `{text.strip()}` "
                                f"({self.f.name}): ISO C 7.13.1.1 allows its value only as a "
                                f"controlling expression, alone, under `!` or compared with an "
                                f"integer constant (UB)")
                    val, flag = frozenset(nval), frozenset(nflag)
                    if x.op in ("jmp", "bz", "bnz", "ret") or j + 1 in leader_set:
                        kk = self.block_of.get(j)
                        if kk is None:
                            break
                        for t in succs[kk]:
                            work.append((self.blocks[t][0], val, flag))
                        break
                    j += 1

    def emit_return_value_local(self, r):
        """Return from the function with the value of IR register r, as the
        function's result type (used when a setjmp site is the last thing)."""
        self.emit_epilogue()
        ty = self.fi.result_ir
        c = self.c
        if ty is not None:
            if ty in FLOAT_TYPES:
                self.push_float(r)
                if ty == "f32":
                    self.round_f32()
            else:
                self.push_int(r, ty)
        c.op(RETURN)

    def _emit_vla_jump(self, ins):
        """longjmp resumes here: arrays alive at the setjmp must still be alive."""
        c = self.c
        # target = env[24] (the VLA list saved by setjmp)
        c.gget(G_LJ)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 24)
        c.set(self.vla_level)        # the record id saved by setjmp (0: none)
        self._lj_save_clear()
        c.get(self.vla_hs)
        c.set(self.vla_cur)
        c.i32c(0)
        c.set(self.vla_found)
        c.op(BLOCK, VOID)
        c.op(LOOP, VOID)
        c.get(self.vla_cur)
        c.op(I64_EQZ)
        c.op(BR_IF)
        c.u(1)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 32)
        c.get(self.vla_level)
        c.op(I64_EQ)
        c.op(IF, VOID)
        c.i32c(1)
        c.set(self.vla_found)
        c.op(BR)
        c.u(2)
        c.op(END)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 0)
        c.set(self.vla_rec)          # next record
        if self.gen.free_idx is not None:
            c.get(self.vla_cur)
            c.op(I32_WRAP_I64)
            c.mem(I64_LOAD, 3, 24)
            c.set(self.vla_tmp)
            c.get(self.vla_tmp)
            c.op(I64_EQZ)
            c.op(I32_EQZ)
            c.op(IF, VOID)
            c.get(self.vla_tmp)
            c.op(CALL)
            c.u(self.gen.free_idx)
            c.op(END)
            c.get(self.vla_cur)
            c.op(CALL)
            c.u(self.gen.free_idx)
        c.get(self.vla_rec)
        c.set(self.vla_cur)
        c.op(BR)
        c.u(0)
        c.op(END)
        c.op(END)
        # no VLA alive at setjmp: all newer records were freed above
        c.get(self.vla_level)
        c.op(I64_EQZ)
        c.op(IF, VOID)
        c.i32c(1)
        c.set(self.vla_found)
        c.op(END)
        c.get(self.vla_found)
        c.op(I32_EQZ)
        c.op(IF, VOID)
        self._die(4, "#0", "#0", ins)
        c.op(END)
        c.get(self.vla_cur)
        c.set(self.vla_hs)
        # restore the stack pointer saved at setjmp; newer stack VLAs were
        # freed above, and without this the stack would leak on every longjmp
        if self.lj_save is not None:
            c.get(self.lj_save)
            c.op(I32_WRAP_I64)
            c.mem(I64_LOAD, 3, 32)
            c.gset(G_SP)
        self._lj_restore()

    def emit_setjmp(self, site):
        """setjmp(env): write (activation, site id, frame base) into the jmp_buf
        and produce 0.  A longjmp fills the module globals; the check after
        each call compares the activation and the site id and resumes here."""
        c = self.c
        for off, val in ((0, None), (8, site.id), (16, None)):
            c.get(self.arg_i(0))
            c.op(I32_WRAP_I64)
            if off == 0:
                c.get(self.sj_act)
            elif off == 8:
                c.i64c(val)
            else:
                c.get(self.fb)
            c.mem(I64_STORE, 3, off)
        if self.track_vla and self.vla_hs is not None:
            # remember the id of the newest VLA record alive at setjmp
            c.i64c(0)
            c.set(self.vla_tmp)
            c.get(self.vla_hs)
            c.op(I64_EQZ)
            c.op(I32_EQZ)
            c.op(IF, VOID)
            c.get(self.vla_hs)
            c.op(I32_WRAP_I64)
            c.mem(I64_LOAD, 3, 32)
            c.set(self.vla_tmp)
            c.op(END)
            c.get(self.arg_i(0))
            c.op(I32_WRAP_I64)
            c.get(self.vla_tmp)
            c.mem(I64_STORE, 3, 24)
        c.get(self.arg_i(0))
        c.op(I32_WRAP_I64)
        c.gget(G_SP)
        c.mem(I64_STORE, 3, 32)
        c.i64c(0)
        c.set(self.ilocal(site.dst))

    def emit_lj_check(self, i):
        """If a longjmp is pending: resume at this function's matching setjmp
        site, or (no site here) unwind, returning a default value."""
        c = self.c
        c.gget(G_LJ)
        c.op(I64_EQZ)
        c.op(I32_EQZ)
        c.op(IF, VOID)
        if self.sj_site_list:
            for site in self.sj_site_list:
                c.gget(G_LJ)
                c.op(I32_WRAP_I64)
                c.mem(I64_LOAD, 3, 0)          # env[0] == this activation
                c.get(self.sj_act)
                c.op(I64_EQ)
                c.gget(G_LJ)
                c.op(I32_WRAP_I64)
                c.mem(I64_LOAD, 3, 8)          # env[8] == this site
                c.i64c(site.id)
                c.op(I64_EQ)
                c.op(I32_AND)
                c.op(IF, VOID)
                if self.track_vla:
                    self._emit_vla_jump(self.f.body[i])
                c.gget(G_LJV)
                c.set(self.ilocal(site.dst))
                c.i64c(0)
                c.gset(G_LJ)
                if site.block is not None:
                    c.i32c(site.block)
                    c.set(self.pc)
                    c.op(BR)
                    c.u(i + 2)
                else:
                    self.emit_return_value_local(site.dst)
                c.op(END)
            # a longjmp to a frame outside this function: unwind to the caller
            self.emit_return_default()
        else:
            self.emit_return_default()
        c.op(END)

    # ---- VLA / alloca helpers
    def _emit_vla_resolve_marker(self):
        c = self.c
        if self.vla_marker is None:
            return
        c.get(self.vla_marker)
        c.op(IF, VOID)
        c.get(self.vla_mark_token)
        c.set(self.vla_tmp)
        self._emit_vla_back()
        c.op(END)

    def _emit_vla_goto(self):
        c = self.c
        # a goto does not free the arrays it may still need at its target:
        # keep the list, remember the token, and resolve it at the next use.
        c.get(self.vla_tmp)
        c.set(self.vla_level)
        c.get(self.vla_hs)
        c.set(self.vla_cur)
        c.op(BLOCK, VOID)
        c.op(LOOP, VOID)
        c.get(self.vla_cur)
        c.op(I64_EQZ)
        c.op(BR_IF)
        c.u(1)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 8)
        c.get(self.vla_tmp)
        c.op(I64_EQ)
        c.op(IF, VOID)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 16)
        c.set(self.vla_level)
        c.op(BR)
        c.u(2)
        c.op(END)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 0)
        c.set(self.vla_cur)
        c.op(BR)
        c.u(0)
        c.op(END)
        c.op(END)
        c.get(self.vla_level)
        c.gset(G_SP)
        c.i32c(1)
        c.set(self.vla_marker)
        c.get(self.vla_tmp)
        c.set(self.vla_mark_token)

    def _die(self, kind, a, b, ins):
        """Runtime diagnostic through the host, then trap.

        kind: 1 = VLA with <= 0 elements; 2 = VLA size does not fit;
              3 = VLA out of memory; 4 = VLA left before longjmp."""
        c = self.c
        c.i64c(kind)
        self.push_int(a)
        self.push_int(b)
        c.i64c(self.gen.where_id(self.f, ins))
        c.op(CALL)
        c.u(self.gen.die_idx)
        c.op(UNREACHABLE)

    def _emit_vla_push_record(self, array_local, block_local, a, ins, level_local=None):
        """Push a VLA record [next, array, level, block, id] onto vla_hs."""
        c = self.c
        c.i64c(40)
        c.op(CALL)
        c.u(self.gen.malloc_idx)
        c.set(self.vla_cur)
        c.get(self.vla_cur)
        c.op(I64_EQZ)
        c.op(IF, VOID)
        self._die(3, a[1], "#0", ins)
        c.op(END)
        # unique id: a freed record can be reallocated at the same address
        c.gget(G_VLA_SEQ)
        c.i64c(1)
        c.op(I64_ADD)
        c.gset(G_VLA_SEQ)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.get(self.vla_hs)
        c.mem(I64_STORE, 3, 0)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.get(array_local)
        c.mem(I64_STORE, 3, 8)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        if level_local is None:
            c.gget(G_SP)
        else:
            c.get(level_local)
        c.mem(I64_STORE, 3, 16)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        if block_local is None:
            c.i64c(0)
        else:
            c.get(block_local)
        c.mem(I64_STORE, 3, 24)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.gget(G_VLA_SEQ)
        c.mem(I64_STORE, 3, 32)
        c.get(self.vla_cur)
        c.set(self.vla_hs)

    def _emit_vla(self, ins):
        c = self.c
        a = ins.args
        align = max(int(a[2][1:]), 16)
        self._emit_vla_resolve_marker()
        # p = (sp - n) & -align
        c.gget(G_SP)
        self.push_int(a[1])
        c.op(I64_SUB)
        c.i64c(-align)
        c.op(I64_AND)
        c.set(self.vla_tmp)
        if self.gen.malloc_idx is None:
            # no allocator linked: stack only, like a fixed frame
            c.get(self.vla_tmp)
            c.gget(G_SL)
            c.op(I64_LT_S)
            c.op(IF, VOID, UNREACHABLE, END)
            c.get(self.vla_tmp)
            c.gset(G_SP)
            c.set(self.vla_vp)
            return
        # stack if n <= FRAME_LIMIT and p >= stack_limit
        self.push_int(a[1])
        c.i64c(FRAME_LIMIT)
        c.op(I64_LE_S)
        c.get(self.vla_tmp)
        c.gget(G_SL)
        c.op(I64_GE_S)
        c.op(I32_AND)
        c.op(IF, VOID)
        c.gget(G_SP)
        c.set(self.vla_rec)
        c.get(self.vla_tmp)
        c.gset(G_SP)
        c.get(self.vla_tmp)
        c.set(self.vla_vp)
        if self.track_vla:
            self._emit_vla_push_record(self.vla_tmp, None, a, ins,
                                        level_local=self.vla_rec)
        c.op(ELSE)
        # heap: block = malloc(n + align)
        self.push_int(a[1])
        c.i64c(align)
        c.op(I64_ADD)
        c.op(CALL)
        c.u(self.gen.malloc_idx)
        c.set(self.vla_rec)          # block
        c.get(self.vla_rec)
        c.op(I64_EQZ)
        c.op(IF, VOID)
        self._die(3, a[1], "#0", ins)
        c.op(END)
        # p = (block + align - 1) & -align
        c.get(self.vla_rec)
        c.i64c(align - 1)
        c.op(I64_ADD)
        c.i64c(-align)
        c.op(I64_AND)
        c.set(self.vla_tmp)
        c.get(self.vla_tmp)
        c.set(self.vla_vp)
        # record: [next, array, level, block]
        self._emit_vla_push_record(self.vla_vp, self.vla_rec, a, ins)
        c.op(END)

    def _emit_vla_save(self):
        c = self.c
        self._emit_vla_resolve_marker()
        c.gget(G_SP)
        c.set(self.vla_tmp)
        if self.gen.free_idx is None:
            return
        c.get(self.vla_hs)
        c.op(I64_EQZ)
        c.op(I32_EQZ)
        c.op(IF, VOID)
        c.get(self.vla_hs)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 16)
        c.gget(G_SP)
        c.op(I64_EQ)
        c.op(IF, VOID)
        c.get(self.vla_hs)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 8)
        c.set(self.vla_tmp)
        c.op(END)
        c.op(END)

    def _emit_vla_back(self):
        c = self.c
        c.i32c(0)
        c.set(self.vla_marker)
        if self.gen.free_idx is None:
            c.get(self.vla_tmp)
            c.gset(G_SP)
            return
        # find the array (or the saved sp) in the heap records
        c.get(self.vla_tmp)
        c.set(self.vla_level)
        c.i32c(0)
        c.set(self.vla_found)
        c.get(self.vla_hs)
        c.set(self.vla_cur)
        c.op(BLOCK, VOID)
        c.op(LOOP, VOID)
        c.get(self.vla_cur)
        c.op(I64_EQZ)
        c.op(BR_IF)
        c.u(1)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 8)
        c.get(self.vla_tmp)
        c.op(I64_EQ)
        c.op(IF, VOID)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 16)
        c.set(self.vla_level)
        c.i32c(1)
        c.set(self.vla_found)
        c.op(BR)
        c.u(2)
        c.op(END)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 0)
        c.set(self.vla_cur)
        c.op(BR)
        c.u(0)
        c.op(END)
        c.op(END)
        # free the records newer than the target
        c.op(BLOCK, VOID)
        c.op(LOOP, VOID)
        c.get(self.vla_hs)
        c.op(I64_EQZ)
        c.op(BR_IF)
        c.u(1)
        c.get(self.vla_found)
        c.op(IF, VOID)
        c.get(self.vla_hs)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 8)
        c.get(self.vla_tmp)
        c.op(I64_EQ)
        c.op(IF, VOID)
        c.op(BR)
        c.u(3)
        c.op(END)
        c.op(ELSE)
        c.get(self.vla_hs)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 16)
        c.get(self.vla_tmp)
        c.op(I64_GT_S)
        c.op(IF, VOID)
        c.op(BR)
        c.u(3)
        c.op(END)
        c.op(END)
        c.get(self.vla_hs)
        c.set(self.vla_cur)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 0)
        c.set(self.vla_hs)
        c.get(self.vla_cur)
        c.op(I32_WRAP_I64)
        c.mem(I64_LOAD, 3, 24)
        c.op(CALL)
        c.u(self.gen.free_idx)
        c.get(self.vla_cur)
        c.op(CALL)
        c.u(self.gen.free_idx)
        c.op(BR)
        c.u(0)
        c.op(END)
        c.op(END)
        c.get(self.vla_level)
        c.gset(G_SP)

    def _emit_alloca(self, ins):
        c = self.c
        if self.gen.malloc_idx is None:
            # no allocator linked: stack only
            c.gget(G_SP)
            c.get(self.arg_i(0))
            c.op(I64_SUB)
            c.i64c(-16)
            c.op(I64_AND)
            c.set(self.alloc_cur)
            c.get(self.alloc_cur)
            c.gget(G_SL)
            c.op(I64_LT_S)
            c.op(IF, VOID, UNREACHABLE, END)
            c.get(self.alloc_cur)
            c.gset(G_SP)
            c.get(self.alloc_cur)
            return
        c.get(self.arg_i(0))
        c.i64c(16)
        c.op(I64_ADD)
        c.op(CALL)
        c.u(self.gen.malloc_idx)
        c.set(self.alloc_cur)
        c.get(self.alloc_cur)
        c.op(I64_EQZ)
        c.op(IF, VOID, UNREACHABLE, END)
        c.get(self.alloc_cur)
        c.op(I32_WRAP_I64)
        c.get(self.alloc_head)
        c.mem(I64_STORE, 3, 0)
        c.get(self.alloc_cur)
        c.set(self.alloc_head)
        c.get(self.alloc_cur)
        c.i64c(16)
        c.op(I64_ADD)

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
                if self.vla_hs is None:
                    raise WasmError(f"{self.f.name}: VLA (ld sp) without a VLA")
                base = a[1].strip("[]")
                self.push_addr(base)
                c.mem(I64_LOAD, 3, 0)
                c.set(self.vla_tmp)
                if self.insn_index and self.f.body[self.insn_index - 1].op == ".goto":
                    self._emit_vla_goto()
                else:
                    self._emit_vla_back()
                return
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
                if self.vla_hs is None:
                    raise WasmError(f"{self.f.name}: VLA (st sp) without a VLA")
                base = a[0].strip("[]")
                if self.insn_index and self.f.body[self.insn_index - 1].op == "vla":
                    self.push_addr(base)
                    c.get(self.vla_vp)
                else:
                    self._emit_vla_save()
                    self.push_addr(base)
                    c.get(self.vla_tmp)
                c.mem(I64_STORE, 3, 0)
                return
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
        if op == "vlasize":
            if self.gen.die_idx is not None:
                # n <= 0 is UB (C11 6.7.6.2p5)
                self.push_int(a[1])
                c.i64c(0)
                c.op(I64_LE_S)
                c.op(IF, VOID)
                self._die(1, a[1], "#0", ins)
                c.op(END)
                # n * size must fit into a signed 64-bit offset
                self.push_int(a[1])
                self.push_int(a[2])
                c.op(I64_MUL)
                c.i64c(63)
                c.op(I64_SHR_U)
                c.op(I64_EQZ)
                c.op(I32_EQZ)
                c.op(IF, VOID)
                self._die(2, a[1], a[2], ins)
                c.op(END)
            self.push_int(a[1])
            self.push_int(a[2])
            c.op(I64_MUL)
            c.set(self.ilocal(a[0]))
            return
        if op == "vla":
            self._emit_vla(ins)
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
            if self.insn_index in self.sj_map:
                self.emit_setjmp(self.sj_map[self.insn_index])
                return
            if self.gen.cabi.get(addr) == "alloca" and self.alloc_head is not None:
                self._emit_alloca(ins)
                if ty in ("void", ""):
                    self.c.op(DROP)
                else:
                    self.norm_int(ty)
                    self.c.set(self.ilocal(dst))
                return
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
                neg_off, slots, sentinel = self.va_blocks[self.insn_index]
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
                # zero sentinel after the last vararg: scanf knows where the
                # argument list ends
                self.push_frame_addr(neg_off + sentinel)
                c.i64c(0)
                c.mem(I64_STORE, 3, 0)
                self.push_frame_ptr(neg_off)
            c.op(CALL)
            c.u(callee_fi.idx)
            res_ir = callee_fi.result_ir
        else:
            params = tuple(F64 if args[k].ty in FLOAT_TYPE_LIST else I64 for k in keys)
            results = () if ty in ("void", "") else \
                (F64 if ty in FLOAT_TYPE_LIST else I64,)
            tidx = self.gen.thunk_map.get((params, results))
            if tidx is None:
                raise WasmError(f"{self.f.name}: no indirect call thunk for {params} -> {results}")
            self.push_int(tgt)
            for k in keys:
                self.push_arg_local(args[k].ty, k)
            c.op(CALL)
            c.u(tidx)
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
        self.cabi_by_name = {nm: addr for addr, nm in self.cabi.items()}
        self.needs_vla = any(
            ins.op in ("vla", "vlasize")
            or (ins.op == "ld" and ins.args and ins.args[0] == "sp")
            or (ins.op == "st" and len(ins.args) > 1 and ins.args[1] == "sp")
            for f in self.funcs for ins in f.body)
        self.has_alloca = any(
            ins.op == "call" and len(ins.args) > 1 and ins.args[1].startswith("$")
            and self.cabi.get(int(ins.args[1][1:], 16)) == "alloca"
            for f in self.funcs for ins in f.body)
        self.has_alloc = False
        self.malloc_idx = None
        self.free_idx = None
        self.malloc_imp_idx = None
        self.free_imp_idx = None
        self.die_idx = None
        self.where_strings = []
        self.where_ids = {}
        self.types = []
        self.type_map = {}
        self.fis = []
        self.imports = []
        self.import_of = {}
        self.fidx_index = None
        self.has_indirect = any(ins.op == "call" and not ins.args[1].startswith("$")
                                 for f in self.funcs for ins in f.body)
        self.thunk_map = {}
        self.entry = self.by_addr.get(self.elf["entry"])
        self.meta = {}
        # setjmp / longjmp: the sites and the two imports the mechanism needs
        self.sj_sites = []
        self.sj_by_func = {}
        self.has_sj = False
        self.sj_enter_idx = None
        self.sj_leave_idx = None
        self.fidx_unknown_idx = None
        self.fidx_call_idx = {}
        self.resume_infos = []
        self.find_setjmp()

    def find_setjmp(self):
        """Find setjmp call sites (direct calls to a LibPy setjmp name) and
        whether any longjmp is called directly at all."""
        for f in self.funcs:
            for i, ins in enumerate(f.body):
                if ins.op != "call":
                    continue
                tgt = ins.args[1]
                if not tgt.startswith("$"):
                    continue
                addr = int(tgt[1:], 16)
                if addr in self.by_addr:
                    continue
                nm = self.cabi.get(addr)
                if nm in SETJMP_NAMES:
                    site = SjSite(len(self.sj_sites), f, i, ins.args[0])
                    self.sj_sites.append(site)
                    self.sj_by_func.setdefault(f.addr, []).append(site)
                    self.has_sj = True
                elif nm in LONGJMP_NAMES:
                    self.has_sj = True

    def intern_type(self, params, results):
        key = (tuple(params), tuple(results))
        if key not in self.type_map:
            self.type_map[key] = len(self.types)
            self.types.append(key)
        return self.type_map[key]

    def where_id(self, f, ins):
        """Index of the source position string for runtime diagnostics."""
        key = f"{f.file or '?'}:{ins.line or '?'}"
        if key not in self.where_ids:
            self.where_ids[key] = len(self.where_strings)
            self.where_strings.append(key)
        return self.where_ids[key]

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
                            if nm in SETJMP_NAMES:
                                # a setjmp site: compiled inline and resumed by
                                # the longjmp check, not a host call
                                continue
                            if nm == "alloca":
                                # alloca is compiled to a heap allocation by
                                # wasmmat, not a host call
                                continue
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
        # malloc/free for VLA, alloca and large stack frames: use the
        # program's own malloc/free when it has them (wasm_libc), otherwise
        # the LibPy C functions, otherwise leave the old fixed stack only.
        defined = set(self.by_name)
        need_alloc = (self.needs_vla or self.has_alloca
                       or ("malloc" in defined and "free" in defined))
        can_alloc = all((nm in defined or nm in self.cabi_by_name)
                         for nm in ("malloc", "free"))
        if need_alloc and can_alloc:
            for nm, params, result in (("malloc", ["u64"], "u64"),
                                        ("free", ["u64"], "void")):
                if nm in defined:
                    continue
                existing = None
                for imp in imports:
                    if imp.cfunc == nm and imp.params == params and imp.result == result:
                        existing = imp
                        break
                if existing is not None:
                    if nm == "malloc": self.malloc_imp_idx = existing.idx
                    else: self.free_imp_idx = existing.idx
                    continue
                addr = self.cabi_by_name[nm]
                wparams = [I64 for _ in params]
                wres = [] if result in ("void", "") else [I64]
                tidx = self.intern_type(wparams, wres)
                n = taken.get(nm, 0)
                taken[nm] = n + 1
                name = nm if n == 0 else f"{nm}${n}"
                imp = Import(len(imports), name, nm, list(params), result,
                              wparams, wres, tidx)
                imports.append(imp)
                if nm == "malloc": self.malloc_imp_idx = imp.idx
                else: self.free_imp_idx = imp.idx
            self.has_alloc = True
        else:
            self.has_alloc = False
        if self.has_sj:
            for nm, cfunc, params, result in (
                    ("__sj_enter", "sj_enter", [], "i64"),
                    ("__sj_leave", "sj_leave", ["i64"], "void")):
                wparams = [I64 for _ in params]
                wres = [] if result in ("void", "") else [I64]
                tidx = self.intern_type(wparams, wres)
                imp = Import(len(imports), nm, cfunc, list(params), result,
                              wparams, wres, tidx)
                imports.append(imp)
                if cfunc == "sj_enter":
                    self.sj_enter_idx = imp.idx
                else:
                    self.sj_leave_idx = imp.idx
        if self.has_indirect and self.cabi:
            # called by __fidx for an address that is not a function of the
            # program (a LibPy C function taken as a pointer, or a bad pointer)
            tidx = self.intern_type([I64], [I64])
            imp = Import(len(imports), "__fidx_unknown", "__fidx_unknown",
                          ["i64"], "i64", [I64], [I64], tidx)
            imports.append(imp)
            self.fidx_unknown_idx = imp.idx
        if self.has_indirect:
            # generic host-import call through a function pointer: one import
            # per indirect-call signature, dispatching by the address in
            # .pycabi at the host (tools/wasmhost.js, tools/wasmpy.py)
            for sig in self.indirect_signatures():
                sparams, sresults = sig
                tidx = self.intern_type([I64] + list(sparams), list(sresults))
                n = len(self.fidx_call_idx)
                nm = "__fidx_call" if n == 0 else f"__fidx_call${n}"
                imp = Import(len(imports), nm, "__fidx_call",
                              ["i64"] + ["f64" if t == F64 else "u64" for t in sparams],
                              "void" if not sresults else
                              ("f64" if sresults == (F64,) else "i64"),
                              [I64] + list(sparams), list(sresults), tidx)
                imports.append(imp)
                self.fidx_call_idx[sig] = imp.idx
        self.yield_loop_idx = None
        if int(self.opts.get("yield_loops", 0) or 0) > 0:
            if not self.opts.get("copy_stack"):
                raise WasmError("--yield-loops requires --copy-stack")
            # yield to the scheduler from a loop back edge; the current
            # function's shadow frame was stored just before this call
            tidx = self.intern_type([], [])
            imp = Import(len(imports), "__wasmgen_yield", "__wasmgen_yield",
                          [], "void", [], [], tidx)
            imports.append(imp)
            self.yield_loop_idx = imp.idx
        if self.needs_vla or self.has_alloca:
            # runtime diagnostics of wasmmat (VLA/alloca limits and UB):
            # arguments are (kind, a, b, where index into meta["where"])
            tidx = self.intern_type([I64, I64, I64, I64], [])
            imp = Import(len(imports), "__wasmgen_die", "__wasmgen_die",
                          ["i64", "i64", "i64", "i64"], "void",
                          [I64, I64, I64, I64], [], tidx)
            imports.append(imp)
            self.die_idx = imp.idx
        self.imports, self.import_of = imports, import_of

    def indirect_signatures(self):
        """Distinct wasm signatures of indirect calls (target is the wasm pointer)."""
        sigs, seen = [], set()
        for f in self.funcs:
            cur = {}
            for ins in f.body:
                if ins.op == "arg":
                    cur[int(ins.args[0][1:])] = ins
                elif ins.op == "call":
                    if not ins.args[1].startswith("$"):
                        keys = sorted(cur)
                        params = tuple(F64 if cur[k].ty in FLOAT_TYPES else I64 for k in keys)
                        results = () if ins.ty in ("void", "") else (
                            F64 if ins.ty in FLOAT_TYPES else I64,)
                        sig = (params, results)
                        if sig not in seen:
                            seen.add(sig)
                            sigs.append(sig)
                    cur = {}
        return sigs

    def build_thunk(self, sig):
        """One dispatcher per indirect call signature: the first parameter is the
        target address, the rest are the call's arguments.  It calls the matching
        wasm function directly; a variadic one gets its va block in the stack."""
        params, results = sig
        c = Code()
        for fi in self.fis:
            callee_results = () if fi.res_vt is None else (fi.res_vt,)
            if callee_results != results:
                continue
            c.get(0)
            c.i64c(fi.f.addr)
            c.op(I64_EQ)
            c.op(IF, VOID)
            if not fi.f.vararg:
                if tuple(fi.wparams) == params:
                    for k in range(len(params)):
                        c.get(k + 1)
                    c.op(CALL)
                    c.u(fi.idx)
                    c.op(RETURN)
            else:
                nfixed = len(fi.f.params)
                if len(params) >= nfixed and tuple(fi.wparams[:nfixed]) == params[:nfixed]:
                    extras = params[nfixed:]
                    size = (max(len(extras), 1) * 8 + 15) & -16
                    c.gget(G_SP)
                    c.i64c(size)
                    c.op(I64_SUB)
                    c.gset(G_SP)
                    for k, vt in enumerate(extras):
                        c.gget(G_SP)
                        c.i64c(k * 8)
                        c.op(I64_ADD)
                        c.op(I32_WRAP_I64)
                        c.get(1 + nfixed + k)
                        c.mem(F64_STORE if vt == F64 else I64_STORE, 3, 0)
                    for k in range(nfixed):
                        c.get(1 + k)
                    c.gget(G_SP)
                    c.op(CALL)
                    c.u(fi.idx)
                    c.gget(G_SP)
                    c.i64c(size)
                    c.op(I64_ADD)
                    c.gset(G_SP)
                    c.op(RETURN)
            c.op(END)
        if sig in self.fidx_call_idx:
            for k in range(len(params) + 1):
                c.get(k)
            c.op(CALL)
            c.u(self.fidx_call_idx[sig])
            c.op(RETURN)
        if self.fidx_unknown_idx is not None:
            c.get(0)
            c.op(CALL)
            c.u(self.fidx_unknown_idx)
            if not results:
                c.op(DROP)
                c.op(RETURN)
            elif results == (I64,):
                c.op(RETURN)
            else:
                c.op(DROP)
                if results == (F64,):
                    c.f64c(0.0)
                    c.op(RETURN)
                else:
                    c.op(UNREACHABLE)
        else:
            c.op(UNREACHABLE)
        c.op(END)
        return c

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
        if self.has_alloc:
            self.malloc_idx = self.malloc_imp_idx
            self.free_idx = self.free_imp_idx
            for fi in self.fis:
                if fi.f.name == "malloc":
                    self.malloc_idx = fi.idx
                elif fi.f.name == "free":
                    self.free_idx = fi.idx
        nfuncs = len(self.funcs)
        # helper type indices
        if self.has_indirect:
            self.fidx_index = nimports + nfuncs
            fidx_tidx = self.intern_type([I64], [I32])
        start_idx = nimports + nfuncs + (1 if self.has_indirect else 0)
        entry_fi = None
        exit_hook_idx = None
        exit_hook_name = None
        for fi in self.fis:
            if fi.f is self.entry:
                entry_fi = fi
            elif (fi.f.name == "__wasmgen_atexit" and not fi.wparams
                  and fi.res_vt is None):
                exit_hook_idx = fi.idx
                exit_hook_name = fi.pyname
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
        if exit_hook_idx is not None:
            # a program with the C library flushes its stdio before returning
            start_code.op(CALL)
            start_code.u(exit_hook_idx)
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
            if self.fidx_unknown_idx is not None:
                fidx_code.get(0)
                fidx_code.op(CALL)
                fidx_code.u(self.fidx_unknown_idx)
                fidx_code.op(I32_WRAP_I64)
                fidx_code.op(RETURN)
            else:
                fidx_code.op(UNREACHABLE)
            fidx_code.op(END)
        # indirect call dispatchers, one per call signature
        thunk_entries = []
        for i, sig in enumerate(self.indirect_signatures()):
            params, results = sig
            tidx = self.intern_type([I64] + list(params), list(results))
            idx = start_idx + i
            self.thunk_map[sig] = idx
            thunk_entries.append((idx, tidx, self.build_thunk(sig)))
        start_idx += len(thunk_entries)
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
        cs_base = None
        if self.opts.get("copy_stack"):
            cs_base = (stack_top + 15) & -16
            pages = (cs_base + CS_SIZE + PAGE - 1) // PAGE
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
        if cs_base is not None:
            meta["copy_stack"] = {
                "base": cs_base,
                "size": CS_SIZE,
                "exports": {
                    "top": "__cs_top",
                    "cur": "__cs_cur",
                    "saved_top": "__cs_saved_top",
                    "suspend": "__cs_suspend",
                    "sp": "__cs_sp",
                    "sl": "__cs_sl",
                    "lj": "__cs_lj",
                    "ljv": "__cs_ljv",
                    "vla_seq": "__cs_vla_seq",
                },
            }
        if self.has_sj:
            meta["setjmp"] = {
                "env": "__lj_env",
                "val": "__lj_val",
                "sites": [{"id": site.id, "function": site.f.pyname,
                            "dst": site.dst} for site in self.sj_sites],
            }
        if self.fidx_unknown_idx is not None:
            meta["cabi"] = {hex(a): n for a, n in sorted(self.cabi.items())}
        if self.where_strings:
            meta["where"] = list(self.where_strings)
        if exit_hook_name is not None:
            meta["atexit"] = exit_hook_name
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
        ftypes.extend(tidx for _, tidx, _ in thunk_entries)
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
        g_inits = [stack_top, stack_limit]
        if self.has_sj:
            g_inits += [0, 0]          # G_LJ, G_LJV
        if self.needs_vla:
            while len(g_inits) <= G_VLA_SEQ:
                g_inits.append(0)      # unused G_LJ/G_LJV when there is no setjmp
        if cs_base is not None:
            while len(g_inits) <= G_CS_SUSP:
                g_inits.append(0)
            g_inits[G_CS_TOP] = cs_base
            g_inits[G_CS_CUR] = 0
            g_inits[G_CS_SAVED_TOP] = cs_base
            g_inits[G_CS_SUSP] = 0
            if int(self.opts.get("yield_loops", 0) or 0) > 0:
                while len(g_inits) <= G_LOOP_BUDGET:
                    g_inits.append(0)
                g_inits[G_LOOP_BUDGET] = int(self.opts.get("yield_loops"))
        p = bytearray(uleb(len(g_inits)))
        for init in g_inits:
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
        if self.has_sj:
            exps.append(("__lj_env", 0x03, G_LJ))
            exps.append(("__lj_val", 0x03, G_LJV))
        if cs_base is not None:
            exps.append(("__cs_top", 0x03, G_CS_TOP))
            exps.append(("__cs_cur", 0x03, G_CS_CUR))
            exps.append(("__cs_saved_top", 0x03, G_CS_SAVED_TOP))
            exps.append(("__cs_suspend", 0x03, G_CS_SUSP))
            # exported so that a forked child can copy the parent's wasm globals
            exps.append(("__cs_sp", 0x03, G_SP))
            exps.append(("__cs_sl", 0x03, G_SL))
            exps.append(("__cs_lj", 0x03, G_LJ))
            exps.append(("__cs_ljv", 0x03, G_LJV))
            exps.append(("__cs_vla_seq", 0x03, G_VLA_SEQ))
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
        for _, _, thunk_code in thunk_entries:
            bodies.append((bytes(thunk_code), bytes(uleb(0))))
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
    ap.add_argument("--copy-stack", action="store_true",
                    help="experimental: spill frames into a shadow stack on suspend")
    ap.add_argument("--yield-loops", type=int, default=0, metavar="N",
                    help="with --copy-stack: yield from loop back edges every N iterations")
    ns = ap.parse_args(argv)
    data = open(ns.elf, "rb").read()
    try:
        wasm, meta = materialize(data, {"stack_size": ns.stack,
                                         "copy_stack": ns.copy_stack,
                                         "yield_loops": ns.yield_loops})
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
