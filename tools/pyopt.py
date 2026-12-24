"""pyopt: the optimizer of pymat, over the Python AST of one function.

Value numbering on structured code.  Every variable and every known memory cell has a
value number; equal numbers are equal values.  A value number has a range.  From these:

- a value computed or loaded before is not computed again (a variable that holds it, or a
  temporary `_cN` bound with := where it is first evaluated);
- a stored value is known until a store that may overlap it, or a call;
- a conversion whose operand is already in range goes away; `if i < n` bounds i in the branch;
- assignments to variables nobody reads go away.

Memory: all views share the same bytes, so a store kills every cell that may overlap it,
whatever its view.  Cells are apart only when they have the same base value and disjoint
offsets, or both have constant addresses.

Python ints are exact: nothing here relies on overflow being undefined, a conversion goes
only when the range proves it."""
import ast
import bisect
import copy
import math
import re
import struct
import sys

INF = None                      # an unknown range
M64 = (1 << 64) - 1
VIEWS = {"buf": ("u8", 0), "i8": ("i8", 0), "i16": ("i16", 1), "u16": ("u16", 1),
         "i32": ("i32", 2), "u32": ("u32", 2), "i64": ("i64", 3), "u64": ("u64", 3),
         "f32": ("f32", 2), "f64": ("f64", 3)}
SIZE = {"i8": 1, "u8": 1, "i16": 2, "u16": 2, "i32": 4, "u32": 4, "i64": 8, "u64": 8,
        "f32": 4, "f64": 8}
FORMAT = {"i8": "b", "u8": "B", "i16": "h", "u16": "H", "i32": "i", "u32": "I", "i64": "q",
          "u64": "Q", "f32": "f", "f64": "d"}
OPS = {k.__name__: k for k in (ast.Add, ast.Sub, ast.Mult, ast.BitAnd, ast.BitOr, ast.BitXor,
                               ast.LShift, ast.RShift)}
# helpers of pymat without side effects (a trap repeats itself)
PURE = {"_f32", "_i2f32", "_fdiv", "_fbits", "_sdiv", "_srem"}
UNPACK = re.compile(r"(un)?pack_(b?)([iuf]\d+)$")
MAXWORK = 5_000_000             # branches * variables: a state is copied at every branch
MAXNODES = 1_000_000            # a function of more is left as it is
MAXCELLS = 256                  # known memory cells; the oldest go
MAXBITS = 1 << 60               # a mask stays when the number under it would grow past this


CHILDREN = {ast.Name: (), ast.Constant: (), ast.BinOp: ("left", "right"), ast.UnaryOp: ("operand",),
            ast.Attribute: ("value",), ast.Subscript: ("value", "slice"),
            ast.NamedExpr: ("target", "value"), ast.IfExp: ("test", "body", "orelse"),
            ast.Compare: ("left", "comparators"), ast.BoolOp: ("values",),
            ast.Call: ("func", "args", "keywords"), ast.Assign: ("targets", "value"),
            ast.Expr: ("value",), ast.If: ("test", "body", "orelse"),
            ast.While: ("test", "body", "orelse"), ast.Return: ("value",)}


def walk(n):
    """ast.walk without contexts and operators, which nobody here looks for."""
    todo = [n]
    while todo:
        n = todo.pop()
        yield n
        fields = CHILDREN.get(type(n))
        if fields is None:
            todo.extend(ast.iter_child_nodes(n))
            continue
        for f in fields:
            v = getattr(n, f, None)
            if type(v) is list:
                todo.extend(v)
            elif isinstance(v, ast.AST):
                todo.append(v)


def type_range(ty):
    if ty == "bool":
        return 0, 1
    if ty is None or ty[0] not in "iu":
        return INF
    n = int(ty[1:])
    return (-(1 << n - 1), (1 << n - 1) - 1) if ty[0] == "i" else (0, (1 << n) - 1)


def is_int(e):
    return isinstance(e, ast.Constant) and type(e.value) is int


def is_op(e, op):
    return isinstance(e, ast.BinOp) and isinstance(e.op, op)


def const(v):
    return ast.Constant(v) if v >= 0 else ast.UnaryOp(ast.USub(), ast.Constant(-v))


def load(n):
    return ast.Name(n, ast.Load())


def conv_of(e):
    """(x, H) if e is the conversion (x + H & 2H-1) - H to a signed type."""
    if is_op(e, ast.Sub) and is_int(e.right) and is_op(e.left, ast.BitAnd) \
            and is_int(e.left.right) and is_op(e.left.left, ast.Add) and is_int(e.left.left.right):
        h = e.right.value
        if h > 0 and h & h - 1 == 0 and e.left.left.right.value == h and e.left.right.value == 2 * h - 1:
            return e.left.left.left, h
    return None


def make_conv(x, h):
    return ast.BinOp(ast.BinOp(ast.BinOp(x, ast.Add(), ast.Constant(h)), ast.BitAnd(),
                               ast.Constant(2 * h - 1)), ast.Sub(), ast.Constant(h))


def hull(a, b):
    return INF if a is INF or b is INF else (min(a[0], b[0]), max(a[1], b[1]))


def within(r, lo, hi):
    return r is not INF and r[0] >= lo and r[1] <= hi


def op_range(op, a, b):
    """The range of `a op b`."""
    if a is not INF and b is not INF and a[0] == a[1] and b[0] == b[1] and \
            isinstance(op, (ast.BitAnd, ast.BitOr, ast.BitXor)):
        x, y = a[0], b[0]
        v = x & y if isinstance(op, ast.BitAnd) else x | y if isinstance(op, ast.BitOr) else x ^ y
        return v, v
    if isinstance(op, ast.BitAnd):
        if a is not INF and b is not INF and a[0] >= 0 and b[0] >= 0:
            return 0, min(a[1], b[1])
        for r in (a, b):
            if r is not INF and r[0] >= 0:
                return 0, r[1]
    if a is INF or b is INF:
        if isinstance(op, ast.Mod) and b is not INF and b[0] > 0 and a is not INF:
            return 0, b[1] - 1
        return INF
    if isinstance(op, ast.Add):
        return a[0] + b[0], a[1] + b[1]
    if isinstance(op, ast.Sub):
        return a[0] - b[1], a[1] - b[0]
    if isinstance(op, ast.Mult):
        p = [x * y for x in a for y in b]
        return min(p), max(p)
    if isinstance(op, ast.LShift) and 0 <= b[0] and b[1] <= 64:
        p = [x << y for x in a for y in b]
        return min(p), max(p)
    if isinstance(op, ast.RShift) and 0 <= b[0]:
        p = [x >> y for x in a for y in b]
        return min(p), max(p)
    if isinstance(op, (ast.BitAnd, ast.BitOr, ast.BitXor)):
        n = max((x if x >= 0 else ~x).bit_length() for x in a + b)
        return (0 if a[0] >= 0 and b[0] >= 0 else -(1 << n)), (1 << n) - 1
    if isinstance(op, ast.Mod) and b[0] > 0:
        return 0, b[1] - 1
    if isinstance(op, ast.FloorDiv) and b[0] > 0 and a[0] >= 0:
        return 0, a[1] // b[0]
    return INF


class Program:
    """What is known about the whole program: read-only data, types of results, and the
    ranges of arguments seen at every call of a function whose callers are all optimized."""

    def __init__(self, sections=(), results=None):
        self.ro = sorted(sections)          # (address, bytes)
        self.results = results or {}        # function -> C type
        self.args = {}                      # function -> [range of each argument]

    def read(self, ty, a):
        """The value of a cell in read-only data, or None."""
        k = bisect.bisect_right(self.ro, a, key=lambda s: s[0]) - 1
        if k < 0 or a + SIZE[ty] > self.ro[k][0] + len(self.ro[k][1]):
            return None
        v = struct.unpack_from("<" + FORMAT[ty], self.ro[k][1], a - self.ro[k][0])[0]
        return v if type(v) is int or math.isfinite(v) else None

    def unseen(self, nodes):
        """Calls in something the walk does not enter: nothing is known of their arguments."""
        for n in nodes:
            for x in ast.walk(n):
                if isinstance(x, ast.Call) and isinstance(x.func, ast.Name):
                    self.args[x.func.id] = []

    def called(self, f, ranges):
        old = self.args.get(f)
        self.args[f] = ranges if old is None else \
            [hull(x, y) for x, y in zip(old, ranges)] if len(old) == len(ranges) else \
            [INF] * len(old)


