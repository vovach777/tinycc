"""pytask: a program with tasks (<threads.h>, <pthread.h>), after the optimizer.

A task has to stop in the middle of a function and go on later.  In Python a generator can,
an ordinary call cannot, so every function that may run long or wait becomes a generator:

- one with a loop (but not `for` over 64 constants or fewer), recursive, that calls through
  a pointer or calls a function of LibPy that waits (`@cgen`);
- and every function that calls such a one.

`if _T: yield` stands at its entry and at the start of each turn of its loops, calls of
generators are `yield from`, calls through pointers go through `_GN`.  Another task may have
grown the memory by the time a point is passed: the views kept in locals (pyopt.local_views)
are taken again there.  The rest stay ordinary
functions and nothing is switched while they run.  `_FN`, what LibPy calls (qsort, signals,
atexit), holds for a generator a function that runs it to its end (libpy/tasks.py)."""
import ast
import copy

SHORT = 64


CREATE = "thrd_create", "pthread_create"


def cgens(src):
    """Names of LibPy's functions that wait."""
    return {n.name for n in ast.parse(src).body if isinstance(n, ast.FunctionDef)
            and any(isinstance(d, ast.Name) and d.id == "cgen" for d in n.decorator_list)}


def libpy_call(x):
    """The name of the LibPy function x calls."""
    if isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute) and \
            isinstance(x.func.value, ast.Name) and x.func.value.id == "_c":
        return x.func.attr


def twins(src):
    """Names of LibPy's functions that wait only in a program with tasks: read, read_gen."""
    names = set()
    for n in ast.parse(src).body:
        if isinstance(n, ast.FunctionDef):
            names.add(n.name)
        elif isinstance(n, ast.Assign):
            names |= {t.id for t in n.targets if isinstance(t, ast.Name)}
    return {n for n in names if n + "_gen" in names}


def by_pointer(x):
    return isinstance(x.func, ast.Subscript) and isinstance(x.func.value, ast.Name) and \
        x.func.value.id == "_FN"


def short(loop):
    """A `for` of a few turns, or a `while True` that never comes round."""
    if isinstance(loop, ast.For):
        r = loop.iter
        return isinstance(r, ast.Call) and all(isinstance(a, ast.Constant) for a in r.args) \
            and len(range(*[a.value for a in r.args])) <= SHORT
    return isinstance(loop.test, ast.Constant) and \
        isinstance(loop.body[-1], (ast.Break, ast.Return)) and not again(loop.body)


def again(block):
    """A `continue` of this loop."""
    for s in block:
        if isinstance(s, ast.Continue):
            return True
        if isinstance(s, (ast.For, ast.While)):
            continue
        for f in ("body", "orelse", "finalbody"):
            if again(getattr(s, f, [])):
                return True
        if any(again(h.body) for h in getattr(s, "handlers", [])):
            return True
    return False


def recursive(calls):
    """Functions on a cycle of calls (Tarjan)."""
    index, low, on, stack, out = {}, {}, set(), [], set()
    for root in calls:
        if root in index:
            continue
        work = [(root, iter(calls[root]))]
        index[root] = low[root] = len(index)
        stack.append(root)
        on.add(root)
        while work:
            u, it = work[-1]
            v = next(it, None)
            if v is None:
                work.pop()
                if work:
                    p = work[-1][0]
                    low[p] = min(low[p], low[u])
                if low[u] == index[u]:
                    part = []
                    while True:
                        x = stack.pop()
                        on.discard(x)
                        part.append(x)
                        if x == u:
                            break
                    if len(part) > 1 or u in calls[u]:
                        out |= set(part)
            elif v not in index:
                index[v] = low[v] = len(index)
                stack.append(v)
                on.add(v)
                work.append((v, iter(calls[v])))
            elif v in on:
                low[u] = min(low[u], index[v])
    return out


def generators(defs, waits):
    """The functions that become generators."""
    names = {d.name for d in defs}
    calls, gens = {}, set()
    for d in defs:
        c = calls[d.name] = set()
        for x in ast.walk(d):
            if isinstance(x, (ast.For, ast.While)):
                if not short(x):
                    gens.add(d.name)
            elif isinstance(x, ast.Call):
                if isinstance(x.func, ast.Name) and x.func.id in names:
                    c.add(x.func.id)
                elif by_pointer(x) or libpy_call(x) in waits:
                    gens.add(d.name)
    gens |= recursive(calls)
    callers = {}
    for a, bs in calls.items():
        for b in bs:
            callers.setdefault(b, set()).add(a)
    todo = list(gens)
    while todo:
        for a in callers.get(todo.pop(), ()):
            if a not in gens:
                gens.add(a)
                todo.append(a)
    return gens


def view(s):
    """`_m_i32 = M.i32`"""
    return isinstance(s, ast.Assign) and isinstance(s.targets[0], ast.Name) and \
        isinstance(s.value, ast.Attribute) and isinstance(s.value.value, ast.Name) and \
        s.value.value.id == "M"


def point(views=()):
    return ast.If(ast.Name("_T", ast.Load()),
                  [ast.Expr(ast.Yield(None)), *(copy.deepcopy(v) for v in views)], [])


