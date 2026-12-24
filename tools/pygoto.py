"""pygoto: Python code for a function with goto (or setjmp), as few states as it takes.

Python has no goto.  Any control flow can be a machine: `while True:` over the numbers of
the blocks, a comparison tree to find the block, an assignment for each jump.  Here a block is
a state only when it has to be one; the rest are `if`, `while`, `break`, `continue`:

- a block with one way in stands where that way is;
- a block where ways come together stands after the construct of its immediate dominator, and
  the ways to it fall out of the nested ifs; a way that has to pass another such block over
  sets a guard (`_g = k`, the block behind `if _g <= j`);
- a header of a natural loop is a `while True`; the block after the loop is reached by break,
  other ways out of it set `_x` and go on from behind the loop;
- a short block where ways come together is written again for each of them.

A jump that none of this reaches makes its target a state, and the function is laid out again
(there are only more states every time, so it ends).  No states: no machine at all.
The machine itself is a tree of comparisons, a Huffman tree over how often, by the depth of
loops, the states are expected to be entered."""
import ast
import copy
import heapq

SHORT = 5               # instructions of a block worth writing again
SHORT_RET = 16          # the same, when it returns
GUARDED = 6             # blocks after one construct
LOOPS = 14              # Python allows 20 nested blocks
DEPTH = 45              # nested ifs


def name(x, store=False):
    return ast.Name(x, ast.Store() if store else ast.Load())


def assign(var, value):
    return ast.Assign([name(var, True)], value if isinstance(value, ast.AST) else ast.Constant(value))


class Node:
    """A block, with the blocks folded into its condition."""
    __slots__ = ("id", "block", "code", "test", "succ", "preds", "size", "forced", "term",
                 "once")

    def __init__(self, id, block, code, test, succ, size, term):
        self.id, self.block, self.code, self.test, self.succ = id, block, code, test, succ
        self.size, self.term, self.preds, self.forced = size, term, [], False
        self.once = False           # its code holds the number of a state


class Seq:
    """After the construct of a node: the blocks its ways come together in, in order."""
    def __init__(self, node, targets):
        self.var, self.targets = f"_g{node}", targets
        self.index = {t: k for k, t in enumerate(targets)}
        self.pos, self.passed = 0, set()


class Loop:
    def __init__(self, header, follow):
        self.header, self.follow, self.var = header, follow, f"_x{header}"
        self.exits = {}             # target -> [assignments of its number]


STOP = object()
STATE = "state"                     # a target: whatever _st says