class Loop:
    """A loop being walked: the state before it, and what is computed there for it."""

    def __init__(self, pre, depth):
        self.pre, self.depth = pre, depth
        self.hoist = {}                     # value number -> [id, variable]
        self.stmts = []


class State:
    __slots__ = ("vn", "mem", "avail", "hold", "fact")

    def __init__(self):
        self.vn = {}            # variable -> value number
        self.mem = {}           # (type, base number, offset) -> value number
        self.avail = {}         # value number -> [id of its first evaluation, temporary]
        self.hold = {}          # value number -> a variable that got it
        self.fact = {}          # value number -> range known here from conditions

    def copy(self):
        s = State()
        s.vn, s.mem, s.avail = self.vn.copy(), self.mem.copy(), self.avail.copy()
        s.hold, s.fact = self.hold.copy(), self.fact.copy()
        return s


def assigned(nodes):
    """Variables written anywhere in nodes, and whether memory may be."""
    names, mem = set(), False
    for n in nodes:
        for x in walk(n):
            if isinstance(x, ast.Name) and not isinstance(x.ctx, ast.Load):
                names.add(x.id)
            elif isinstance(x, ast.Subscript) and not isinstance(x.ctx, ast.Load):
                mem = True
            elif isinstance(x, ast.Call) and not pure_call(x):
                mem = True
    return names, mem


def pure_call(c):
    f = c.func
    if isinstance(f, ast.Name):
        return f.id in PURE
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "_lp":
        return f.attr.startswith("unpack_")
    return False


def leaves(body):
    """Control never runs off the end of body."""
    if not body:
        return False
    s = body[-1]
    if isinstance(s, (ast.Return, ast.Break, ast.Continue, ast.Raise)):
        return True
    if isinstance(s, ast.If):
        return leaves(s.body) and leaves(s.orelse)
    return isinstance(s, ast.While) and isinstance(s.test, ast.Constant) and bool(s.test.value) \
        and not has_break(s.body)


def has_break(body):
    """A `break` of the loop whose body this is."""
    for s in body:
        if isinstance(s, ast.Break):
            return True
        if isinstance(s, ast.While):
            if has_break(s.orelse):
                return True
            continue
        for f in ("body", "orelse", "finalbody"):
            if has_break(getattr(s, f, None) or []):
                return True
        if any(has_break(h.body) for h in getattr(s, "handlers", ())):
            return True
    return False


# ---------------------------------------------------------------- the shape of loops

def negate(t):
    if isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not):
        return t.operand
    flip = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq}       # an order is not flipped: NaN
    if isinstance(t, ast.Compare) and len(t.ops) == 1 and type(t.ops[0]) in flip:
        return ast.Compare(t.left, [flip[type(t.ops[0])]()], t.comparators)
    return ast.UnaryOp(ast.Not(), t)


def shape(body):
    """`while True: if c: A; continue / else: break` is `while c: A`."""
    out = []
    for s in body:
        for f in ("body", "orelse", "finalbody"):
            if getattr(s, f, None):
                setattr(s, f, shape(getattr(s, f)))
        for h in getattr(s, "handlers", ()):
            h.body = shape(h.body)
        after = []
        if isinstance(s, ast.While) and isinstance(s.test, ast.Constant) and s.test.value is True \
                and isinstance(s.body[0], ast.If):
            i, rest = s.body[0], s.body[1:]
            for stay, go, t in ((i.body, i.orelse, i.test), (i.orelse, i.body, None)):
                # `go` leaves the loop; `stay` (and what follows the if) is its body
                if not go or not leaves(go) or isinstance(go[-1], ast.Continue):
                    continue
                if go is i.orelse and rest and leaves(stay) and not rest == []:
                    continue
                alone = len(go) == 1 and isinstance(go[0], ast.Break)
                inner = stay + rest
                if len(inner) > 1 and isinstance(inner[-1], ast.Continue):
                    inner = inner[:-1]
                if not inner or not alone and (has_break(inner) or has_break(go) or
                                               has_continue(go)):
                    continue
                s.test = t if t is not None else negate(i.test)
                s.body = inner
                after = [] if alone else go
                break
        out.append(s)
        out += after
        if after:
            break                       # it leaves: nothing after it is reached
    return out


def has_continue(body):
    for s in body:
        if isinstance(s, ast.Continue):
            return True
        if isinstance(s, ast.While):
            continue
        for f in ("body", "orelse", "finalbody"):
            if has_continue(getattr(s, f, None) or []):
                return True
        if any(has_continue(h.body) for h in getattr(s, "handlers", ())):
            return True
    return False


# ---------------------------------------------------------------- value numbering

