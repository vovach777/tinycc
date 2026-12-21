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
import struct
import sys

if sys.version_info < (3, 13):
    sys.exit("pymat: Python 3.13+ required (py313-cpython-libpy)")

EM_PYGEN = 0x5059
SHF_EXECINSTR = 0x4

INT_TYPES = {
    "i8": (8, True), "u8": (8, False), "i16": (16, True), "u16": (16, False),
    "i32": (32, True), "u32": (32, False), "i64": (64, True), "u64": (64, False),
}
FLOAT_TYPES = ("f32", "f64")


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
        secs.append(dict(name=name, type=typ, flags=flags, addr=addr, off=off, size=size))
    strtab = secs[e_shstrndx]
    for s in secs:
        raw = data[strtab["off"] + s["name"]:]
        s["name"] = raw[:raw.index(b"\0")].decode()
    return dict(type=e_type, entry=e_entry, sections=secs)


# ---------------------------------------------------------------- IR parsing

class Insn:
    __slots__ = ("addr", "op", "ty", "args", "text")

    def __init__(self, addr, op, ty, args, text):
        self.addr, self.op, self.ty, self.args, self.text = addr, op, ty, args, text


class Func:
    def __init__(self, name, addr):
        self.name, self.addr = name, addr
        self.params = []        # [(slot, type)]
        self.sret = None
        self.frame = 0
        self.body = []          # [Insn]


def parse_ir(text_bytes, base):
    funcs, cur = [], None
    pos = 0
    for raw in text_bytes.split(b"\n"):
        addr = base + pos
        pos += len(raw) + 1
        line = raw.decode().strip()
        if not line:
            continue
        head, _, rest = line.partition(" ")
        args = [a.strip() for a in rest.split(",")] if rest else []
        if head == ".func":
            cur = Func(rest, addr)
            funcs.append(cur)
            continue
        if cur is None:
            raise PymatError(f"IR outside a function at 0x{addr:x}: {line}")
        if head == ".param":
            slot, ty = rest.split()
            cur.params.append((slot, ty))
        elif head == ".sret":
            cur.sret = rest
        elif head == ".end":
            cur.frame = int(rest)
            cur = None
        else:
            op, _, ty = head.partition(".")
            cur.body.append(Insn(addr, op, ty, args, line))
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


