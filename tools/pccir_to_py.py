#!/usr/bin/env python3
"""
Materialize TinyCC TCC_TARGET_PCCIR (.pccir / ELF64 .pccir section) into standalone Python using LibPy.

Follows the same library + CLI pattern as tools/astir_to_py.py:
  - materialize_pccir(text: str) -> str
  - materialize_elf(raw: bytes) -> str
  - materialize_file(path: str) -> str
  - CLI: pccir_to_py.py [input.o|input.pccir] [output.py]

Runtime model:
  - Direct LibPy FlatMemory M.* views (M.buf, M.i8, M.i16, M.u16, M.i32, M.u32, M.i64, M.u64, M.f32, M.f64)
  - 256 x 64 B (16 KiB) fast stack SP..HP with automatic heap fallback when _spn > HP
  - Frames > 256 B allocated directly on heap (_malloc/_free) with try/finally unwind
"""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

# ---------- PCC IR type & opcode constants (matching tinycc/pccir-gen.c) ----------

T_VOID = 0
T_BOOL = 1
T_CHAR = 2
T_UCHAR = 3
T_SHORT = 4
T_USHORT = 5
T_INT = 6
T_UNSIGNED = 7
T_LONG = 8
T_ULONG = 9
T_LONGLONG = 10
T_ULONGLONG = 11
T_FLOAT = 12
T_DOUBLE = 13
T_LDOUBLE = 14
T_STRTY = 15
T_UNIONTY = 16

OP_NAME = 2
OP_ICON = 4
OP_FCON = 5
OP_REG = 6
OP_OREG = 7
OP_TEMP = 8
OP_PLUS = 10
OP_MINUS = 11
OP_DIV = 12
OP_MOD = 13
OP_MUL = 14
OP_AND = 15
OP_OR = 16
OP_ER = 17
OP_LS = 18
OP_RS = 19
OP_COMPL = 20
OP_UMUL = 23
OP_UMINUS = 24
OP_EQ = 25
OP_NE = 26
OP_LE = 27
OP_LT = 28
OP_GE = 29
OP_GT = 30
OP_ULE = 31
OP_ULT = 32
OP_UGE = 33
OP_UGT = 34
OP_CBRANCH = 35
OP_SCONV = 37
OP_PCONV = 38
OP_CALL = 41
OP_UCALL = 42
OP_STCALL = 45
OP_USTCALL = 46
OP_CM = 48
OP_ASSIGN = 49
OP_STASG = 50
OP_STARG = 51
OP_FORCE = 52
OP_GOTO = 54
OP_FUNARG = 57
OP_ADDROF = 58
OP_FLD = 59

LEAF_OPS = {OP_NAME, OP_ICON, OP_FCON, OP_REG, OP_OREG, OP_TEMP}
BINARY_OPS = {
    OP_PLUS, OP_MINUS, OP_DIV, OP_MOD, OP_MUL, OP_AND, OP_OR, OP_ER,
    OP_LS, OP_RS, OP_EQ, OP_NE, OP_LE, OP_LT, OP_GE, OP_GT,
    OP_ULE, OP_ULT, OP_UGE, OP_UGT, OP_CBRANCH, OP_CALL, OP_STCALL,
    OP_CM, OP_ASSIGN, OP_STASG,
}
COMPARE_OPS = {
    OP_EQ, OP_NE, OP_LE, OP_LT, OP_GE, OP_GT, OP_ULE, OP_ULT, OP_UGE, OP_UGT,
}

OP_SYMBOLS = {
    OP_PLUS: "+", OP_MINUS: "-", OP_MUL: "*", OP_DIV: "//", OP_MOD: "%",
    OP_AND: "&", OP_OR: "|", OP_ER: "^", OP_LS: "<<", OP_RS: ">>",
    OP_EQ: "==", OP_NE: "!=", OP_LE: "<=", OP_LT: "<", OP_GE: ">=", OP_GT: ">",
    OP_ULE: "<=", OP_ULT: "<", OP_UGE: ">=", OP_UGT: ">",
}

SETJMP_NAMES = {
    "_setjmp", "__setjmp", "___setjmp",
    "_sigsetjmp", "__sigsetjmp", "___sigsetjmp",
}

FAST_STACK_BYTES = 256 * 64  # 16 KiB
HEAP_FRAME_THRESHOLD = 256


# ---------- Type helpers ----------

def tybase(ty: int) -> int:
    return ty & 0x1F


def is_pointer(ty: int) -> bool:
    return (ty & 0x60) == 0x20


def is_unsigned(ty: int) -> bool:
    if is_pointer(ty):
        return True
    return tybase(ty) in (T_BOOL, T_UCHAR, T_USHORT, T_UNSIGNED, T_ULONG, T_ULONGLONG)


def is_float(ty: int) -> bool:
    return (not is_pointer(ty)) and tybase(ty) in (T_FLOAT, T_DOUBLE, T_LDOUBLE)


def is_f32(ty: int) -> bool:
    return (not is_pointer(ty)) and tybase(ty) == T_FLOAT


def is_sou(ty: int) -> bool:
    return (not is_pointer(ty)) and tybase(ty) in (T_STRTY, T_UNIONTY)


def objbytes(ty: int) -> int:
    if is_pointer(ty):
        return 8
    b = tybase(ty)
    if b in (T_BOOL, T_CHAR, T_UCHAR):
        return 1
    if b in (T_SHORT, T_USHORT):
        return 2
    if b in (T_INT, T_UNSIGNED, T_FLOAT):
        return 4
    if b in (T_LONG, T_ULONG, T_LONGLONG, T_ULONGLONG, T_DOUBLE, T_LDOUBLE):
        return 8
    return 0


def tybits(ty: int) -> int:
    if is_pointer(ty):
        return 64
    b = tybase(ty)
    if b == T_BOOL:
        return 1
    if b in (T_CHAR, T_UCHAR):
        return 8
    if b in (T_SHORT, T_USHORT):
        return 16
    if b in (T_INT, T_UNSIGNED):
        return 32
    if b in (T_LONG, T_ULONG, T_LONGLONG, T_ULONGLONG):
        return 64
    return 0


def deref_ty(ty: int) -> int:
    if (ty & 0x60) == 0x20:
        return (ty & 0x1F) | ((ty >> 2) & ~0x1F)
    return ty


def unaligned_suffix(ty: int) -> str:
    if is_pointer(ty):
        return "u64"
    b = tybase(ty)
    return {
        T_CHAR: "i8", T_BOOL: "u8", T_UCHAR: "u8",
        T_SHORT: "i16", T_USHORT: "u16",
        T_INT: "i32", T_UNSIGNED: "u32",
        T_LONG: "i64", T_LONGLONG: "i64",
        T_ULONG: "u64", T_ULONGLONG: "u64",
        T_FLOAT: "f32", T_DOUBLE: "f64", T_LDOUBLE: "f64",
    }.get(b, "u64")


def view_for_type(ty: int) -> Tuple[str, int]:
    """Return (view_expr, shift) for aligned FlatMemory M.* access."""
    if is_pointer(ty):
        return "M.u64", 3
    b = tybase(ty)
    if b == T_CHAR:
        return "M.i8", 0
    if b in (T_BOOL, T_UCHAR):
        return "M.buf", 0
    if b == T_SHORT:
        return "M.i16", 1
    if b == T_USHORT:
        return "M.u16", 1
    if b == T_INT:
        return "M.i32", 2
    if b == T_UNSIGNED:
        return "M.u32", 2
    if b in (T_LONG, T_LONGLONG):
        return "M.i64", 3
    if b in (T_ULONG, T_ULONGLONG):
        return "M.u64", 3
    if b == T_FLOAT:
        return "M.f32", 2
    if b in (T_DOUBLE, T_LDOUBLE):
        return "M.f64", 3
    return "M.u64", 3


def wrap_expr(expr: str, ty: int) -> str:
    """Wrap an integer/float Python expression to C type width/signedness."""
    if is_float(ty):
        return f"f32({expr})" if is_f32(ty) else f"float({expr})"
    if is_pointer(ty):
        return f"(({expr}) & _M64)"
    b = tybase(ty)
    if b == T_BOOL:
        return f"(1 if ({expr}) else 0)"
    bits = tybits(ty)
    if bits == 0:
        return expr
    if is_unsigned(ty):
        if bits == 32:
            return f"(({expr}) & _M32)"
        if bits == 64:
            return f"(({expr}) & _M64)"
        mask = (1 << bits) - 1
        return f"(({expr}) & 0x{mask:x})"
    if bits == 32:
        return f"(((({expr}) + _S32) & _M32) - _S32)"
    if bits == 64:
        return f"(((({expr}) + _S64) & _M64) - _S64)"
    half = 1 << (bits - 1)
    mask = (1 << bits) - 1
    return f"(((({expr}) + 0x{half:x}) & 0x{mask:x}) - 0x{half:x})"


# ---------- IR AST & Data structures ----------