class Numbering:
    """One walk over a function.  mode 0: simplify; 1: also count the uses of values that
    are already there; 2: bind and use temporaries."""

    def __init__(self, types, volatile, mode, plan, first_tmp=0, prog=None):
        self.types, self.volatile = types, volatile
        self.prog = prog or Program()
        self.inside = []        # the loops around this point, outermost first
        self.depth = 0          # conditions around this point
        self.hoists = 0
        self.mode, self.plan = mode, plan
        self.table = {}         # key -> value number
        self.range = []         # value number -> range
        self.key = []
        self.ids = 0
        self.tmps = first_tmp
        self.rewrite = mode == 0        # patterns over nodes; later modes see temporaries
        self.loops = {}
        self.eff = 0            # effects met (calls, :=): such an expression is not dropped
        self.log = []           # uses counted, to undo
        self.new = []           # values made available, to undo

    # numbers

    def number(self, key, rng=INF):
        n = self.table.get(key)
        if n is None:
            n = self.table[key] = len(self.range)
            self.range.append(rng)
            self.key.append(key)
        return n

    def fresh(self, rng=INF):
        self.range.append(rng)
        self.key.append(None)
        return len(self.range) - 1

    def rng(self, st, n):
        return st.fact.get(n, self.range[n])

    def var(self, st, v):
        n = st.vn.get(v)
        if n is None:
            n = st.vn[v] = self.number(("init", v), type_range(self.types.get(v)))
        return n

    # state changes

    def forget(self, st, names, mem):
        for v in names:
            st.vn[v] = self.fresh(type_range(self.types.get(v)))
        if mem:
            st.mem.clear()

    def join(self, a, b):
        """The state after two ways come together (None: that way does not arrive)."""
        if a is None or b is None:
            return a if b is None else b
        if a is b:
            return a
        s = State()
        for v in a.vn.keys() | b.vn.keys():
            x, y = self.var(a, v), self.var(b, v)
            s.vn[v] = x if x == y else self.fresh(hull(self.rng(a, x), self.rng(b, y)))
        s.mem = {k: n for k, n in a.mem.items() if b.mem.get(k) == n}
        s.avail = {n: e for n, e in a.avail.items() if b.avail.get(n) is e}
        s.hold = {n: v for n, v in a.hold.items() if s.vn.get(v) == n}
        for n in a.fact.keys() & b.fact.keys():
            s.fact[n] = hull(a.fact[n], b.fact[n])
        return s

    def split(self, idx, view, st):
        """(type, base number, offset) of the cell M.view[idx]; None if not understood."""
        ty, k = VIEWS[view]
        if k:
            if not (is_op(idx, ast.RShift) and is_int(idx.right) and idx.right.value == k):
                if is_int(idx):
                    return ty, -1, idx.value << k
                return None
            idx = idx.left
        return self.cell(ty, idx, st)

    def cell(self, ty, a, st):
        off = 0
        while True:
            if is_op(a, ast.Add) and is_int(a.right):
                off, a = off + a.right.value, a.left
            elif is_op(a, ast.Sub) and is_int(a.right):
                off, a = off - a.right.value, a.left
            elif is_op(a, ast.Add) and isinstance(a.right, ast.UnaryOp) and \
                    isinstance(a.right.op, ast.USub) and is_int(a.right.operand):
                off, a = off - a.right.operand.value, a.left
            else:
                break
        if is_int(a):
            return ty, -1, off + a.value
        n = self.peek(a, st)
        if n is None:
            return None
        # a variable that holds `base + constant`
        while self.key[n] is not None and self.key[n][0] == "Add" and \
                (k := self.key[self.key[n][2]]) is not None and k[0] == "const" and k[1] == "int":
            off, n = off + int(k[2]), self.key[n][1]
        return ty, n, off

    def peek(self, e, st):
        """The value number of e without evaluating it."""
        mode, self.mode = self.mode, 0
        try:
            if any(isinstance(x, (ast.NamedExpr, ast.Call)) for x in walk(e)):
                return None
            return self.ev(e, st)[1]
        finally:
            self.mode = mode

    def store(self, st, cell, n):
        """A store to cell (None: anywhere) of value n (None: unknown)."""
        if cell is None:
            st.mem.clear()
            return
        ty, base, off = cell
        end = off + SIZE[ty]
        for k in [k for k in st.mem if k[1] != base or k[2] < end and off < k[2] + SIZE[k[0]]]:
            del st.mem[k]
        if n is not None:
            r = type_range(ty)
            if ty == "f64" or r is not INF and within(self.rng(st, n), *r):
                self.keep(st, cell, n)

    @staticmethod
    def keep(st, cell, n):
        st.mem[cell] = n
        if len(st.mem) > MAXCELLS:
            del st.mem[next(iter(st.mem))]

    # expressions: ev(e, st) -> (node, value number)

    def ev(self, e, st):
        if isinstance(e, ast.Constant):
            v = e.value
            return e, self.number(("const", type(v).__name__, repr(v)),
                                  (v, v) if type(v) is int else (int(v), int(v))
                                  if type(v) is bool else INF)
        if isinstance(e, ast.Name):
            if e.id in self.volatile:
                return e, self.fresh()
            n = self.var(st, e.id)
            r = self.rng(st, n)
            if r is not INF and r[0] == r[1]:
                return const(r[0]), self.number(("const", "int", repr(r[0])), r)
            k = self.known(n, st)
            if k is None:
                st.hold[n] = e.id
            return k or e, n
        if isinstance(e, ast.NamedExpr):
            v, n = self.ev(e.value, st)
            self.eff += 1
            self.bind(st, e.target.id, n)
            return ast.NamedExpr(e.target, v), n
        if isinstance(e, ast.BoolOp) or isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.Not):
            node, t, f = self.cond(e, st, value=True)
            self.replace(st, self.join(t, f))
            return node, self.fresh((0, 1) if isinstance(e, ast.UnaryOp) else INF)
        mark, eff = (len(self.log), len(self.new)), self.eff
        node, key, rng = self.build(e, st)
        if key is None:
            return node, self.fresh(rng)
        if key[0] == "same":                        # it came down to one of its parts
            return node, key[1]
        if key[0] == "both":                        # two ways to one value
            n = key[1]
        elif key[0] == "ld":
            n = st.mem.get(key[1])
            if n is None:
                n = self.fresh(rng)
                self.keep(st, key[1], n)
        else:
            # the number stands for this expression everywhere, its range here may come
            # from a condition: it belongs to the state, not to the number
            n = self.number(key, rng if key[0] == "conv" else INF)
            if rng is not INF:
                old = self.rng(st, n)
                if old is INF or rng[0] > old[0] or rng[1] < old[1]:
                    st.fact[n] = rng if old is INF else (max(rng[0], old[0]), min(rng[1], old[1]))
        if self.eff != eff:
            return node, n
        r = self.rng(st, n)
        if r is not INF and r[0] == r[1] and isinstance(node, ast.BinOp):
            self.undo(st, mark)
            return const(r[0]), n
        if isinstance(node, (ast.Name, ast.Constant)):
            return node, n
        k = self.known(n, st)
        if k is not None:
            self.undo(st, mark)
            return k, n
        if not self.mode or isinstance(node, ast.UnaryOp) and is_int(node.operand):
            return node, n
        for lp in self.inside:
            a = lp.hoist.get(n)
            if a is not None:
                self.undo(st, mark)
                return load(a[1]) if self.mode == 2 else node, n
        for lp in self.inside:
            if lp.depth == self.depth and self.before(n, lp):
                self.undo(st, mark)
                x = self.rebuild(n, lp, True)
                self.hoists += 1
                a = lp.hoist[n] = [0, f"_l{self.hoists}"]
                self.new.append((lp, n))
                lp.stmts.append((n, ast.Assign([ast.Name(a[1], ast.Store())], x)))
                return load(a[1]) if self.mode == 2 else node, n
        a = st.avail.get(n)
        if a is not None:
            self.undo(st, mark)
            if self.mode == 1:
                self.log.append(a[0])
                self.plan[a[0]] = self.plan.get(a[0], 0) + 1
                return node, n
            return load(a[1]), n
        self.ids += 1
        a = st.avail[n] = [self.ids, None]
        self.new.append(n)
        if self.mode == 2 and self.plan.get(a[0]):
            self.tmps += 1
            a[1] = f"_c{self.tmps}"
            return ast.NamedExpr(ast.Name(a[1], ast.Store()), node), n
        return node, n

    def undo(self, st, mark):
        """The parts of an expression are not evaluated after all."""
        for i in self.log[mark[0]:]:
            self.plan[i] -= 1
        del self.log[mark[0]:]
        for n in self.new[mark[1]:]:
            if isinstance(n, tuple):
                lp, n = n
                del lp.hoist[n]
                lp.stmts = [x for x in lp.stmts if x[0] != n]
            else:
                st.avail.pop(n, None)
        del self.new[mark[1]:]

    def before(self, n, lp, top=True):
        """Value n can be computed before loop lp: arithmetic on values known there."""
        if self.known(n, lp.pre) is not None:
            return not top
        k = self.key[n]
        if k is not None and k[0] in OPS and len(k) == 3:
            if k[0] in ("LShift", "RShift") and not within(self.rng(lp.pre, k[2]), 0, 64):
                return False
            return self.before(k[1], lp, False) and self.before(k[2], lp, False)
        if k is not None and k[0] in ("conv", "neg", "inv"):
            return self.before(k[1], lp, False)
        return not top and n in lp.pre.avail

    def rebuild(self, n, lp, top=False):
        x = self.known(n, lp.pre)
        if x is not None:
            return x
        if not top and n in lp.hoist:
            return load(lp.hoist[n][1])
        k = self.key[n]
        if k is not None and k[0] in OPS and len(k) == 3:
            return ast.BinOp(self.rebuild(k[1], lp), OPS[k[0]](), self.rebuild(k[2], lp))
        if k is not None and k[0] == "conv":
            x, r = self.rebuild(k[1], lp), self.rng(lp.pre, k[1])
            return x if within(r, -k[2], k[2] - 1) else make_conv(x, k[2])
        if k is not None and k[0] in ("neg", "inv"):
            return ast.UnaryOp(ast.USub() if k[0] == "neg" else ast.Invert(), self.rebuild(k[1], lp))
        a = lp.pre.avail[n]
        if self.mode == 1 and a[0]:
            self.log.append(a[0])
            self.plan[a[0]] = self.plan.get(a[0], 0) + 1
        return load(a[1] or "?")

    def known(self, n, st):
        """A constant or a variable with value n."""
        r = self.rng(st, n)
        if r is not INF and r[0] == r[1]:
            return const(r[0])
        k = self.key[n]
        if k is not None and k[0] == "const" and k[1] == "int":
            return const(int(k[2]))
        v = st.hold.get(n)
        if v is not None and st.vn.get(v) == n:
            return load(v)
        return None

    def bind(self, st, v, n):
        if v in self.volatile:
            return
        st.vn[v] = n
        h = st.hold.get(n)
        if h is None or st.vn.get(h) != n:
            st.hold[n] = v

    def build(self, e, st):
        """(node, key or number or None, range) of an operation on evaluated operands."""
        if isinstance(e, ast.IfExp):
            test, t, f = self.cond(e.test, st)
            if t is None or f is None:
                x, n = self.ev(e.body if f is None else e.orelse, t or f)
                self.replace(st, t or f)
                if isinstance(test, ast.Constant):
                    return x, ("same", n), INF
                return ast.IfExp(test, x, x), None, self.rng(st, n)
            ca, cb = self.cell_of(e.body, t), self.cell_of(e.orelse, f)
            self.depth += 1
            a, x = self.ev(e.body, t)
            b, y = self.ev(e.orelse, f)
            self.depth -= 1
            rg = hull(self.rng(t, x), self.rng(f, y))
            self.replace(st, self.join(t, f))
            if ca is not None and ca == cb:         # the two accesses of an alignment fork
                self.keep(st, ca, x)
                y = x
            return ast.IfExp(test, a, b), ("both", x) if x == y else None, rg
        c = conv_of(e)
        if c is not None:
            x, n = self.ev(c[0], st)
            h, r = c[1], self.rng(st, n)
            if within(r, -h, h - 1):
                return x, ("same", n), r
            short = self.strip(x, 2 * h, st)    # may go below zero without its masks
            if within(r, 0, 2 * h - 1):         # one operation less
                if within(self.quick(short, st), 0, 2 * h - 1):
                    x = short
                return ast.BinOp(ast.BinOp(x, ast.BitXor(), ast.Constant(h)), ast.Sub(),
                                 ast.Constant(h)), ("conv", n, h), (-h, h - 1)
            return make_conv(short, h), ("conv", n, h), (-h, h - 1)
        if isinstance(e, ast.BinOp):
            return self.binop(e, st)
        if isinstance(e, ast.UnaryOp):
            x, n = self.ev(e.operand, st)
            r = self.rng(st, n)
            if isinstance(e.op, ast.USub):
                if is_int(x):
                    return const(-x.value), ("same", self.number(
                        ("const", "int", repr(-x.value)), (-x.value, -x.value))), INF
                return ast.UnaryOp(e.op, x), ("neg", n), INF if r is INF else (-r[1], -r[0])
            if isinstance(e.op, ast.Invert):
                return ast.UnaryOp(e.op, x), ("inv", n), INF if r is INF else (~r[1], ~r[0])
            return ast.UnaryOp(e.op, x), None, INF
        if isinstance(e, ast.Compare):
            return self.compare(e, st)
        if isinstance(e, ast.Subscript) and isinstance(e.ctx, ast.Load):
            return self.subscript(e, st)
        if isinstance(e, ast.Attribute):
            return e, None, INF
        if isinstance(e, ast.Call):
            return self.call(e, st)
        if isinstance(e, (ast.Tuple, ast.List)):
            return type(e)([self.ev(x, st)[0] for x in e.elts], e.ctx), None, INF
        if isinstance(e, ast.Starred):
            return ast.Starred(self.ev(e.value, st)[0], e.ctx), None, INF
        self.eff += 1
        self.prog.unseen([e])
        names, _ = assigned([e])                    # not ours: leave it, forget what it may do
        self.forget(st, names, True)
        return e, None, INF

    def binop(self, e, st):
        x, a = self.ev(e.left, st)
        y, b = self.ev(e.right, st)
        op, ra, rb = e.op, self.rng(st, a), self.rng(st, b)
        if isinstance(op, ast.BitAnd) and rb is not INF and rb[0] == rb[1] and rb[0] > 0 \
                and rb[0] & rb[0] + 1 == 0:         # a mask of low bits
            m = rb[0]
            if within(ra, 0, m):
                return x, ("same", a), ra
            x = self.strip(x, m + 1, st)
        elif isinstance(op, ast.BitOr) and self.rewrite:
            w = self.bytes(x, y, st)
            if w is not None:
                return w
        elif isinstance(op, (ast.Add, ast.Sub)) and is_int(y) and ra is not INF:
            if y.value == 0:
                return x, ("same", a), ra
            if self.rewrite and is_op(x, ast.Add) and is_int(x.right) and isinstance(op, ast.Add):
                y = ast.Constant(x.right.value + y.value)
                x = x.left
                k = self.key[a]
                if k is not None and k[0] == "Add":
                    b = self.number(("const", "int", repr(y.value)), (y.value, y.value))
                    a = k[1]
        elif isinstance(op, ast.Sub) and is_int(x) and x.value == 0 and rb is not INF:
            return ast.UnaryOp(ast.USub(), y), ("neg", b), (-rb[1], -rb[0])
        r = op_range(op, ra, rb)
        if isinstance(op, (ast.FloorDiv, ast.Mod)) and (rb is INF or rb[0] <= 0 <= rb[1]):
            r = INF if rb is INF else r             # may trap: kept, but a value like others
        key = (type(op).__name__, a, b)
        if isinstance(op, (ast.Add, ast.Mult, ast.BitAnd, ast.BitOr, ast.BitXor)) and a > b \
                and ra is not INF and rb is not INF and not is_int(y):
            key = (key[0], b, a)
        if ra is not INF and rb is not INF:
            r = op_range(op, ra, rb)
        return ast.BinOp(x, op, y), key, r

    def strip(self, e, m, st):
        """e with conversions that `mod m` makes useless taken out of it, while the numbers
        stay short."""
        def go(x):
            c = conv_of(x)
            if c is not None and 2 * c[1] >= m:
                return go(c[0])
            if is_op(x, ast.BitAnd) and is_int(x.right) and x.right.value & m - 1 == m - 1:
                return go(x.left)
            if is_op(x, ast.Sub) and is_int(x.right) and is_op(x.left, ast.BitXor) and \
                    is_int(x.left.right) and x.left.right.value == x.right.value and \
                    2 * x.right.value >= m and x.right.value & x.right.value - 1 == 0:
                return go(x.left.left)
            if isinstance(x, ast.BinOp) and isinstance(x.op, (ast.Add, ast.Sub, ast.Mult, ast.BitAnd,
                                                              ast.BitOr, ast.BitXor)):
                return ast.BinOp(go(x.left), x.op, go(x.right))
            if is_op(x, ast.LShift):
                return ast.BinOp(go(x.left), x.op, x.right)
            return x
        if any(isinstance(x, (ast.NamedExpr, ast.Call)) for x in walk(e)):
            return e                    # a temporary bound here is used elsewhere
        new = go(e)
        r = self.quick(new, st)
        return new if r is not INF and within(r, -MAXBITS, MAXBITS) else e

    def quick(self, e, st):
        """The range of a node made of evaluated parts."""
        if is_int(e):
            return e.value, e.value
        if isinstance(e, ast.Name) and e.id not in self.volatile:
            if e.id in st.vn or e.id in self.types:
                return self.rng(st, self.var(st, e.id))
            return INF
        c = conv_of(e)
        if c is not None:
            return -c[1], c[1] - 1
        if isinstance(e, ast.BinOp):
            return op_range(e.op, self.quick(e.left, st), self.quick(e.right, st))
        if isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.USub):
            r = self.quick(e.operand, st)
            return INF if r is INF else (-r[1], -r[0])
        if isinstance(e, ast.Subscript) and isinstance(e.value, ast.Attribute):
            return type_range(VIEWS.get(e.value.attr, (None,))[0])
        return INF

    def bytes(self, x, y, st):
        """M.buf[a] | M.buf[a+1] << 8 | ... read at once."""
        parts = []

        def flat(e):
            if is_op(e, ast.BitOr):
                flat(e.left)
                flat(e.right)
            else:
                parts.append(e)
        flat(x)
        flat(y)
        if len(parts) not in (2, 4, 8):
            return None
        at, first = {}, None
        for p in parts:
            sh = 0
            if is_op(p, ast.LShift) and is_int(p.right):
                sh, p = p.right.value, p.left
            if isinstance(p, ast.NamedExpr) or not (isinstance(p, ast.Subscript) and isinstance(
                    p.value, ast.Attribute) and p.value.attr == "buf"
                    and isinstance(p.value.value, ast.Name) and p.value.value.id == "M"):
                return None
            c = self.cell("u8", p.slice, st)
            if c is None or sh in at or sh % 8 or first is not None and c[1] != first:
                return None
            first = c[1]
            at[sh // 8] = c[2], p.slice
        n = len(parts)
        if sorted(at) != list(range(n)):
            return None
        lo = at[0][0]
        if all(at[i][0] == lo + i for i in range(n)):
            ty, order, a = f"u{8 * n}", "", at[0][1]
        elif all(at[i][0] == lo - i for i in range(n)):
            ty, order, a, lo = f"u{8 * n}", "b", at[n - 1][1], lo - n + 1
        else:
            return None
        if any(isinstance(z, (ast.NamedExpr, ast.Call)) for p in at.values() for z in walk(p[1])):
            return None
        node = ast.Subscript(ast.Call(ast.Attribute(load("_lp"), f"unpack_{order}{ty}", ast.Load()),
                                      [ast.Attribute(load("M"), "buf", ast.Load()), a], []),
                             ast.Constant(0), ast.Load())
        r = type_range(ty)
        if order:                       # a value of these bytes, by the bytes' own numbers
            ns = tuple(st.mem.get(("u8", first, lo + i)) for i in range(n))
            return (node, ("be",) + ns, r) if None not in ns else (node, None, r)
        return node, ("ld", (ty, first, lo)), r

    def compare(self, e, st):
        x, a = self.ev(e.left, st)
        if len(e.ops) != 1:
            ys = []
            t = st.copy()
            for i, y in enumerate(e.comparators):
                ys.append(self.ev(y, st if not i else t)[0])
            names, mem = assigned(e.comparators)
            self.forget(st, names, mem)
            return ast.Compare(x, e.ops, ys), None, (0, 1)
        y, b = self.ev(e.comparators[0], st)
        op = e.ops[0]
        if isinstance(op, (ast.Eq, ast.NotEq)) and self.rewrite:
            # conv(x) == c, x already a residue: x == c mod 2**N
            k, kb, c = self.key[a], self.key[b], conv_of(x)
            if k is not None and k[0] == "conv" and kb is not None and kb[0] == "const" \
                    and kb[1] == "int" and within(self.rng(st, k[1]), 0, 2 * k[2] - 1):
                v = int(kb[2])
                inner = c[0] if c is not None else x.left.left if is_op(x, ast.Sub) and \
                    is_op(x.left, ast.BitXor) else None
                if inner is not None and -k[2] <= v < k[2]:
                    v %= 2 * k[2]
                    x, a = inner, k[1]
                    y, b = ast.Constant(v), self.number(("const", "int", repr(v)), (v, v))
        key = (type(op).__name__, a, b)
        return ast.Compare(x, [op], [y]), key, self.decided(op, a, b, st)

    def decided(self, op, a, b, st):
        ra, rb = self.rng(st, a), self.rng(st, b)
        if ra is not INF and rb is not INF:
            k = type(op).__name__
            if k in ("Gt", "GtE"):
                k, ra, rb = {"Gt": "Lt", "GtE": "LtE"}[k], rb, ra
            if k == "Lt" and (ra[1] < rb[0] or ra[0] >= rb[1]):
                return (int(ra[1] < rb[0]),) * 2
            if k == "LtE" and (ra[1] <= rb[0] or ra[0] > rb[1]):
                return (int(ra[1] <= rb[0]),) * 2
            if k in ("Eq", "NotEq") and (ra[1] < rb[0] or ra[0] > rb[1]):
                return (int(k == "NotEq"),) * 2
            if k in ("Eq", "NotEq") and ra[0] == ra[1] == rb[0] == rb[1]:
                return (int(k == "Eq"),) * 2
        return 0, 1

    def subscript(self, e, st):
        v = e.value
        if isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name) and v.value.id == "M" \
                and v.attr in VIEWS and not isinstance(e.slice, ast.Slice):
            c = self.cell_of(e, st)
            if (x := self.constant(c)) is not None:
                return x
            i = self.index(e.slice, v.attr, st)
            ty = VIEWS[v.attr][0]
            return ast.Subscript(v, i, e.ctx), ("ld", c) if c is not None else None, type_range(ty)
        if isinstance(v, ast.Call) and is_int(e.slice) and e.slice.value == 0 \
                and isinstance(v.func, ast.Attribute) and isinstance(v.func.value, ast.Name) \
                and v.func.value.id == "_lp":
            m = UNPACK.match(v.func.attr)
            if m and m[1]:
                c = self.cell(m[3], v.args[1], st)
                if not m[2] and (x := self.constant(c)) is not None:
                    return x
                a, _ = self.ev(v.args[1], st)
                node = ast.Subscript(ast.Call(v.func, [v.args[0], a], []), e.slice, e.ctx)
                if m[2]:
                    return node, None, type_range(m[3])
                return node, ("ld", c) if c is not None else None, type_range(m[3])
        if isinstance(e.slice, ast.Slice):
            s = e.slice
            parts = [self.ev(p, st)[0] if p is not None else None for p in (s.lower, s.upper, s.step)]
            return ast.Subscript(v, ast.Slice(*parts), e.ctx), None, INF
        x = v if isinstance(v, (ast.Name, ast.Attribute)) else self.ev(v, st)[0]
        return ast.Subscript(x, self.ev(e.slice, st)[0], e.ctx), None, INF

    def constant(self, c):
        """What a load from read-only data at a constant address gives, for build."""
        v = self.prog.read(c[0], c[2]) if c is not None and c[1] == -1 else None
        if v is None:
            return None
        node = const(v) if type(v) is int else ast.Constant(v)
        return node, ("same", self.number(("const", type(v).__name__, repr(v)),
                                          (v, v) if type(v) is int else INF)), INF

    def cell_of(self, e, st):
        """The memory cell that e loads, or None."""
        if not isinstance(e, ast.Subscript):
            return None
        v = e.value
        if isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name) and v.value.id == "M" \
                and v.attr in VIEWS and not isinstance(e.slice, ast.Slice):
            return self.split(self.address(e.slice, v.attr, st), v.attr, st)
        if isinstance(v, ast.Call) and is_int(e.slice) and pure_call(v):
            m = UNPACK.match(v.func.attr) if isinstance(v.func, ast.Attribute) else None
            if m and m[1] and not m[2]:
                return self.cell(m[3], v.args[1], st)
        return None

    @staticmethod
    def plain(a):
        """An address without the := around it."""
        while isinstance(a, ast.NamedExpr):
            a = a.value
        return a

    def index(self, i, view, st):
        return self.ev(self.address(i, view, st), st)[0]

    def address(self, i, view, st):
        """The index of a view: an address as a signed number is the address."""
        k = VIEWS[view][1]
        a = i.left if k and is_op(i, ast.RShift) and is_int(i.right) and i.right.value == k else \
            i if not k else None
        c = conv_of(a) if a is not None else None
        if c is not None and c[1] == 1 << 63:
            n = self.peek(c[0], st)
            if n is not None and within(self.rng(st, n), 0, M64):
                i = ast.BinOp(c[0], ast.RShift(), i.right) if k else c[0]
        return i

    def call(self, e, st):
        f = e.func
        pure = pure_call(e)
        if not isinstance(f, (ast.Name, ast.Attribute)):
            f = self.ev(f, st)[0]
        if isinstance(f, ast.Name) and f.id == "_volatile":    # pymat: a read of its own
            ro, self.prog.ro = self.prog.ro, []                 # const volatile is read too
            st.mem.clear()
            x, n = self.ev(e.args[0], st)
            st.mem.clear()
            self.prog.ro = ro
            self.eff += 1
            return ast.Call(f, [x], []), None, self.rng(st, n)
        args, ns = [], []
        for x in e.args:
            x, n = self.ev(x, st)
            args.append(x)
            ns.append(n)
        kw = [ast.keyword(k.arg, self.ev(k.value, st)[0]) for k in e.keywords]
        node = ast.Call(f, args, kw)
        if pure and not e.keywords:
            return node, ("call", f.id, *ns) if isinstance(f, ast.Name) else None, INF
        self.eff += 1
        st.mem.clear()
        if not isinstance(f, ast.Name) or kw:
            return node, None, INF
        if self.mode == 2:
            self.prog.called(f.id, [] if any(isinstance(x, ast.Starred) for x in args) else
                             [self.rng(st, n) for n in ns])
        return node, None, type_range(self.prog.results.get(f.id))

    # conditions: (node, state if true, state if false); st itself is used up

    def cond(self, e, st, value=False):
        """A state is None when that way is not taken."""
        if isinstance(e, ast.BoolOp):
            is_and = isinstance(e.op, ast.And)
            vals, out = [], None
            for i, v in enumerate(e.values):
                self.depth += i > 0
                node, t, f = self.cond(v, st, value)
                self.depth -= i > 0
                go, stop = (t, f) if is_and else (f, t)
                out = stop if out is None else self.join(out, stop)
                if not (isinstance(node, ast.Constant) and stop is None):
                    vals.append(node)           # a value that always goes on is dropped
                st = go
                if go is None:
                    break
            node = ast.BoolOp(e.op, vals) if len(vals) > 1 else vals[0] if vals else \
                ast.Constant(is_and)
            return (node, st, out) if is_and else (node, out, st)
        if isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.Not):
            node, t, f = self.cond(e.operand, st, False)
            if isinstance(node, ast.Constant):
                return ast.Constant(not node.value), f, t
            return ast.UnaryOp(e.op, node), f, t
        eff = self.eff
        node, n = self.ev(e, st)
        r = self.rng(st, n)
        if r is not INF and (r[0] > 0 or r[1] < 0 or r[0] == r[1] == 0):
            yes = r[0] != 0 or r[1] != 0
            if self.eff == eff and not any(isinstance(x, ast.NamedExpr) for x in walk(node)):
                node = ast.Constant(yes)
            return node, st if yes else None, None if yes else st
        t, f = st, st.copy()
        x = self.plain(node)
        k = self.key[n]
        if k is not None and k[0] in FLIP and len(k) == 3:
            self.refine(t, k[0], k[1], k[2])
            self.refine(f, FLIP[k[0]], k[1], k[2])
        elif r is not INF:                      # a plain value: zero or not
            zero = self.number(("const", "int", "0"), (0, 0))
            self.refine(t, "NotEq", n, zero)
            self.refine(f, "Eq", n, zero)
        if not value and isinstance(node, ast.Compare) and is_int(x.comparators[0]) and \
                x.comparators[0].value == 0 and isinstance(x.ops[0], (ast.Eq, ast.NotEq)):
            node = x.left if isinstance(x.ops[0], ast.NotEq) else ast.UnaryOp(ast.Not(), x.left)
        return node, t, f

    def refine(self, st, op, a, b):
        ra, rb = self.rng(st, a), self.rng(st, b)
        if ra is INF or rb is INF:
            return
        (al, ah), (bl, bh) = ra, rb
        if op in ("Lt", "LtE"):
            d = op == "Lt"
            ah, bl = min(ah, bh - d), max(bl, al + d)
        elif op in ("Gt", "GtE"):
            d = op == "Gt"
            al, bh = max(al, bl + d), min(bh, ah - d)
        elif op == "Eq":
            al = bl = max(al, bl)
            ah = bh = min(ah, bh)
        else:
            if bl == bh:
                al, ah = al + (al == bl), ah - (ah == bl)
            if al == ah:
                bl, bh = bl + (bl == al), bh - (bh == al)
        if al <= ah:
            st.fact[a] = al, ah
        if bl <= bh:
            st.fact[b] = bl, bh

    def replace(self, st, s):
        for f in State.__slots__:
            setattr(st, f, getattr(s, f))

    # statements

    def block(self, body, st):
        """(new body, state at its end; None if the end is not reached)"""
        out = []
        for s in body:
            del self.log[:], self.new[:]
            new, st = self.stmt(s, st)
            out += new
            if st is None:
                break
        return out, st

    def stmt(self, s, st):
        if isinstance(s, ast.Assign) and len(s.targets) == 1:
            t = s.targets[0]
            if isinstance(t, ast.Name):
                v, n = self.ev(s.value, st)
                r = type_range(self.types.get(t.id))
                if r is not INF and self.rng(st, n) is INF:
                    st.fact[n] = r                  # pymat converts what it stores
                self.bind(st, t.id, n)
                return [ast.Assign([t], v)], st
            if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Attribute) and \
                    isinstance(t.value.value, ast.Name) and t.value.value.id == "M" and \
                    t.value.attr in VIEWS and not isinstance(t.slice, ast.Slice):
                v, n = self.ev(s.value, st)
                c = self.split(self.address(t.slice, t.value.attr, st), t.value.attr, st)
                i = self.index(t.slice, t.value.attr, st)
                self.store(st, c, n)
                return [ast.Assign([ast.Subscript(t.value, i, t.ctx)], v)], st
            v = self.ev(s.value, st)[0]
            names, _ = assigned([t])
            self.forget(st, names, True)
            return [ast.Assign([t], v)], st
        if isinstance(s, ast.Expr):
            c = s.value
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and \
                    isinstance(c.func.value, ast.Name) and c.func.value.id == "_lp":
                m = UNPACK.match(c.func.attr)
                if m and not m[1]:
                    cell = self.cell(m[3], c.args[1], st)
                    a = self.ev(c.args[1], st)[0]
                    v, n = self.ev(c.args[2], st)
                    self.store(st, cell, n)
                    return [ast.Expr(ast.Call(c.func, [c.args[0], a, v], []))], st
            return [ast.Expr(self.ev(c, st)[0])], st
        if isinstance(s, ast.Return):
            return [ast.Return(self.ev(s.value, st)[0] if s.value is not None else None)], None
        if isinstance(s, (ast.Break, ast.Continue)):
            return [s], None
        if isinstance(s, ast.If):
            test, t, f = self.cond(s.test, st)
            if isinstance(test, ast.Constant):
                return self.block(s.body if test.value else s.orelse, t if test.value else f)
            self.depth += 1
            a, t = self.block(s.body, t) if t is not None else ([], None)
            b, f = self.block(s.orelse, f) if f is not None else ([], None)
            self.depth -= 1
            return [ast.If(test, a or [ast.Pass()], b)], self.join(t, f)
        if isinstance(s, ast.While):
            return self.loop(s, st)
        if isinstance(s, ast.Try):
            names, mem = assigned([s])
            a, end = self.block(s.body, st.copy())
            self.forget(st, names, True)            # an exception may come from anywhere
            hs = []
            for h in s.handlers:
                if h.type is not None and h.name:
                    self.forget(st, [h.name], False)
                b, e = self.block(h.body, st.copy())
                hs.append(ast.ExceptHandler(h.type, h.name, b))
            els = s.orelse
            if els:
                els, _ = self.block(els, st.copy())
            fin, _ = self.block(s.finalbody, st.copy()) if s.finalbody else ([], None)
            if not s.handlers and not s.orelse and end is None:
                st = None
            return [ast.Try(a, hs, els, fin)], st
        if isinstance(s, (ast.Global, ast.Pass, ast.Nonlocal)):
            return [s], st
        self.prog.unseen([s])
        if isinstance(s, ast.Raise):
            return [s], None
        names, _ = assigned([s])
        self.forget(st, names, True)
        return [s], st

    def loop(self, s, st):
        names, mem, up = self.written(s)
        before = {v: self.rng(st, self.var(st, v)) for v in up}
        lp = Loop(st.copy(), self.depth)
        self.forget(st, names, mem)
        for v, r in before.items():
            t = self.range[st.vn[v]]
            if r is not INF and t is not INF:
                self.range[st.vn[v]] = (max(r[0], t[0]), t[1]) if up[v] > 0 else \
                    (t[0], min(r[1], t[1]))
        head = st.copy()
        self.inside.append(lp)
        test, t, f = self.cond(s.test, st)
        if t is None and isinstance(test, ast.Constant):
            self.inside.pop()
            return self.block(s.orelse, f)      # never entered
        body = self.block(s.body, t)[0] if t is not None else []
        self.inside.pop()
        forever = f is None
        if has_break(s.body):
            f = head
        elif forever:
            f = None
        pre = [x[1] for x in lp.stmts] if self.mode == 2 else []
        if f is not None:
            for n, a in lp.hoist.items():
                f.avail.setdefault(n, a)
        if s.orelse:
            els, f = self.block(s.orelse, f or head)
            return [*pre, ast.While(test, body, els)], f
        return [*pre, ast.While(test, body or [ast.Pass()], [])], f

    def written(self, s):
        """(variables a loop writes, whether it writes memory, +1 or -1 for a variable it only
        ever moves that way by a constant, exactly: `v = v + c` whose conversion is gone).
        The last do not get below, above, their value at the entry."""
        r = self.loops.get(id(s))
        if r is not None:
            return r[1:]
        names, mem, way, bad, ok = set(), False, {}, set(), set()
        for b in [s.test, *s.body]:
            for x in walk(b):
                if isinstance(x, ast.Name):
                    if not isinstance(x.ctx, ast.Load):
                        names.add(x.id)
                        if id(x) not in ok:
                            bad.add(x.id)
                elif isinstance(x, ast.Assign):
                    t, e = x.targets[0], x.value
                    if isinstance(t, ast.Name) and is_op(e, ast.Add) and is_int(e.right) and \
                            isinstance(e.left, ast.Name) and e.left.id == t.id and t.id in self.types:
                        c = 1 if e.right.value >= 0 else -1
                        if way.setdefault(t.id, c) == c:
                            ok.add(id(t))   # met before its target
                elif isinstance(x, ast.Subscript):
                    mem = mem or not isinstance(x.ctx, ast.Load)
                elif isinstance(x, ast.Call):
                    mem = mem or not pure_call(x)
        way = {v: c for v, c in way.items() if v not in bad}
        self.loops[id(s)] = s, names, mem, way
        return names, mem, way