class Convert(ast.NodeTransformer):
    def __init__(self, gens, waits, twins):
        self.gens, self.waits, self.twins, self.views = gens, waits, twins, []

    def function(self, d):
        self.views = list({s.targets[0].id: s for s in ast.walk(d) if view(s)}.values())
        self.visit(d)
        k = next((k for k, s in enumerate(d.body) if not isinstance(s, ast.Global)), 0)
        d.body.insert(k, point())

    def visit_Call(self, x):
        self.generic_visit(x)
        f = x.func
        if isinstance(f, ast.Name):
            if f.id == "_more" and x.args[0].id in self.gens:
                f.id = "_more_gen"
                return ast.YieldFrom(x)
            if f.id in self.gens:
                return ast.YieldFrom(x)
        elif by_pointer(x):
            f.value.id = "_GN"
            return ast.YieldFrom(x)
        elif libpy_call(x) in self.waits:
            if f.attr in self.twins:
                f.attr += "_gen"
            return ast.YieldFrom(x)
        return x

    def visit_While(self, x):
        self.generic_visit(x)
        if not short(x):
            x.body.insert(0, point(self.views))
        return x

    visit_For = visit_While


MORE = '''
def _more_gen(f, args):
    global _sp, _sl
    sp, sl = _sp, _sl
    b = _c.malloc(@STACK@ + 16)
    if not b:
        raise SystemExit(f"pygen: stack overflow: no memory ({f.__name__})")
    _sl = b + 15 & -16
    _sp = _sl + @STACK@
    try:
        return (yield from f(*args))
    finally:
        _sp, _sl = sp, sl
        _c.free(b)
'''


class Alone(ast.NodeTransformer):
    """A program without tasks: what waits is an ordinary function (tasks.alone)."""
    def __init__(self, waits):
        self.waits, self.used = waits, set()

    def visit_Call(self, x):
        self.generic_visit(x)
        if (n := libpy_call(x)) in self.waits:
            self.used.add(n)
            x.func = ast.Name("_now_" + n, ast.Load())
        return x


def ordinary(defs, waits):
    """defs in place; definitions to put before them"""
    a = Alone(waits)
    for d in defs:
        a.visit(d)
    return ast.parse("\n".join(f"_now_{n} = _c.tasks.alone(_c.{n})" for n in sorted(a.used))).body


def convert(defs, waits, twins, stack):
    """defs in place; (names of the generators, definitions to put before them)"""
    waits = waits | twins
    gens = generators(defs, waits)
    conv = Convert(gens, waits, twins)
    for d in defs:
        if d.name in gens:
            conv.function(d)
        for x in ast.walk(d):
            if isinstance(x, (ast.Lambda, ast.GeneratorExp, ast.ListComp)) and \
                    any(isinstance(y, ast.YieldFrom) for y in ast.walk(x)):
                raise ValueError(f"{d.name}: a generator called inside a comprehension")
    more = any(isinstance(x, ast.Name) and x.id == "_more_gen" for d in defs for x in ast.walk(d))
    pre = ast.parse("_T = False").body
    return gens, pre + (ast.parse(MORE.replace("@STACK@", str(stack))).body if more else [])


def switching(defs, waits, twins):
    """For stacks that switch (-fstacks, libpy/stacks.py): the functions stay ordinary.  A point is
    a call, only in long loops and at the entry of what is recursive; what waits is called on
    the stack of the task (tasks.waiting).  defs in place; definitions to put before them"""
    waits = waits | twins
    names = {d.name for d in defs}
    calls = {d.name: {x.func.id for x in ast.walk(d) if isinstance(x, ast.Call)
                      and isinstance(x.func, ast.Name) and x.func.id in names} for d in defs}
    turns, used = recursive(calls), set()

    def point(views=()):
        return ast.If(ast.Name("_T", ast.Load()), [
            ast.Expr(ast.Call(ast.Name("_pause", ast.Load()), [], [])),
            *(copy.deepcopy(v) for v in views)], [])

    class Switch(ast.NodeTransformer):
        def visit_Call(self, x):
            self.generic_visit(x)
            if by_pointer(x):
                x.func.value.id = "_GN"
            elif (n := libpy_call(x)) in waits:
                used.add(n)
                x.func = ast.Name("_now_" + n, ast.Load())
            return x

        def visit_While(self, x):
            self.generic_visit(x)
            if not short(x):
                x.body.insert(0, point(self.views))
            return x

        visit_For = visit_While

    s = Switch()
    for d in defs:
        s.views = list({v.targets[0].id: v for v in ast.walk(d) if view(v)}.values())
        s.visit(d)
        if d.name in turns:
            k = next((k for k, b in enumerate(d.body) if not isinstance(b, ast.Global)), 0)
            d.body.insert(k, point())
    return ast.parse("\n".join(["_T = False", "_pause = _c.tasks.on_stacks()"] + [
        f"_now_{n} = _c.tasks.waiting(_c.{n}{'_gen' if n in twins else ''}, _c.{n})"
        for n in sorted(used)])).body