class Goto:
    def __init__(self, gen):
        self.gen = gen
        self.refs = []              # (Constant to be the number of a state, node)

    # ------------------------------------------------------------ graph

    def ref(self, n):
        c = ast.Constant(-1)
        self.refs.append((c, n))
        return c

    def resume(self, block):
        """The number of the state a longjmp comes back to (FuncGen.gen_setjmp)."""
        return self.ref(block)

    def build(self, forced):
        g = self.gen
        blocks = g.blocks
        # a folded block comes after the one it is folded into: reverse postorder
        reach, post = {0}, []
        stack = [(0, iter(blocks[0].succ))]
        while stack:
            u, it = stack[-1]
            v = next(it, STOP)
            if v is STOP:
                post.append(u)
                stack.pop()
            elif v is not None and v not in reach:
                reach.add(v)
                stack.append((v, iter(blocks[v].succ)))
        ctx = g.goto_ctx(reach, forced)
        self.nodes, folded = {}, set()
        body = g.f.body
        for k in reversed(post):
            if k in folded:
                continue
            code, cond = g.block_code(k)
            b = blocks[k]
            size = sum(body[i].op not in ("jmp", "ret") and not body[i].op.startswith(".")
                       for i in range(b.start, b.end))
            if b.term == "br":
                test, yes, no, chain = g.fold_condition(k, cond, ctx)
                folded |= chain - {k}
                self.nodes[k] = Node(k, k, code, test, [yes, no], size, "br")
            elif b.term == "ret":
                self.nodes[k] = Node(k, k, code, None, [], size, "ret")
            elif b.succ and b.succ[0] is not None:
                self.nodes[k] = Node(k, k, code, None, [b.succ[0]], size, "jmp")
            else:
                self.nodes[k] = Node(k, k, code + [ast.Return(None)], None, [], size, "ret")
        for k in folded:
            self.nodes.pop(k, None)
        self.next = len(blocks)
        for k in forced:
            if k in self.nodes:
                self.nodes[k].forced = True
        for i in g.sj_sites:
            if g.block_of[i] in self.nodes:
                self.nodes[g.block_of[i]].once = True
        self.link()
        self.duplicate()
        self.analyse()

    def link(self):
        """Predecessors, one for each edge; blocks nobody comes to are dropped."""
        seen, work = set(), [0, *(n.id for n in self.nodes.values() if n.forced)]
        while work:
            k = work.pop()
            if k not in seen:
                seen.add(k)
                work += self.nodes[k].succ
        self.nodes = {k: n for k, n in self.nodes.items() if k in seen}
        for n in self.nodes.values():
            n.preds = []
        for n in self.nodes.values():
            for t in n.succ:
                self.nodes[t].preds.append(n.id)

    def duplicate(self):
        """Short blocks with several ways in, once for each way.  Not the target of a jump
        back: that is a loop."""
        room = sum(n.size + 1 for n in self.nodes.values()) // 5 + 60
        for _ in range(3):
            back = self.jumps_back()
            done = False
            for n in list(self.nodes.values()):
                if n.forced or n.once or n.id == 0 or n.term == "br" or len(n.preds) < 2 or \
                        n.id in back or n.succ == [n.id]:
                    continue
                if n.size > (SHORT if n.term == "jmp" else SHORT_RET):
                    continue
                cost = (n.size + 1) * (len(n.preds) - 1)
                if cost > room:
                    continue
                room -= cost
                done = True
                first = True
                for p in dict.fromkeys(n.preds):
                    for i, t in enumerate(self.nodes[p].succ):
                        if t != n.id:
                            continue
                        if first:
                            first = False
                            continue
                        c = Node(self.next, n.block, copy.deepcopy(n.code), None, list(n.succ),
                                 n.size, n.term)
                        self.next += 1
                        self.nodes[c.id] = c
                        self.nodes[p].succ[i] = c.id
            if not done:
                break
            self.link()

    def jumps_back(self):
        """Targets of DFS back edges."""
        state, back = {}, set()
        for root in [0, *(n.id for n in self.nodes.values() if n.forced)]:
            if root in state:
                continue
            state[root] = 1
            stack = [(root, iter(self.nodes[root].succ))]
            while stack:
                u, it = stack[-1]
                v = next(it, None)
                if v is None:
                    state[u] = 2
                    stack.pop()
                elif v not in state:
                    state[v] = 1
                    stack.append((v, iter(self.nodes[v].succ)))
                elif state[v] == 1:
                    back.add(v)
        return back

    def analyse(self):
        """Order, dominators, natural loops.  Resume points hang off a root of their own."""
        nodes, ROOT = self.nodes, -1
        roots = [0] + sorted(n.id for n in nodes.values() if n.forced and n.id != 0)
        post, seen = [], set()
        for root in roots:
            if root in seen:
                continue
            seen.add(root)
            stack = [(root, iter(reversed(nodes[root].succ)))]
            while stack:
                u, it = stack[-1]
                v = next(it, None)
                if v is None:
                    post.append(u)
                    stack.pop()
                elif v not in seen:
                    seen.add(v)
                    stack.append((v, iter(reversed(nodes[v].succ))))
        rpo = post[::-1]
        self.order = {n: k for k, n in enumerate(rpo)}
        self.order[ROOT] = -1
        idom = {ROOT: ROOT}
        entries = set(roots)
        changed = True
        while changed:
            changed = False
            for n in rpo:
                new = ROOT if n in entries else None
                for p in nodes[n].preds:
                    if p not in idom:
                        continue
                    if new is None:
                        new = p
                        continue
                    a, b = p, new
                    while a != b:
                        while self.order[a] > self.order[b]:
                            a = idom[a]
                        while self.order[b] > self.order[a]:
                            b = idom[b]
                    new = a
                if idom.get(n) != new:
                    idom[n] = new
                    changed = True
        self.idom = idom
        # intervals of the dominator tree: a dominates b
        kids = {}
        for n in rpo:
            kids.setdefault(idom[n], []).append(n)
        self.kids, self.tin, self.tout, t = kids, {}, {}, 0
        stack = [(ROOT, iter(kids.get(ROOT, ())))]
        self.tin[ROOT] = 0
        while stack:
            u, it = stack[-1]
            v = next(it, None)
            t += 1
            if v is None:
                self.tout[u] = t
                stack.pop()
            else:
                self.tin[v] = t
                stack.append((v, iter(kids.get(v, ()))))
        self.loops = {}
        for n in rpo:
            for p in nodes[n].preds:
                if self.dominates(n, p):
                    body = self.loops.setdefault(n, {n})
                    work = [p]
                    while work:
                        x = work.pop()
                        if x not in body:
                            body.add(x)
                            work += nodes[x].preds
        self.depth = dict.fromkeys(rpo, 0)
        for body in self.loops.values():
            for x in body:
                self.depth[x] += 1
        self.ways = {n: sum(not self.dominates(n, p) for p in nodes[n].preds) for n in rpo}

    def dominates(self, a, b):
        return self.tin[a] <= self.tin[b] and self.tout[b] <= self.tout[a]

    # ------------------------------------------------------------ plan

    def plan(self):
        """For the present set of states: the block after each loop, the blocks after each
        node."""
        self.follow, placed = {}, set()
        for h in sorted(self.loops, key=lambda h: len(self.loops[h]), reverse=True):  # outer first
            body = self.loops[h]
            best = None
            for x in body:
                for t in self.nodes[x].succ:
                    if t in body or t in self.states or t in placed or not self.dominates(h, t):
                        continue
                    key = (min(self.ways[t], 2), self.tout[t] - self.tin[t], self.order[t])
                    if best is None or key > best[0]:
                        best = key, t
            if best:
                self.follow[h] = best[1]
                placed.add(best[1])
        self.after = {}
        for n, kids in self.kids.items():
            if n == -1:
                continue
            ts = [t for t in kids if self.ways[t] > 1 and t not in self.states and t not in placed]
            if len(ts) > GUARDED:
                keep = sorted(ts, key=lambda t: (self.weight(t), self.ways[t]))[-GUARDED:]
                self.missing |= set(ts) - set(keep)
                ts = [t for t in ts if t in keep]
            if ts:
                self.after[n] = sorted(ts, key=self.order.get)

    def weight(self, t):
        """How often t is entered, by the depth of the loops it is jumped to from."""
        return sum(8 ** min(self.depth[p], 6) for p in self.nodes[t].preds) or 1

    # ------------------------------------------------------------ code

    def goto(self, p, t, scopes, depth):
        """Statements for the way from node p to t."""
        back = self.dominates(t, p)
        if t in self.states and not (back and self.finds(t, scopes)):
            self.refs.append((c := ast.Constant(-1), t))
            return [assign("_st", c)] + self.leave(STATE, scopes)[0]
        if back or self.finds(t, scopes):
            if self.finds(t, scopes):
                return self.leave(t, scopes)[0]
        elif self.ways[t] == 1:
            if depth < DEPTH:
                return self.emit(t, scopes, depth)
        self.missing.add(t)
        return [ast.Pass()]

    def finds(self, t, scopes):
        for s in scopes:
            if isinstance(s, Seq):
                if s.index.get(t, -1) >= s.pos:
                    return True
            elif t == s.header or t == s.follow:
                return True
        return False

    def leave(self, t, scopes):
        """(statements, whether they jump by themselves): to a place that one of the scopes
        knows.  Every way is the last thing in its branch, so not to jump is to fall out of
        the ifs to what the innermost scope has next."""
        if not scopes:
            return [ast.Continue()], True           # the machine
        s, rest = scopes[-1], scopes[:-1]
        if isinstance(s, Seq):
            k = s.index.get(t, -1)
            if k >= s.pos:
                if k == s.pos:
                    return [], False
            else:
                k = len(s.targets)
                out, jumps = self.leave(t, rest)
                if jumps or s.pos == k:
                    return out, jumps
                s.passed |= set(range(s.pos, k))
                return out + [assign(s.var, k)], False
            s.passed |= set(range(s.pos, k))
            return [assign(s.var, k)], False
        if t == s.header:
            return [ast.Continue()], True
        mark = assign(s.var, 0)
        s.exits.setdefault(t, []).append(mark)
        return [mark, ast.Break()], True

    def emit(self, n, scopes, depth):
        out = []
        while True:
            if n in self.loops and not (scopes and isinstance(scopes[-1], Loop)
                                        and scopes[-1].header == n):
                if sum(isinstance(s, Loop) for s in scopes) >= LOOPS:
                    self.missing.add(n)
                    return out
                loop = Loop(n, self.follow.get(n))
                body = self.emit(n, scopes + [loop], depth + 1)
                while body and isinstance(body[-1], ast.Continue):
                    body.pop()
                out.append(ast.While(ast.Constant(True), body or [ast.Pass()], []))
                n = self.after_loop(loop, scopes, out, depth)
                if n is None:
                    return out
                continue
            node = self.nodes[n]
            targets = self.after.get(n)
            if not targets:
                out += node.code
                if node.term == "ret":
                    return out
                if node.term == "br":
                    out.append(self.branch(node, scopes, depth))
                    return out
                t = node.succ[0]
                if self.ways[t] == 1 and t not in self.states and not self.dominates(t, n) \
                        and not self.finds(t, scopes):
                    n = t                       # straight on
                    continue
                return out + self.goto(n, t, scopes, depth)
            seq = Seq(n, targets)
            inner = scopes + [seq]
            first = list(node.code)
            if node.term == "br":
                first.append(self.branch(node, inner, depth))
            else:
                first += self.goto(n, node.succ[0], inner, depth)
            parts = [first]
            for k, t in enumerate(targets):
                last = k == len(targets) - 1
                seq.pos = k + 1
                if last and k not in seq.passed:
                    break
                code = self.emit(t, scopes if last else inner, depth + (k in seq.passed))
                parts.append([ast.If(ast.Compare(name(seq.var), [ast.LtE()], [ast.Constant(k)]),
                                     code or [ast.Pass()], [])] if k in seq.passed else code)
            if seq.passed:
                out.append(assign(seq.var, 0))
            for p in parts:
                out += p
            if len(parts) > len(targets):
                return out
            n = targets[-1]

    def branch(self, node, scopes, depth):
        a, b = (self.goto(node.id, t, scopes, depth + 1) for t in node.succ)
        return ast.If(node.test, a or [ast.Pass()], b)

    def after_loop(self, loop, scopes, out, depth):
        """What the ways out of the loop do behind it; the node to go on with, or None."""
        exits = loop.exits
        if not exits:
            return None
        follow = loop.follow if loop.follow in exits else None
        main = follow if follow is not None else max(exits, key=lambda t: len(exits[t]))
        for mark in exits[main]:
            mark.drop = True
        others = [t for t in exits if t != main]
        stay = False                            # one of the others falls on
        chain = []
        for k, t in reversed(list(enumerate(others, 1))):
            for mark in exits[t]:
                mark.value.value = k
            code, jumps = self.leave(t, scopes)
            stay |= not jumps
            chain = [ast.If(ast.Compare(name(loop.var), [ast.Eq()], [ast.Constant(k)]),
                            code or [ast.Pass()], chain)] if chain else code or [ast.Pass()]
        if others:
            out.insert(len(out) - 1, assign(loop.var, 0))
        if follow is None:
            code = self.leave(main, scopes)[0]
        elif stay:
            code = self.emit(follow, scopes, depth + 1)
        else:
            code = None
        if others:
            out.append(ast.If(name(loop.var), chain, code if stay and code else []))
        if follow is not None and not stay:
            return follow
        if not (others and stay):
            out += code
        return None

    # ------------------------------------------------------------ the whole

    def run(self, forced=()):
        """(statements of the body, whether it is a machine, node -> number of its state)"""
        self.build(set(forced))
        refs = list(self.refs)                  # of the setjmp calls
        self.states = {n.id for n in self.nodes.values() if n.forced}
        while True:
            self.refs, self.missing = list(refs), set()
            self.plan()
            bodies = {}
            for s in [0, *sorted(self.states - {0})]:
                bodies[s] = self.emit(s, [], 0)
            if not self.missing - self.states:
                break
            self.states |= self.missing
        machine = bool(self.states)
        number = {}
        if machine:
            code = self.tree(bodies, number)
            for c, n in self.refs:
                c.value = number[n]
        else:
            code = bodies[0]
        return clean(code), machine, number

    def tree(self, bodies, number):
        """Huffman: the numbers go to the leaves from left to right."""
        heap = [(self.weight(s) if s in self.states else 1, k, s) for k, s in enumerate(bodies)]
        heapq.heapify(heap)
        k = len(heap)
        while len(heap) > 1:
            a, b = heapq.heappop(heap), heapq.heappop(heap)
            k += 1
            heapq.heappush(heap, (a[0] + b[0], k, (a[2], b[2])))

        def leaves(t):
            if not isinstance(t, tuple):
                number[t] = len(number)
                return list(bodies[t])
            left = leaves(t[0])
            mid = len(number)
            return [ast.If(ast.Compare(name("_st"), [ast.Lt()], [ast.Constant(mid)]),
                           left or [ast.Pass()], leaves(t[1]) or [ast.Pass()])]
        return leaves(heap[0][2])


def clean(block):
    """Without the marks nobody reads; what follows a jump in its block goes too."""
    out = []
    for s in block:
        if getattr(s, "drop", False):
            continue
        for f in ("body", "orelse"):
            if isinstance(s, (ast.If, ast.While)) and getattr(s, f):
                setattr(s, f, clean(getattr(s, f)))
        if isinstance(s, (ast.If, ast.While)) and not s.body:
            s.body = [ast.Pass()]
        out.append(s)
        if isinstance(s, (ast.Continue, ast.Break, ast.Return)):
            break
    return out