FLIP = {"Lt": "GtE", "GtE": "Lt", "Gt": "LtE", "LtE": "Gt", "Eq": "NotEq", "NotEq": "Eq"}


# ---------------------------------------------------------------- unused assignments

def droppable(e):
    for x in walk(e):
        if isinstance(x, (ast.Call, ast.NamedExpr)) and not (isinstance(x, ast.Call) and
                                                            isinstance(x.func, ast.Attribute) and
                                                            pure_call(x)):
            return False
        if isinstance(x, ast.BinOp) and isinstance(x.op, (ast.FloorDiv, ast.Mod, ast.Div)) and \
                not (is_int(x.right) and x.right.value):
            return False                            # a trap
        if isinstance(x, ast.Subscript) and not (isinstance(x.value, (ast.Attribute, ast.Call))):
            return False
    return True


def unbind(e, dead):
    """e without the := of the variables in dead."""
    if isinstance(e, ast.NamedExpr) and e.target.id in dead:
        return unbind(e.value, dead)
    fields = CHILDREN.get(type(e))
    if not fields:
        return e                        # a leaf, or something not ours: := stays
    new = copy.copy(e)
    for f in fields:
        v = getattr(e, f, None)
        if type(v) is list:
            setattr(new, f, [unbind(x, dead) for x in v])
        elif isinstance(v, ast.AST):
            setattr(new, f, unbind(v, dead))
    return new