@dataclass
class Node:
    op: int
    ty: int
    val: int = 0
    rval: int = 0
    name: str = ""
    fpswap: bool = False
    ssz: int = 0
    l: Optional["Node"] = None
    r: Optional["Node"] = None


@dataclass
class DataLine:
    kind: str  # LABEL, SKIP, BYTE, WORD, COMM, FLTF, FLTX
    name: str = ""
    val: int = 0
    sym: str = ""
    width: int = 0
    rest: str = ""
    ftype: int = 0
    w0: int = 0
    w1: int = 0


@dataclass
class FuncIR:
    name: str
    entry_lbl: int
    ret_lbl: int = -1
    autos: int = 8
    items: List[Tuple[str, object]] = field(default_factory=list)  # ("lbl", int) | ("stmt", Node)
    params_hint: List[Tuple[int, int]] = field(default_factory=list)  # (off, ty)
    stargs: List[Tuple[int, int]] = field(default_factory=list)       # (off, sz)
    laddrs: List[Tuple[int, int]] = field(default_factory=list)       # (off, sz)
    has_vararg: bool = False
    va_off: int = 0


# ---------- Parsers ----------

_DIR_WIDTH = {
    ".byte": 1, ".2byte": 2, ".short": 2, ".word": 2, ".value": 2,
    ".4byte": 4, ".long": 4, ".int": 4,
    ".8byte": 8, ".quad": 8, ".xword": 8,
}


def parse_data_line(ln: str) -> Optional[DataLine]:
    s = ln.rstrip("\r\n")
    if not s:
        return None
    if (s[0].isalpha() or s[0] == "_") and ":" in s:
        name, rest = s.split(":", 1)
        rest = rest.strip()
        if rest.startswith(".=.+"):
            return DataLine("SKIP", name=name, val=int(rest[4:].split()[0]))
        if rest.startswith(".byte "):
            return DataLine("BYTE", name=name, rest=rest[6:].strip())
        return DataLine("LABEL", name=name)
    if s.startswith(".comm "):
        parts = s[6:].strip().split(",")
        if len(parts) == 2:
            return DataLine("COMM", name=parts[0].strip(), val=int(parts[1].strip(), 8))
        return None
    if s.startswith(".byte "):
        return DataLine("BYTE", rest=s[6:].strip())
    if s.startswith("@x "):
        ps = s[3:].split()
        if len(ps) >= 3:
            return DataLine("FLTX", ftype=int(ps[0]), w0=int(ps[1], 16), w1=int(ps[2], 16))
        return None
    if s.startswith("@f ") or s.startswith("@d "):
        return DataLine("FLTF", name=s[1], rest=s[3:].strip())
    if s.startswith("*"):
        p = s[1:].strip()
        if p.startswith(".=.+"):
            return DataLine("SKIP", val=int(p[4:].split()[0]))
        w = 0
        if p.startswith("."):
            ps = p.split(None, 1)
            w = _DIR_WIDTH.get(ps[0], 0)
            p = ps[1].strip() if len(ps) > 1 else ""
        if not p:
            return None
        tok = p.split()[0]
        if tok[0].isdigit() or tok[0] == "-":
            return DataLine("WORD", width=w, val=int(tok))
        # symbol[+off] or symbol[-off]
        m = re.match(r"^([A-Za-z_.$][A-Za-z0-9_.$]*)([+-]\d+)?$", tok)
        if m:
            sym = m.group(1)
            off = int(m.group(2)) if m.group(2) else 0
            return DataLine("WORD", width=w, sym=sym, val=off)
        return DataLine("WORD", width=w, sym=tok, val=0)
    return None


def _parse_oct_bytes(rest: str) -> List[int]:
    out: List[int] = []
    for tok in rest.split(","):
        tok = tok.strip()
        if not tok:
            continue
        out.append(int(tok, 8) & 0xFF)
    return out


class IRParser:
    def __init__(self, lines: List[str]):
        self.lines = lines
        self.n = len(lines)
        self.pos = 0

    def parse_node(self) -> Optional[Node]:
        if self.pos >= self.n or not self.lines[self.pos].startswith('" '):
            return None
        raw = self.lines[self.pos][2:].rstrip("\r\n")
        self.pos += 1

        # Split off optional " + <attr_type> <attr_cnt> <args...>"
        fpswap = False
        ssz = 0
        attr_idx = raw.find(" + ")
        main_part = raw
        if attr_idx != -1:
            attr_tokens = raw[attr_idx + 3 :].split()
            ai = 0
            while ai + 1 < len(attr_tokens):
                try:
                    at = int(attr_tokens[ai])
                    cnt = int(attr_tokens[ai + 1])
                except ValueError:
                    break
                ai += 2
                a0 = int(attr_tokens[ai]) if cnt > 0 and ai < len(attr_tokens) else 0
                ai += cnt
                if at == 1 and a0 == 1:
                    fpswap = True
                elif at == 7:
                    ssz = a0
            main_part = raw[:attr_idx]

        toks = main_part.split()
        op = int(toks[0])
        ty = int(toks[1])
        # toks[2] is qual
        val = 0
        rval = 0
        name = ""

        if op in LEAF_OPS:
            if len(toks) > 3:
                t3 = toks[3]
                if t3[0].isdigit() or (t3[0] == "-" and len(t3) > 1 and t3[1].isdigit()):
                    val = int(t3)
                    if op in (OP_REG, OP_OREG, OP_TEMP) and len(toks) > 4:
                        rval = int(toks[4])
                    elif op in (OP_NAME, OP_ICON) and len(toks) > 4:
                        name = toks[4]
                else:
                    name = t3
        else:
            if len(toks) > 3:
                try:
                    rval = int(toks[3])
                except ValueError:
                    pass

        if op == OP_ICON and val == 0 and name and (name[0].isdigit() or (name[0] == "-" and len(name) > 1 and name[1].isdigit())):
            val = int(name)
            name = ""

        node = Node(op=op, ty=ty, val=val, rval=rval, name=name, fpswap=fpswap, ssz=ssz)
        if op not in LEAF_OPS:
            node.l = self.parse_node()
        if op in BINARY_OPS:
            node.r = self.parse_node()
        return node


# ---------- Frame & Node Helpers ----------

def is_framereg(n: Optional[Node]) -> bool:
    return n is not None and n.op == OP_REG and n.rval == 5


def is_slotplus(n: Optional[Node]) -> Optional[int]:
    if n is None:
        return None
    if n.op == OP_PLUS and is_framereg(n.l) and n.r and n.r.op == OP_ICON and not n.r.name and n.r.val >= 0:
        return n.r.val
    return None


def is_slotminus(n: Optional[Node]) -> Optional[int]:
    if n is None:
        return None
    if n.op == OP_MINUS and is_framereg(n.l) and n.r and n.r.op == OP_ICON and not n.r.name and n.r.val > 0:
        return n.r.val
    if n.op == OP_PLUS and is_framereg(n.l) and n.r and n.r.op == OP_ICON and not n.r.name and n.r.val < 0:
        return -n.r.val
    return None


def slotoff(n: Optional[Node]) -> Optional[int]:
    if n is None:
        return None
    if n.op == OP_UMUL:
        return is_slotminus(n.l)
    if n.op == OP_OREG and n.rval == 5 and n.val < 0:
        return -n.val
    return None


def flatten_args(n: Optional[Node], out: List[Node]) -> None:
    if n is None:
        return
    if n.op == OP_CM:
        flatten_args(n.l, out)
        flatten_args(n.r, out)
    elif n.op == OP_FUNARG:
        if n.l is not None:
            out.append(n.l)
    else:
        out.append(n)


def match_setjmp_stmt(n: Optional[Node]) -> Optional[Tuple[Optional[Node], Node]]:
    """Return (lhs, buf_expr) if n is a call to setjmp/sigsetjmp."""
    if n is None:
        return None
    lhs: Optional[Node] = None
    call: Optional[Node] = None
    if n.op == OP_ASSIGN and n.r is not None:
        r = n.r
        if r.op == OP_STASG and r.l is not None:
            r = r.l
        if r.op == OP_CALL and r.l and r.l.op == OP_ICON and r.l.name in SETJMP_NAMES:
            lhs = n.l
            call = r
    elif n.op == OP_CALL and n.l and n.l.op == OP_ICON and n.l.name in SETJMP_NAMES:
        call = n
    if call is None:
        return None
    args: List[Node] = []
    flatten_args(call.r, args)
    if not args:
        return None
    return lhs, args[0]


# ---------- Materializer ----------

