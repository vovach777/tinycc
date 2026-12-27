#!/usr/bin/env python3
"""pymat: materializer of pygen IR (py-tcc output) into Python.

Reads a linked ELF64 (exe) whose code section holds pygen IR text (see the
header of py-gen.c and docs/PYGEN.md), rebuilds expression trees and writes a
Python module.

    pymat.py a.out -o a.py       # module with a __main__ runner calling main()

Stage 1 of docs/PYGEN.md: straight-line functions, locals as Python
variables, integer arithmetic.  Control flow, memory, calls and floats come
in later stages; unsupported IR is rejected with the stage number.
"""

import ast
import bisect
import builtins
import copy
import keyword
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pyalign  # noqa: E402
import pygoto  # noqa: E402
import pytask  # noqa: E402
import pyinline  # noqa: E402
import pyopt  # noqa: E402
from pyalign import Align  # noqa: E402

if sys.version_info < (3, 13):
    sys.exit("pymat: Python 3.13+ required (py313-cpython-libpy)")

EM_PYGEN = 0x5059
SHF_TLS = 0x400
SHF_EXECINSTR = 0x4

INT_TYPES = {
    "i8": (8, True), "u8": (8, False), "i16": (16, True), "u16": (16, False),
    "i32": (32, True), "u32": (32, False), "i64": (64, True), "u64": (64, False),
}
FLOAT_TYPES = ("f32", "f64")
C_NAMES = {"i8": "signed char", "u8": "unsigned char", "i16": "short", "u16": "unsigned short",
           "i32": "int", "u32": "unsigned int", "i64": "long", "u64": "unsigned long"}


MARKERS = (".switch", ".swdisp", ".endswitch", ".goto", ".noreturn")


class PymatError(Exception):
    pass


def unsupported(what, stage):
    raise PymatError(f"{what} is not materialized yet (docs/PYGEN.md, stage {stage})")


# ---------------------------------------------------------------- ELF

def read_elf(data):
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise PymatError("not a little-endian ELF64 file")
    e_type, e_machine = struct.unpack_from("<HH", data, 16)
    if e_machine != EM_PYGEN:
        raise PymatError(f"e_machine 0x{e_machine:x} is not pygen (0x{EM_PYGEN:x})")
    e_entry, _, e_shoff = struct.unpack_from("<QQQ", data, 24)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    secs = []
    for i in range(e_shnum):
        (name, typ, flags, addr, off, size, link, info, align, entsize) = \
            struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize)
        secs.append(dict(name=name, type=typ, flags=flags, addr=addr, off=off, size=size,
                         link=link))
    strtab = secs[e_shstrndx]
    for s in secs:
        raw = data[strtab["off"] + s["name"]:]
        s["name"] = raw[:raw.index(b"\0")].decode()
    syms = []
    for s in secs:
        if s["type"] != 2:                      # SHT_SYMTAB
            continue
        names = secs[s["link"]]
        for k in range(s["size"] // 24):
            st_name, st_info, _, st_shndx, st_value, st_size = \
                struct.unpack_from("<IBBHQQ", data, s["off"] + k * 24)
            raw = data[names["off"] + st_name:]
            nm = raw[:raw.index(b"\0")].decode()
            if nm and st_shndx and st_shndx < len(secs):
                syms.append(dict(name=nm, value=st_value, bind=st_info >> 4,
                                 type=st_info & 15, sec=secs[st_shndx]["name"]))
    return dict(type=e_type, entry=e_entry, sections=secs, syms=syms, data=data)


# ---------------------------------------------------------------- LibPy intrinsics

LIBPY = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "lib", "py"))


class LibPy:
    """The intrinsics of LibPy's memory, read from its source (AST): the
    materializer substitutes their bodies and never knows the memory layout."""

    def __init__(self, root):
        self.root = root
        tree = ast.parse(self.source("memops.py"), "memops.py")
        self.ops = {}
        for fn in tree.body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            for d in fn.decorator_list:
                if isinstance(d, ast.Call) and getattr(d.func, "id", "") == "intrinsic":
                    op = d.args[0].value
                    mode = "inline"
                    for kw in d.keywords:
                        if kw.arg == "mode":
                            mode = kw.value.value
                    self.ops[op] = (fn, mode)

    def source(self, module):
        try:
            if self.root is None:       # the libpy of this process (in a .pyz)
                import pkgutil
                return pkgutil.get_data("libpy", module).decode()
            with open(os.path.join(self.root, "libpy", module)) as fp:
                return fp.read()
        except OSError as e:
            raise PymatError(f"LibPy not found: {e}")

    def use(self, op, args, stmt=False):
        """Expression (or statement) for intrinsic `op` applied to args."""
        import copy
        if op not in self.ops:
            raise PymatError(f"LibPy has no intrinsic {op}")
        fn, mode = self.ops[op]
        params = [p.arg for p in fn.args.args]
        body = [b for b in fn.body if not (isinstance(b, ast.Expr) and
                                           isinstance(b.value, ast.Constant))]
        if mode == "inline" and len(body) == 1:
            sub = dict(zip(params, args))

            class Subst(ast.NodeTransformer):
                def visit_Name(self, node):
                    if node.id in sub:
                        return copy.deepcopy(sub[node.id])
                    return node
            b = Subst().visit(copy.deepcopy(body[0]))
            if isinstance(b, ast.Return):
                return b.value if not stmt else ast.Expr(b.value)
            if stmt:
                return b
        call = ast.Call(ast.Attribute(name("_lp"), fn.name, ast.Load()), list(args), [])
        return ast.Expr(call) if stmt else call


# ---------------------------------------------------------------- IR parsing

TYPE_SIZE = {"i8": 1, "u8": 1, "i16": 2, "u16": 2, "i32": 4, "u32": 4, "i64": 8, "u64": 8,
             "f32": 4, "f64": 8}


class Insn:
    __slots__ = ("addr", "op", "ty", "args", "text", "target", "line", "volatile")

    def __init__(self, addr, op, ty, args, text, line=None):
        self.volatile = args[-1:] == ["volatile"]
        self.addr, self.op, self.ty, self.text = addr, op, ty, text
        self.args = args[:-1] if self.volatile else args
        self.line = line


class Func:
    def __init__(self, name, addr):
        self.name, self.addr = name, addr
        self.params = []        # [(slot, type)]
        self.sret = None
        self.frame = 0
        self.locals = []        # [(offset, size)] objects of the frame
        self.vlas = []          # slots with the address of a variable length array
        self.always_inline = False      # __attribute__((always_inline))
        self.vararg = False     # takes `...`: Python *_va
        self.lines = set()      # addresses of every line (a jump may land on a marker)
        self.file = None        # source position of the function (.file / .line)
        self.line = None
        self.body = []          # [Insn]


def parse_ir(text_bytes, base):
    funcs, cur = [], None
    pos = 0
    src_line = None
    for raw in text_bytes.split(b"\n"):
        addr = base + pos
        pos += len(raw) + 1
        code = raw.lstrip(b"\0")
        if len(code) != len(raw):       # the linker aligns the .text of every object file
            addr += len(raw) - len(code)
            if cur or (code and not code.startswith(b".func ")):
                raise PymatError(f"padding inside a function at 0x{addr:x}")
        line = code.decode().strip()
        if not line:
            continue
        head, _, rest = line.partition(" ")
        args = [a.strip() for a in rest.split(",")] if rest else []
        if head == ".func":
            name, *marks = rest.split()
            cur = Func(name, addr)
            cur.always_inline = "always_inline" in marks
            funcs.append(cur)
            src_line = None
            continue
        if cur is None:
            raise PymatError(f"IR outside a function at 0x{addr:x}: {line}")
        cur.lines.add(addr)
        if head == ".param":
            slot, ty = rest.split()
            cur.params.append((slot, ty))
        elif head == ".vararg":
            cur.vararg = True
        elif head == ".file":
            cur.file = cur.file or rest
        elif head == ".line":
            src_line = int(rest)
            if cur.line is None:
                cur.line = src_line
        elif head == ".end":
            cur.frame = int(rest)
            cur = None
        elif head == ".local":
            off, size = rest.split()
            cur.locals.append((int(off[1:]), int(size)))
        elif head == ".vla":
            cur.vlas.append(line.split()[1])
        elif head in MARKERS:
            cur.body.append(Insn(addr, head, "", [], line, src_line))
        else:
            op, _, ty = head.partition(".")
            cur.body.append(Insn(addr, op, ty, args, line, src_line))
    return funcs


# ---------------------------------------------------------------- values

class Val:
    """An expression: its AST, the type it is known to be normalized to
    (None = unnormalized), and what it reads (for reordering checks)."""
    __slots__ = ("node", "norm", "reads")

    def __init__(self, node, norm=None, reads=frozenset()):
        self.node, self.norm, self.reads = node, norm, reads


def const(v):
    return ast.Constant(v)


def f32(x):
    """x rounded to binary32 (round to nearest even; out of range gives inf)."""
    return struct.unpack("<f", struct.pack("<f", x))[0] if abs(x) < 3.4e38 or x != x \
        else __import__("array").array("f", [x])[0]


def float_node(f):
    if f != f:                          # a NaN keeps its sign and payload
        return ast.Call(name("_fbits"), [const(struct.unpack("<Q", struct.pack("<d", f))[0])], [])
    return const(f)


def float_const(bits):
    """#f:<hex> of the IR: 8 digits binary32, 16 digits binary64 (exact values)."""
    b = int(bits, 16)
    f = struct.unpack("<f", b.to_bytes(4, "little"))[0] if len(bits) == 8 else \
        struct.unpack("<d", b.to_bytes(8, "little"))[0]
    return Val(float_node(f), None, frozenset())


def name(n, store=False):
    return ast.Name(n, ast.Store() if store else ast.Load())


def binop(a, op, b):
    return ast.BinOp(a, op, b)


def norm_node(node, ty):
    """x -> value of type ty (two's complement wrap), plain Python ints."""
    bits, signed = INT_TYPES[ty]
    mask = (1 << bits) - 1
    if isinstance(node, ast.Constant):
        v = node.value & mask
        if signed and v >> (bits - 1):
            v -= 1 << bits
        return const(v)
    masked = binop(node, ast.BitAnd(), const(mask))
    if not signed:
        return masked
    half = 1 << (bits - 1)
    # ((x + half) & mask) - half
    return binop(binop(binop(node, ast.Add(), const(half)), ast.BitAnd(), const(mask)),
                 ast.Sub(), const(half))


def as_type(v, ty):
    """Use value v where a normalized ty is needed."""
    if ty in FLOAT_TYPES:
        if v.norm == "f32r":            # an f32 operation computed in double: round it
            return ast.Call(name("_f32"), [v.node], [])
        return v.node
    if v.norm == ty or v.norm == "bool":     # compare results are 0/1
        return v.node
        return v.node
    if v.norm is not None and ty in INT_TYPES:
        # already normalized to a type whose range fits ty
        b0, s0 = INT_TYPES[v.norm]
        b1, s1 = INT_TYPES[ty]
        if s0 == s1 and b0 <= b1 or (not s0 and s1 and b0 < b1):
            return v.node
    return norm_node(v.node, ty)


def wtype(width, signed):
    return ("i" if signed else "u") + str(width)


# ---------------------------------------------------------------- function translation

SIGNED_OPS = {"div": True, "mod": True, "sar": True, "lt": True, "le": True,
              "gt": True, "ge": True, "udiv": False, "umod": False, "shr": False,
              "ult": False, "ule": False, "ugt": False, "uge": False}
CMP_OPS = {"eq": ast.Eq, "ne": ast.NotEq, "lt": ast.Lt, "le": ast.LtE, "gt": ast.Gt,
           "ge": ast.GtE, "ult": ast.Lt, "ule": ast.LtE, "ugt": ast.Gt, "uge": ast.GtE}
WRAP_OPS = {"add": ast.Add, "sub": ast.Sub, "mul": ast.Mult, "and": ast.BitAnd,
            "or": ast.BitOr, "xor": ast.BitXor}


def slot_var(slot):
    off = int(slot[1:])
    return f"v{-off}" if off < 0 else f"vp{off}"


class Block:
    def __init__(self, idx, start, end):
        self.idx, self.start, self.end = idx, start, end
        self.succ, self.preds = [], []
        self.term = "fall"
        self.switch = False


class Ctx:
    """A structured region: its entry, which blocks belong to it, and the
    blocks that are left by a fixed statement (continue/break/assignment)."""
    def __init__(self, entry, inside, header=None, switch_block=None):
        self.entry, self.inside = entry, inside
        self.header, self.switch_block = header, switch_block
        self.special = {}
        self.escape = None
        self.pdom = None
        self.falls = False          # special statements do not jump (switch dispatch)
        self.edges = {}