class Live:
    def __init__(self, keep, last=False):
        self.keep = keep                # globals: never dropped
        self.last = last                # the last time: loops become counted
        self.always = frozenset()       # read by a handler or a finally
        self.seen = {}                  # expression -> what `names` found in it
        self.drop = {}

    def names(self, e):
        """(variables read, variables bound with :=) of an expression."""
        r = self.seen.get(id(e))
        if r is None:
            reads, binds = set(), set()
            for x in walk(e):
                if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load):
                    reads.add(x.id)
                elif isinstance(x, ast.NamedExpr):
                    binds.add(x.target.id)
            r = self.seen[id(e)] = e, frozenset(reads), frozenset(binds)    # e: keeps the id
        return r[1:]

    def droppable(self, e):
        r = self.drop.get(id(e))
        if r is None:
            r = self.drop[id(e)] = e, droppable(e)
        return r[1]

    def uses(self, e, live):
        """live before e is evaluated, given live after; drops := nobody reads."""
        if e is None:
            return e, live
        reads, binds = self.names(e)
        dead = binds and binds - live - reads - self.keep - self.always
        if dead:
            e = unbind(e, dead)
        return e, live | reads

    def block(self, body, live, brk, cont):
        out = []
        for s in reversed(body):
            live = live | self.always
            s, live = self.stmt(s, live, brk, cont)
            if s is not None:
                out.append(s)
        out.reverse()
        return out, live

    def stmt(self, s, live, brk, cont):
        if isinstance(s, ast.Assign):
            t = s.targets[0]
            if len(s.targets) == 1 and isinstance(t, ast.Name):
                if t.id not in live and t.id not in self.keep:
                    if self.droppable(s.value):
                        return None, live
                    return self.expr(s.value, live)
                if isinstance(s.value, ast.Name) and s.value.id == t.id:
                    return None, live
                v, l2 = self.uses(s.value, live - {t.id} if t.id not in self.always else live)
                return ast.Assign([t], v), l2
            for x in s.targets:                     # evaluated after the value
                live = live | {y.id for y in walk(x) if isinstance(y, ast.Name)}
            v, live = self.uses(s.value, live)
            return ast.Assign(s.targets, v), live
        if isinstance(s, ast.Expr):
            return self.expr(s.value, live)
        if isinstance(s, ast.Pass):
            return None, live
        if isinstance(s, ast.Return):
            v, live = self.uses(s.value, frozenset(self.always))
            return ast.Return(v), live
        if isinstance(s, ast.Break):
            return s, brk
        if isinstance(s, ast.Continue):
            return s, cont
        if isinstance(s, ast.If):
            a, la = self.block(s.body, live, brk, cont)
            b, lb = self.block(s.orelse, live, brk, cont)
            if not a and not b:
                return self.expr(s.test, la | lb)
            if not a:
                a, b, s = b, [], ast.If(negate(s.test), [], [])
            t, live = self.uses(s.test, la | lb)
            return ast.If(t, a, b), live
        if isinstance(s, ast.While):
            after = live
            head = after | self.names(s.test)[0]
            if s.orelse:
                head |= {x.id for y in s.orelse for x in walk(y) if isinstance(x, ast.Name)}
            while True:
                body, lb = self.block(s.body, head, after, head)
                new = head | lb
                if new == head:
                    break
                head = new
            t, _ = self.uses(s.test, head)
            s = ast.While(t, body or [ast.Pass()], s.orelse)
            return self.last and counted(s, after | self.always) or s, head
        if isinstance(s, ast.Try):
            old = self.always
            late = {x.id for y in s.handlers + s.finalbody + s.orelse for x in walk(y)
                    if isinstance(x, ast.Name)}
            if s.handlers:                          # and all that runs after the handler
                late |= live
            self.always = old | late
            if not s.handlers and not s.orelse:
                body, lb = self.block(s.body, live | late, brk | late, cont | late)
            else:
                body, lb = s.body, live | {x.id for y in s.body for x in walk(y)
                                           if isinstance(x, ast.Name)}
            self.always = old
            return ast.Try(body or [ast.Pass()], s.handlers, s.orelse, s.finalbody), lb | late
        return s, live | {x.id for x in walk(s) if isinstance(x, ast.Name)}

    def expr(self, e, live):
        if self.droppable(e):
            return None, live
        e, live = self.uses(e, live)
        return ast.Expr(e), live


