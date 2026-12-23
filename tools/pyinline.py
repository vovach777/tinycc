"""pyinline: bodies of small functions in place of their calls, over the Python AST.

A call of a Python function costs about as much as six operations, often more than the body
of the C function; after inlining pyopt also sees the arguments.  A function
marked always_inline goes into every call it can, whatever it costs, without any key; for the
others (-finline-functions) `inline` or `static` in the source means nothing, what counts is
what the translated body costs.

The estimate, in operations of the simplified body (names and constants are free):
- the only call of a function nobody has a pointer to: the function goes away, so the program
  does not grow; allowed up to ONCE;
- otherwise the growth must fit a limit that depends on how deep in loops the call is, with
  a bonus for constant arguments (branches on them will fold);
- the program as a whole grows by no more than BUDGET; then only calls that do not grow it.

Not inlined: functions with a frame in memory, with try, with a return inside a loop,
recursive ones, and into functions that are already big."""
import ast
import copy

import pyopt

CALL = 6                        # what a call costs besides its arguments
LIMIT = (12, 40, 80, 120)       # growth allowed at loop depth 0, 1, 2, 3 and more
ONCE = 1500
BIG = 12000                     # a function of more is not made bigger
BUDGET = 0.10
FRAME = {"_sp", "_sl", "_fb", "_hb", "_st", "_more", "_big", "_va"}
FREE = (ast.Name, ast.Constant, ast.Expr)


def cost(nodes):
    return sum(1 for n in nodes for x in pyopt.walk(n)
               if isinstance(x, (ast.expr, ast.stmt)) and not isinstance(x, FREE))


def returns(nodes):
    return any(isinstance(x, ast.Return) for n in nodes for x in pyopt.walk(n))


def straight(block, target):
    """block with its returns turned into assignments to target (None: the value is not
    used), what follows them moved into the other branch; None if it does not fit."""
    out = []
    for k, s in enumerate(block):
        if isinstance(s, ast.Return):
            if s.value is not None:
                out.append(ast.Assign([ast.Name(target, ast.Store())], s.value) if target
                           else ast.Expr(s.value))
            return out
        if returns([s]):
            if not isinstance(s, ast.If):
                return None
            rest = block[k + 1:]
            a, b = s.body, s.orelse
            if pyopt.leaves(a):
                b = b + rest if not pyopt.leaves(b) else b
            elif pyopt.leaves(b):
                a = a + rest
            else:
                return None             # what follows would be needed twice
            a, b = straight(a, target), straight(b, target)
            if a is None or b is None:
                return None
            return out + [ast.If(s.test, a or [ast.Pass()], b)]
        out.append(s)
    return out


class Callee:
    """A function as something to inline."""

    def __init__(self, fn, types):
        self.fn, self.types = fn, types
        self.params = [a.arg for a in fn.args.args]
        self.why = None
        names, self.local = set(), set(self.params)
        for s in fn.body:
            for x in pyopt.walk(s):
                if isinstance(x, ast.Name):
                    names.add(x.id)
                    if not isinstance(x.ctx, ast.Load):
                        self.local.add(x.id)
                elif isinstance(x, (ast.Global, ast.Try, ast.Yield)):
                    self.why = "frame or try"
                elif isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and \
                        x.func.id == fn.name:
                    self.why = "recursive"
        if fn.args.vararg or names & FRAME:
            self.why = "frame or try"
        self.size = cost(fn.body)
        if self.why is None and straight(fn.body, "x") is None:
            self.why = "return inside a loop"

    def body(self, prefix, args, target):
        """Statements that do the call; types of the new variables."""
        new = {v: prefix + v for v in self.local}

        class Rename(ast.NodeTransformer):
            def visit_Name(self, x):
                return ast.Name(new[x.id], x.ctx) if x.id in new else x
        inner = [Rename().visit(copy.deepcopy(s)) for s in self.fn.body]
        out = [ast.Assign([ast.Name(new[p], ast.Store())], a) for p, a in zip(self.params, args)]
        return out + straight(inner, target), {new[v]: t for v, t in self.types.items() if v in new}


