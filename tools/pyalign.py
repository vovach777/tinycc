"""pyalign: alignment of memory accesses for pymat (docs/PYGEN.md, decisions of 21.12).

A fact about an address value is (root, A, r): value - root == r (mod A); root None means
the value itself (an absolute fact), else the value is relative to a root: a pointer that
came from outside (a parameter, a load, a call: kind "in") or a cast the front end could
not prove (`claim`, kind "claim").  Unknown is (None, 1, 0).  Facts flow through registers
and the Python-variable slots of a function; joins meet them.

For an access of N bytes:
* absolute fact: proven (A >= N, r % N == 0) -> fast; refuted (r % min(A, N) != 0) -> slow;
  else the type decides: `a<N>` (the type is a lower bound) fast, `u<N>` (poisoned) slow;
* relative to a root, with A >= N: aligned exactly when root % N == (-r) % N — a fork
  (group: root, N, want), unless the root came from outside and the type says aligned;
* a `claim` refuted by its absolute fact is a compile error (by default).

What a call returns is a fact too: LibPy's allocators (RETURNS), its functions that give back
an argument (SAME), and the functions of the program, callees first: the meet of the facts at
every `ret`, a parameter standing for the caller's argument.  Unknown is a root "in".

Forks are decided by the estimator (cost table COST, noise SIGMA, weight 8^depth): outside
loops a flag computed once at the root (`fast if ok else slow`) or slow; a loop holds no
forks: it is versioned (one check before it, a fast copy and a slow copy) or slow.  If the
duplicated code exceeds BUDGET times the function, the function falls back to slow (the
avalanche).

-fsanitize=alignment: no forks; every access whose address is not proven checks it at the
access (self.acc_chk), whatever the type says and wherever the cast was: a pointer that came
through a return, a parameter or memory is a promise too.
"""

import ast

# cost of one access (ns, CPython 3.13, measured 21.12 by the thread): fast M.i32[a >> 2],
# slow M.rd_u_i32(a), the flag test `fast if ok else slow` on top of fast, the check at the
# root; SIGMA is the noise of one measurement, LAMBDA the price of one duplicated AST node
COST = {"fast": 31.0, "slow": 68.0, "flag": 8.0, "check": 10.0}
SIGMA = 1.6
LAMBDA = 1.0
BUDGET = 2.0
LOOP_WEIGHT = 8

# LibPy's functions that return memory: its alignment (alloc.ALIGN, C11 7.22.3), or 0 for
# "the first argument says".  A failed mmap is -1, no address: nothing may read through it.
RETURNS = {"malloc": 8, "calloc": 8, "realloc": 8, "strdup": 8, "strndup": 8, "alloca": 16,
           "mmap": 4096, "aligned_alloc": 0}
SAME = {"memcpy", "memmove", "memset", "strcpy", "strncpy", "strcat", "strncat"}

EXACT = 1 << 64
UNKNOWN = (None, 1, 0)
SELF = ("self", EXACT, 0)       # what a function that calls itself returns, not known yet
SIZE = {"i8": 1, "u8": 1, "i16": 2, "u16": 2, "i32": 4, "u32": 4, "i64": 8, "u64": 8,
        "f32": 4, "f64": 8}


def lowbit(x):
    x &= EXACT - 1
    return x & -x if x else EXACT


def mk(root, a, r):
    a = min(a, EXACT)
    return (root, a, r % a)


def meet(f, g):
    if f == g or g == SELF:
        return f
    if f == SELF:
        return g
    if f[0] != g[0]:
        return UNKNOWN
    a = min(f[1], g[1])
    d = f[2] - g[2]
    while a > 1 and d % a:
        a //= 2
    return mk(f[0], a, f[2])


def add(f, g, sign=1):
    if f[0] is not None and g[0] is not None:
        if sign < 0 and f[0] == g[0]:           # difference of one root: absolute
            return mk(None, min(f[1], g[1]), f[2] - g[2])
        return UNKNOWN
    if g[0] is not None and sign < 0:
        return UNKNOWN
    return mk(f[0] if f[0] is not None else g[0], min(f[1], g[1]), f[2] + sign * g[2])


def scale(f, k):
    if f[0] is not None:
        # a multiple of k whatever the root is
        return f if k == 1 else mk(None, lowbit(k), 0)
    if f[1] == EXACT:
        return mk(None, EXACT, f[2] * k)
    return mk(None, f[1] * lowbit(k), f[2] * k)