# ---------------------------------------------------------------- counted loops

def reads(nodes, v):
    return any(isinstance(x, ast.Name) and x.id == v for n in nodes for x in walk(n))


def writes_memory(nodes):
    return assigned(nodes)[1]


def test_loads(body):
    """`while i < M.i32[a]` where the loop writes no memory and leaves a alone: load once."""
    out = []
    for s in body:
        for f in ("body", "orelse", "finalbody"):
            if getattr(s, f, None):
                setattr(s, f, test_loads(getattr(s, f)))
        if isinstance(s, ast.While) and isinstance(s.test, ast.Compare) and len(s.test.ops) == 1:
            x = s.test.comparators[0]
            if any(isinstance(y, ast.Subscript) for y in walk(x)) and droppable(x):
                names, mem = assigned([s])
                if not mem and not any(isinstance(y, ast.Name) and y.id in names for y in walk(x)):
                    test_loads.count += 1
                    v = f"_n{test_loads.count}"
                    out.append(ast.Assign([ast.Name(v, ast.Store())], x))
                    s.test = ast.Compare(s.test.left, s.test.ops, [load(v)])
        out.append(s)
    return out


test_loads.count = 0


def counted(s, live):
    """`while i < n: ...; i = i + c` as `for i in range(i, n, c)`, or None.  live: variables
    read after the loop."""
    t = s.test
    if s.orelse or not (isinstance(t, ast.Compare) and len(t.ops) == 1 and isinstance(t.left, ast.Name)):
        return None
    v, n, op = t.left.id, t.comparators[0], type(t.ops[0])
    if op not in (ast.Lt, ast.LtE, ast.Gt, ast.GtE):
        return None
    if any(not isinstance(x, (ast.Name, ast.Constant, ast.BinOp, ast.UnaryOp)) or
           isinstance(x, ast.BinOp) and type(x.op).__name__ not in OPS or
           isinstance(x, ast.Constant) and type(x.value) is not int for x in walk(n)):
        return None
    step = []

    def is_step(x):
        if not (isinstance(x, ast.Assign) and isinstance(x.targets[0], ast.Name) and
                x.targets[0].id == v and isinstance(x.value, ast.BinOp) and
                isinstance(x.value.left, ast.Name) and x.value.left.id == v):
            return False
        y, c = x.value.right, None
        if is_int(y):
            c = y.value
        elif isinstance(y, ast.UnaryOp) and isinstance(y.op, ast.USub) and is_int(y.operand):
            c = -y.operand.value
        if c is None or not isinstance(x.value.op, (ast.Add, ast.Sub)):
            return False
        step.append(c if isinstance(x.value.op, ast.Add) else -c)
        return True

    def strip(block, tail):
        """block without the step on every way that goes on with the loop; None: some way
        has no step, or uses the variable after it.  tail: its end is the end of the body."""
        for k, x in enumerate(block):
            if is_step(x):
                rest = block[k + 1:]
                if rest and isinstance(rest[-1], ast.Continue):
                    rest = rest[:-1]
                    ends = True
                else:
                    ends = tail
                if not ends or reads(rest, v) or has_break(rest) or has_continue(rest) or \
                        any(isinstance(y, ast.Return) for z in rest for y in ast.walk(z)):
                    return None
                return block[:k] + rest + ([] if tail else [ast.Continue()])
            if isinstance(x, ast.Continue):
                return None
            if isinstance(x, (ast.Return, ast.Break, ast.Raise)):
                return block
            if isinstance(x, ast.If):
                last = tail and k == len(block) - 1
                if last or has_continue([x]):
                    a, b = strip(x.body, last), strip(x.orelse, last)
                    if not last:                # an arm that falls through needs no step
                        a = x.body if a is None and not has_continue(x.body) and \
                            not reads_store(x.body, v) else a
                        b = x.orelse if b is None and not has_continue(x.orelse) and \
                            not reads_store(x.orelse, v) else b
                    if a is None or b is None:
                        return None
                    block = block[:k] + [ast.If(x.test, a or [ast.Pass()], b)] + block[k + 1:]
                    if last:
                        return block
            elif has_continue([x]):
                return None
        return None

    body = strip(s.body, True)
    if body is None or len(set(step)) != 1:
        return None
    c = step[0]
    names, _ = assigned(body)
    if v in names or any(isinstance(x, ast.Name) and (x.id in names or x.id == v or x.id in
                                                      ("_sp", "_sl", "M")) for x in walk(n)):
        return None
    if (c > 0) != (op in (ast.Lt, ast.LtE)) or c == 0:
        return None
    stop = n
    if op is ast.LtE:
        stop = ast.BinOp(n, ast.Add(), ast.Constant(1))
    elif op is ast.GtE:
        stop = ast.BinOp(n, ast.Sub(), ast.Constant(1))
    args = [load(v), stop] + ([const(c)] if c != 1 else [])
    after = []
    if v in live:                               # one step past the last one, if there was one
        after = [ast.If(ast.Compare(load(v), [op()], [n]), [ast.Assign(
            [ast.Name(v, ast.Store())], ast.BinOp(load(v), ast.Add() if c > 0 else ast.Sub(),
                                                  ast.Constant(abs(c))))], [])]
    return ast.For(ast.Name(v, ast.Store()), ast.Call(load("range"), args, []),
                   body or [ast.Pass()], after)