class FuncGen:
    def __init__(self, f, helpers):
        self.f = f
        self.helpers = helpers
        self.stmts = []
        self.regs = {}          # reg name -> pending Val (not yet emitted)
        self.uses = {}          # (reg, def index) -> number of uses
        self.slot_types = {}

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
        if ins.op in ("st", "ret"):
            return None
        return ins.args[0] if ins.args else None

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
        else:
            for a in ins.args[1:]:
                out += self.regs_in(a)
        return out

    def operand(self, a):
        if a.startswith("r"):
            v = self.regs.pop(a, None)
            if v is None:
                raise PymatError(f"{self.f.name}: register {a} used before definition")
            if isinstance(v, str):      # materialized into a variable
                self.regs[a] = v
                return Val(name(v), self.var_norm.get(v), frozenset([v]))
            return v
        if a.startswith("#f:"):
            unsupported("float constants", 6)
        if a.startswith("#"):
            n = int(a[1:])
            return Val(const(n), None, frozenset())
        if a.startswith("$"):
            unsupported("symbol addresses", 4)
        raise PymatError(f"{self.f.name}: bad operand {a}")

    def flush_reads(self, written):
        """A write to `written` is about to happen: materialize pending
        register values that read it, so they see the old value."""
        for r, v in list(self.regs.items()):
            if isinstance(v, Val) and written in v.reads:
                self.materialize(r, v)

    def materialize(self, r, v):
        var = f"_{r}"
        self.flush_reads(var)
        self.stmts.append(ast.Assign([name(var, True)], v.node))
        self.var_norm[var] = v.norm
        self.regs[r] = var

    def define(self, idx, r, v):
        uses = self.def_uses.get(idx, 0)
        if uses == 1:
            self.regs[r] = v            # inlined into its single use
        elif uses > 1:
            self.materialize(r, v)
        else:
            self.regs.pop(r, None)      # dead value (IR values have no side effects)

    def gen(self):
        f = self.f
        self.var_norm = {}
        self.count_uses()
        args = []
        for slot, ty in f.params:
            var = slot_var(slot)
            args.append(ast.arg(var))
            self.slot_types[var] = ty
            self.var_norm[var] = ty
        for i, ins in enumerate(f.body):
            self.insn(i, ins)
        body = self.stmts or [ast.Pass()]
        return ast.FunctionDef(
            name=py_name(f), args=ast.arguments(posonlyargs=[], args=args, kwonlyargs=[],
                                                 kw_defaults=[], defaults=[]),
            body=body, decorator_list=[], returns=None, type_params=[])

    def insn(self, i, ins):
        op, ty, a = ins.op, ins.ty, ins.args
        if op == "mov":
            v = self.operand(a[1])
            if a[1].startswith("#"):
                v = Val(as_type(v, ty), ty)
            self.define(i, a[0], v)
        elif op == "ld":
            base = a[1].strip("[]")
            if base.startswith("L"):
                var = slot_var(base)
                stored = self.slot_types.get(var)
                node = name(var)
                if stored is None:
                    raise PymatError(f"{self.f.name}: local {base} read before any store")
                # subtype access: a narrower or differently signed view of the slot
                v = Val(node, stored, frozenset([var]))
                if stored != ty:
                    v = Val(norm_node(node, ty), ty, frozenset([var]))
                self.define(i, a[0], v)
            else:
                unsupported("memory loads", 4)
        elif op == "st":
            base = a[0].strip("[]")
            if not base.startswith("L"):
                unsupported("memory stores", 4)
            var = slot_var(base)
            v = self.operand(a[1])
            prev = self.slot_types.get(var)
            if prev is not None and INT_TYPES.get(prev, (0,))[0] > INT_TYPES.get(ty, (0,))[0]:
                unsupported("partial store into a wider local", 4)
            self.flush_reads(var)
            self.stmts.append(ast.Assign([name(var, True)], as_type(v, ty)))
            self.slot_types[var] = ty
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
            if a:
                x = self.operand(a[0])
                self.stmts.append(ast.Return(as_type(x, ty) if ty in INT_TYPES else x.node))
            else:
                self.stmts.append(ast.Return(None))
        elif op == "addr":
            unsupported("addresses of locals and symbols", 4)
        elif op in ("call", "jmp", "br"):
            unsupported(op, 3 if op != "call" else 5)
        else:
            raise PymatError(f"{self.f.name}: unknown IR at 0x{ins.addr:x}: {ins.text}")

    def shift_count(self, y, w):
        if isinstance(y.node, ast.Constant):
            return const(y.node.value & (w - 1))
        return binop(y.node, ast.BitAnd(), const(w - 1))


HELPERS = {
    "_sdiv": """
def _sdiv(a, b):
    q = abs(a) // abs(b)
    return -q if (a < 0) != (b < 0) else q
""",
    "_srem": """
def _srem(a, b):
    r = abs(a) % abs(b)
    return -r if a < 0 else r
""",
}


def py_name(f):
    return f.pyname


def materialize(elf_bytes):
    elf = read_elf(elf_bytes)
    funcs = []
    for s in elf["sections"]:
        if s["flags"] & SHF_EXECINSTR and s["type"] == 1:
            funcs += parse_ir(elf_bytes[s["off"]:s["off"] + s["size"]], s["addr"])
    seen = {}
    for f in funcs:
        n = f.name if f.name.isidentifier() else "f"
        if n in seen or n.startswith("_"):
            n = f"{n}__{f.addr:x}"
        seen[n] = f
        f.pyname = n
    by_addr = {f.addr: f for f in funcs}
    helpers = set()
    defs = [FuncGen(f, helpers).gen() for f in funcs]
    mod = ast.Module(body=[], type_ignores=[])
    for h in sorted(helpers):
        mod.body += ast.parse(HELPERS[h]).body
    mod.body += defs
    entry = by_addr.get(elf["entry"])
    if entry is not None:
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
    o = ap.parse_args(argv)
    try:
        src = materialize(open(o.elf, "rb").read())
    except PymatError as e:
        sys.exit(f"pymat: {o.elf}: {e}")
    with open(o.out, "w") as fp:
        fp.write(src)


if __name__ == "__main__":
    main(sys.argv[1:])