def results(prog, gens):
    """prog.results for the functions whose result somebody uses as an address, callees
    before callers (a cycle is cut where it is met: unknown there, which is always true)."""
    by_addr = {g.f.addr: g for g in gens}
    wanted = {}                             # function -> functions of the program it calls
    for g in gens:
        wanted[g.f.addr] = [int(ins.args[1][1:], 16) for ins in g.f.body
                            if ins.op == "call" and ins.ty in ("u64", "i64") and
                            ins.args[1].startswith("$")]
    called = {t for c in wanted.values() for t in c if t in by_addr}
    done = set()
    for top in called:
        stack = [(top, iter(wanted[top]))]
        done.add(top)
        while stack:
            at, it = stack[-1]
            for t in it:
                if t in by_addr and t not in done:
                    done.add(t)
                    stack.append((t, iter(wanted[t])))
                    break
            else:
                stack.pop()
                by_addr[at].align_return()


class Align:
    """Mixin of FuncGen: analysis, decisions and the access nodes."""

    # ------------------------------------------------------------ analysis

    def align_slot(self, arg):
        """Python-variable slot named by an IR operand `[L<off>]`, else None."""
        if arg.startswith("[L"):
            ref = arg.strip("[]")
            if not self.in_frame(ref):
                return ref
        return None

    def align_operand(self, st, a):
        if a.startswith("r"):
            return st.get(a, UNKNOWN)
        if a.startswith("#") and not a.startswith("#f:"):
            return mk(None, EXACT, int(a[1:]))
        if a == "sp":                           # always a multiple of 16
            return mk(None, 16, 0)
        return UNKNOWN

    def align_new_root(self, st, root, kind, i, n=0):
        for key in [k for k, f in st.items() if f[0] == root]:
            del st[key]                         # values of an older run of this root
        self.roots[root] = dict(kind=kind, at=i, n=n, line=self.f.body[i].line if i >= 0 else
                                self.f.line)
        return mk(root, EXACT, 0)

    def align_step(self, st, i, ins, record):
        op, ty, a = ins.op, ins.ty, ins.args
        if op in ("ld", "st"):
            base = (a[1] if op == "ld" else a[0]).strip("[]")
            if base.startswith("r") and record is not None:
                record[i] = st.get(base, UNKNOWN)
        if op == "mov":
            st[a[0]] = self.align_operand(st, a[1])
        elif op == "addr":
            ref = a[1]
            if ref.startswith("$"):
                v, tls = int(ref[1:], 16), self.prog.tls
                if tls and tls[0] <= v < tls[1]:
                    st[a[0]] = mk(None, 16, v - tls[2])        # a thread-local block is aligned
                else:
                    st[a[0]] = mk(None, EXACT, v)
            elif ref.startswith("L"):
                st[a[0]] = mk(None, 16, int(ref[1:]))          # the frame base is 16-aligned
            else:
                st[a[0]] = UNKNOWN
        elif op in ("add", "sub"):
            x, y = self.align_operand(st, a[1]), self.align_operand(st, a[2])
            f = add(x, y, 1 if op == "add" else -1)
            if ty == "32" and f[0] is None:
                f = mk(None, min(f[1], 1 << 32), f[2])
            elif ty == "32":
                f = UNKNOWN
            st[a[0]] = f
        elif op == "mul":
            x, y = self.align_operand(st, a[1]), self.align_operand(st, a[2])
            if y[0] is None and y[1] == EXACT:
                st[a[0]] = scale(x, y[2])
            elif x[0] is None and x[1] == EXACT:
                st[a[0]] = scale(y, x[2])
            elif x[0] is None and y[0] is None:
                st[a[0]] = mk(None, x[1] * y[1], x[2] * y[2]) if not (x[2] or y[2]) else UNKNOWN
            else:
                st[a[0]] = UNKNOWN
        elif op == "shl":
            x, y = self.align_operand(st, a[1]), self.align_operand(st, a[2])
            st[a[0]] = scale(x, 1 << (y[2] & 63)) if y[0] is None and y[1] == EXACT else UNKNOWN
        elif op == "and":
            x, y = self.align_operand(st, a[1]), self.align_operand(st, a[2])
            if x[0] is None and y[0] is None and x[1] == EXACT and y[1] == EXACT:
                st[a[0]] = mk(None, EXACT, x[2] & y[2])
            elif y[0] is None and y[1] == EXACT:
                st[a[0]] = mk(None, lowbit(y[2]), 0)
            elif x[0] is None and x[1] == EXACT:
                st[a[0]] = mk(None, lowbit(x[2]), 0)
            else:
                st[a[0]] = UNKNOWN
        elif op == "cvt":
            s, d = ty.split(".")
            x = self.align_operand(st, a[1])
            if s in SIZE and d in SIZE and SIZE[s] == 8 and SIZE[d] == 8:
                st[a[0]] = x
            elif x[0] is None:
                st[a[0]] = mk(None, min(x[1], 1 << (8 * min(SIZE.get(s, 1), SIZE.get(d, 1)))),
                              x[2])
            else:
                st[a[0]] = UNKNOWN
        elif op == "ld":
            slot = self.align_slot(a[1])
            if slot is not None and SIZE.get(ty) == 8:
                st[a[0]] = st.get(slot, UNKNOWN)
            else:
                st[a[0]] = self.align_new_root(st, ("ld", i), "in", i)
        elif op == "st":
            slot = self.align_slot(a[0])
            if slot is not None:
                st[slot] = self.align_operand(st, a[1]) if SIZE.get(ty) == 8 else UNKNOWN
        elif op == "arg":
            st["#" + a[0]] = self.align_operand(st, a[1])
        elif op == "call":
            args = {k: st.pop(k) for k in [k for k in st if k.startswith("##")]}
            if ins.ty != "void":
                f = self.align_result(ins, args)
                st[a[0]] = f if f is not None else self.align_new_root(st, ("call", i), "in", i)
            # the callee cannot change Python variables; registers are not values after
        elif op == "vastart":
            st[a[0]] = mk(None, 16, 0)
        elif op == "claim":
            n = int(a[1][1:])
            f = st.get(a[0], UNKNOWN)
            if f == SELF or f[0] is None and f[1] >= n and f[2] % n == 0:
                pass                                            # proven
            elif f[0] is None and f[2] % min(f[1], n):
                if record is not None:
                    self.refuted.append((i, n, f))
                st[a[0]] = f                                    # slow by its fact
            else:
                st[a[0]] = self.align_new_root(st, ("claim", i), "claim", i, n)
        else:
            d = self.dst(ins)
            if d and d.startswith("r"):
                st[d] = UNKNOWN

    def align_result(self, ins, args):
        """The fact about the result of a call, None when nothing is known."""
        if ins.ty not in ("u64", "i64") or not ins.args[1].startswith("$"):
            return None
        addr = int(ins.args[1][1:], 16)
        nm = None if addr in self.prog.funcs else self.prog.cabi.get(addr)
        if nm in SAME:
            f = args.get("##0", UNKNOWN)
        elif nm in RETURNS:
            n = RETURNS[nm]
            if not n:                                       # aligned_alloc(n, size)
                root, A, n = args.get("##0", UNKNOWN)
                n = max(n, 8) if root is None and A == EXACT and n and n & n - 1 == 0 else 8
            return mk(None, n, 0)
        else:
            f = self.prog.results.get(addr)
            if f is None or f == SELF:
                return f
            if f[0] is not None:                            # a parameter of the callee
                k = [slot for slot, _ in self.prog.funcs[addr].params].index(f[0][1])
                f = add(args.get(f"##{k}", UNKNOWN), mk(None, f[1], f[2]))
        # less than a pointer promises anyway: the type says more
        return f if f[0] is not None or f[1] >= 8 or f[2] % f[1] else None

    def align_return(self):
        """prog.results of the function: a fact whose root is None or a parameter.  A call of
        itself is SELF at first, then what came out, until it comes out again."""
        self.prepare()
        me, results = self.f.addr, self.prog.results
        results[me] = SELF
        while True:
            self.align_analyze()
            out = SELF
            for f in self.ret_fact.values():
                if f[0] is not None and f[0][0] != "param" and f != SELF:
                    f = UNKNOWN
                out = meet(out, f)
            if out in (UNKNOWN, SELF):                      # SELF: no way out of it
                del results[me]
                return
            if out == results[me]:
                return
            results[me] = out

    def align_analyze(self):
        """Facts at every access through a register (self.acc_fact) and at every `ret`
        (self.ret_fact) by a forward fixpoint."""
        self.roots = {}
        self.refuted = []
        n = len(self.blocks)
        entry = {}
        for slot, ty in self.f.params:
            if not self.in_frame(slot):
                root = ("param", slot)
                self.roots[root] = dict(kind="in", at=-1, n=0, line=self.f.line, slot=slot)
                entry[slot] = mk(root, EXACT, 0)
        ins_state = [None] * n
        ins_state[0] = entry
        work = [0]
        body = self.f.body
        while work:
            k = work.pop(0)
            st = dict(ins_state[k])
            blk = self.blocks[k]
            for i in range(blk.start, blk.end):
                self.align_step(st, i, body[i], None)
            for t in blk.succ:
                if t is None:
                    continue
                if ins_state[t] is None:
                    new = dict(st)
                else:
                    old = ins_state[t]
                    new = {key: meet(old[key], st[key]) for key in old if key in st}
                if new != ins_state[t]:
                    ins_state[t] = new
                    if t not in work:
                        work.append(t)
        self.acc_fact = {}
        self.ret_fact = {}
        self.refuted = []
        for k in range(n):
            if ins_state[k] is None:
                continue
            st = dict(ins_state[k])
            blk = self.blocks[k]
            for i in range(blk.start, blk.end):
                self.align_step(st, i, body[i], self.acc_fact)
                if body[i].op == "ret" and body[i].args:
                    self.ret_fact[i] = self.align_operand(st, body[i].args[0])

    # ------------------------------------------------------------ decisions

    def loop_chain(self, k):
        """Loops containing block k, outermost first."""
        ls = [h for h, b in getattr(self, "loops", {}).items() if k in b]
        return sorted(ls, key=lambda h: -len(self.loops[h]))

    def align_decide(self, opts):
        """Decision for every access through a register: self.acc_dec[i] is
        'fast' | 'slow' | ('fork', group, unit); groups and units decided below."""
        body = self.f.body
        self.acc_dec = {}
        self.groups = {}                    # (root, N, want) -> [(i, unit, w)]
        self.flag_of = {}                   # group -> flag variable
        self.flags_at = {}                  # root -> [group]
        self.unit_choice = {}               # (group, None) -> 'flag'|'slow'
        self.ver_groups = {}                # loop -> {group: [weights]}
        self.acc_chk = {}                   # access -> the alignment to check, sanitizer
        if opts.sanitize:
            for i, (root, A, r) in self.acc_fact.items():
                n, tag = SIZE[body[i].ty], body[i].args[2]
                proven = min(A, n) if root is None and r % min(A, n) == 0 else 1
                c = min(int(tag[1:]), n)
                self.acc_dec[i] = "fast" if max(proven, c) >= n else "slow"
                if c > proven:
                    self.acc_chk[i] = c
            return
        heavy = not hasattr(self, "loops")
        for i, f in self.acc_fact.items():
            ins = body[i]
            tag = ins.args[2] if len(ins.args) > 2 else "a1"
            n = SIZE[ins.ty]
            if n == 1:
                self.acc_dec[i] = "fast"
                continue
            root, A, r = f
            if root is None:
                if A >= n and r % n == 0:
                    self.acc_dec[i] = "fast"
                elif r % min(A, n):
                    self.acc_dec[i] = "slow"
                else:
                    self.acc_dec[i] = "fast" if tag[0] == "a" and int(tag[1:]) >= n else "slow"
                continue
            info = self.roots[root]
            typed = tag[0] == "a" and int(tag[1:]) >= n
            if info["kind"] == "in" and typed:
                self.acc_dec[i] = "fast"                # the type is a lower bound
                continue
            if A < n:
                self.acc_dec[i] = "fast" if typed and info["kind"] == "in" else "slow"
                continue
            if heavy:
                self.acc_dec[i] = "slow"                # a state machine: no loop structure
                continue
            # the fork is hoisted to the outermost loop around the access that does not
            # hold the root; a loop that holds it has no place for the check: slow
            kb = self.block_of[i]
            rb = self.block_of[info["at"]] if info["at"] >= 0 else None
            chain = self.loop_chain(kb) if not heavy else []
            unit = None
            for h in chain:
                if rb is None or rb not in self.loops[h]:
                    unit = h
                    break
            if chain and unit is None:
                self.acc_dec[i] = "slow"
                continue
            w = LOOP_WEIGHT ** len(chain)
            g = (root, n, (-r) % n)
            self.groups.setdefault(g, []).append((i, unit, w))
            self.acc_dec[i] = ("fork", g, unit)
        # outside loops: a flag or slow, per group
        for g, accs in self.groups.items():
            outside = [w for i, u, w in accs if u is None]
            if outside:
                sw = sum(outside)
                slow = sw * COST["slow"]
                flag = COST["check"] + sw * (COST["fast"] + COST["flag"])
                self.unit_choice[(g, None)] = \
                    "flag" if slow - flag >= 3 * SIGMA * sw ** 0.5 else "slow"
        # loops: versioned or slow (decided with the size of the loop, see versioning)
        for g, accs in self.groups.items():
            for i, u, w in accs:
                if u is not None:
                    self.ver_groups.setdefault(u, {}).setdefault(g, []).append(w)

    def loop_versioned(self, h, nodes):
        """Estimator for loop h of `nodes` AST nodes: version it or keep it slow."""
        gs = self.ver_groups.get(h)
        if not gs or self.avalanche:
            return False
        ws = [w for g in gs.values() for w in g]
        sw = sum(ws)
        slow = sw * COST["slow"]
        ver = COST["check"] * len(gs) + sw * COST["fast"] + LAMBDA * nodes
        if slow - ver < 3 * SIGMA * sw ** 0.5:
            return False
        if self.dup_nodes + nodes > BUDGET * self.base_nodes:
            self.avalanche = True
            return False
        self.dup_nodes += nodes
        return True

    def align_flags_needed(self):
        """Groups whose flag is computed at their root (after the decisions)."""
        self.flags_at = {}
        for g in self.groups:
            need = self.unit_choice.get((g, None)) == "flag" or \
                any(h in self.versioned and g in self.ver_groups.get(h, {})
                    for h in self.versioned)
            if need:
                self.flag_of[g] = f"_ok{len(self.flag_of)}"
                self.flags_at.setdefault(g[0], []).append(g)

    # ------------------------------------------------------------ emission

    def flag_stmts(self, root, value):
        """Statements computing the flags of a root whose value is the expression `value`."""
        out = []
        for g in self.flags_at.get(root, []):
            _, n, want = g
            test = ast.Compare(ast.BinOp(value, ast.BitAnd(), ast.Constant(n - 1)), [ast.Eq()],
                               [ast.Constant(want)])
            out.append(ast.Assign([ast.Name(self.flag_of[g], ast.Store())], test))
        return out

    def access_kind(self, i):
        """'fast' | 'slow' | flag variable name, for access i in the current emission."""
        d = self.acc_dec.get(i, "slow")
        if isinstance(d, str):
            return d
        _, g, unit = d
        if unit is None:
            c = self.unit_choice.get((g, None), "slow")
            if c == "flag" and g in self.flag_of:
                return self.flag_of[g]
            return "slow"
        mode = self.ver_mode.get(unit)
        return "fast" if mode == "fast" else "slow"

    def align_checked(self, i, node, c, n):
        """The address `node` of access i (n bytes), checked for alignment c."""
        self.helpers.add("_align_check")
        info = self.roots.get(self.acc_fact.get(i, UNKNOWN)[0])
        cast = f", cast at {self.where(info['line'])}" if info and info["kind"] == "claim" else ""
        return ast.Call(ast.Name("_align_check", ast.Load()),
                        [node, ast.Constant(c), ast.Constant(n),
                         ast.Constant(self.where(self.f.body[i].line)), ast.Constant(cast)], [])

    def where(self, line):
        return f"{self.f.file or '?'}:{line or '?'}"

    def align_report(self, opts):
        """Refuted claims (errors unless --align-refuted=warn) and, with -Walign, the
        claims the compiler itself turned into a fork or a slow path."""
        msgs = []
        for i, n, f in self.refuted:
            line = self.f.body[i].line
            known = f"0x{f[2]:x} is {f[2] % n} mod {n}" if f[1] == EXACT else \
                f"is {f[2]} mod {f[1]}"
            msgs.append(("error" if not opts.refuted_warn else "warning",
                         f"{self.where(line)}: the cast claims alignment {n}, but the "
                         f"address {known} ({self.f.name})"))
        if opts.warn_align:
            # the point of infection: a cast whose accesses the compiler itself sent to a
            # fork or to the slow path (declared __unaligned / packed stays silent)
            how = {}
            for i, f in self.acc_fact.items():
                info = self.roots.get(f[0])
                if info is None or info["kind"] != "claim":
                    continue
                d = self.acc_dec.get(i)
                if d == "slow" or (isinstance(d, tuple) and d[1] not in self.flag_of):
                    how.setdefault(f[0], set()).add("slow path")
                elif isinstance(d, tuple):
                    how.setdefault(f[0], set()).add("fork")
            for root, hs in sorted(how.items(), key=lambda kv: self.roots[kv[0]]["at"]):
                info = self.roots[root]
                msgs.append(("warning", f"{self.where(info['line'])}: alignment {info['n']} of "
                             f"the cast is not proven: {' and '.join(sorted(hs))} ({self.f.name})"))
        return msgs