RUNTIME_HEADER = """# generated by tinycc/tools/pccir_to_py.py
import sys as _sys, os as _os
_sys.setrecursionlimit(100000)
from math import inf as _inf, nan as _nan, copysign as _copysign
from struct import Struct as _Struct, error as _StructError
import libpy as _libpy

_lrt = _libpy.get_runtime(line_buffered=True if _os.environ.get('PCC_LINE_BUFFERED') else None)
M = _lrt.mem
HEAP = M.buf
_reserve = M.reserve
_heap = _lrt.heap
_alloc = _malloc = _heap.malloc
_calloc, _realloc, _free = _heap.calloc, _heap.realloc, _heap.free
_io, _lc, _lm = _lrt.stdio, _lrt.libc, _lrt.libm

_M32 = 0xffffffff
_S32 = 0x80000000
_M64 = 0xffffffffffffffff
_S64 = 1 << 63

_S1U = _Struct('<B'); _S1S = _Struct('<b')
_S2U = _Struct('<H'); _S2S = _Struct('<h')
_S4U = _Struct('<I'); _S4S = _Struct('<i')
_S8U = _Struct('<Q'); _S8S = _Struct('<q')
_SF = _Struct('<f'); _SD = _Struct('<d')
_pkf, _upf = _SF.pack, _SF.unpack
_pkd, _upd = _SD.pack, _SD.unpack

def _st1(b, a, v): _S1U.pack_into(b, a, v & 0xff)
def _st2(b, a, v): _S2U.pack_into(b, a, v & 0xffff)
def _st4(b, a, v): _S4U.pack_into(b, a, v & _M32)
def _st8(b, a, v): _S8U.pack_into(b, a, v & _M64)
def _stf(b, a, v): _SF.pack_into(b, a, float(v))
def _std(b, a, v): _SD.pack_into(b, a, float(v))

def f32(x):
    try:
        return _upf(_pkf(float(x)))[0]
    except OverflowError:
        return _copysign(_inf, float(x))

def fadd(a, b): return f32(a + b)
def fsub(a, b): return f32(a - b)
def fmul(a, b): return f32(a * b)
def fdiv(a, b):
    if b == 0.0:
        return _nan if a == 0.0 else _copysign(_inf, a * _copysign(1.0, b))
    return f32(a / b)
def ddiv(a, b):
    if b == 0.0:
        return _nan if a == 0.0 else _copysign(_inf, a * _copysign(1.0, b))
    return a / b

def tdiv(a, b):
    if (a < 0) != (b < 0):
        return -(abs(a) // abs(b))
    return abs(a) // abs(b)

def tmod(a, b):
    r = abs(a) % abs(b)
    return -r if a < 0 else r

def _dec(fmt, w0, w1):
    if fmt == 'f':
        return _upf(_S4U.pack(w0 & _M32))[0]
    return _upd(_S4U.pack(w0 & _M32) + _S4U.pack(w1 & _M32))[0]

def _num(s):
    return float.fromhex(s) if ('x' in s or 'X' in s) else float(s)

def _asg(a, v, sz, sgn):
    b = M.buf
    if sz == -4:
        v = f32(v); _SF.pack_into(b, a, v); return v
    if sz == -8:
        v = float(v); _SD.pack_into(b, a, v); return v
    if sz == 1:
        _S1U.pack_into(b, a, v & 0xff)
        v &= 0xff
        return (v - 0x100) if (sgn and (v & 0x80)) else v
    if sz == 2:
        _S2U.pack_into(b, a, v & 0xffff)
        v &= 0xffff
        return (v - 0x10000) if (sgn and (v & 0x8000)) else v
    if sz == 4:
        _S4U.pack_into(b, a, v & _M32)
        v &= _M32
        return (v - 0x100000000) if (sgn and (v & _S32)) else v
    _S8U.pack_into(b, a, v & _M64)
    v &= _M64
    return (v - (1 << 64)) if (sgn and (v & _S64)) else v

def _cstr(p):
    return M.read_cstr(p).decode('latin1')

def _memcpy(d, s, k):
    b = M.buf
    b[d:d+k] = b[s:s+k]
    return d

def _stasg(d, s, k):
    b = M.buf
    b[d:d+k] = b[s:s+k]
    return d

def _stv(a, k):
    return bytes(M.buf[a:a+k])

def _memset(d, c, k):
    M.buf[d:d+k] = bytes([c & 0xff]) * k
    return d

def _strlen(p):
    b = M.buf
    e = b.find(b'\\0', p)
    return (e if e >= 0 else len(b)) - p

def _strcmp(a, b):
    m = M.buf
    i = 0
    while m[a+i] == m[b+i] and m[a+i]:
        i += 1
    return m[a+i] - m[b+i]

def _strncmp(a, b, n):
    m = M.buf
    i = 0
    while i < n:
        x, y = m[a+i], m[b+i]
        if x != y or x == 0:
            return x - y
        i += 1
    return 0

def _strchr(p, c):
    m = M.buf
    c &= 0xff
    while m[p]:
        if m[p] == c:
            return p
        p += 1
    return 0 if c else p

def _strstr(h, n):
    m = M.buf
    e = m.find(b'\\0', n)
    nd = bytes(m[n:e])
    z = m.find(b'\\0', h)
    i = m.find(nd, h, z if z >= 0 else len(m))
    return 0 if i < 0 else i

def _strcspn(p, setp):
    m = M.buf
    i = 0
    while m[p+i]:
        j = 0
        while m[setp+j]:
            if m[p+i] == m[setp+j]:
                return i
            j += 1
        i += 1
    return i

def _atoi(p):
    s = _cstr(p).strip()
    n = 0
    i = 1 if s[:1] in ('-', '+') else 0
    while i < len(s) and s[i].isdigit():
        n = n * 10 + int(s[i])
        i += 1
    return -n if s[:1] == '-' else n

def _isalpha(c): return 97 <= (c | 32) <= 122
def _isdigit(c): return 48 <= c <= 57
def _isspace(c): return c in (32, 9, 10, 11, 12, 13)
def _isupper(c): return 65 <= c <= 90
def _islower(c): return 97 <= c <= 122
def _toupper(c): return c - 32 if 97 <= c <= 122 else c
def _tolower(c): return c + 32 if 65 <= c <= 90 else c
def _abs(x): return -x if x < 0 else x
_labs = _llabs = _abs

def _mkargv(lst):
    ptrs = []
    for s in reversed(lst):
        b = s.encode('utf-8') + b'\\0'
        a = _alloc(len(b))
        M.buf[a:a+len(b)] = b
        ptrs.append(a)
    ptrs.reverse()
    a = _alloc((len(ptrs) + 1) * 8)
    for i, ptr in enumerate(ptrs):
        _st8(M.buf, a + i * 8, ptr)
    _st8(M.buf, a + len(ptrs) * 8, 0)
    return len(ptrs), a

_putchar, _getchar = _io.putchar, _io.getchar
_putc = _fputc = _io.fputc
_getc = _fgetc = _io.fgetc
_ungetc, _puts, _fputs, _fgets = _io.ungetc, _io.puts, _io.fputs, _io.fgets
_fread, _fwrite, _fopen, _fclose = _io.fread, _io.fwrite, _io.fopen, _io.fclose
_fflush, _feof, _ferror, _clearerr = _io.fflush, _io.feof, _io.ferror, _io.clearerr
_fseek, _ftell, _rewind = _io.fseek, _io.ftell, _io.rewind
_setvbuf, _setbuf, _setlinebuf = _io.setvbuf, _io.setbuf, _io.setlinebuf
_printf, _fprintf = _io.printf, _io.fprintf
_sprintf, _snprintf = _io.sprintf, _io.snprintf
_vprintf, _vfprintf, _vsprintf, _vsnprintf = _io.vprintf, _io.vfprintf, _io.vsprintf, _io.vsnprintf
def _exit(n):
    _io.close_files()
    _sys.exit(n)

_sscanf, _scanf, _fscanf, _gets = _lc.sscanf, _lc.scanf, _lc.fscanf, _lc.gets
_time, _clock, _difftime = _lc.time, _lc.clock, _lc.difftime
_localtime, _gmtime, _localtime_r, _gmtime_r = _lc.localtime, _lc.gmtime, _lc.localtime_r, _lc.gmtime_r
_mktime, _strftime, _asctime, _ctime = _lc.mktime, _lc.strftime, _lc.asctime, _lc.ctime
_gettimeofday, _clock_gettime, _nanosleep = _lc.gettimeofday, _lc.clock_gettime, _lc.nanosleep
_write, _read, _usleep, _sleep = _lc.write, _lc.read, _lc.usleep, _lc.sleep
_getpid, _getppid, _getuid, _geteuid, _getgid = _lc.getpid, _lc.getppid, _lc.getuid, _lc.geteuid, _lc.getgid
_isatty, _open, _creat, _close, _lseek = _lc.isatty, _lc.open, _lc.creat, _lc.close, _lc.lseek
_unlink, _access, __exit, _system = _lc.unlink, _lc.access, _lc._exit, _lc.system
_strtok, _strtok_r, _strcasecmp, _strncasecmp, _strndup = _lc.strtok, _lc.strtok_r, _lc.strcasecmp, _lc.strncasecmp, _lc.strndup
_LongJmp = _libpy.LongJmp
_longjmp = __longjmp = _siglongjmp = _lc.longjmp
___errno_location = _lc.errno_location
_strtod, _strtof, _strtold = _lc.strtod, _lc.strtof, _lc.strtold
_strtol, _strtoll, _strtoul, _strtoull = _lc.strtol, _lc.strtoll, _lc.strtoul, _lc.strtoull
_getenv = _lc.getenv
def _qsort(base, nmemb, size, cmp_id): _lc.qsort(base, nmemb, size, _FTAB[cmp_id])
_getcwd, _realpath, _remove, _fdopen = _lc.getcwd, _lc.realpath, _lc.remove, _lc.fdopen
_strcpy, _strncpy, _strcat, _strrchr, _strdup = _lc.strcpy, _lc.strncpy, _lc.strcat, _lc.strrchr, _lc.strdup
_memcmp, _memchr, _memmove = _lc.memcmp, _lc.memchr, _lc.memmove
_strpbrk, _strerror, _isalnum, _ldexpl = _lc.strpbrk, _lc.strerror, _lc.isalnum, _lm.ldexp
_signal, _sigemptyset, _sigaction = _lc.signal, _lc.sigemptyset, _lc.sigaction
_sem_init, _sem_wait, _sem_post, _sem_destroy = _lc.sem_init, _lc.sem_wait, _lc.sem_post, _lc.sem_destroy

_sin, _cos, _tan, _asin, _acos, _atan, _atan2 = _lm.sin, _lm.cos, _lm.tan, _lm.asin, _lm.acos, _lm.atan, _lm.atan2
_sinh, _cosh, _tanh, _exp, _exp2, _expm1 = _lm.sinh, _lm.cosh, _lm.tanh, _lm.exp, _lm.exp2, _lm.expm1
_log, _log10, _log2, _log1p, _pow, _sqrt, _cbrt = _lm.log, _lm.log10, _lm.log2, _lm.log1p, _lm.pow, _lm.sqrt, _lm.cbrt
_hypot, _fabs, _copysign, _floor, _ceil, _trunc, _round = _lm.hypot, _lm.fabs, _lm.copysign, _lm.floor, _lm.ceil, _lm.trunc, _lm.round
_fmod, _remainder, _ldexp, _frexp, _modf = _lm.fmod, _lm.remainder, _lm.ldexp, _lm.frexp, _lm.modf
_fmin, _fmax, _isnan, _isinf, _isfinite, _signbit = _lm.fmin, _lm.fmax, _lm.isnan, _lm.isinf, _lm.isfinite, _lm.signbit
"""