class FuncGen(Align):
    def __init__(self, f, helpers, lp=None, prog=None, opts=None):
        self.f = f
        self.opts = opts or Options()
        self.sanitize = self.opts.sanitize
        self.ver_mode = {}
        self.versioned = set()
        self.flag_of = {}
        self.flags_at = {}
        self.acc_dec = {}
        self.prog = prog
        self.call_args = {}
        self.lp = lp
        self.helpers = helpers
        self.stmts = []
        self.regs = {}          # reg name -> pending Val (not yet emitted)
        self.uses = {}          # (reg, def index) -> number of uses
        self.slot_types = {}
        self.prepared = False

    # register def/use bookkeeping: a def is inlined into its single use when
    # nothing between them writes what it reads
    def count_uses(self):
        cur = {}
        counts = {}
        for i, ins in enumerate(self.f.body):
            for a in self.src_operands(ins):
                if a in cur:
                    counts[cur[a]] = counts.get(cur[a], 0) + 1
            d = self.dst(ins)
            if d:
                cur[d] = i
        self.def_uses = counts

    @staticmethod
    def dst(ins):
        if ins.op in ("st", "ret", "jmp", "bnz", "bz", "copy", "arg") or ins.op in MARKERS:
            return None
        return ins.args[0] if ins.args and ins.args[0] != "sp" else None

    @staticmethod
    def regs_in(arg):
        arg = arg.strip("[]")
        return [arg] if arg.startswith("r") else []

    def src_operands(self, ins):
        out = []
        if ins.op == "st":
            out += self.regs_in(ins.args[0]) + self.regs_in(ins.args[1])
        elif ins.op == "ret":
            out += self.regs_in(ins.args[0]) if ins.args else []
        elif ins.op in ("bnz", "bz"):
            out += self.regs_in(ins.args[0])
        elif ins.op == "jmp" or ins.op in MARKERS:
            pass
        elif ins.op == "copy":
            out += self.regs_in(ins.args[0]) + self.regs_in(ins.args[1])
        elif ins.op == "claim":
            out += self.regs_in(ins.args[0])
        else:
            for a in ins.args[1:]:
                out += self.regs_in(a)
        return out

    def check_vla_jumps(self):
        """A jump into the scope of a variable length array (C11 6.8.6.1p1, 6.8.4.2p2): tcc
        accepts it.  The slot with the array's address must be filled whatever way control
        came to a use of it.  Forward dataflow: the slots that hold a saved stack pointer,
        in the order they were filled; leaving a scope drops the ones after its own."""
        body = self.f.body
        vla = {f"[{slot}]" for slot in self.f.vlas}
        if not vla:
            return

        def step(st, k):
            b = self.blocks[k]
            for i in range(b.start, b.end):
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
            for t in self.blocks[k].succ:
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
                raise PymatError(f"{self.where(bad.line)}: jump into the scope of a variable "
                                 f"length array ({self.f.name}; C11 6.8.6.1p1, 6.8.4.2p2)")

    def operand(self, a):
        if a.startswith("r"):
            v = self.regs.pop(a, None)
            if v is None:               # defined in another block: its variable
                v = f"_{a}"
            if isinstance(v, str):      # materialized into a variable
                self.regs[a] = v
                return Val(name(v), self.var_norm.get(v), frozenset([v]))
            return v
        if a.startswith("#f:"):
            return float_const(a[3:])
        if a.startswith("#"):
            n = int(a[1:])
            return Val(const(n), None, frozenset())
        if a == "sp":                   # only stored into a slot, at once
            return Val(name(self.sp_var), "u64", frozenset())
        if a.startswith("$"):
            unsupported("symbol addresses", 4)
        raise PymatError(f"{self.f.name}: bad operand {a}")

    def flush_reads(self, written):
        """A write to `written` is about to happen: materialize pending
        register values that read it, so they see the old value."""
        for r, v in list(self.regs.items()):
            if isinstance(v, Val) and written in v.reads:
                self.materialize(r, v)
        for k, v in self.call_args.items():     # arguments of the call to come
            if written in v.reads:
                self.stmts.append(ast.Assign([name(f"_a{k}", True)], v.node))
                self.call_args[k] = Val(name(f"_a{k}"))

    def materialize(self, r, v):
        var = f"_{r}"
        if isinstance(self.regs.get(r), Val):
            del self.regs[r]            # overwritten: its old value is dead or being emitted
        self.flush_reads(var)
        if v.norm == "f32r" and not self.opts.fast_float:
            v = Val(as_type(v, "f32"), "f32", v.reads)
        self.stmts.append(ast.Assign([name(var, True)], v.node))
        self.var_norm[var] = v.norm
        self.regs[r] = var

    def define(self, idx, r, v):
        uses, escapes = self.def_info.get(idx, (0, False))
        if uses == 1 and not escapes:
            self.regs[r] = v            # inlined into its single use
        elif uses or escapes:
            self.materialize(r, v)
        else:
            self.regs.pop(r, None)      # dead value (IR values have no side effects)

    # ------------------------------------------------------------ CFG

    @staticmethod
    def jump_target(ins):
        at = ins.text.index("@")
        rel = int(ins.text[at + 1:at + 9], 16)
        if rel >= 0x80000000:
            rel -= 1 << 32
        return ins.addr + at + 1 + rel

    def build_cfg(self):
        body = self.f.body
        import bisect
        by_addr = {ins.addr: i for i, ins in enumerate(body)}
        addrs = [ins.addr for ins in body]
        leaders = {0}
        for i, ins in enumerate(body):
            if ins.op in ("jmp", "bnz", "bz"):
                t = self.jump_target(ins)
                if t not in by_addr and t not in self.f.lines:
                    raise PymatError(f"{self.f.name}: jump to 0x{t:x} lands inside a line")
                # a marker line (.local) is no instruction: the next one is the target
                ins.target = by_addr.get(t, bisect.bisect_left(addrs, t))
                leaders.add(ins.target)
                leaders.add(i + 1)
            elif ins.op in ("ret", ".noreturn") or i in self.sj_sites:
                leaders.add(i + 1)          # a setjmp call: its return is a resume point
            elif ins.op in (".switch", ".swdisp", ".endswitch"):
                leaders.add(i)
        starts = sorted(x for x in leaders if x < len(body))
        self.leader_set = set(starts)
        self.blocks = []
        self.block_of = {}
        for k, st in enumerate(starts):
            en = starts[k + 1] if k + 1 < len(starts) else len(body)
            blk = Block(k, st, en)
            self.blocks.append(blk)
            for i in range(st, en):
                self.block_of[i] = k
        for blk in self.blocks:
            last = body[blk.end - 1] if blk.end > blk.start else None
            nxt = blk.idx + 1 if blk.idx + 1 < len(self.blocks) else None
            if last is not None and last.op == "jmp":
                blk.term, blk.succ = "jmp", [self.block_of[last.target]]
            elif last is not None and last.op in ("bnz", "bz"):
                blk.term = "br"
                blk.succ = [self.block_of[last.target], nxt]   # taken, fallthrough
            elif last is not None and last.op in ("ret", ".noreturn"):
                blk.term, blk.succ = "ret", []      # after .noreturn: no way on
            else:
                blk.term, blk.succ = "fall", [nxt] if nxt is not None else []
            blk.switch = any(body[i].op == ".switch" for i in range(blk.start, blk.end))
        # thread jumps through blocks that are a bare `jmp` (break/continue
        # trampolines), so loops and branches see their real targets
        def bare(k):
            b = self.blocks[k]
            return b.term == "jmp" and all(body[i].op in ("jmp", ".goto")
                                           for i in range(b.start, b.end))
        def final(t):
            seen = set()
            while t is not None and bare(t) and t not in seen:
                seen.add(t)
                t = self.blocks[t].succ[0]
            return t
        # case entries must stay where the dispatch points (a `case X: continue;`
        # entry is itself a bare jump)
        in_disp, disp_blocks = False, set()
        for blk in self.blocks:
            ops = [body[i].op for i in range(blk.start, blk.end)]
            if ".swdisp" in ops:
                in_disp = True
            if ".endswitch" in ops:
                in_disp = False
            if in_disp:
                disp_blocks.add(blk.idx)
        for blk in self.blocks:
            if blk.idx not in disp_blocks:
                blk.succ = [final(t) for t in blk.succ]
        for blk in self.blocks:
            for t in blk.succ:
                if t is not None:
                    self.blocks[t].preds.append(blk.idx)

    def liveness(self):
        body = self.f.body
        for blk in self.blocks:
            use, defs = set(), set()
            for i in range(blk.start, blk.end):
                ins = body[i]
                for r in self.src_operands(ins):
                    if r not in defs:
                        use.add(r)
                d = self.dst(ins)
                if d and d.startswith("r"):
                    defs.add(d)
            blk.use, blk.defs = use, defs
            blk.live_in, blk.live_out = set(), set()
        changed = True
        while changed:
            changed = False
            for blk in reversed(self.blocks):
                out = set()
                for t in blk.succ:
                    out |= self.blocks[t].live_in
                inn = blk.use | (out - blk.defs)
                if out != blk.live_out or inn != blk.live_in:
                    blk.live_out, blk.live_in = out, inn
                    changed = True
        # per definition: in-block uses before redefinition, and whether it escapes
        self.def_info = {}
        for blk in self.blocks:
            for i in range(blk.start, blk.end):
                d = self.dst(body[i])
                if not (d and d.startswith("r")):
                    continue
                uses, redefined = 0, False
                for j in range(i + 1, blk.end):
                    uses += self.src_operands(body[j]).count(d)
                    if self.dst(body[j]) == d:
                        redefined = True
                        break
                self.def_info[i] = (uses, not redefined and d in blk.live_out)

    def find_loops(self):
        """Natural loops from DFS back edges: header -> body set."""
        n = len(self.blocks)
        state = [0] * n          # 0 new, 1 on stack, 2 done
        back = []
        stack = [(0, 0)]
        state[0] = 1
        while stack:
            u, k = stack.pop()
            succ = self.blocks[u].succ
            if k < len(succ):
                stack.append((u, k + 1))
                v = succ[k]
                if state[v] == 0:
                    state[v] = 1
                    stack.append((v, 0))
                elif state[v] == 1:
                    back.append((u, v))
            else:
                state[u] = 2
        self.loops = {}
        for u, h in back:
            body = self.loops.setdefault(h, {h})
            work = [u]
            while work:
                x = work.pop()
                if x not in body:
                    body.add(x)
                    work += self.blocks[x].preds
        self.loop_exit = {}
        live, work = set(), [0]
        while work:
            k = work.pop()
            if k is not None and k not in live:
                live.add(k)
                work += self.blocks[k].succ
        for h, body in self.loops.items():
            follow, reg = self.loop_follow(h, body, live)
            body |= reg
            self.loop_exit[h] = follow

    def loop_follow(self, h, body, live):
        """Where control goes on after the loop, and the blocks between the loop and
        that point: `{ work; break; }` never comes back to the header, so its blocks are
        not in the natural loop, but they are structured inside it (work, then Break).
        A candidate is valid when the region cut off by it is entered only from the loop
        and leaves only to it (or returns), and when it is not inside a `switch` of the
        loop (its `default: break;` block); the smallest region wins.  No candidate:
        every way out of the loop ends in returns."""
        exits = self.loop_exits(body)
        if not exits or len(exits) == 1 and not self.in_switch_of(min(exits), body):
            return next(iter(exits), None), set()
        order, seen, work = [], set(exits), sorted(exits)
        while work:                             # candidates, nearest first
            k = work.pop(0)
            order.append(k)
            for t in self.blocks[k].succ:
                if t is not None and t not in seen and t not in body and not self.returns(t):
                    seen.add(t)
                    work.append(t)
        best = None
        for f in order:
            reg = self.loop_region(h, body, live, exits, f, best and len(best[1]))
            if reg is not None and (best is None or len(reg) < len(best[1])) and \
                    not self.in_switch_of(f, body | reg):
                best = (f, reg)
                if not reg:
                    break
        if best is None:
            reg = self.loop_region(h, body, live, exits, None)
            if reg is None:
                raise PymatError(f"{self.f.name}: loop at block {h} has {len(exits)} exits")
            best = (None, reg)
        return best

    def in_switch_of(self, k, region):
        """Block k lies between a `.switch` of the region and its break target."""
        return any(self.blocks[n].switch and n < k < self.switch_info(n)["exit"]
                   for n in region if n < k)

    def loop_region(self, h, body, live, exits, follow, limit=None):
        """Blocks reachable from the loop's exits without passing `follow`, or None
        when they are not a region of the loop alone."""
        reg, work = set(), [t for t in exits if t != follow]
        while work:
            k = work.pop()
            if k is None or k == follow or k in reg or k in body or self.returns(k):
                continue
            reg.add(k)
            if limit is not None and len(reg) >= limit:
                return None
            work += self.blocks[k].succ
        for k in reg:
            if any(p in live and p not in body and p not in reg for p in self.blocks[k].preds):
                return None
        return reg

    def loop_exits(self, body):
        exits = set()
        for x in body:
            for t in self.blocks[x].succ:
                if t is not None and t not in body and not self.returns(t):
                    exits.add(t)
        return exits

    def reaches_out(self, k, region):
        """Block k has a successor outside region that is not a plain return."""
        return any(t is not None and t not in region and not self.returns(t)
                   for t in self.blocks[k].succ)

    def returns(self, k):
        """Block k leads straight (no branch, no construct) to a return."""
        seen = set()
        while k is not None and k not in seen:
            seen.add(k)
            b = self.blocks[k]
            if b.term == "ret":
                return True
            if b.term == "br" or b.switch or k in getattr(self, "loops", {}):
                return False
            k = b.succ[0] if b.succ else None
        return False

    def emit_return_path(self, k):
        out = []
        while True:
            code, _ = self.block_code(k)
            out += code
            b = self.blocks[k]
            if b.term == "ret":
                return out
            k = b.succ[0]

    # ------------------------------------------------------------ block code

    def block_code(self, k):
        """Statements of block k (without its terminating jump) and, for a
        conditional branch, the condition as (Val, branch-if-nonzero)."""
        blk = self.blocks[k]
        body = self.f.body
        saved, self.stmts = self.stmts, []
        self.regs = {}
        self.var_norm = dict(self.slot_norm)
        cond = None
        for i in range(blk.start, blk.end):
            ins = body[i]
            if ins.op == ".noreturn":           # coming back is UB (C11 6.7.4p8)
                self.helpers.add("_noreturn_trap")
                self.stmts.append(ast.Expr(ast.Call(name("_noreturn_trap"),
                                                    [ast.Constant(self.f.name)], [])))
                continue
            if ins.op in MARKERS or ins.op == "jmp":
                continue
            if ins.op in ("bnz", "bz"):
                cond = (self.operand(ins.args[0]), ins.op == "bnz")
                continue
            self.insn(i, ins)
        out, self.stmts = self.stmts, saved
        return out, cond

    # ------------------------------------------------------------ structuring

    def construct_exit(self, n, ctx):
        """If block n starts a construct nested in ctx (loop, switch), the
        block where control continues after it; else None."""
        if n in self.loops and n != ctx.header:
            return ("loop", self.loop_exit[n])
        if self.blocks[n].switch and n != ctx.switch_block:
            return ("switch", self.switch_info(n)["exit"])
        return None

    def region_pdom(self, ctx):
        """Immediate post-dominators of the region graph of ctx."""
        if ctx.pdom is not None:
            return ctx.pdom
        SINK = -1
        succ = {}
        work = [ctx.entry]
        while work:
            n = work.pop()
            if n in succ:
                continue
            ce = self.construct_exit(n, ctx)
            if ce is not None:
                tg = [ce[1]] if ce[1] is not None else []
            else:
                tg = list(self.blocks[n].succ)
            out = []
            for t in tg:
                if t is None or (t in ctx.special and t != ctx.entry) or not ctx.inside(t):
                    out.append(SINK)
                else:
                    out.append(t)
                    work.append(t)
            succ[n] = out or [SINK]
        nodes = list(succ)
        pdom = {n: set(nodes) | {SINK} for n in nodes}
        pdom[SINK] = {SINK}
        changed = True
        while changed:
            changed = False
            for n in nodes:
                new = set.intersection(*[pdom[t] for t in succ[n]]) | {n}
                if new != pdom[n]:
                    pdom[n] = new
                    changed = True
        ipdom = {}
        for n in nodes:
            cand = pdom[n] - {n}
            best = None
            for c in cand:
                if all(o == c or o in pdom[c] for o in cand):
                    best = c
                    break
            ipdom[n] = best
        ctx.pdom = ipdom
        return ipdom

    def reach(self, k, cut, stop, ctx):
        """Blocks of the region reachable from k short of `cut`: (blocks, falls), falls if
        some path gets to `stop` or off the end of the function.  Other ways out are
        statements that jump: break, continue, return."""
        seen, work, falls = set(), [k], False
        while work:
            k = work.pop()
            if k == cut or k in seen:
                continue
            if k is None or k == stop:
                falls = True
                continue
            if k in ctx.special or not ctx.inside(k):
                continue
            seen.add(k)
            if k not in ctx.edges:
                ce = self.construct_exit(k, ctx)
                ctx.edges[k] = self.blocks[k].succ if ce is None else \
                    [ce[1]] if ce[1] is not None else []
            work += ctx.edges[k]
        return seen, falls

    def merge(self, n, yes, no, stop, ctx):
        """Where the two ways of a branch come together: the block after its `if`.  The
        post-dominator is that block when no way leaves by return, break or continue.
        One that does never comes back, so what the others share need not be written
        twice (`if (a) { if (b) return; } rest`: rest, 2**n in a row of them)."""
        m = self.region_pdom(ctx).get(n)
        m = None if m == -1 else m
        if ctx.falls:
            return m
        def shared(cut):
            a, fa = self.reach(yes, cut, stop, ctx)
            b, fb = self.reach(no, cut, stop, ctx)
            return {k for k in a & b if not self.short_return(k)}, fa or fb
        twice, falls = shared(m)
        if not twice and not (falls and m != stop):
            return m
        for c in sorted(twice if m is None else shared(None)[0]):
            again, f = shared(c)
            if not again and not f:
                return c
        return stop if falls and stop is not None else m

    def short_return(self, k):
        """A return that is as well written again as jumped to."""
        size = 0
        if not self.returns(k):
            return False
        while True:
            b = self.blocks[k]
            size += b.end - b.start
            if b.term == "ret":
                return size <= 16
            k = b.succ[0]

    def emit_seq(self, n, stop, ctx, first=False):
        out = []
        while True:
            if n is None or (n == stop and not first):
                return out
            if not first and n in ctx.special:
                return out + ctx.special[n]()
            if not first and not ctx.inside(n):
                if self.returns(n):
                    return out + self.emit_return_path(n)
                if ctx.escape is not None:
                    return out + ctx.escape(n)
                raise PymatError(f"{self.f.name}: jump out of a structured region (block {n})")
            first = False
            ce = self.construct_exit(n, ctx)
            if ce is not None:
                kind, ex = ce
                out += self.emit_loop(n, ctx) if kind == "loop" else self.emit_switch(n, ctx)
                if ex is None:
                    return out
                n = ex
                continue
            code, cond = self.block_code(n)
            out += code
            blk = self.blocks[n]
            if blk.term == "ret":
                return out
            if blk.term in ("fall", "jmp"):
                if not blk.succ:
                    return out
                n = blk.succ[0]
                continue
            taken, fall = blk.succ
            test, yes, no = self.short_circuit(n, cond, ctx)
            m = self.merge(n, yes, no, stop, ctx)
            then = self.emit_seq(yes, m, ctx) or [ast.Pass()]
            orelse = self.emit_seq(no, m, ctx)
            out.append(ast.If(test, then, orelse))
            if m is None:
                return out
            n = m

    def short_circuit(self, n, cond, ctx):
        """Fold the condition blocks that tcc chains for && and || behind the
        branch of block n into one test: (test, yes-block, no-block)."""
        return self.fold_condition(n, cond, ctx)[:3]

    def fold_condition(self, n, cond, ctx):
        """The same, and the blocks that went into the test."""
        val, nz = cond
        taken, fall = self.blocks[n].succ
        yes, no = (taken, fall) if nz else (fall, taken)
        return self.fold(val.node, yes, no, frozenset({n}), ctx, {})

    def fold(self, test, yes, no, chain, ctx, memo, goal=None):
        """goal (is_and, block) is what an outer test needs from this one: stop as soon as
        it fits, or (a || b) && (c || d) is read as a || (b && (c || d)) and does not fold.
        None if it never fits.  memo: a tail that did not fit is tried by every outer
        level (2**n)."""
        while True:
            if goal and (no if goal[0] else yes) == goal[1]:
                return test, yes, no, chain
            for y, is_and in ((yes, True), (no, False)):
                if not self.pure_branch(y, chain, ctx):
                    continue
                want = is_and, no if is_and else yes
                key = y, chain, want
                if key not in memo:
                    code, (yv, ynz) = self.block_code(y)
                    ytest = self.embed(code, yv.node)
                    memo[key] = None
                    if ytest is not None:
                        yt, yf = self.blocks[y].succ
                        y_yes, y_no = (yt, yf) if ynz else (yf, yt)
                        memo[key] = self.fold(ytest, y_yes, y_no, chain | {y}, ctx, memo, want)
                if memo[key] is None:
                    continue
                ytest, y_yes, y_no, chain = memo[key]
                if is_and:
                    test, yes = self.bool_op(ast.And, test, ytest), y_yes
                else:
                    test, no = self.bool_op(ast.Or, test, ytest), y_no
                break
            else:
                return None if goal else (test, yes, no, chain)

    @staticmethod
    def bool_op(op, a, b):
        if isinstance(a, ast.BoolOp) and isinstance(a.op, op):
            return ast.BoolOp(op(), a.values + [b])
        return ast.BoolOp(op(), [a, b])

    @staticmethod
    def embed(code, test):
        """The statements of a condition block inside its test: `r = f(x)`, `r != 0` is
        `(r := f(x)) != 0`.  None if that would change the order of evaluation, or a
        statement is more than a register.  Without it the tail behind `a() && b()` is
        translated for both branches, 2**n in an else-if chain."""
        for s in reversed(code):
            if not (isinstance(s, ast.Assign) and len(s.targets) == 1
                    and isinstance(s.targets[0], ast.Name)):
                return None
            test, done = FuncGen.first_use(test, s.targets[0].id, s.value)
            if done is not True:
                return None
        return test

    @staticmethod
    def first_use(e, var, value):
        """Put (var := value) at the first use of var in e: (e, True), if nothing but
        constants, other locals and arithmetic that cannot trap is evaluated before it.
        (e, None): not used yet, go on; (e, False): no."""
        go = FuncGen.first_use
        if isinstance(e, ast.Name):
            return (ast.NamedExpr(name(var, True), value), True) if e.id == var else (e, None)
        if isinstance(e, ast.Constant):
            return e, None
        if isinstance(e, ast.Attribute):
            if isinstance(e.value, ast.Name) and e.value.id in ("_lp", "_c"):
                return e, None
            fields, pure = ["value"], False
        elif isinstance(e, ast.BinOp):
            fields = ["left", "right"]
            pure = isinstance(e.op, (ast.Add, ast.Sub, ast.Mult, ast.BitAnd, ast.BitOr, ast.BitXor))
        elif isinstance(e, ast.UnaryOp):
            fields, pure = ["operand"], True
        elif isinstance(e, ast.Compare):
            fields, pure = ["left", "comparators"], len(e.ops) == 1
        elif isinstance(e, ast.BoolOp):
            fields, pure = ["values"], False
        elif isinstance(e, ast.IfExp):
            fields, pure = ["test"], False
        elif isinstance(e, ast.Call) and not e.keywords:
            fields, pure = ["func", "args"], False
        elif isinstance(e, ast.Subscript):
            fields, pure = ["value", "slice"], False
        elif isinstance(e, ast.NamedExpr):
            fields, pure = ["value"], False
        else:
            return e, False
        for f in fields:
            old = getattr(e, f)
            items = old if isinstance(old, list) else [old]
            if isinstance(e, (ast.BoolOp, ast.Compare)):
                items = items[:1]                       # the rest may not be evaluated
            for i, x in enumerate(items):
                new, done = go(x, var, value)
                if done is None:
                    continue
                if done:
                    e = copy.copy(e)                    # nodes are shared
                    setattr(e, f, old[:i] + [new] + old[i + 1:] if isinstance(old, list) else new)
                return e, done
        return e, None if pure else False

    def pure_branch(self, y, chain, ctx):
        """Block y is a condition, with calls or without, reached only from the chain."""
        if y is None or y in ctx.special or not ctx.inside(y):
            return False
        b = self.blocks[y]
        if b.term != "br" or b.switch or y in self.loops:
            return False
        if any(p not in chain for p in b.preds):
            return False
        body = self.f.body
        return all(body[i].op not in ("st", "ret", "vastart", "copy")
                   for i in range(b.start, b.end))

    def emit_state_machine(self):
        """The heavy path for functions with goto and setjmp: pygoto lays the blocks out,
        with a state of `while True:` only for those that need one."""
        self.loops = {}
        self.layout = pygoto.Goto(self)
        body = self.f.body
        resume = {self.block_of[i + 1] for i in self.sj_sites if i + 1 < len(body)}
        code, machine, number = self.layout.run(resume)
        if not machine:
            return code
        if self.sj_sites:
            return self.setjmp_frame(code, number)
        return [ast.Assign([name("_st", True)], const(number[0])),
                ast.While(const(True), code, [])]

    def goto_ctx(self, reach, single):
        """The region for folding conditions; the entry and the blocks a longjmp comes back
        to stay blocks."""
        ctx = Ctx(0, lambda t: t in reach)
        ctx.special = dict.fromkeys(set(single) | {0})
        return ctx

    # ------------------------------------------------------------ setjmp / longjmp

    def setjmp_frame(self, disp, index):
        """A function with setjmp (ISO C 7.13): the state machine runs in a try; a
        longjmp to one of this activation's setjmp is a LongJmp exception that sets the
        state to the block after that setjmp, the stack pointer to the one saved there and
        the setjmp's value to the longjmp's.  Locals keep their values at the longjmp (the
        Python frame is the same), registers do not need to: none but the setjmp's value is
        live there (check_setjmp).  The activation stays registered while the function
        runs, so a longjmp into a function that has returned traps (LibPy cabi.longjmp)."""
        h = ast.parse(
            "_sja = _c.sj_enter()\n"
            "try:\n"
            "    _st = %d\n"
            "    while True:\n"
            "        try:\n"
            "            pass\n"
            "        except _c.LongJmp as _lj:\n"
            "            _st, _sp, _sjv = _c.sj_catch(_lj, _sja)\n"
            "finally:\n"
            "    _c.sj_leave(_sja)\n" % index[0]).body
        inner = h[1].body[1].body[0]
        inner.body = disp
        regs = {}
        for i in sorted(self.sj_sites):
            k = index.get(self.block_of[i + 1])
            if k is not None:                           # a setjmp nobody comes to
                regs.setdefault(self.f.body[i].args[0], []).append(k)
        handler = inner.handlers[0].body
        if self.sj_vla:
            # the arrays alive at the setjmp are still alive, or it is UB (7.13.2.1p2)
            self.helpers.add("_vla_jump")
            handler += ast.parse("_hs = _vla_jump(_hs, _vsj[_lj.buf])").body
        if len(regs) == 1:
            handler.append(ast.Assign([name(f"_{next(iter(regs))}", True)], name("_sjv")))
        else:
            for r, sts in regs.items():
                handler.append(ast.If(ast.Compare(name("_st"), [ast.In()],
                                                  [ast.Tuple([const(x) for x in sts], ast.Load())]),
                                      [ast.Assign([name(f"_{r}", True)], name("_sjv"))], []))
        self.prog.need_cabi = True
        return h

    def gen_setjmp(self, i, ins):
        """setjmp(env) itself: save (activation, resume state, stack pointer) in env; 0."""
        env = self.call_args.pop(0).node
        self.call_args = {}
        st = self.layout.resume(self.block_of[i + 1])
        self.flush_reads("mem")
        if self.sj_vla:
            self.stmts.append(ast.Assign([name("_env", True)], env))
            env = name("_env")
            self.helpers.add("_vla_back")
            self.stmts += ast.parse("if _hs and _hs[0] is None:\n"
                                    "    _hs = _vla_back(_hs, _hs[1])\n"
                                    "_vsj[_env] = _hs").body
        self.stmts.append(ast.Expr(ast.Call(ast.Attribute(name("_c"), "sj_save", ast.Load()),
                                            [env, name("_sja"), st, name("_sp")], [])))
        r = ins.args[0]
        self.stmts.append(ast.Assign([name(f"_{r}", True)], const(0)))
        self.var_norm[f"_{r}"] = "i32"
        self.regs[r] = f"_{r}"

    def check_setjmp(self, i):
        """ISO C 7.13.1.1: setjmp may only be a whole expression statement, or the
        controlling expression of if/switch/while/do/for, alone, under `!`, or compared
        with an integer constant.  Anything else is UB and a compile error here: values
        computed before the setjmp would be live across it, or its value would be stored,
        computed with or passed on."""
        body = self.f.body
        ins = body[i]
        where = f"{self.where(ins.line)}: setjmp"
        k = self.block_of.get(i + 1)
        live = (self.blocks[k].live_in if k is not None else set()) - {ins.args[0]}
        if live:
            raise PymatError(f"{where} inside an expression ({self.f.name}): ISO C 7.13.1.1 "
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
                srcs = self.src_operands(x)
                d = self.dst(x)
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
                            and other and other[0].startswith("#") and not other[0].startswith("#f"):
                        nflag.add(d)
                    elif x.op in ("bz", "bnz"):
                        pass
                    else:
                        raise PymatError(
                            f"{where} whose value is used by `{x.text.strip()}` "
                            f"({self.f.name}): ISO C 7.13.1.1 allows its value only as a "
                            f"controlling expression, alone, under `!` or compared with an "
                            f"integer constant (UB)")
                val, flag = frozenset(nval), frozenset(nflag)
                if x.op in ("jmp", "bz", "bnz", "ret") or j + 1 in self.leader_set:
                    blk = self.blocks[self.block_of[j]]
                    for t in blk.succ:
                        if t is not None:
                            work.append((self.blocks[t].start, val, flag))
                    break
                j += 1

    def emit_loop(self, h, outer):
        if h in self.versioned and h not in self.ver_mode:
            # one check before the loop; a fast copy without checks and a slow one
            out = []
            for mode in ("fast", "slow"):
                self.ver_mode[h] = mode
                out.append(self.emit_loop1(h, outer))
            del self.ver_mode[h]
            flags = [name(self.flag_of[g]) for g in self.ver_groups[h] if g in self.flag_of]
            test = flags[0] if len(flags) == 1 else ast.BoolOp(ast.And(), flags)
            return [ast.If(test, out[0], out[1])]
        stmts = self.emit_loop1(h, outer)
        self.loop_nodes[h] = sum(1 for _ in ast.walk(ast.Module(stmts, [])))
        return stmts

    def emit_loop1(self, h, outer):
        ex = self.loop_exit[h]
        body = self.loops[h]
        ctx = Ctx(h, lambda t: t in body, header=h)
        ctx.special = {h: lambda: [ast.Continue()]}
        if ex is not None:
            ctx.special[ex] = lambda: [ast.Break()]
        stmts = self.emit_seq(h, None, ctx, first=True)
        while stmts and isinstance(stmts[-1], ast.Continue):
            stmts.pop()
        return [ast.While(const(True), stmts or [ast.Pass()], [])]

    def switch_info(self, n):
        if n in self.switches:
            return self.switches[n]
        body = self.f.body
        blk = self.blocks[n]
        jmp = body[blk.end - 1]
        if jmp.op != "jmp":
            raise PymatError(f"{self.f.name}: .switch is not followed by its jump")
        disp = self.block_of[jmp.target]
        ex = min(self.block_of[i] for i in range(jmp.target, len(body))
                 if body[i].op == ".endswitch")
        entries = set()
        for k in range(disp, ex):
            for t in self.blocks[k].succ:
                if t is not None and not (disp <= t < ex):
                    entries.add(t)
        cases = sorted(t for t in entries if n < t < disp)
        info = {"disp": disp, "exit": ex, "cases": cases, "var": f"_sw{n}",
                "cont": f"_swc{n}", "used_cont": False}
        self.switches[n] = info
        return info

    def emit_switch(self, n, outer):
        info = self.switch_info(n)
        disp, ex, cases, var = info["disp"], info["exit"], info["cases"], info["var"]
        out, _ = self.block_code(n)                 # code before the entry jump
        # dispatch: a DAG whose exits are the case entries (their index) or the exit
        dctx = Ctx(disp, lambda t: disp <= t < ex)
        dctx.falls = True
        for k, c in enumerate(cases):
            dctx.special[c] = (lambda k=k: [ast.Assign([name(var, True)], const(k))])
        dctx.special[ex] = lambda: [ast.Assign([name(var, True)], const(len(cases)))]
        out += self.emit_seq(disp, None, dctx, first=True)
        # body: segments guarded by `if _sw <= k`, in a one-shot loop for break
        bctx = Ctx(None, lambda t: n < t < disp, switch_block=n)
        bctx.special[ex] = lambda: [ast.Break()]
        # leaving the switch elsewhere (continue of the enclosing loop): remember
        # where, break out, and go there after the switch
        escapes = []
        def escape(t):
            if t not in escapes:
                escapes.append(t)
            return [ast.Assign([name(info["cont"], True)], const(escapes.index(t) + 1)), ast.Break()]
        bctx.escape = escape
        loop = []
        for k, c in enumerate(cases):
            stop = cases[k + 1] if k + 1 < len(cases) else None
            bctx.entry, bctx.pdom = c, None
            seg = self.emit_seq(c, stop, bctx, first=True) or [ast.Pass()]
            loop.append(ast.If(ast.Compare(name(var), [ast.LtE()], [const(k)]), seg, []))
        loop.append(ast.Break())
        if escapes:
            out.append(ast.Assign([name(info["cont"], True)], const(0)))
        out.append(ast.While(const(True), loop, []))
        for k, t in enumerate(escapes):
            go = self.emit_seq(t, None, outer) or [ast.Pass()]
            out.append(ast.If(ast.Compare(name(info["cont"]), [ast.Eq()], [const(k + 1)]), go, []))
        return out

    def prepare(self):
        """What the facts of a function stand on: its blocks and which slots live in memory."""
        f = self.f
        if self.prepared:
            return
        self.prepared = True
        self.sj_sites = {i for i, ins in enumerate(f.body) if ins.op == "call"
                         and ins.args[1].startswith("$")
                         and self.prog.cabi.get(int(ins.args[1][1:], 16)) in SETJMP}
        self.alloca_sites = {i for i, ins in enumerate(f.body) if ins.op == "call"
                             and ins.args[1].startswith("$")
                             and self.prog.cabi.get(int(ins.args[1][1:], 16)) == "alloca"}
        self.heavy = any(ins.op == ".goto" for ins in f.body) or bool(self.sj_sites)
        self.build_cfg()
        # frame objects whose address is taken live in memory
        taken = {int(ins.args[1][1:]) for ins in f.body
                 if ins.op == "addr" and ins.args[1].startswith("L")}
        # tcc reuses frame slots across scopes: one object per (offset, size)
        objects = sorted(set(f.locals + [(int(slot[1:]), 8) for slot, _ in f.params]))
        self.slot_acc = {}                  # offset -> {(size, is store)}
        kinds = {}                          # offset -> {accessed as a float?}
        for ins in f.body:
            if ins.op in ("ld", "st"):
                ref = (ins.args[1] if ins.op == "ld" else ins.args[0]).strip("[]")
                if ref.startswith("L"):
                    self.slot_acc.setdefault(int(ref[1:]), set()).add(
                        (TYPE_SIZE[ins.ty], ins.op == "st"))
                    kinds.setdefault(int(ref[1:]), set()).add(ins.ty in FLOAT_TYPES)
        for slot, ty in f.params:
            kinds.setdefault(int(slot[1:]), set()).add(ty in FLOAT_TYPES)
        # float and integer in one place (a union): a Python variable would hold the
        # value of the wrong type, memory holds the bits
        self.slot_punned = {o for o, k in kinds.items() if len(k) > 1}
        taken_s = sorted(taken)
        self.mem_objects = [(o, o + n) for o, n in objects
                            if bisect.bisect_left(taken_s, o) < bisect.bisect_left(taken_s, o + n)
                            or self.overlapped(o, n)]
        self.frame_spans = []               # the same, merged and in order, for in_frame
        for lo, hi in sorted(self.mem_objects):
            if self.frame_spans and lo <= self.frame_spans[-1][1]:
                self.frame_spans[-1][1] = max(hi, self.frame_spans[-1][1])
            else:
                self.frame_spans.append([lo, hi])
        # the frame holds these and nothing else; a piece keeps its place modulo 16
        self.frame_to, at = [], 0           # what to add to an offset of the piece
        for lo, hi in reversed(self.frame_spans):
            at -= hi - lo
            at -= (at - lo) % 16
            self.frame_to.append(at - lo)
        self.frame_to.reverse()
        self.frame_size = -at + 15 & -16
        # nobody of the program below: the stack need not be spared
        self.leaf = not any(ins.op == "call" and not self.lib_call(ins) for ins in f.body)

    def gen(self):
        f = self.f
        self.prepare()
        heavy = self.heavy
        self.liveness()
        for i in sorted(self.sj_sites):
            self.check_setjmp(i)
        self.check_vla_jumps()
        self.switches = {}
        if not heavy:
            self.find_loops()
        self.stmts = []
        args = []
        stored, loaded = {}, set()
        for ins in f.body:
            if ins.op == "st" and ins.args[0].startswith("[L"):
                stored.setdefault(slot_var(ins.args[0].strip("[]")), set()).add(ins.ty)
            if ins.op == "ld" and ins.args[1].startswith("[L"):
                loaded.add(slot_var(ins.args[1].strip("[]")))
        params = set()
        for slot, ty in f.params:
            var = slot_var(slot)
            params.add(var)
            args.append(ast.arg(var))
            stored.setdefault(var, set()).add(ty)
        # a slot always stored with one type keeps that normalization everywhere
        self.slot_norm = {v: next(iter(t)) for v, t in stored.items() if len(t) == 1}
        self.slot_types = {v: (next(iter(t)) if len(t) == 1 else None) for v, t in stored.items()}
        widths = {}
        for ins in f.body:
            for arg in (ins.args[:1] if ins.op == "st" else ins.args[1:2] if ins.op == "ld" else []):
                if arg.startswith("[L"):
                    widths.setdefault(slot_var(arg.strip("[]")), set()).add(
                        INT_TYPES.get(ins.ty, (64,))[0])
        for v, tys in stored.items():
            for ty in tys:
                widths.setdefault(v, set()).add(INT_TYPES.get(ty, (64,))[0])
        # a slot read at a width wider than some store would see other memory
        self.slot_mixed = {v for v, ws in widths.items() if len(ws) > 1 and
                           max(ws) > min(INT_TYPES.get(t, (64,))[0] for t in stored.get(v, {"u64"}))}
        self.slot_widths = {}
        self.uses_memory = bool(self.mem_objects) or any(
            ins.op in ("copy", "vastart", "vla") or bool(self.alloca_sites) or (ins.op in ("ld", "st") and not
                                 (ins.args[1] if ins.op == "ld" else ins.args[0]).startswith("[L"))
            or (ins.op == "addr" and ins.args[1].startswith("$")) for ins in f.body)
        loaded = {v for v in loaded if not any(lo <= int(v[1:]) * (-1 if v[0] == "v" else 1) < hi
                                               for lo, hi in self.mem_objects)} \
            if self.mem_objects else loaded
        init = [ast.Assign([name(v, True)], const(0)) for v in sorted(loaded - params)]
        # va_start, alloca, a VLA: below the frame, or in the heap when there is no room
        self.dynamic = bool(self.alloca_sites) or \
            any(ins.op in ("vastart", "vla") for ins in f.body)
        if not self.frame_size and self.dynamic:
            self.frame_size = 16
        self.pro = []
        self.big = False
        if self.frame_size:
            self.prog.need_cabi = True          # the heap
            self.big = self.frame_size > self.stack_limit()
            if self.big:
                self.helpers.add("_big")
                self.pro = ast.parse(
                    f"_hb = _big({self.frame_size + 15}, {f.name!r})\n"
                    f"_fb = _hb + {self.frame_size + 15} & -16").body
                if self.dynamic or self.sj_sites:
                    self.pro = ast.parse("global _sp\n_sp0 = _sp").body + self.pro
            else:
                self.helpers.add("_more")
                argv = "".join(f"{a.arg}, " for a in args) + ("*_va, " if f.vararg else "")
                self.pro = ast.parse(
                    f"global _sp\n_fb = _sp\n_sp = _fb - {self.frame_size}\n"
                    f"if _sp < _sl:\n    _sp = _fb\n"
                    f"    return _more({py_name(f)}, ({argv}))").body
            pro = []
            for slot, ty in f.params:
                if self.in_frame(slot):
                    pro.append(self.lp.use(f"st.{ty}", [self.in_mem(int(slot[1:])),
                                                        name(slot_var(slot))], stmt=True))
            init = pro + init
        elif self.sj_sites:
            self.pro = [ast.Global(["_sp"])]        # a longjmp restores the stack pointer
        self.sj_vla = bool(self.sj_sites) and any(ins.op == "vla" for ins in f.body)
        if self.sj_vla:
            init = init + ast.parse("_vsj = {}").body
        # alignment: facts, decisions; pass A with every fork slow measures the function
        # and its loops, then the estimator versions loops within the budget (pass B)
        self.align_analyze()
        self.align_decide(self.opts)
        self.loop_nodes = {}
        self.avalanche = False
        self.dup_nodes = 0
        body = self.emit_body(init, heavy)
        self.base_nodes = sum(1 for _ in ast.walk(ast.Module(body, [])))
        if self.groups:
            self.versioned = set()
            for h in sorted(self.ver_groups, key=lambda h: -len(self.loops[h])):
                if h in self.loop_nodes and self.loop_versioned(h, self.loop_nodes[h]):
                    self.versioned.add(h)
            if self.avalanche:
                self.versioned = set()
                for key in list(self.unit_choice):
                    if self.unit_choice[key] == "flag":
                        self.unit_choice[key] = "slow"
            self.align_flags_needed()
            if self.flag_of:
                pinit = []
                for slot, ty in f.params:
                    root = ("param", slot)
                    if self.flags_at.get(root):
                        pinit += self.flag_stmts(root, name(slot_var(slot)))
                body = self.emit_body(init + pinit, heavy)
                grown = sum(1 for _ in ast.walk(ast.Module(body, []))) - self.base_nodes
                if grown > pyalign.BUDGET * self.base_nodes:
                    # the avalanche: the function falls back to the slow path, which
                    # always works (proven accesses stay fast)
                    self.avalanche = True
                    self.versioned = set()
                    self.flag_of, self.flags_at = {}, {}
                    body = self.emit_body(init, heavy)
        self.reports = self.align_report(self.opts)
        end = ast.parse("_c.free(_hb)").body if self.big else []
        if self.dynamic:
            self.helpers.add("_vla_end")
            end = ast.parse("if _hs or _ha:\n    _vla_end(_hs, _ha)").body + end
            body = ast.parse("_hs = None\n_ha = []").body + body
        if end:
            body = [ast.Try(body, [], [], end)]
        body = self.pro + body
        return ast.FunctionDef(
            name=py_name(f), args=ast.arguments(posonlyargs=[], args=args,
                                                 vararg=ast.arg("_va") if f.vararg else None,
                                                 kwonlyargs=[], kw_defaults=[], defaults=[]),
            body=body or [ast.Pass()], decorator_list=[], returns=None, type_params=[])

    def insn1(self, i, ins):
        op, ty, a = ins.op, ins.ty, ins.args
        if op == "mov":
            v = self.operand(a[1])
            if a[1].startswith("#") and ty not in FLOAT_TYPES:
                v = Val(as_type(v, ty), ty)
            self.define(i, a[0], v)
        elif op == "ld" and a[0] == "sp":       # leave the scope of a VLA
            base = a[1].strip("[]")
            node = name(slot_var(base)) if not self.in_frame(base) else \
                self.lp.use("ld.u64", [self.in_mem(int(base[1:]))])
            goto = i and self.f.body[i - 1].op == ".goto"
            self.flush_reads("mem")             # the array may be freed: read it before
            self.helpers.add("_vla_back")
            back = ast.Call(name("_vla_goto" if goto else "_vla_back"), [name("_hs"), node], [])
            self.stmts.append(ast.If(name("_hs"), [ast.Assign([name("_hs", True)], back)],
                                     [ast.Assign([name("_sp", True)], copy.deepcopy(node))]))
        elif op == "vla":
            self.helpers.add("_vla")
            self.flush_reads("mem")             # arrays given back by a goto are freed
            self.stmts.append(ast.Assign(
                [ast.Tuple([name("_hs", True), name("_vp", True)], ast.Store())],
                ast.Call(name("_vla"), [
                    name("_hs"), self.operand(a[1]).node, const(max(int(a[2][1:]), 16)),
                    ast.Constant(self.where(ins.line)), const(self.sj_vla),
                    const(self.stack_limit())], [])))
        elif op == "vlasize":
            self.helpers.add("_vla_size")
            x, y = self.operand(a[1]), self.operand(a[2])
            self.materialize(a[0], Val(ast.Call(name("_vla_size"), [
                as_type(x, "i64"), as_type(y, "i64"), ast.Constant(self.where(ins.line))], []),
                "i64", x.reads | y.reads))
        elif op == "ld":
            base = a[1].strip("[]")
            if base.startswith("L") and not self.in_frame(base):
                var = slot_var(base)
                self.check_slot_width(var, ty)
                stored = self.slot_types.get(var)
                node = name(var)
                # a view of the slot at its stored type, or renormalized
                v = Val(node, ty, frozenset([var])) if stored == ty else \
                    Val(norm_node(node, ty), ty, frozenset([var]))
                self.define(i, a[0], v)
            else:
                addr, op_ = self.mem_ref(base, a[2] if len(a) > 2 else None, ty, "ld", i)
                if isinstance(op_, tuple):          # a fork: `fast if ok else slow`
                    flag, fop, sop = op_
                    node = ast.IfExp(name(flag), self.lp.use(fop, [copy.deepcopy(addr.node)]),
                                     self.lp.use(sop, [addr.node]))
                else:
                    node = self.lp.use(op_, [addr.node])
                norm = ty if ty in INT_TYPES else None
                if ins.volatile:        # read here and now, used or not; pyopt sees a call
                    self.materialize(a[0], Val(ast.Call(name("_volatile"), [node], []), norm,
                                               addr.reads | {"mem"}))
                else:
                    self.define(i, a[0], Val(node, norm, addr.reads | {"mem"}))
        elif op == "st":
            base = a[0].strip("[]")
            self.sp_var = "_vp"         # the address of the array just made, or
            if a[1] == "sp" and not (i and self.f.body[i - 1].op == "vla"):
                self.helpers.add("_vla_back")
                self.flush_reads("mem")
                self.stmts += ast.parse("if _hs:\n    _hs, _vp = _vla_save(_hs)\n"
                                        "else:\n    _vp = _sp").body
            if base.startswith("L") and not self.in_frame(base):
                var = slot_var(base)
                self.check_slot_width(var, ty)
                v = self.operand(a[1])
                self.flush_reads(var)
                self.stmts.append(ast.Assign([name(var, True)], as_type(v, ty)))
            else:
                addr, op_ = self.mem_ref(base, a[2] if len(a) > 2 else None, ty, "st", i)
                v = self.operand(a[1])
                self.flush_reads("mem")
                if isinstance(op_, tuple):
                    flag, fop, sop = op_
                    if not isinstance(v.node, (ast.Name, ast.Constant)):
                        tmp = f"_v{i}"
                        self.stmts.append(ast.Assign([name(tmp, True)], v.node))
                        v = Val(name(tmp))
                    self.stmts.append(ast.If(
                        name(flag),
                        [self.lp.use(fop, [copy.deepcopy(addr.node), copy.deepcopy(v.node)], stmt=True)],
                        [self.lp.use(sop, [addr.node, v.node], stmt=True)]))
                else:
                    self.stmts.append(self.lp.use(op_, [addr.node, v.node], stmt=True))
        elif op == "addr":
            ref = a[1]
            if ref.startswith("L"):
                if not self.in_frame(ref):
                    raise PymatError(f"{self.f.name}: address of {ref} outside any local")
                v = Val(self.in_mem(int(ref[1:])), "u64", frozenset())
            elif ref.startswith("$"):
                v = self.prog.symbol(int(ref[1:], 16))
                if int(ref[1:], 16) in self.prog.cabi:
                    self.prog.need_cabi = True      # a C library function's address
            else:
                raise PymatError(f"{self.f.name}: bad address operand {ref}")
            self.define(i, a[0], v)
        elif op == "copy":
            d, s_ = self.operand(a[0]), self.operand(a[1])
            n = int(a[2][1:])
            self.flush_reads("mem")
            nodes = [d.node, s_.node]
            if self.sanitize:
                for k, tag in enumerate(a[3:5]):
                    if int(tag[1:]) > 1:
                        nodes[k] = self.align_checked(i, nodes[k], int(tag[1:]), n)
            self.stmts.append(self.lp.use("mem.copy", [*nodes, const(n)], stmt=True))
        elif ty in FLOAT_TYPES and op in ("add", "sub", "mul", "div", "neg") or \
                op in CMP_OPS and ty in FLOAT_TYPES:
            self.float_op(i, ins)
        elif op == "cvtsat" or op == "cvt" and any(t in FLOAT_TYPES for t in ty.split(".")):
            self.float_cvt(i, ins)
        elif op in WRAP_OPS or op == "shl":
            x, y = self.operand(a[1]), self.operand(a[2])
            w = int(ty)
            if op == "shl":
                node = binop(x.node, ast.LShift(), self.shift_count(y, w))
            else:
                node = binop(x.node, WRAP_OPS[op](), y.node)
            self.define(i, a[0], Val(node, None, x.reads | y.reads))
        elif op in ("sar", "shr"):
            x, y = self.operand(a[1]), self.operand(a[2])
            w = int(ty)
            t = wtype(w, op == "sar")
            node = binop(as_type(x, t), ast.RShift(), self.shift_count(y, w))
            self.define(i, a[0], Val(node, t, x.reads | y.reads))
        elif op in ("div", "udiv", "mod", "umod"):
            x, y = self.operand(a[1]), self.operand(a[2])
            w = int(ty)
            signed = SIGNED_OPS[op]
            t = wtype(w, signed)
            xs, ys = as_type(x, t), as_type(y, t)
            if signed:
                fn = "_sdiv" if op == "div" else "_srem"
                self.helpers.add(fn)
                node = ast.Call(name(fn), [xs, ys], [])
                norm = None     # INT_MIN / -1 overflows
            else:
                node = binop(xs, ast.FloorDiv() if op == "udiv" else ast.Mod(), ys)
                norm = t
            self.define(i, a[0], Val(node, norm, x.reads | y.reads))
        elif op in CMP_OPS:
            if ty in FLOAT_TYPES:
                unsupported("float compares", 6)
            x, y = self.operand(a[1]), self.operand(a[2])
            w = int(ty)
            reads = x.reads | y.reads
            if x.norm == "bool" and a[2] == "#0" and op in ("ne", "eq"):
                # (cmp) != 0 -> cmp ; (cmp) == 0 -> not cmp
                node = x.node if op == "ne" else ast.UnaryOp(ast.Not(), x.node)
            else:
                t = wtype(w, SIGNED_OPS.get(op, True))
                if op in ("eq", "ne") and x.norm == y.norm and x.norm in INT_TYPES \
                        and INT_TYPES[x.norm][0] == w:
                    t = x.norm      # equality is sign-agnostic
                node = ast.Compare(as_type(x, t), [CMP_OPS[op]()], [as_type(y, t)])
            self.define(i, a[0], Val(node, "bool", reads))
        elif op == "cvt":
            s, d = ty.split(".")
            x = self.operand(a[1])
            if s in FLOAT_TYPES or d in FLOAT_TYPES:
                unsupported("float conversions", 6)
            bs, ss = INT_TYPES[s]
            bd, sd = INT_TYPES[d]
            if bd <= bs:
                v = Val(as_type(x, d), d, x.reads)
            else:
                xs = as_type(x, s)
                v = Val(xs, s, x.reads)
                v = Val(as_type(v, d), d, x.reads)
            self.define(i, a[0], v)
        elif op == "ret":
            if self.frame_size and not self.big:
                self.stmts.append(ast.Assign([name("_sp", True)], name("_fb")))
            elif self.big and self.dynamic:
                self.stmts.append(ast.Assign([name("_sp", True)], name("_sp0")))
            if a:
                x = self.operand(a[0])
                self.stmts.append(ast.Return(as_type(x, ty) if ty in INT_TYPES or
                                             ty in FLOAT_TYPES else x.node))
            else:
                self.stmts.append(ast.Return(None))
        elif op == "arg":
            x = self.operand(a[1])
            if ty.startswith("b"):          # a structure through `...`: its bytes
                node = self.lp.use("mem.slice", [x.node, const(int(ty[1:]))])
            else:
                node = as_type(x, ty) if ty in INT_TYPES or ty in FLOAT_TYPES else x.node
            self.call_args[int(a[0][1:])] = Val(node, None, x.reads)
        elif op == "call":
            self.gen_call(i, ins)
        elif op == "claim":
            self.define(i, a[0], self.operand(a[0]))
        elif op == "vastart":
            self.helpers.add("_va_pack")
            self.stmts.append(ast.Assign([name(f"_{a[0]}", True)],
                                         ast.Call(name("_va_pack"), [name("_va"), name("_ha")], [])))
            self.var_norm[f"_{a[0]}"] = "u64"
            self.regs[a[0]] = f"_{a[0]}"
        elif op in ("jmp", "br"):
            unsupported(op, 3)
        else:
            raise PymatError(f"{self.f.name}: unknown IR at 0x{ins.addr:x}: {ins.text}")

    def insn(self, i, ins):
        self.insn1(i, ins)
        for root in (("ld", i), ("call", i), ("claim", i)):
            if self.flags_at.get(root):
                r = ins.args[0]
                v = self.regs.get(r)
                if isinstance(v, Val):
                    self.materialize(r, v)
                self.stmts += self.flag_stmts(root, name(self.regs.get(r, f"_{r}")))

    def gen_call(self, i, ins):
        if i in self.sj_sites:
            return self.gen_setjmp(i, ins)
        ty, a = ins.ty, ins.args
        if i in self.alloca_sites:
            self.helpers.add("_alloca")
            size, self.call_args = self.call_args.pop(0).node, {}
            self.materialize(a[0], Val(ast.Call(name("_alloca"), [
                name("_ha"), size, ast.Constant(self.where(ins.line)),
                const(-1 if self.f.vlas else self.stack_limit())], []), "u64", frozenset()))
            return
        args = [self.call_args.pop(k).node for k in sorted(self.call_args)]
        self.call_args = {}
        tgt = a[1]
        norm = None
        if tgt.startswith("$"):
            addr = int(tgt[1:], 16)
            callee = self.prog.funcs.get(addr)
            if callee is not None:
                fn = name(py_name(callee))
                norm = ty if ty in INT_TYPES else None     # `ret` normalizes
            else:
                fn = self.prog.extern(addr, self.f.name)
        else:
            p = self.operand(tgt)
            fn = ast.Subscript(name("_FN"), p.node, ast.Load())
            self.prog.need_fn = True
        call = ast.Call(fn, args, [])
        self.flush_reads("mem")             # the callee may write memory
        uses, escapes = self.def_info.get(i, (0, False))
        if ty == "void" or not (uses or escapes):
            self.regs.pop(a[0], None)
            self.stmts.append(ast.Expr(call))
        else:
            self.materialize(a[0], Val(call, norm, frozenset(["mem"])))

    def emit_body(self, init, heavy):
        self.switches = {}
        self.slot_widths = {}
        self.stmts = []
        self.call_args = {}
        if heavy:
            return init + self.emit_state_machine()
        ctx = Ctx(0, lambda t: True)
        return init + self.emit_seq(0, None, ctx, first=True)

    def overlapped(self, o, n):
        """The object [o, o+n) is accessed through overlapping pieces (a union,
        bytes of an int): Python variables per piece would not alias, so it
        lives in memory.  Reading a narrower piece at the start of a slot
        stored at full width is a truncation and stays a variable."""
        if any(x in self.slot_punned for x in range(o, o + n)):
            return True
        acc = set()
        for slot, ty in self.f.params:
            if int(slot[1:]) == o:
                acc.add((o, TYPE_SIZE[ty], True))
        for x in range(o, o + n):
            for w, st in self.slot_acc.get(x, ()):
                acc.add((x, w, st))
        pieces = {(x, w) for x, w, _ in acc}
        for x1, w1 in pieces:
            for x2, w2 in pieces:
                if (x1, w1) == (x2, w2) or not (x1 < x2 + w2 and x2 < x1 + w1):
                    continue
                if x1 != x2:
                    return True
                widest = max(w for x, w in pieces if x == x1)
                if any(st and x == x1 and w < widest for x, w, st in acc):
                    return True
        return False

    def lib_call(self, ins):
        """A call into LibPy which does not call the program back."""
        if not ins.args[1].startswith("$"):
            return False
        addr = int(ins.args[1][1:], 16)
        return addr not in self.prog.funcs and \
            self.prog.cabi.get(addr, "qsort") not in CALLS_BACK

    def stack_limit(self):
        return STACK_SIZE if self.leaf else FRAME_LIMIT

    def in_mem(self, off):
        """`_fb` plus the place in the frame of the local at `off`."""
        k = bisect.bisect_right(self.frame_spans, off, key=lambda s: s[0]) - 1
        return binop(name("_fb"), ast.Add(), const(off + self.frame_to[k]))

    def in_frame(self, ref):
        """Local L<off> lives in the frame memory (its object has its address taken)."""
        off = int(ref[1:])
        k = bisect.bisect_right(self.frame_spans, off, key=lambda s: s[0]) - 1
        return k >= 0 and off < self.frame_spans[k][1]

    def mem_ref(self, base, tag, ty, kind, i=None):
        """Address Val and intrinsic name for a memory access."""
        size = {"i8": 1, "u8": 1, "i16": 2, "u16": 2, "i32": 4, "u32": 4, "i64": 8,
                "u64": 8, "f32": 4, "f64": 8}[ty]
        if base.startswith("L"):
            off = int(base[1:])
            addr = Val(self.in_mem(off), "u64", frozenset())
            aligned = off % size == 0          # the frame base is 16-aligned
        elif base.startswith("$"):
            v = int(base[1:], 16)
            addr = self.prog.symbol(v)
            aligned = v % size == 0         # `_tp` has the alignment of the block, 16
        elif base.startswith("#"):
            v = int(base[1:])
            addr = Val(const(v), "u64")
            aligned = v % size == 0
        else:
            addr = self.operand(base)     # pointer arithmetic stays in range (else UB)
            if tag is None or tag[0] not in "au":
                raise PymatError(f"{self.f.name}: access through {base} without alignment")
            # the alignment of the address decides (pyalign), not only the tag
            k = self.access_kind(i)
            if k not in ("fast", "slow"):
                return addr, (k, f"{kind}.{ty}", f"{kind}u.{ty}")
            aligned = k == "fast"
            if i in self.acc_chk:
                addr = Val(self.align_checked(i, addr.node, self.acc_chk[i], size), addr.norm, addr.reads)
        return addr, f"{kind if aligned else kind + 'u'}.{ty}"

    # ------------------------------------------------------------ floating point

    def float_op(self, i, ins):
        """IEEE-754 binary32/binary64 as gcc on x86-64 (SSE, FLT_EVAL_METHOD 0): Python
        floats are binary64; an f32 operation is computed in double and rounded to f32,
        which is exact for + - * / (53 >= 2*24 + 2).  The rounding waits for the first
        use (a store to memory rounds by itself).  -ffast-float (FLT_EVAL_METHOD 1) keeps
        operands of operations unrounded: f32 is rounded by assignment, return, argument
        and cast (C11 6.3.1.8, 6.8.6.4).  Division by zero gives inf/NaN, as in C, instead
        of Python's ZeroDivisionError."""
        op, ty, a = ins.op, ins.ty, ins.args
        raw = "f32r" if ty == "f32" else None

        def opnd(v):
            return v.node if self.opts.fast_float and v.norm == "f32r" else as_type(v, ty)
        if op == "neg":
            x = self.operand(a[1])
            self.define(i, a[0], Val(ast.UnaryOp(ast.USub(), opnd(x)),
                                     x.norm if raw else None, x.reads))
            return
        x, y = self.operand(a[1]), self.operand(a[2])
        xn, yn = opnd(x), opnd(y)
        reads = x.reads | y.reads
        if op in CMP_OPS:                    # Python compares floats as IEEE does
            self.define(i, a[0], Val(ast.Compare(xn, [CMP_OPS[op]()], [yn]), "bool", reads))
            return
        if op != "div":
            node = binop(xn, {"add": ast.Add, "sub": ast.Sub, "mul": ast.Mult}[op](), yn)
        elif isinstance(yn, ast.Constant) and yn.value:
            node = binop(xn, ast.Div(), yn)          # nonzero, inf and NaN divide plainly
        elif isinstance(yn, ast.Name):
            self.helpers.add("_fdiv0")
            node = ast.IfExp(yn, binop(xn, ast.Div(), copy.deepcopy(yn)),
                             ast.Call(name("_fdiv0"), [copy.deepcopy(xn), copy.deepcopy(yn)], []))
        else:
            self.helpers.add("_fdiv")
            node = ast.Call(name("_fdiv"), [xn, yn], [])
        self.define(i, a[0], Val(node, raw, reads))

    def float_cvt(self, i, ins):
        s, d = ins.ty.split(".")
        x = self.operand(ins.args[1])
        if s in FLOAT_TYPES and d in FLOAT_TYPES:
            node = as_type(x, s)
            if s == "f64" and d == "f32":
                node = ast.Call(name("_f32"), [node], [])
            v = Val(node, None, x.reads)
        elif s in FLOAT_TYPES:
            # truncation toward zero; out of range is UB (C11 6.3.1.4): cvt traps, cvtsat
            # takes the limit.  The choice is the compiler's: it folds constants alike
            n, signed = INT_TYPES[d]
            lo, hi = (-(1 << n - 1), (1 << n - 1) - 1) if signed else (0, (1 << n) - 1)
            if ins.op == "cvtsat":
                self.helpers.add("_f2i_sat")
                v = Val(ast.Call(name("_f2i_sat"), [as_type(x, s), const(lo), const(hi)], []),
                        d, x.reads)
            else:                   # open bounds: int and float compare exactly
                self.helpers.add("_f2i_trap")
                where = f"{C_NAMES[d]}, {self.where(ins.line)}"
                v = Val(ast.Call(name("_f2i_trap"), [as_type(x, s), const(lo - 1), const(hi + 1),
                                                     ast.Constant(where)], []), d, x.reads)
                # stays in its place, even when the value is not used
                if any(self.def_info.get(i, (0, False))):
                    self.materialize(ins.args[0], v)
                else:
                    self.regs.pop(ins.args[0], None)
                    self.stmts.append(ast.Expr(v.node))
                return
        else:
            xs = as_type(x, s)
            if isinstance(xs, ast.Constant):
                f = float(xs.value)
                v = Val(float_node(f32(f) if d == "f32" and INT_TYPES[s][0] <= 32 else f)
                        if d == "f64" or INT_TYPES[s][0] <= 32 else
                        ast.Call(name("_i2f32"), [xs], []), None)
                if d == "f32" and INT_TYPES[s][0] > 32:
                    self.helpers.add("_i2f32")
            elif d == "f64":
                v = Val(ast.Call(name("float"), [xs], []), None, x.reads)
            elif INT_TYPES[s][0] <= 32:         # exact in double: one rounding to f32
                v = Val(ast.Call(name("_f32"), [ast.Call(name("float"), [xs], [])], []),
                        None, x.reads)
            else:                               # 64 bits: round once, not twice
                self.helpers.add("_i2f32")
                v = Val(ast.Call(name("_i2f32"), [xs], []), None, x.reads)
        self.define(i, ins.args[0], v)

    def check_slot_width(self, var, ty):
        """A slot kept as a Python variable must be accessed at one width."""
        w = INT_TYPES.get(ty, (64,))[0]
        ws = self.slot_widths.setdefault(var, set())
        ws.add(w)
        if len(ws) > 1 and max(ws) > min(ws) and var in self.slot_mixed:
            unsupported("a local accessed at different widths", 4)

    def shift_count(self, y, w):
        if isinstance(y.node, ast.Constant):
            return const(y.node.value & (w - 1))
        return binop(y.node, ast.BitAnd(), const(w - 1))


# The stack belongs to a module, so it is small.  A frame or an array over FRAME_LIMIT goes
# straight to the heap, to spare the room for those below; a leaf has nobody below and may
# take all of it.  When the stack is full the function runs on a new piece.
FRAME_LIMIT = 2048
STACK_SIZE = 16384
# LibPy's functions that call the program: who calls them is no leaf
CALLS_BACK = {"qsort", "bsearch", "raise", "kill", "exit", "pthread_create", "pthread_once"}

HELPERS = {
    "_f32": """
import array as _array
_f32a = _array.array('f', b'\\0\\0\\0\\0')
def _f32(x):
    _f32a[0] = x
    return _f32a[0]
""",
    "_fdiv0": """
from math import inf as _INF, nan as _NAN, copysign as _copysign
def _fdiv0(x, y):
    if x != x:
        return x
    if x == 0:
        return -_NAN                    # x86's default NaN has the sign bit
    return _INF if (x < 0) == (_copysign(1.0, y) < 0) else -_INF
""",
    "_fdiv": """
def _fdiv(x, y):
    return x / y if y else _fdiv0(x, y)
""",
    "_i2f32": """
def _i2f32(x):
    if -0x20000000000000 <= x <= 0x20000000000000:
        return _f32(float(x))
    m = abs(x)
    e = m.bit_length() - 24
    q, r = m >> e, m & ((1 << e) - 1)
    h = 1 << (e - 1)
    if r > h or r == h and q & 1:
        q += 1
    return _f32(float(q << e) if x > 0 else -float(q << e))
""",
    "_fbits": """
import struct as _struct
def _fbits(b):
    return _struct.unpack('<d', b.to_bytes(8, 'little'))[0]
""",
    "_sdiv": """
def _sdiv(a, b):
    q = abs(a) // abs(b)
    return -q if (a < 0) != (b < 0) else q
""",
    "_va_pack": """
def _va_pack(va, ha):
    n = sum((len(v) + 7) & -8 if isinstance(v, bytes) else 8 for v in va)
    a = p = _alloca(ha, n, "va_start")
    for v in va:
        if isinstance(v, float):
            _lp.st_f64(a, v)
        elif isinstance(v, bytes):          # a structure: its bytes, 8-aligned
            _lp.mem_put_bytes(a, a + len(v), v)
            a += (len(v) + 7) & -8
            continue
        else:
            _lp.st_u64(a, v & 0xFFFFFFFFFFFFFFFF)
        a += 8
    return p
""",
    "_align_check": """
def _align_check(a, c, n, where, cast):
    if a & c - 1:
        raise SystemExit(f"pygen: {where}: misaligned address 0x{a:x}, {a % c} mod {c}, for a {n}-byte "
                         f"access (-fsanitize=alignment{cast})")
    return a
""",
    "_f2i_trap": """
def _f2i_trap(x, lo, hi, where):
    if lo < x < hi:
        return int(x)
    raise SystemExit(f"pygen: {x!r} is outside the range of {where} "
                     f"(UB, C11 6.3.1.4)")
""",
    "_f2i_sat": """
def _f2i_sat(x, lo, hi):
    return int(x) if lo <= x <= hi else hi if x > hi else lo if x < lo else 0
""",
    "_more": """
def _more(f, args):
    # the stack is full: f runs on a new piece of it from the heap
    global _sp, _sl
    sp, sl = _sp, _sl
    b = _c.malloc(@STACK@ + 16)
    if not b:
        raise SystemExit(f"pygen: stack overflow: no memory ({f.__name__})")
    _sl = b + 15 & -16
    _sp = _sl + @STACK@
    try:
        return f(*args)
    finally:
        _sp, _sl = sp, sl
        _c.free(b)
""".replace("@STACK@", str(STACK_SIZE)),
    "_big": """
def _big(n, where):
    # a large frame
    b = _c.malloc(n)
    if not b:
        raise SystemExit(f"pygen: stack overflow: no memory for a frame of {n} bytes ({where})")
    return b
""",
    "_alloca": """
def _alloca(ha, n, where, lim=@LIMIT@):
    # on the stack while there is room, else in the heap until the function returns
    # (lim -1: always; leaving the scope of a variable length array would free the stack)
    global _sp
    p = _sp - n & -16
    if n <= lim and p >= _sl:
        _sp = p
        return p
    b = _c.malloc(n + 16)
    if not b:
        raise SystemExit(f"pygen: out of memory: {n} bytes on the stack at {where}")
    ha.append(b)
    return b + 15 & -16
""".replace("@LIMIT@", str(FRAME_LIMIT)),
    "_vla": """
def _vla(hs, n, align, where, track, lim):
    # (hs, address).  hs: the arrays in the heap, newest first, (address, _sp, block,
    # older); with setjmp (track) those on the stack too, block 0
    global _sp
    if hs and hs[0] is None:
        hs = _vla_back(hs, hs[1])
    p = _sp - n & -align
    if n <= lim and p >= _sl:
        if track:
            hs = (p, _sp, 0, hs)
        _sp = p
        return hs, p
    b = _c.malloc(n + align)
    if not b:
        raise SystemExit(f"pygen: out of memory: a variable length array of {n} bytes at {where}")
    p = b + align - 1 & -align
    return (p, _sp, b, hs), p
""",
    "_vla_back": """
def _vla_level(hs, v):
    # the stack pointer when v, the address of an array or a saved _sp, was current
    while hs:
        if hs[0] == v:
            return hs[1] if hs[2] else v, True
        hs = hs[3]
    return v, False
def _vla_back(hs, v):
    # the scope of the arrays newer than v is left
    global _sp
    if hs and hs[0] is None:
        hs = hs[3]
    _sp, array = _vla_level(hs, v)
    while hs and (hs[0] != v if array else hs[1] <= v):
        if hs[2]:
            _c.free(hs[2])
        hs = hs[3]
    return hs
def _vla_save(hs):
    # the level now, for _vla_back: an array in the heap does not move _sp, its address
    # tells it from the level before it
    if hs[0] is None:
        hs = _vla_back(hs, hs[1])
    return hs, hs[0] if hs and hs[2] and hs[1] == _sp else _sp
def _vla_goto(hs, v):
    # before a goto: the label takes back what is still in scope there, the next array or
    # the end of the function frees the rest
    global _sp
    if hs and hs[0] is None:
        hs = hs[3]
    _sp = _vla_level(hs, v)[0]
    return (None, v, 0, hs)
""",
    "_vla_end": """
def _vla_end(hs, ha):
    while hs:
        if hs[2]:
            _c.free(hs[2])
        hs = hs[3]
    for b in ha:
        _c.free(b)
""",
    "_vla_size": """
def _vla_size(n, size, where):
    if n <= 0:
        raise SystemExit(f"pygen: variable length array of {n} elements at {where} "
                         f"(UB, C11 6.7.6.2p5)")
    if n * size >> 63:
        raise SystemExit(f"pygen: variable length array of {n} * {size} bytes at {where}: "
                         f"the size does not fit")
    return n * size
""",
    "_vla_jump": """
def _vla_jump(now, then):
    # the arrays alive at the setjmp are still alive, or it is UB; the newer ones end
    global _sp
    sp = _sp
    if now and now[0] is None:
        now = _vla_back(now, now[1])
    while now is not then:
        if not now:
            raise SystemExit("pygen: longjmp to a setjmp in the scope of a variable length "
                             "array that has been left (UB, ISO C 7.13.2.1p2)")
        if now[2]:
            _c.free(now[2])
        now = now[3]
    _sp = sp
    return then
""",
    "_noreturn_trap": """
def _noreturn_trap(where):
    raise SystemExit(f"pygen: a noreturn function returned to {where} (UB, C11 6.7.4p8)")
""",
    "_srem": """
def _srem(a, b):
    r = abs(a) % abs(b)
    return -r if a < 0 else r
""",
}


SETJMP = ("setjmp", "_setjmp", "sigsetjmp", "__sigsetjmp")

HELPER_DEPS = {"_fdiv": ["_fdiv0"], "_i2f32": ["_f32"],
               "_va_pack": ["_alloca"], "_vla": ["_vla_back"], "_vla_jump": ["_vla_back"]}


def py_name(f):
    return f.pyname


class Options:
    """pymat options: -fsanitize=alignment, -Walign, --align-refuted=warn, -ffast-float."""
    def __init__(self, sanitize=False, warn_align=False, refuted_warn=False, fast_float=False,
                 optimize=True, whole=True, inline=False, stacks=False):
        self.inline = inline            # True, False or "report"
        self.stacks = stacks            # tasks as stacks that switch (libpy/stacks.py)
        self.optimize = optimize
        self.whole = whole              # nobody outside calls its functions
        self.sanitize, self.warn_align, self.refuted_warn = sanitize, warn_align, refuted_warn
        self.fast_float = fast_float


CABI_SECTION = ".pycabi"        # the link stub of LibPy's C ABI (tools/pycabi.py)
VARS_SECTION = ".pyvars"        # and the variables of the library, in the data of the program


class Prog:
    """What the functions of one program see of each other and of LibPy."""

    def __init__(self, elf, funcs):
        self.funcs = {f.addr: f for f in funcs}
        # the stub section holds the names of LibPy's C functions: each one's address
        self.cabi = {}
        for sec in elf["sections"]:
            if sec["name"] == CABI_SECTION:
                raw = elf["data"][sec["off"]:sec["off"] + sec["size"]]
                pos = 0
                for nm in raw.split(b"\0"):
                    if nm:
                        self.cabi[sec["addr"] + pos] = nm.decode()
                    pos += len(nm) + 1
        self.results = {}           # function -> the fact about what it returns (pyalign)
        self.need_fn = False
        self.need_cabi = False
        # a program with tasks: thrd_create, pthread_create are called or their address taken
        make = {a for a, n in self.cabi.items() if n in pytask.CREATE}
        self.tasks = bool(make) and any(int(a[1:], 16) in make for f in funcs for ins in f.body
                                        for a in ins.args if a.startswith("$"))
        # its thread-local block: from, to, base of `_tp`; without tasks there is only the image's
        tls = [(s["addr"], s["addr"] + s["size"]) for s in elf["sections"]
               if s["flags"] & SHF_TLS and s["size"]] if self.tasks else []
        self.tls = tls and (min(tls)[0], max(b for _, b in tls), min(tls)[0] & -16) or None

    def symbol(self, addr):
        """The address of a symbol: a constant, or in the block of the task."""
        if self.tls and self.tls[0] <= addr < self.tls[1]:
            return Val(binop(name("_tp"), ast.Add(), const(addr - self.tls[2])), "u64", frozenset())
        return Val(const(addr), "u64")

    def extern(self, addr, caller):
        nm = self.cabi.get(addr)
        if nm is None:
            raise PymatError(f"{caller}: call to 0x{addr:x}, neither a function of the "
                             f"program nor a LibPy C function")
        self.need_cabi = True
        return ast.Attribute(name("_c"), nm, ast.Load())




# what the generated code itself calls: a C function `abs` or `len` must not replace it
PY_NAMES = set(dir(builtins)) | {"M", "sys"}


def analyze(elf_bytes, libpy_root=LIBPY, opts=None):
    """Read a linked pygen ELF and translate every function: (elf, funcs, gens, defs,
    prog, lp, helpers).  pyinsights reads the facts of the gens without writing Python."""
    elf = read_elf(elf_bytes)
    lp = LibPy(libpy_root)
    funcs = []
    for s in elf["sections"]:
        if s["flags"] & SHF_EXECINSTR and s["type"] == 1:
            funcs += parse_ir(elf_bytes[s["off"]:s["off"] + s["size"]], s["addr"])
    seen = {}
    for f in funcs:
        n = f.name if f.name.isidentifier() else "f"
        if n in seen or n.startswith("_") or n in PY_NAMES or keyword.iskeyword(n) or \
                n[0] in "vp" and n[1:].isdigit():       # or a slot's variable
            n = f"{n}__{f.addr:x}"
        seen[n] = f
        f.pyname = n
    by_addr = {f.addr: f for f in funcs}
    helpers = set()
    prog = Prog(elf, funcs)
    gens = [FuncGen(f, helpers, lp, prog, opts) for f in funcs]
    pyalign.results(prog, gens)
    defs = [g.gen() for g in gens]
    return elf, funcs, gens, defs, prog, lp, helpers


def optimize(elf, elf_bytes, funcs, gens, defs, entry, inline=False):
    """pyopt over the program: (funcs, defs) without functions nothing leads to."""
    by_addr = {f.addr: f for f in funcs}
    sections = [(s["addr"], s["flags"], elf_bytes[s["off"]:s["off"] + s["size"]])
                for s in elf["sections"] if s["flags"] & 0x2 and not s["flags"] & SHF_EXECINSTR
                and s["addr"] and s["type"] == 1 and s["size"]]
    calls, taken = {}, {}                   # function -> addresses it calls, it mentions
    results = {}
    for f in funcs:
        c, t, rets = calls.setdefault(f.addr, []), taken.setdefault(f.addr, set()), set()
        for ins in f.body:
            direct = ins.op == "call" and ins.args[1].startswith("$")
            if direct:
                c.append(int(ins.args[1][1:], 16))
            for k, a in enumerate(ins.args):
                if not (direct and k == 1):
                    for x in re.findall(r"\$([0-9a-fA-F]+)|#(\d+)", a):
                        t.add(int(x[0], 16) if x[0] else int(x[1]))
            if ins.op == "ret" and ins.args:
                rets.add(ins.ty)
        if len(rets) == 1:
            results[f.pyname] = rets.pop()
    # an address in the data at any offset, in the code as any number: a pointer
    pointed = {v for a, fl, d in sections for k in range(8)
               for v in memoryview(d)[k:k + (len(d) - k) // 8 * 8].cast("Q") if v in by_addr}
    alive = set(by_addr)
    if entry is not None:
        alive, todo = set(), [entry.addr, *pointed]
        while todo:
            a = todo.pop()
            if a in by_addr and a not in alive:
                alive.add(a)
                todo += calls[a]
                todo += taken[a]
    for a in alive:
        pointed |= {x for x in taken[a] if x in by_addr}
    if entry is not None:
        pointed.add(entry.addr)
    prog = pyopt.Program([(a, d) for a, fl, d in sections if not fl & 1], results)
    names = {f.pyname: f for f in funcs if f.addr in alive}
    fns = {g.f.pyname: (d, g.slot_norm | {"_fb": "u64", "_tp": "u64"}) for g, d in zip(gens, defs)
           if g.f.pyname in names}
    everyone = {n for n, f in names.items() if entry is None or f.addr in pointed}
    small = {n: x for n, x in fns.items() if not pyopt.giant(x[0])}
    for d, types in small.values():
        pyopt.simplify(d, types, prog)

    def callees(d):
        return dict.fromkeys(x.func.id for s in d.body for x in pyopt.walk(s) if isinstance(
            x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id in names)
    marked = {n for n in small if names[n].always_inline}
    if inline or marked:
        after = postorder({n: callees(d) for n, (d, _) in fns.items()}, sorted(everyone))
        inl = pyinline.Inliner(small, [n for n in after if n in small], everyone | set(fns) - set(small),
                                marked, bool(inline))
        report = inl.run(lambda n: pyopt.simplify(*fns[n], prog))
        if inline == "report":
            pyinline.show(report, sys.stderr)
    # callers first: then the arguments of a function are known at every call of it
    calls = {n: callees(d) for n, (d, _) in fns.items()}
    callers = {}
    order = postorder(calls, sorted(everyone))[::-1]
    for a in order:
        for b in calls[a]:
            callers.setdefault(b, set()).add(a)
    done = set()
    for n in order:
        if n in small and not pyopt.giant(fns[n][0]):
            known = entry is not None and n not in everyone and callers.get(n, set()) <= done
            pyopt.optimize(*fns[n], prog, prog.args.get(n) if known else None)
            done.add(n)
    kept = set(order)                   # the others were inlined everywhere
    return [f for f in funcs if f.pyname in kept], [fns[f.pyname][0] for f in funcs if f.pyname in kept]


def postorder(calls, roots):
    """Functions reachable from roots, callees first."""
    order, seen = [], set()
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(calls[root]))]
        while stack:
            a, it = stack[-1]
            b = next((b for b in it if b not in seen), None)
            if b is None:
                order.append(stack.pop()[0])
            else:
                seen.add(b)
                stack.append((b, iter(calls[b])))
    return order


class Volatile(ast.NodeTransformer):
    """`_volatile(x)` kept a volatile read apart from the others while the program was
    optimized; what is left of it is x.  Stores and copies need nothing: they are statements,
    nobody removes, joins or moves them.  Nor does a volatile local that lives in a Python
    variable: no pointer to it, so no signal handler either."""
    def visit_Call(self, x):
        self.generic_visit(x)
        return x.args[0] if isinstance(x.func, ast.Name) and x.func.id == "_volatile" else x


DEEP = 40           # levels of indentation; Python's tokenizer takes no more than 100


def levels(body):
    """How deep body is nested; `elif` costs nothing."""
    top, stack = 0, [(body, 1)]
    while stack:
        stmts, d = stack.pop()
        top = max(top, d)
        for s in stmts:
            for name in ("body", "orelse", "finalbody"):
                inner = getattr(s, name, None)
                if isinstance(inner, list) and inner:
                    chain = name == "orelse" and len(inner) == 1 and isinstance(s, ast.If) \
                        and isinstance(inner[0], ast.If)
                    stack.append((inner, d if chain else d + 1))
            for h in getattr(s, "handlers", ()):
                stack.append((h.body, d + 1))
    return top


def unnest(body):
    """`if (bad) return 0;` a hundred times over is a hundred nested `else` once every way out
    has met in the one `return _r0`: the last `if` of a function takes a copy of what is after
    it (a few plain statements) and returns, its deeper branch goes on without indentation."""
    out = []
    while True:
        k = len(body)
        while k and not isinstance(body[k - 1], (ast.If, ast.While, ast.For, ast.Try, ast.With)):
            k -= 1
        rest = body[k:]
        if not k or not isinstance(body[k - 1], ast.If) \
                or len(rest) > 4 or not rest or not isinstance(rest[-1], ast.Return):
            return out + body
        s, test, short, far = body[k - 1], body[k - 1].test, body[k - 1].body, body[k - 1].orelse
        if not far or levels(short) > levels(far):
            test, short, far = pyopt.negate(test), far, short
        if not short or not isinstance(short[-1], (ast.Return, ast.Raise)):
            short = short + copy.deepcopy(rest)
        if levels(short) > DEEP:
            short = unnest(short)
        out += body[:k - 1] + [ast.copy_location(ast.If(test, short, []), s)]
        body = far if isinstance(far[-1], (ast.Return, ast.Raise)) else far + rest


def materialize(elf_bytes, libpy_root=LIBPY, opts=None):
    elf, funcs, gens, defs, prog, lp, helpers = analyze(elf_bytes, libpy_root, opts)
    if any(f.name == "main" and f.params for f in funcs):
        prog.need_cabi = True       # argc, argv come from the process runtime
    if prog.need_fn and prog.cabi:
        prog.need_cabi = True       # a function pointer may hold a C library function
    by_addr = {f.addr: f for f in funcs}
    errors = 0
    for g in gens:
        for kind, msg in g.reports:
            print(f"pymat: {kind}: {msg}", file=sys.stderr)
            errors += kind == "error"
    if errors:
        raise PymatError(f"{errors} refuted alignment claim(s) (--align-refuted=warn to go on)")
    entry = by_addr.get(elf["entry"])
    if opts is None or opts.optimize:
        whole = entry is not None and (opts is None or opts.whole)
        funcs, defs = optimize(elf, elf_bytes, funcs, gens, defs, entry if whole else None,
                               opts is not None and opts.inline)
    if any(ins.volatile for f in funcs for ins in f.body):
        defs = [Volatile().visit(d) for d in defs]
    for d in defs:
        if isinstance(d, ast.FunctionDef) and levels(d.body) > DEEP:
            d.body = unnest(d.body)
    tasks = entry is not None and prog.tasks
    if prog.need_cabi:
        waits = pytask.cgens(lp.source("tasks.py")) | pytask.cgens(lp.source("posix.py"))
        if tasks:
            twins = pytask.twins(lp.source("posix.py")) | pytask.twins(lp.source("cabi.py"))
            if opts is not None and opts.stacks:
                before = pytask.switching(defs, waits, twins)
            else:
                _, before = pytask.convert(defs, waits, twins, STACK_SIZE)
        else:
            before = pytask.ordinary(defs, waits)
        defs = before + defs
    mod = ast.Module(body=[], type_ignores=[])
    if prog.need_cabi or any(g.uses_memory for g in gens):
        # the memory image: allocated data sections at their addresses, a stack above
        image, end = [], 0
        for s in elf["sections"]:
            if s["flags"] & 0x2 and not s["flags"] & SHF_EXECINSTR and s["addr"] \
                    and not s["name"].startswith((".interp", ".dyn", ".hash", ".gnu", ".rela")):
                end = max(end, s["addr"] + s["size"])
                if s["type"] == 1 and s["size"]:          # PROGBITS (NOBITS is zero)
                    image.append((s["addr"], elf_bytes[s["off"]:s["off"] + s["size"]]))
        top = ((end + 0xFFFF) & -0x10000) + STACK_SIZE
        if prog.need_cabi:
            # the process runtime of LibPy: its heap starts above the stack
            pre = ["from libpy import memops as _lp",
                   "from libpy import cabi as _c",
                   f"M = _c.memory({top})"]
        else:
            pre = ["from libpy import memops as _lp",
                   "from libpy.process import FlatMemory as _FlatMemory",
                   f"M = _FlatMemory({top})",
                   "_lp.bind(M)"]
        for a, data in image:
            pre.append(f"M.buf[{a}:{a + len(data)}] = {bytes(data)!r}")
        if prog.need_cabi:
            pre += [f"_c.vars_at({s['addr']})" for s in elf["sections"] if s["name"] == VARS_SECTION]
        pre.append(f"_sp = {top}")
        pre.append(f"_sl = {top - STACK_SIZE}")
        if prog.tls:
            pre.append(f"_tp = {prog.tls[2]}")
        mod.body += ast.parse("\n".join(pre)).body
    # helpers named by the generated code (as_type and the like add no entry themselves),
    # with the helpers they call
    used = {n.id for d in defs for n in ast.walk(d) if isinstance(n, ast.Name)} | set(helpers)
    need = set()
    todo = [h for h in HELPERS if h in used]
    while todo:
        h = todo.pop()
        if h not in need:
            need.add(h)
            todo += HELPER_DEPS.get(h, [])
    for h in sorted(need):
        mod.body += ast.parse(HELPERS[h]).body
    mod.body += defs
    if prog.need_fn or prog.need_cabi:
        # function pointers: the function's address is its number in the registry
        items = [f"{f.addr}: {f.pyname}" for f in funcs]
        if prog.need_cabi:
            items += [f"{a}: _c.{n}" for a, n in sorted(prog.cabi.items())]
        mod.body += ast.parse("_FN = {" + ", ".join(items) + "}").body
        if prog.need_cabi:
            mod.body += ast.parse("_GN = _c.tasks.functions(_FN)\n_FN = _c.FN" if tasks else
                                  "_c.FN.update(_FN)\n_FN = _c.FN").body
    if entry is not None and prog.need_cabi:
        main, n = entry.pyname, len(entry.params)
        call = f"_c.start({main}, {n}, sys.argv)"
        if tasks:
            tls = prog.tls and f", ({prog.tls[2]}, {prog.tls[1] - prog.tls[2]})" or ""
            call = f"_c.start_tasks(globals(), {main}, {n}, sys.argv{tls})"
            mod.body += ast.parse(          # for a program that runs asyncio itself
                "async def _run_async(argv):\n"
                f"    return await _c.start_async(globals(), {main}, {n}, argv{tls})\n").body
        mod.body += ast.parse(
            "if __name__ == '__main__':\n"
            "    import sys\n"
            "    sys.setrecursionlimit(20000)\n"
            f"    sys.exit({call})\n").body
    elif entry is not None:
        mod.body += ast.parse(
            "if __name__ == '__main__':\n"
            "    import sys\n"
            f"    sys.exit({entry.pyname}() & 0xff)\n").body
    ast.fix_missing_locations(mod)
    return "# materialized by pymat (pygen IR)\n" + ast.unparse(mod) + "\n"


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("elf")
    ap.add_argument("-o", dest="out", required=True)
    ap.add_argument("--libpy", default=LIBPY,
                    help="LibPy root (default: lib/py of this tree)")
    ap.add_argument("-fsanitize", dest="sanitize", default="",
                    help="alignment: every access through a pointer checks its address")
    ap.add_argument("-Walign", action="store_true",
                    help="report casts whose alignment the compiler turned into a fork or slow path")
    ap.add_argument("--align-refuted", choices=("error", "warn"), default="error")
    ap.add_argument("-ffast-float", dest="fast_float", action="store_true",
                    help="FLT_EVAL_METHOD 1: float operations in double, rounded only by "
                         "stores and casts")
    ap.add_argument("-O", dest="level", type=int, choices=(0, 1), default=1,
                    help="0: the translation as it is; 1: optimized by pyopt (default)")
    ap.add_argument("-fstacks", dest="stacks", action="store_true",
                    help="tasks as stacks that switch, not generators: CPython 3.13 or 3.14 with ctypes")
    ap.add_argument("-fno-whole-program", dest="whole", action="store_false",
                    help="the functions of the module are called from outside: keep them all, "
                         "assume nothing about their arguments")
    ap.add_argument("-finline-functions", dest="inline", action="store_true", default=False,
                    help="put the bodies of small functions in place of their calls: some 5%% "
                         "faster, slower to translate")
    ap.add_argument("-fno-inline-functions", dest="inline", action="store_false",
                    help="only the functions marked always_inline (default)")
    ap.add_argument("--inline-report", dest="inline", action="store_const", const="report",
                    help="-finline-functions, and print what was inlined, what was not and why")
    o = ap.parse_args(argv)
    san = set(filter(None, o.sanitize.split(",")))
    if san - {"alignment"}:
        ap.error("-fsanitize: only alignment")
    opts = Options(sanitize="alignment" in san, warn_align=o.Walign,
                   refuted_warn=o.align_refuted == "warn", fast_float=o.fast_float,
                   optimize=o.level > 0, whole=o.whole, inline=o.inline,
                   stacks=o.stacks)
    try:
        src = materialize(open(o.elf, "rb").read(), o.libpy, opts)
    except PymatError as e:
        sys.exit(f"pymat: {o.elf}: {e}")
    with open(o.out, "w") as fp:
        fp.write(src)


if __name__ == "__main__":
    main(sys.argv[1:])