class Inliner:
    """fns: name -> (FunctionDef, types), simplified; order: callees before callers; pointed:
    functions that may be called through a pointer or from outside; marked: always_inline;
    others: the estimate decides about the rest (False: they stay)."""

    def __init__(self, fns, order, pointed, marked=(), others=True):
        self.fns, self.order, self.pointed = fns, order, pointed
        self.marked, self.others = marked, others
        self.sites = {}                 # function -> number of calls left
        self.calls = {}                 # function -> {callee: calls}
        for n, (fn, _) in fns.items():
            c = self.calls[n] = self.called(fn)
            for f, k in c.items():
                self.sites[f] = self.sites.get(f, 0) + k
        self.total = sum(cost(fn.body) for fn, _ in fns.values())
        self.room = max(int(self.total * BUDGET), 3000)
        self.report = {}                # function -> [size, inlined, kept, why kept]

    def called(self, fn):
        c = {}
        for s in fn.body:
            for x in pyopt.walk(s):
                if isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id in self.fns:
                    c[x.func.id] = c.get(x.func.id, 0) + 1
        return c

    def run(self, simplify):
        """Inline everywhere; simplify(name) is called for each function that changed."""
        ready = {}
        for n in self.order:
            fn, types = self.fns[n]
            self.types, self.count, self.temps = types, 0, 0
            self.size = cost(fn.body)
            if any(f in ready for f in self.calls[n]):
                fn.body = self.block(fn.body, 0, ready)
                if self.count:
                    simplify(n)
            if self.others or n in self.marked:
                ready[n] = Callee(fn, types)
        return self.report

    def wanted(self, c, call, depth):
        """None to inline this call, or why not."""
        f = call.func.id
        if c.why:
            return c.why
        if len(call.args) != len(c.params) or call.keywords or \
                any(isinstance(a, ast.Starred) for a in call.args):
            return "arguments"
        if f in self.marked:
            return None
        if self.size + c.size > BIG:
            return "caller too big"
        if self.sites[f] == 1 and f not in self.pointed:
            return None if c.size <= ONCE else "too big"
        grows = c.size - CALL - len(c.params)
        fixed = sum(isinstance(a, (ast.Constant, ast.UnaryOp)) for a in call.args)
        if grows * 4 > LIMIT[min(depth, 3)] * (4 + min(fixed, 4)):
            return "too big"
        if grows > max(self.room, 0):
            return "budget"
        self.room -= max(grows, 0)
        return None

    def expand(self, call, target, depth, ready):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
            return None
        f = call.func.id
        c = ready.get(f)
        if c is None:
            return None                         # not ours, or recursion
        why = self.wanted(c, call, depth)
        r = self.report.setdefault(f, [c.size, 0, 0, None])
        if why:
            r[2], r[3] = r[2] + 1, why
            return None
        r[1] += 1
        self.count += 1
        self.sites[f] -= 1
        for g, k in self.called(c.fn).items():  # its own calls are here now too
            self.sites[g] += k
        if self.sites[f] == 0 and f not in self.pointed:
            for g, k in self.called(c.fn).items():
                self.sites[g] -= k              # the function itself goes away
        self.size += c.size
        body, types = c.body(f"_i{self.count}", call.args, target)
        self.types.update(types)
        return body

    def temp(self, value):
        self.temps += 1
        v = f"_h{self.temps}"
        return ast.Assign([ast.Name(v, ast.Store())], value), ast.Name(v, ast.Load())

    def pull(self, e, depth, ready):
        """(statements, e): calls inside e inlined into the statements, to run before what is
        left of e; the order of evaluation stays."""
        if not any(isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id in ready
                   for x in pyopt.walk(e)):
            return [], e
        if isinstance(e, ast.BoolOp):
            pre, first = self.pull(e.values[0], depth, ready)
            done = [first]                      # values that stay in the expression
            for v in e.values[1:]:
                new, v = self.pull(v, depth, ready)
                if new:                         # these run only if v is evaluated
                    s, t = self.temp(ast.BoolOp(e.op, done) if len(done) > 1 else done[0])
                    pre += [s, ast.If(t if isinstance(e.op, ast.And) else ast.UnaryOp(ast.Not(), t),
                                      new + [ast.Assign([ast.Name(t.id, ast.Store())], v)], [])]
                    done = [t]
                else:
                    done.append(v)
            return pre, ast.BoolOp(e.op, done) if len(done) > 1 else done[0]
        if isinstance(e, ast.IfExp):
            pre, test = self.pull(e.test, depth, ready)
            a, x = self.pull(e.body, depth, ready)
            b, y = self.pull(e.orelse, depth, ready)
            if not a and not b:
                return pre, ast.IfExp(test, x, y)
            s, t = self.temp(x)
            return pre + [ast.If(test, a + [s], b + [ast.Assign(s.targets, y)])], t
        if isinstance(e, ast.Compare) and len(e.ops) > 1 or \
                not isinstance(e, (ast.Compare, ast.BinOp, ast.UnaryOp, ast.Call, ast.Subscript,
                                   ast.NamedExpr, ast.Tuple)):
            return [], e
        pre, done = [], []                      # done: (field, index) evaluated so far
        new = copy.copy(e)
        for f in pyopt.CHILDREN[type(e)] if type(e) in pyopt.CHILDREN else e._fields:
            old = getattr(e, f)
            if isinstance(old, list):
                setattr(new, f, list(old))
            for i, x in enumerate(old if isinstance(old, list) else [old]):
                if not isinstance(x, ast.expr) or f in ("func", "target"):
                    continue
                more, x = self.pull(x, depth, ready)
                if more:                        # what came before it is computed before it
                    for g, k in done:
                        y = getattr(new, g) if k is None else getattr(new, g)[k]
                        if isinstance(y, (ast.Constant, ast.Attribute)):
                            continue            # a view of memory is taken after the call
                        s, y = self.temp(y)
                        pre.append(s)
                        if k is None:
                            setattr(new, g, y)
                        else:
                            getattr(new, g)[k] = y
                    pre += more
                    done = []
                if isinstance(old, list):
                    getattr(new, f)[i] = x
                else:
                    setattr(new, f, x)
                done.append((f, i if isinstance(old, list) else None))
        if isinstance(e, ast.Call):
            s, t = self.temp(new)
            body = self.expand(new, t.id, depth, ready)
            if body is not None:
                return pre + body, t
        return pre, new

    def statement(self, s, depth, ready):
        """s as a list of statements; its blocks are done already."""
        value = getattr(s, "test" if isinstance(s, ast.If) else "value", None)
        if not isinstance(s, (ast.Assign, ast.Expr, ast.If, ast.Return)) or value is None:
            return [s]
        if isinstance(value, ast.Call) and isinstance(s, (ast.Assign, ast.Expr)) and \
                (isinstance(s, ast.Expr) or isinstance(s.targets[0], ast.Name)):
            args = ast.Tuple(value.args, ast.Load())
            pre, args = self.pull(args, depth, ready)
            value = ast.Call(value.func, args.elts, value.keywords)
            body = self.expand(value, None if isinstance(s, ast.Expr) else s.targets[0].id,
                               depth, ready)
            if body is not None:
                return pre + body
        else:
            pre, value = self.pull(value, depth, ready)
        s = copy.copy(s)
        setattr(s, "test" if isinstance(s, ast.If) else "value", value)
        return pre + [s]

    def block(self, body, depth, ready):
        out = []
        for s in body:
            if isinstance(s, (ast.If, ast.While, ast.Try)):
                loop = isinstance(s, ast.While)
                for f in ("body", "orelse", "finalbody"):
                    if getattr(s, f, None):
                        setattr(s, f, self.block(getattr(s, f), depth + loop, ready))
                if loop and not s.orelse:
                    pre, test = self.pull(s.test, depth + 1, ready)
                    if pre:
                        s = ast.While(ast.Constant(True), pre + [
                            ast.If(test, [ast.Pass()], [ast.Break()])] + s.body, [])
                    else:
                        s.test = test
            out += self.statement(s, depth, ready)
        return out


def show(report, out):
    rows = sorted(report.items(), key=lambda r: (-r[1][1], r[0]))
    print(f"{'size':>6} {'inlined':>8} {'kept':>6}  function (why the rest is kept)", file=out)
    for f, (size, yes, no, why) in rows:
        print(f"{size:6} {yes:8} {no:6}  {f}{f' ({why})' if why else ''}", file=out)
    print(f"{sum(r[1] for r in report.values())} calls inlined, "
          f"{sum(r[2] for r in report.values())} kept", file=out)