def reads_store(nodes, v):
    return any(isinstance(x, ast.Name) and x.id == v and not isinstance(x.ctx, ast.Load)
               for n in nodes for x in walk(n))


# ---------------------------------------------------------------- views in local variables

def local_views(body, top=True):
    """In code that calls nothing the memory cannot grow, so its views stay: M.i32 is a
    local variable there.  body: statements of a function or a loop."""
    def impure(x):
        return any(isinstance(y, ast.Call) and not pure_call(y) and not (
            isinstance(y.func, ast.Name) and y.func.id == "range") for y in ast.walk(x))

    k = len(body)
    while k and not impure(body[k - 1]):
        k -= 1
    out = []
    for s in body[:k]:
        if isinstance(s, (ast.While, ast.For)) and not impure(s):
            out += bind_views([s], 1)
            continue
        for f in ("body", "orelse", "finalbody"):
            b = getattr(s, f, None)
            if b and (f != "body" or not isinstance(s, (ast.While, ast.For)) or impure(s)):
                setattr(s, f, local_views(b, False))
        out.append(s)
    return out + bind_views(body[k:], 3)


def bind_views(body, least):
    weight = {}

    def count(x, w):
        if isinstance(x, (ast.While, ast.For)):
            w *= 8
        if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and (
                x.value.id == "M" and x.attr in VIEWS or
                x.value.id == "_lp" and UNPACK.match(x.attr)):
            weight[x.value.id, x.attr] = weight.get((x.value.id, x.attr), 0) + w
        for y in ast.iter_child_nodes(x):
            count(y, w)
    for s in body:
        count(s, 1)
    use = {k: ("_m_" if k[0] == "M" else "_") + k[1] for k, w in weight.items() if w >= max(least, 3)}
    if not use:
        return body

    class Local(ast.NodeTransformer):
        def visit_Attribute(self, x):
            if isinstance(x.value, ast.Name) and (x.value.id, x.attr) in use:
                return load(use[x.value.id, x.attr])
            self.generic_visit(x)
            return x
    body = [Local().visit(copy.deepcopy(s)) for s in body]
    return [ast.Assign([ast.Name(v, ast.Store())], ast.Attribute(load(m), a, ast.Load()))
            for (m, a), v in sorted(use.items())] + body