_LOCAL_SYM_RE = re.compile(r"~([A-Za-z_][A-Za-z0-9_]*)")


class PccirMaterializer:
    def __init__(self, text: str):
        if "~" in text:
            text = _LOCAL_SYM_RE.sub(r"_u0_\1", text)
        self.lines = text.splitlines()
        self.deffn: List[str] = []
        self.deffn_set: Set[str] = set()
        self.extfn: List[str] = []
        self.extfn_map: Dict[str, int] = {}

        # Static objects: name -> [addr, size, cur_off]
        self.sobj_order: List[str] = []
        self.sobj: Dict[str, List[int]] = {}
        self.acc_width: Dict[str, int] = {}
        self.static_end: int = 8  # address 0 reserved for NULL

        self.funcs: List[FuncIR] = []
        self.data_lines: List[DataLine] = []
        self.main_np: int = 0
        self.have_main: bool = False

        # Per-function state during emission
        self.cur_fn: Optional[FuncIR] = None
        self.poff: List[int] = []
        self.pw: Dict[int, int] = {}
        self.pty: Dict[int, int] = {}
        self.pbad: Set[int] = set()
        self.lbad: Set[int] = set()
        self.loc_ty: Dict[int, int] = {}
        self.memtemps: Dict[int, int] = {}  # temp_num -> fb offset
        self.stcall_slots: Dict[int, int] = {}  # id(node) -> fb offset

    def _fn_id(self, name: str) -> int:
        if name in self.deffn_set:
            return self.deffn.index(name) + 1
        if name not in self.extfn_map:
            self.extfn.append(name)
            self.extfn_map[name] = len(self.deffn) + len(self.extfn)
        return self.extfn_map[name]

    def _stat_get(self, name: str) -> List[int]:
        if name not in self.sobj:
            self.sobj_order.append(name)
            self.sobj[name] = [0, 0, 0]
        return self.sobj[name]

    def _static_addr(self, name: str) -> Optional[int]:
        obj = self.sobj.get(name)
        return obj[0] if obj is not None else None

    def _parse_all(self) -> None:
        parser = IRParser(self.lines)
        cur_fn: Optional[FuncIR] = None

        while parser.pos < parser.n:
            ln = parser.lines[parser.pos]
            if not ln:
                parser.pos += 1
                continue

            if ln.startswith("! "):
                toks = ln[2:].split()
                # ! 70 1 <entry_lbl> 100 <entry_lbl> <fname>
                entry_lbl = int(toks[2]) if len(toks) > 2 else 0
                fname = toks[5] if len(toks) > 5 else toks[-1]
                cur_fn = FuncIR(name=fname, entry_lbl=entry_lbl)
                if fname not in self.deffn_set:
                    self.deffn.append(fname)
                    self.deffn_set.add(fname)
                parser.pos += 1
                continue

            if ln.startswith("% "):
                toks = ln[2:].split()
                if cur_fn is not None:
                    cur_fn.autos = int(toks[0]) if len(toks) > 0 else 8
                    cur_fn.ret_lbl = int(toks[1]) if len(toks) > 1 else -1
                    self.funcs.append(cur_fn)
                    cur_fn = None
                parser.pos += 1
                continue

            if ln.startswith("$ "):
                if cur_fn is not None:
                    toks = ln[2:].split()
                    if toks and toks[0] == "@param" and len(toks) >= 4 and toks[1] == cur_fn.name:
                        cur_fn.params_hint.append((int(toks[2]), int(toks[3])))
                    elif toks and toks[0] == "@starg" and len(toks) >= 4 and toks[1] == cur_fn.name:
                        cur_fn.stargs.append((int(toks[2]), int(toks[3])))
                    elif toks and toks[0] == "@vararg" and len(toks) >= 3 and toks[1] == cur_fn.name:
                        cur_fn.has_vararg = True
                        cur_fn.va_off = int(toks[2])
                    elif toks and toks[0] == "@laddr" and len(toks) >= 4 and toks[1] == cur_fn.name:
                        cur_fn.laddrs.append((int(toks[2]), int(toks[3])))
                parser.pos += 1
                continue

            if ln.startswith("^ "):
                if cur_fn is not None:
                    lbl = int(ln[2:].split()[0])
                    cur_fn.items.append(("lbl", lbl))
                parser.pos += 1
                continue

            if ln.startswith('" '):
                node = parser.parse_node()
                if node is not None:
                    self._note_access_tree(node)
                    if cur_fn is not None:
                        cur_fn.items.append(("stmt", node))
                continue

            # Otherwise try static data line
            dl = parse_data_line(ln)
            if dl is not None:
                self.data_lines.append(dl)
            parser.pos += 1

    def _note_access_tree(self, n: Optional[Node]) -> None:
        if n is None:
            return
        if n.op == OP_NAME and n.name:
            w = objbytes(n.ty)
            if w > self.acc_width.get(n.name, 0):
                self.acc_width[n.name] = w
        self._note_access_tree(n.l)
        self._note_access_tree(n.r)

    def _measure_statics(self) -> None:
        cur: Optional[str] = None
        cur_off = 0
        for d in self.data_lines:
            if d.kind == "LABEL":
                self._stat_get(d.name)
                cur = d.name
                cur_off = 0
                continue
            if d.kind == "COMM":
                obj = self._stat_get(d.name)
                if d.val > obj[1]:
                    obj[1] = d.val
                continue
            if d.kind in ("SKIP", "BYTE") and d.name:
                self._stat_get(d.name)
                cur = d.name
                cur_off = 0
            if cur is None:
                continue
            obj = self.sobj[cur]
            if d.kind == "WORD":
                w = d.width if d.width else self.acc_width.get(cur, 8)
                if w == 0:
                    w = 8
                cur_off += w
            elif d.kind == "BYTE":
                cur_off += len(_parse_oct_bytes(d.rest))
            elif d.kind == "FLTF":
                cur_off += 4 if d.name == "f" else 8
            elif d.kind == "FLTX":
                cur_off += 4 if d.ftype == T_FLOAT else 8
            elif d.kind == "SKIP":
                cur_off += d.val
            if cur_off > obj[1]:
                obj[1] = cur_off

        addr = 8
        for name in self.sobj_order:
            obj = self.sobj[name]
            addr = (addr + 7) & ~7
            obj[0] = addr
            sz = obj[1] if obj[1] > 0 else 8
            addr += sz
        self.static_end = addr

    def _emit_statics(self, out: List[str]) -> None:
        cur: Optional[str] = None
        for d in self.data_lines:
            if d.kind == "LABEL":
                cur = d.name if d.name in self.sobj else None
                if cur is not None:
                    self.sobj[cur][2] = 0
                continue
            if d.kind in ("SKIP", "BYTE") and d.name:
                cur = d.name if d.name in self.sobj else None
                if cur is not None:
                    self.sobj[cur][2] = 0
            if d.kind == "COMM" or cur is None:
                continue
            obj = self.sobj[cur]
            a = obj[0] + obj[2]
            if d.kind == "WORD":
                w = d.width if d.width else self.acc_width.get(cur, 8)
                if w == 0:
                    w = 8
                if d.sym:
                    t = self._static_addr(d.sym)
                    if d.sym in self.deffn_set or t is None:
                        val = self._fn_id(d.sym)
                    else:
                        val = t + d.val
                    out.append(f"_st{w}(M.buf, {a}, {val})")
                else:
                    v = d.val & ((1 << (8 * w)) - 1) if w < 8 else (d.val & 0xFFFFFFFFFFFFFFFF)
                    out.append(f"_st{w}(M.buf, {a}, {v})")
                obj[2] += w
            elif d.kind == "BYTE":
                bs = _parse_oct_bytes(d.rest)
                if bs:
                    out.append(f"M.buf[{a}:{a + len(bs)}] = bytes({bs!r})")
                    obj[2] += len(bs)
            elif d.kind == "FLTF":
                if d.name == "f":
                    out.append(f"_stf(M.buf, {a}, f32(_num({d.rest!r})))")
                    obj[2] += 4
                else:
                    out.append(f"_std(M.buf, {a}, _num({d.rest!r}))")
                    obj[2] += 8
            elif d.kind == "FLTX":
                if d.ftype == T_FLOAT:
                    out.append(f"_stf(M.buf, {a}, f32(_dec('f', 0x{d.w0:x}, 0x{d.w1:x})))")
                    obj[2] += 4
                else:
                    out.append(f"_std(M.buf, {a}, _dec('d', 0x{d.w0:x}, 0x{d.w1:x}))")
                    obj[2] += 8
            elif d.kind == "SKIP":
                obj[2] += d.val

    # ---------- Per-function analysis ----------

    def _analyze_func(self, fn: FuncIR) -> Tuple[int, int, bool, bool]:
        """Analyze params, locals, memtemps, stcall slots. Returns (frame, psize, hasframe, heapframe)."""
        self.cur_fn = fn
        self.pw = {}
        self.pty = {}
        self.pbad = set()
        self.lbad = set()
        self.loc_ty = {}
        self.memtemps = {}
        self.stcall_slots = {}

        # 1. Seed parameters from $ @starg and $ @param
        for off, sz in fn.stargs:
            self.pw[off] = sz
            self.pty[off] = -1  # struct by value
            self.pbad.add(off)
        for off, ty in fn.params_hint:
            if off not in self.pty:
                self.pty[off] = ty
                self.pw[off] = objbytes(ty)

        # 2. Scan IR trees for param accesses, local accesses, address-taken locals, memtemps
        lbad_ranges: List[Tuple[int, int]] = []
        for off, sz in fn.laddrs:
            lbad_ranges.append((off, sz))
            self.lbad.add(off)

        def scan_node(n: Optional[Node], parent_op: int = 0) -> None:
            if n is None:
                return
            # ADDROF(TEMP) -> memtemp
            if n.op == OP_ADDROF and n.l and n.l.op == OP_TEMP:
                tnum = n.l.rval
                if tnum not in self.memtemps:
                    self.memtemps[tnum] = 0
                return

            # STASG: both destination and source addresses mark locals/params as bad
            if n.op == OP_STASG:
                if n.l:
                    addr_l = n.l.l if n.l.op == OP_UMUL else n.l
                    po = is_slotplus(addr_l)
                    if po is not None:
                        self.pbad.add(po)
                    lo = is_slotminus(addr_l)
                    if lo is not None:
                        lbad_ranges.append((lo, max(n.ssz, 1)))
                        self.lbad.add(lo)
                if n.r:
                    po = is_slotplus(n.r)
                    if po is not None:
                        self.pbad.add(po)
                    lo = is_slotminus(n.r)
                    if lo is not None:
                        lbad_ranges.append((lo, max(n.ssz, 1)))
                        self.lbad.add(lo)
                scan_node(n.l, n.op)
                scan_node(n.r, n.op)
                return

            def in_starg(off: int) -> bool:
                return any(soff <= off < soff + ssz for soff, ssz in fn.stargs)

            # Direct deref of param: UMUL(fb + off)
            if n.op == OP_UMUL and n.l is not None:
                po = is_slotplus(n.l)
                if po is not None and not (fn.has_vararg and po >= fn.va_off):
                    if in_starg(po):
                        return
                    if po not in self.pty:
                        self.pty[po] = n.ty
                        self.pw[po] = objbytes(n.ty)
                    elif self.pty[po] != -1 and self.pty[po] != n.ty:
                        # Accessed with different type -> keep in memory
                        self.pbad.add(po)
                    return
                lo = is_slotminus(n.l)
                if lo is not None:
                    if is_sou(n.ty) or objbytes(n.ty) == 0:
                        self.lbad.add(lo)
                    elif lo in self.loc_ty and self.loc_ty[lo] != n.ty:
                        self.lbad.add(lo)
                    else:
                        self.loc_ty[lo] = n.ty
                    return

            # Bare address of param (not directly under UMUL): fb + off
            po = is_slotplus(n)
            if po is not None:
                if not (fn.has_vararg and po >= fn.va_off) and not in_starg(po):
                    if po not in self.pty:
                        dt = deref_ty(n.ty)
                        self.pty[po] = dt
                        self.pw[po] = objbytes(dt)
                    self.pbad.add(po)
                return

            # Bare address of local (not directly under UMUL): fb - off
            lo = is_slotminus(n)
            if lo is not None:
                dt = deref_ty(n.ty)
                sz = objbytes(dt) or 8
                lbad_ranges.append((lo, sz))
                self.lbad.add(lo)
                return

            # Any other frame register usage (e.g. fb + dyn_expr)
            if n.op == OP_STARG and n.l is not None:
                lo2 = is_slotminus(n.l)
                if lo2 is not None:
                    lbad_ranges.append((lo2, max(n.ssz, 1)))
                    self.lbad.add(lo2)
                po2 = is_slotplus(n.l)
                if po2 is not None:
                    self.pbad.add(po2)

            scan_node(n.l, n.op)
            scan_node(n.r, n.op)

        for kind, obj in fn.items:
            if kind == "stmt":
                scan_node(obj)

        # Overlap check: any local overlapping an address-taken local range is also bad
        for lo, lty in list(self.loc_ty.items()):
            lsz = objbytes(lty) or 8
            l_start, l_end = -lo, -lo + lsz
            for bo, bsz in lbad_ranges:
                b_start, b_end = -bo, -bo + bsz
                if l_start < b_end and b_start < l_end:
                    self.lbad.add(lo)
                    break

        # If function is variadic, any param at >= va_off is part of varargs, not fixed param
        if fn.has_vararg:
            for off in list(self.pty.keys()):
                if off >= fn.va_off:
                    del self.pty[off]
                    self.pw.pop(off, None)
                    self.pbad.discard(off)

        self.poff = sorted(self.pty.keys())

        # Compute psize (bytes above fb for spilled params + vararg base)
        psize = 0
        for off in self.poff:
            if off in self.pbad:
                e = off + ((self.pw[off] + 3) & ~3)
                if e > psize:
                    psize = e
        if fn.has_vararg and fn.va_off > psize:
            psize = fn.va_off
        psize = (psize + 15) & ~15

        # Compute frame (bytes below fb for locals + memtemps + stcall slots)
        frame = (fn.autos + 15) & ~15
        for tnum in sorted(self.memtemps.keys()):
            frame += 16
            self.memtemps[tnum] = frame
        frame = (frame + 15) & ~15

        # Check if frame is actually needed (any unpromoted local, spilled param, vararg, memtemp, or fb use)
        def uses_fb(n: Optional[Node]) -> bool:
            if n is None:
                return False
            if n.op == OP_UMUL and n.l is not None:
                po = is_slotplus(n.l)
                if po is not None and po in self.pty and po not in self.pbad:
                    return False
                lo = is_slotminus(n.l)
                if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                    return False
            if is_framereg(n):
                return True
            if n.op == OP_ADDROF and n.l and n.l.op == OP_TEMP:
                return True
            return uses_fb(n.l) or uses_fb(n.r)

        need_fb = bool(self.pbad) or fn.has_vararg or bool(self.memtemps)
        if not need_fb:
            for kind, obj in fn.items:
                if kind == "stmt" and uses_fb(obj):
                    need_fb = True
                    break

        hasframe = need_fb and (frame + psize > 0 or fn.has_vararg)
        heapframe = hasframe and (frame + psize > HEAP_FRAME_THRESHOLD)
        return frame, psize, hasframe, heapframe

    # ---------- Expression & Statement Emitter ----------

    def _known_mod(self, addr_node: Optional[Node], const_addr: Optional[int] = None) -> Optional[int]:
        """Return known address modulo 16 if determinable (fb is 16-byte aligned), else None."""
        if const_addr is not None:
            return const_addr & 15
        if addr_node is None:
            return None
        if addr_node.op == OP_ICON:
            if addr_node.name:
                a = self._static_addr(addr_node.name)
                return ((a + addr_node.val) & 15) if a is not None else None
            return addr_node.val & 15
        lo = is_slotminus(addr_node)
        if lo is not None:
            return (-lo) & 15
        po = is_slotplus(addr_node)
        if po is not None:
            return po & 15
        if addr_node.op == OP_PLUS and addr_node.r and addr_node.r.op == OP_ICON and not addr_node.r.name:
            m = self._known_mod(addr_node.l)
            return ((m + addr_node.r.val) & 15) if m is not None else None
        if addr_node.op == OP_MINUS and addr_node.r and addr_node.r.op == OP_ICON and not addr_node.r.name:
            m = self._known_mod(addr_node.l)
            return ((m - addr_node.r.val) & 15) if m is not None else None
        return None

    def _emit_vload(self, ty: int, addr_expr: str, addr_node: Optional[Node] = None, const_addr: Optional[int] = None) -> str:
        view, sh = view_for_type(ty)
        if sh == 0:
            return f"{view}[{addr_expr}]"
        km = self._known_mod(addr_node, const_addr)
        if km is not None and (km & ((1 << sh) - 1)) != 0:
            return f"M.rd_u_{unaligned_suffix(ty)}({addr_expr})"
        return f"{view}[({addr_expr}) >> {sh}]"

    def _emit_vstore(self, ty: int, addr_expr: str, val_expr: str, addr_node: Optional[Node] = None, const_addr: Optional[int] = None) -> str:
        view, sh = view_for_type(ty)
        if is_float(ty):
            rhs = f"f32({val_expr})" if is_f32(ty) else f"float({val_expr})"
        elif is_pointer(ty):
            rhs = f"({val_expr}) & _M64"
        else:
            rhs = wrap_expr(val_expr, ty)
        if sh == 0:
            return f"{view}[{addr_expr}] = {rhs}"
        km = self._known_mod(addr_node, const_addr)
        if km is not None and (km & ((1 << sh) - 1)) != 0:
            return f"M.wr_u_{unaligned_suffix(ty)}({addr_expr}, {rhs})"
        return f"{view}[({addr_expr}) >> {sh}] = {rhs}"

    def _emit_saddr(self, n: Node) -> str:
        if n.op == OP_UMUL and n.l is not None:
            return self._emit_expr(n.l, n.l.ty)
        if n.op == OP_NAME:
            a = self._static_addr(n.name)
            if a is None:
                raise ValueError(f"Unknown static object {n.name!r}")
            return str(a + n.val)
        return self._emit_expr(n, n.ty)

    def _emit_expr(self, n: Optional[Node], ctx_ty: int) -> str:
        if n is None:
            return "0"
        op = n.op
        ty = n.ty

        if op == OP_ICON:
            if n.name:
                a = self._static_addr(n.name)
                if n.name in self.deffn_set or a is None:
                    return str(self._fn_id(n.name))
                return str(a + n.val)
            if is_unsigned(ty):
                bits = tybits(ty)
                v = n.val & ((1 << bits) - 1) if 0 < bits < 64 else (n.val & 0xFFFFFFFFFFFFFFFF)
                return str(v)
            return str(n.val)

        if op == OP_NAME:
            a = self._static_addr(n.name)
            if a is None:
                raise ValueError(f"Unknown static object {n.name!r}")
            if is_sou(ty) or objbytes(ty) == 0:
                return str(a + n.val)
            return self._emit_vload(ty, str(a + n.val), const_addr=a + n.val)

        if op == OP_TEMP:
            if n.rval in self.memtemps:
                return self._emit_vload(ty, f"fb - {self.memtemps[n.rval]}")
            return f"t{n.rval}"

        if op == OP_REG:
            return "fb" if n.rval == 5 else f"a{n.rval}"

        if op == OP_OREG:
            if n.rval == 5:
                if n.val < 0:
                    lo = -n.val
                    if lo in self.loc_ty and lo not in self.lbad:
                        return f"l{lo}"
                    return self._emit_vload(ty, f"fb - {lo}")
                else:
                    po = n.val
                    if po in self.pty and po not in self.pbad:
                        return f"p{po}"
                    return self._emit_vload(ty, f"fb + {po}")
            return f"a{n.rval}"

        if op == OP_ADDROF:
            if n.l and n.l.op == OP_TEMP and n.l.rval in self.memtemps:
                return f"(fb - {self.memtemps[n.l.rval]})"
            raise ValueError(f"Unsupported ADDROF on op {n.l.op if n.l else None}")

        if op == OP_UMUL:
            if n.l is None:
                return "0"
            if objbytes(ty) == 0 and not is_float(ty) and not is_pointer(ty):
                return self._emit_expr(n.l, ty)
            po = is_slotplus(n.l)
            if po is not None and po in self.pty and po not in self.pbad:
                return f"p{po}"
            lo = is_slotminus(n.l)
            if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                return f"l{lo}"
            addr = self._emit_expr(n.l, n.l.ty)
            return self._emit_vload(ty, addr, addr_node=n.l)

        if op == OP_STASG:
            dst = self._emit_saddr(n.l)
            src = self._emit_expr(n.r, n.r.ty)
            return f"_stasg({dst}, {src}, {n.ssz})"

        if op == OP_STARG:
            addr = self._emit_expr(n.l, n.l.ty)
            return f"_stv({addr}, {n.ssz})"

        if op in (OP_CALL, OP_UCALL, OP_STCALL, OP_USTCALL):
            args: List[Node] = []
            if op in (OP_CALL, OP_STCALL) and n.r is not None:
                flatten_args(n.r, args)
            arg_strs = [self._emit_expr(a, a.ty) for a in args]
            if n.l and n.l.op == OP_ICON and n.l.name:
                callee = n.l.name
            else:
                callee = f"_FTAB[{self._emit_expr(n.l, n.l.ty)}]"
            return f"{callee}({', '.join(arg_strs)})"

        if op == OP_UMINUS:
            inner = self._emit_expr(n.l, ty)
            if is_float(ty):
                return f"f32(-({inner}))" if is_f32(ty) else f"(-({inner}))"
            return wrap_expr(f"-({inner})", ty)

        if op == OP_COMPL:
            inner = self._emit_expr(n.l, ty)
            return wrap_expr(f"~({inner})", ty)

        if op == OP_SCONV:
            src = n.l
            if src is None:
                return "0"
            s_expr = self._emit_expr(src, src.ty)
            if is_float(ty):
                if is_f32(ty):
                    return f"f32({s_expr})"
                return f"float({s_expr})"
            if is_float(src.ty):
                return wrap_expr(f"int({s_expr})", ty)
            if tybase(ty) == T_BOOL and not is_pointer(ty):
                return f"(1 if ({s_expr}) else 0)"
            return wrap_expr(s_expr, ty)

        if op in (OP_PCONV, OP_FORCE):
            return self._emit_expr(n.l, ty)

        if op == OP_ASSIGN:
            # Assignment used as an expression
            lhs, rhs = n.l, n.r
            r_expr = self._emit_expr(rhs, lhs.ty if lhs else ty)
            if lhs is None:
                return r_expr
            if lhs.op == OP_TEMP and lhs.rval not in self.memtemps:
                return f"(t{lhs.rval} := {wrap_expr(r_expr, lhs.ty)})"
            if lhs.op == OP_REG:
                return f"(a{lhs.rval} := {r_expr})"
            if lhs.op == OP_UMUL and lhs.l is not None:
                po = is_slotplus(lhs.l)
                if po is not None and po in self.pty and po not in self.pbad:
                    return f"(p{po} := {wrap_expr(r_expr, lhs.ty)})"
                lo = is_slotminus(lhs.l)
                if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                    return f"(l{lo} := {wrap_expr(r_expr, lhs.ty)})"
            # Memory assignment as expression -> _asg(addr, val, sz, sgn)
            lty = lhs.ty
            if is_pointer(lty):
                sz, sgn = 8, 0
            elif is_f32(lty):
                sz, sgn = -4, 0
            elif is_float(lty):
                sz, sgn = -8, 0
            else:
                sz, sgn = objbytes(lty), (0 if is_unsigned(lty) else 1)
            addr = self._emit_saddr(lhs)
            return f"_asg({addr}, {r_expr}, {sz}, {sgn})"

        if op in BINARY_OPS:
            op_ty = n.l.ty if (op in COMPARE_OPS and n.l is not None) else ty
            if op in COMPARE_OPS and n.fpswap and is_float(op_ty) and OP_LE <= op <= OP_GT:
                inv = {OP_LE: ">", OP_LT: ">=", OP_GE: "<", OP_GT: "<="}[op]
                return f"(not (({self._emit_expr(n.l, op_ty)}) {inv} ({self._emit_expr(n.r, op_ty)})))"

            uns = is_unsigned(op_ty) or (OP_ULE <= op <= OP_UGT)
            le = self._emit_expr(n.l, op_ty)
            re_ = self._emit_expr(n.r, op_ty)

            if op in COMPARE_OPS:
                sym = OP_SYMBOLS[op]
                if not is_float(op_ty) and uns:
                    bits = tybits(op_ty)
                    mask = "_M64" if bits == 64 else ("_M32" if bits == 32 else f"0x{(1 << bits) - 1:x}")
                    return f"(1 if (({le}) & {mask}) {sym} (({re_}) & {mask}) else 0)"
                return f"(1 if ({le}) {sym} ({re_}) else 0)"

            if is_f32(op_ty) and op in (OP_PLUS, OP_MINUS, OP_MUL, OP_DIV):
                fn_name = {OP_PLUS: "fadd", OP_MINUS: "fsub", OP_MUL: "fmul", OP_DIV: "fdiv"}[op]
                return f"{fn_name}({le}, {re_})"

            if is_float(op_ty):
                if op == OP_DIV:
                    return f"ddiv({le}, {re_})"
                sym = OP_SYMBOLS[op]
                return f"(({le}) {sym} ({re_}))"

            # Integer binary ops
            if op == OP_DIV:
                if uns:
                    bits = tybits(op_ty)
                    mask = "_M64" if bits == 64 else ("_M32" if bits == 32 else f"0x{(1 << bits) - 1:x}")
                    return f"((({le}) & {mask}) // (({re_}) & {mask}))"
                return wrap_expr(f"tdiv({le}, {re_})", op_ty)

            if op == OP_MOD:
                if uns:
                    bits = tybits(op_ty)
                    mask = "_M64" if bits == 64 else ("_M32" if bits == 32 else f"0x{(1 << bits) - 1:x}")
                    return f"((({le}) & {mask}) % (({re_}) & {mask}))"
                return wrap_expr(f"tmod({le}, {re_})", op_ty)

            if op == OP_RS:
                if uns:
                    bits = tybits(op_ty)
                    mask = "_M64" if bits == 64 else ("_M32" if bits == 32 else f"0x{(1 << bits) - 1:x}")
                    return f"((({le}) & {mask}) >> ({re_}))"
                return f"(({le}) >> ({re_}))"

            if op == OP_LS:
                return wrap_expr(f"({le}) << ({re_})", op_ty)

            sym = OP_SYMBOLS.get(op, "+")
            if op in (OP_PLUS, OP_MINUS, OP_MUL):
                return wrap_expr(f"({le}) {sym} ({re_})", op_ty)
            if op in (OP_AND, OP_OR, OP_ER):
                return wrap_expr(f"({le}) {sym} ({re_})", op_ty)
            return f"(({le}) {sym} ({re_}))"

        return "0"

    def _emit_stmt(self, n: Node, pad: str, out: List[str], in_dispatch: bool) -> bool:
        """Emit a top-level statement. Returns True if control unconditionally transferred."""
        op = n.op
        if op == OP_GOTO:
            target = n.l.val if n.l else 0
            out.append(f"{pad}pc = {target}")
            out.append(f"{pad}continue")
            return True

        if op == OP_CBRANCH:
            cond = self._emit_expr(n.l, n.l.ty if n.l else T_INT)
            target = n.r.val if n.r else 0
            out.append(f"{pad}if {cond}:")
            out.append(f"{pad}    pc = {target}")
            out.append(f"{pad}    continue")
            return False

        if op == OP_ASSIGN and n.l is not None and n.r is not None:
            lhs, rhs = n.l, n.r
            r_expr = self._emit_expr(rhs, lhs.ty)
            if lhs.op == OP_TEMP:
                if lhs.rval in self.memtemps:
                    out.append(f"{pad}{self._emit_vstore(lhs.ty, f'fb - {self.memtemps[lhs.rval]}', r_expr)}")
                else:
                    out.append(f"{pad}t{lhs.rval} = {wrap_expr(r_expr, lhs.ty)}")
                return False
            if lhs.op == OP_REG:
                out.append(f"{pad}a{lhs.rval} = {r_expr}")
                return False
            if lhs.op == OP_NAME:
                a = self._static_addr(lhs.name)
                if a is None:
                    raise ValueError(f"Unknown static object {lhs.name!r}")
                out.append(f"{pad}{self._emit_vstore(lhs.ty, str(a + lhs.val), r_expr, const_addr=a + lhs.val)}")
                return False
            if lhs.op == OP_UMUL and lhs.l is not None:
                po = is_slotplus(lhs.l)
                if po is not None and po in self.pty and po not in self.pbad:
                    out.append(f"{pad}p{po} = {wrap_expr(r_expr, lhs.ty)}")
                    return False
                lo = is_slotminus(lhs.l)
                if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                    out.append(f"{pad}l{lo} = {wrap_expr(r_expr, lhs.ty)}")
                    return False
                addr = self._emit_expr(lhs.l, lhs.l.ty)
                out.append(f"{pad}{self._emit_vstore(lhs.ty, addr, r_expr, addr_node=lhs.l)}")
                return False
            if lhs.op == OP_OREG and lhs.rval == 5:
                if lhs.val < 0:
                    lo = -lhs.val
                    if lo in self.loc_ty and lo not in self.lbad:
                        out.append(f"{pad}l{lo} = {wrap_expr(r_expr, lhs.ty)}")
                    else:
                        out.append(f"{pad}{self._emit_vstore(lhs.ty, f'fb - {lo}', r_expr)}")
                else:
                    po = lhs.val
                    if po in self.pty and po not in self.pbad:
                        out.append(f"{pad}p{po} = {wrap_expr(r_expr, lhs.ty)}")
                    else:
                        out.append(f"{pad}{self._emit_vstore(lhs.ty, f'fb + {po}', r_expr)}")
                return False

        if op == OP_STASG:
            dst = self._emit_saddr(n.l)
            src = self._emit_expr(n.r, n.r.ty)
            out.append(f"{pad}_stasg({dst}, {src}, {n.ssz})")
            return False

        # General expression statement (calls, etc.)
        out.append(f"{pad}{self._emit_expr(n, n.ty)}")
        return False

    def _emit_sj_assign(self, lhs: Node, val_expr: str, pad: str, out: List[str]) -> None:
        if lhs.op == OP_TEMP:
            if lhs.rval in self.memtemps:
                out.append(f"{pad}{self._emit_vstore(lhs.ty, f'fb - {self.memtemps[lhs.rval]}', val_expr)}")
            else:
                out.append(f"{pad}t{lhs.rval} = {wrap_expr(val_expr, lhs.ty)}")
            return
        if lhs.op == OP_REG:
            out.append(f"{pad}a{lhs.rval} = {val_expr}")
            return
        if lhs.op == OP_UMUL and lhs.l is not None:
            po = is_slotplus(lhs.l)
            if po is not None and po in self.pty and po not in self.pbad:
                out.append(f"{pad}p{po} = {wrap_expr(val_expr, lhs.ty)}")
                return
            lo = is_slotminus(lhs.l)
            if lo is not None and lo in self.loc_ty and lo not in self.lbad:
                out.append(f"{pad}l{lo} = {wrap_expr(val_expr, lhs.ty)}")
                return
        addr = self._emit_saddr(lhs)
        out.append(f"{pad}{self._emit_vstore(lhs.ty, addr, val_expr)}")

    def _emit_func(self, fn: FuncIR, out: List[str]) -> None:
        frame, psize, hasframe, heapframe = self._analyze_func(fn)

        if fn.name == "_main":
            self.have_main = True
            self.main_np = len(self.poff)

        # Signature
        sig_params = [f"p{off}=0" for off in self.poff]
        if fn.has_vararg:
            sig_params.append("*_va")
        out.append(f"\ndef {fn.name}({', '.join(sig_params)}):")

        # Check if function has setjmp calls
        has_sj = any(kind == "stmt" and match_setjmp_stmt(obj) is not None for kind, obj in fn.items)

        # Global SP needed if frame uses fast stack or function has setjmp
        if (hasframe and not heapframe) or has_sj:
            out.append("    global SP")

        # Frame allocation
        if hasframe:
            total = frame + psize
            if heapframe:
                if fn.has_vararg:
                    out.append(f"    _hf = _malloc({total} + ((len(_va) * 8 + 15) & ~15))")
                else:
                    out.append(f"    _hf = _malloc({total})")
                out.append("    if not _hf: raise MemoryError('out of memory')")
                out.append(f"    fb = _hf + {frame}")
            else:
                out.append("    _sp0 = SP")
                if fn.has_vararg:
                    out.append(f"    _fsz = {total} + ((len(_va) * 8 + 15) & ~15)")
                    out.append("    _spn = _sp0 + _fsz")
                else:
                    out.append(f"    _spn = _sp0 + {total}")
                out.append("    if _spn <= HP:")
                out.append(f"        fb = _sp0 + {frame}")
                out.append("        SP = _spn")
                out.append("        _hf = 0")
                out.append("    else:")
                if fn.has_vararg:
                    out.append("        _hf = _malloc(_fsz)")
                else:
                    out.append(f"        _hf = _malloc({total})")
                out.append("        if not _hf: raise MemoryError('out of memory')")
                out.append(f"        fb = _hf + {frame}")
            out.append("    try:")
            fp = "        "
        else:
            fp = "    "

        # Init t0, a0, promoted locals
        out.append(f"{fp}t0 = 0")
        out.append(f"{fp}a0 = 0")
        for lo in sorted(self.loc_ty.keys()):
            if lo not in self.lbad:
                out.append(f"{fp}l{lo} = 0")

        # Wrap promoted params & spill bad params
        for off in self.poff:
            pty = self.pty[off]
            if off not in self.pbad:
                if not is_pointer(pty) and not is_float(pty):
                    out.append(f"{fp}p{off} = {wrap_expr(f'p{off}', pty)}")
            else:
                if pty == -1:  # struct passed by value as bytes
                    sz = self.pw[off]
                    out.append(f"{fp}M.buf[fb + {off} : fb + {off + sz}] = p{off}")
                else:
                    out.append(f"{fp}{self._emit_vstore(pty, f'fb + {off}', f'p{off}', const_addr=off)}")

        # Spill varargs
        if fn.has_vararg:
            out.append(f"{fp}for _vi, _vv in enumerate(_va):")
            out.append(f"{fp}    if isinstance(_vv, float):")
            out.append(f"{fp}        _std(M.buf, fb + {fn.va_off} + _vi * 8, _vv)")
            out.append(f"{fp}    elif isinstance(_vv, (bytes, bytearray)):")
            out.append(f"{fp}        M.buf[fb + {fn.va_off} + _vi * 8 : fb + {fn.va_off} + _vi * 8 + len(_vv)] = _vv")
            out.append(f"{fp}    else:")
            out.append(f"{fp}        _st8(M.buf, fb + {fn.va_off} + _vi * 8, _vv & _M64)")

        # Decide straight-line vs basic-block dispatcher
        has_branch = any(
            kind == "stmt" and obj.op in (OP_GOTO, OP_CBRANCH)
            for kind, obj in fn.items
        )
        use_dispatch = has_branch or has_sj

        if not use_dispatch:
            for kind, obj in fn.items:
                if kind == "stmt":
                    self._emit_stmt(obj, fp, out, in_dispatch=False)
            out.append(f"{fp}return a0")
        else:
            # Partition items into basic blocks keyed by label
            blocks: List[Tuple[int, List[Node]]] = []
            cur_lbl = fn.entry_lbl
            cur_stmts: List[Node] = []
            started = False
            sj_id = 0
            sj_lhs_list: List[Tuple[int, Optional[Node]]] = []

            for kind, obj in fn.items:
                if kind == "lbl":
                    if started:
                        blocks.append((cur_lbl, cur_stmts))
                        cur_stmts = []
                    cur_lbl = obj
                    started = True
                else:
                    if not started:
                        started = True
                    cur_stmts.append(obj)
            if started:
                blocks.append((cur_lbl, cur_stmts))

            # Split blocks on setjmp so each setjmp has a resume label
            if has_sj:
                new_blocks: List[Tuple[int, List[Node]]] = []
                next_synth = 900000
                for lbl, stmts in blocks:
                    part: List[Node] = []
                    cur_b_lbl = lbl
                    for st in stmts:
                        m = match_setjmp_stmt(st)
                        if m is not None:
                            part.append(st)
                            new_blocks.append((cur_b_lbl, part))
                            next_synth += 1
                            cur_b_lbl = next_synth
                            part = []
                        else:
                            part.append(st)
                    new_blocks.append((cur_b_lbl, part))
                blocks = new_blocks

            if has_sj:
                out.append(f"{fp}_sj = {{}}")
            entry = blocks[0][0] if blocks else fn.ret_lbl
            out.append(f"{fp}pc = {entry}")
            out.append(f"{fp}while True:")
            if has_sj:
                out.append(f"{fp}    try:")
                bp = fp + "        "
            else:
                bp = fp + "    "

            for bi, (lbl, stmts) in enumerate(blocks):
                kw = "if" if bi == 0 else "elif"
                out.append(f"{bp}{kw} pc == {lbl}:")
                sp = bp + "    "
                next_lbl = blocks[bi + 1][0] if bi + 1 < len(blocks) else None
                terminated = False

                if lbl == fn.ret_lbl and not stmts:
                    out.append(f"{sp}return a0")
                    terminated = True
                else:
                    for st in stmts:
                        m = match_setjmp_stmt(st) if has_sj else None
                        if m is not None:
                            lhs, buf_node = m
                            sid = sj_id
                            sj_id += 1
                            sj_lhs_list.append((sid, lhs))
                            resume_lbl = next_lbl if next_lbl is not None else fn.ret_lbl
                            buf_expr = self._emit_expr(buf_node, buf_node.ty)
                            out.append(f"{sp}_sj[int({buf_expr})] = ({resume_lbl}, SP, {sid})")
                            if lhs is not None:
                                self._emit_sj_assign(lhs, "0", sp, out)
                            out.append(f"{sp}pc = {resume_lbl}")
                            out.append(f"{sp}continue")
                            terminated = True
                            break
                        if self._emit_stmt(st, sp, out, in_dispatch=True):
                            terminated = True
                            break

                    if not terminated:
                        if lbl == fn.ret_lbl or next_lbl is None:
                            out.append(f"{sp}return a0")
                        else:
                            out.append(f"{sp}pc = {next_lbl}")

            if has_sj:
                ep = fp + "    "
                out.append(f"{ep}except _LongJmp as _lj:")
                out.append(f"{ep}    _sje = _sj.get(_lj.buf)")
                out.append(f"{ep}    if _sje is None: raise")
                out.append(f"{ep}    pc = _sje[0]")
                out.append(f"{ep}    SP = _sje[1]")
                first_sj = True
                for sid, lhs in sj_lhs_list:
                    if lhs is None:
                        continue
                    kw = "if" if first_sj else "elif"
                    first_sj = False
                    out.append(f"{ep}    {kw} _sje[2] == {sid}:")
                    self._emit_sj_assign(lhs, "_lj.val", ep + "        ", out)
                out.append(f"{ep}    continue")

        if hasframe:
            out.append("    finally:")
            if heapframe:
                out.append("        _free(_hf)")
            else:
                out.append("        if _hf:")
                out.append("            _free(_hf)")
                out.append("        else:")
                out.append("            SP = _sp0")

    def materialize(self) -> str:
        self._parse_all()
        self._measure_statics()

        out: List[str] = [RUNTIME_HEADER]

        for fn in self.funcs:
            self._emit_func(fn, out)

        sp_init = (self.static_end + 63) & ~63
        out.append("\n# --- static data & hybrid stack ---")
        out.append(f"SP = {sp_init}")
        out.append(f"HP = SP + {FAST_STACK_BYTES}")
        out.append("_reserve(HP)")
        out.append("_heap.set_brk(HP)")
        self._emit_statics(out)

        ftab_entries = ["None"] + self.deffn + self.extfn
        out.append(f"_FTAB = [{', '.join(ftab_entries)}]")

        if self.have_main:
            out.append("\nif __name__ == '__main__':")
            out.append("    try:")
            if self.main_np > 0:
                out.append("        _argc, _argvp = _mkargv(_sys.argv)")
                args = ["_argc" if i == 0 else ("_argvp" if i == 1 else "0") for i in range(self.main_np)]
                out.append(f"        _r = _main({', '.join(args)})")
            else:
                out.append("        _r = _main()")
            out.append("    finally:")
            out.append("        _io.close_files()")
            out.append("    if _os.environ.get('PCC_ECHO_RESULT'):")
            out.append("        print(_r, file=_sys.stderr)")
            out.append("    _sys.exit(_r & 0xffffffff)")

        return "\n".join(out) + "\n"


def materialize_pccir(text: str) -> str:
    """Materialize textual .pccir into standalone Python source using LibPy."""
    return PccirMaterializer(text).materialize()


def materialize_elf(raw: bytes) -> str:
    """Decode ELF64 .pccir section and materialize into standalone Python source."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from elf_ir import read_elf64_sections, decode_pccir_section

    secs = read_elf64_sections(raw)
    if ".pccir" not in secs:
        raise ValueError("ELF file has no .pccir section")
    return materialize_pccir(decode_pccir_section(secs[".pccir"]))


def materialize_file(path: str) -> str:
    """Materialize either a .pccir text file or an ELF64 .o/exe with a .pccir section."""
    raw = open(path, "rb").read()
    if raw[:4] == b"\x7fELF":
        return materialize_elf(raw)
    return materialize_pccir(raw.decode("utf-8"))


def main() -> None:
    if len(sys.argv) > 1:
        py_src = materialize_file(sys.argv[1])
    else:
        py_src = materialize_pccir(sys.stdin.read())
    if len(sys.argv) > 2:
        open(sys.argv[2], "w", encoding="utf-8").write(py_src)
    else:
        sys.stdout.write(py_src)


if __name__ == "__main__":
    main()