class Last(ast.NodeTransformer):
    """One constant in x + c + H & M; a conversion to a signed type asks first whether the
    value is in range: two comparisons cost half of three operations on long ints."""
    def visit_BinOp(self, e):
        c = conv_of(e)
        if c is not None:
            x, h = self.visit(c[0]), c[1]
            bind = x if isinstance(x, ast.Name) else ast.NamedExpr(ast.Name("_t", ast.Store()), x)
            v = x if isinstance(x, ast.Name) else load("_t")
            return ast.IfExp(ast.Compare(const(-h), [ast.LtE(), ast.LtE()], [bind, const(h - 1)]),
                             v, make_conv(v, h))
        self.generic_visit(e)
        if is_op(e, ast.BitAnd) and is_int(e.right) and is_op(e.left, ast.Add) and \
                is_int(e.left.right) and isinstance(e.left.left, ast.BinOp) and \
                isinstance(e.left.left.op, (ast.Add, ast.Sub)) and is_int(e.left.left.right):
            x, h = e.left.left, e.left.right.value
            c = h + x.right.value if isinstance(x.op, ast.Add) else h - x.right.value
            if c >= 0:
                e.left = ast.BinOp(x.left, ast.Add(), ast.Constant(c)) if c else x.left
        return e


def giant(fn):
    """Too much for the walks here: left as it is (tests2/101_cleanup: 65536 variables)."""
    nodes, forks, names = 0, 0, set()
    for s in fn.body:
        for x in walk(s):
            nodes += 1
            if isinstance(x, ast.Name):
                names.add(x.id)
            elif isinstance(x, (ast.If, ast.While, ast.BoolOp, ast.IfExp)):
                forks += 1
    return nodes > MAXNODES or forks * len(names) > MAXWORK


def deep(f):
    """f with room for recursion over a deep tree."""
    def g(*args, **kw):
        limit = sys.getrecursionlimit()
        sys.setrecursionlimit(max(limit, 100000))
        try:
            return f(*args, **kw)
        finally:
            sys.setrecursionlimit(limit)
    return g


def globals_of(fn):
    return {"_sp", "_sl", "M"} | {n for x in ast.walk(fn) if isinstance(x, ast.Global) for n in x.names}


def live(body, volatile, last=False):
    return Live(volatile, last).block(body, frozenset(), frozenset(), frozenset())[0]


@deep
def simplify(fn, types, prog=None):
    """The first pass alone: what the function costs is seen after it."""
    volatile = globals_of(fn)
    body = Numbering(types, volatile, 0, {}, prog=prog).block(shape(fn.body), State())[0]
    fn.body = live(body, volatile) or [ast.Pass()]


@deep
def optimize(fn, types, prog=None, params=None):
    """fn: a translated function after simplify; types: variable -> C type of its values;
    prog: what is known about the program; params: ranges of the arguments at every call."""
    volatile = globals_of(fn)

    def number(body, mode, plan):
        num, st = Numbering(types, volatile, mode, plan, prog=prog), State()
        for a, r in zip(fn.args.args, params or ()):
            t = type_range(types.get(a.arg))
            if t is not INF and within(r, *t) and a.arg not in volatile:
                st.vn[a.arg] = num.fresh(r)
        return num.block(body, st)[0]
    test_loads.count = 0
    body = live(number(test_loads(shape(fn.body)), 0, {}), volatile)
    plan = {}
    number(body, 1, plan)
    body = live(number(body, 2, plan), volatile, True)
    fn.body = [Last().visit(s) for s in local_views(body)] or [ast.Pass()]
