"""POSIX regular expressions over bytes: the engine behind <regex.h>.

Python's `re` takes the first alternative that fits, POSIX the longest match: `a|ab` on "ab" is
"a" for one and "ab" for the other.  So: a parser of the basic and the extended syntax with the
extensions of glibc (\\+ \\? \\| in the basic one, \\w \\W \\s \\S \\b \\B \\< \\> \\` \\', back references),
a nondeterministic automaton, and over it
  - for the match, a deterministic one made as it goes: a step is a look in a table.  It is tried
    from the places a match can begin at; when that costs more than the text is long, one pass
    from the end over the reversed expression tells the leftmost beginning;
  - for the groups, when they are asked for, a walk with a memory: the first way in the order of
    the expression (greedy, the left alternative first) that ends where the match does;
  - with back references, which no automaton can do, a walk over all the ways.
The locale is "C": a character is a byte.
"""

from __future__ import annotations

import functools as _functools
import re as _re

EXTENDED, ICASE, NEWLINE, NOSUB = 1, 2, 4, 8                    # regcomp
NOTBOL, NOTEOL, STARTEND = 1, 2, 4                              # regexec
(NOMATCH, BADPAT, ECOLLATE, ECTYPE, EESCAPE, ESUBREG, EBRACK, EPAREN, EBRACE, BADBR, ERANGE, ESPACE,
 BADRPT, EEND, ESIZE, ERPAREN) = range(1, 17)
MESSAGES = (
    "Success", "No match", "Invalid regular expression", "Invalid collation character",
    "Invalid character class name", "Trailing backslash", "Invalid back reference",
    "Unmatched [, [^, [:, [., or [=", "Unmatched ( or \\(", "Unmatched \\{",
    "Invalid content of \\{\\}", "Invalid range end", "Memory exhausted",
    "Invalid preceding regular expression", "Premature end of regular expression",
    "Regular expression too big", "Unmatched ) or \\)")
DUP_MAX, STATES_MAX = 0x7FFF, 200000


class Error(Exception):
    def __init__(self, code):
        super().__init__(MESSAGES[code])
        self.code = code


def _set(f):
    return frozenset(c for c in range(256) if f(c))


_ASCII = {
    "alpha": lambda c: 65 <= c <= 90 or 97 <= c <= 122, "digit": lambda c: 48 <= c <= 57,
    "alnum": lambda c: 65 <= c <= 90 or 97 <= c <= 122 or 48 <= c <= 57,
    "upper": lambda c: 65 <= c <= 90, "lower": lambda c: 97 <= c <= 122,
    "space": lambda c: c == 32 or 9 <= c <= 13, "blank": lambda c: c in (32, 9),
    "punct": lambda c: 33 <= c <= 47 or 58 <= c <= 64 or 91 <= c <= 96 or 123 <= c <= 126,
    "print": lambda c: 32 <= c <= 126, "graph": lambda c: 33 <= c <= 126,
    "cntrl": lambda c: c < 32 or c == 127,
    "xdigit": lambda c: 48 <= c <= 57 or 65 <= c <= 70 or 97 <= c <= 102}
CLASSES = {k: _set(f) for k, f in _ASCII.items()}
ALL = frozenset(range(256))
WORD = CLASSES["alnum"] | {95}


def _upper(c):
    return c - 32 if 97 <= c <= 122 else c


_ESCAPED = {b"w": WORD, b"W": ALL - WORD, b"s": CLASSES["space"], b"S": ALL - CLASSES["space"]}
_ANCHORS = {b"<": "<", b">": ">", b"b": "b", b"B": "B", b"`": "`", b"'": "'"}


# ---------------------------------------------------------------- the parser
# A tree: ("set", bytes) ("at", kind) ("back", n) ("cat", trees) ("alt", trees) ("group", n, tree)
# ("rep", tree, from, to or None)

class _Parser:
    def __init__(self, src, flags):
        self.src, self.at, self.flags = src, 0, flags
        self.ere = bool(flags & EXTENDED)
        self.groups, self.done, self.back = 0, set(), False
        self.head = True                # the beginning of a branch: ^ is an anchor in a basic one

    def token(self):
        """What stands here, without going over it: (kind, value, length)."""
        s, i, ere = self.src, self.at, self.ere
        if i >= len(s):
            return "end", None, 0
        c = s[i:i + 1]
        if c == b"\\":
            c = s[i + 1:i + 2]
            if not c:
                raise Error(EESCAPE)
            if c in _ESCAPED:
                return "set", _ESCAPED[c], 2
            if c in _ANCHORS:
                return "at", _ANCHORS[c], 2
            if c in b"123456789":
                return "back", c[0] - 48, 2
            if not ere and c in b"(){|+?":
                return c.decode(), c[0], 2
            return "chr", c[0], 2
        if c == b"[":
            return "[", None, 1
        if c == b".":
            return "set", ALL - {10} if self.flags & NEWLINE else ALL, 1
        if c == b"*" or ere and c in b"(){|+?":
            return c.decode(), c[0], 1
        if c == b"^" and (ere or i == 0 or self.head):
            return "at", "^", 1
        if c == b"$" and (ere or i + 1 == len(s) or s[i + 1:i + 3] in (b"\\)", b"\\|")):
            return "at", "$", 1
        return "chr", c[0], 1

    def alternatives(self, depth):
        out, before, done = [], self.done, set()
        while True:
            self.head, self.done = True, set(before)    # \\1 does not see the group of another branch
            out.append(self.branch(depth))
            done |= self.done
            if self.token()[0] != "|":
                self.done = done
                return out[0] if len(out) == 1 else ("alt", out)
            self.at += self.token()[2]

    def branch(self, depth):
        out = []
        while (t := self.token())[0] not in ("end", "|") and not (t[0] == ")" and depth):
            out.append(self.piece(t, depth))
            self.head = False
        return out[0] if len(out) == 1 else ("cat", out)

    def piece(self, t, depth):
        kind, value, size = t
        if kind in "*+?{":
            if self.ere or kind == "{":
                raise Error(BADRPT)
            kind = "chr"
        if kind == ")":
            if not self.ere:
                raise Error(EPAREN)
            kind = "chr"
        self.at += size
        if kind == "at":
            return "at", value          # and nothing repeats it: a * after it stands for itself
        if kind == "(":
            self.groups += 1
            n = self.groups
            tree = self.alternatives(depth + 1)
            t = self.token()
            if t[0] != ")":
                raise Error(EPAREN)
            self.at += t[2]
            self.done.add(n)
            tree = "group", n, tree
        elif kind == "back":
            if value not in self.done:
                raise Error(ESUBREG)
            self.back = True
            tree = "back", value
        elif kind == "[":
            tree = "set", self.bracket()
        elif kind == "set":
            tree = "set", value
        else:
            tree = "set", self.fold(frozenset((value,)))
        self.head = False
        while (t := self.token())[0] in ("*", "+", "?", "{"):
            self.at += t[2]
            low, high = {"*": (0, None), "+": (1, None), "?": (0, 1)}.get(t[0]) or self.interval()
            tree = "rep", tree, low, high
            if not self.ere and self.token()[0] in ("*", "{"):
                raise Error(BADRPT)
        return tree

    def number(self, close):
        """Up to the comma, the end of the interval or of the expression: -1: nothing, -2: no number."""
        s, i = self.src, self.at
        while self.at < len(s) and s[self.at:self.at + 1] != b"," and not s.startswith(close, self.at):
            self.at += 1
        d = s[i:self.at]
        return -1 if not d and self.at < len(s) else int(d) if d.isdigit() and self.at < len(s) else -2

    def interval(self):
        s, close = self.src, b"}" if self.ere else b"\\}"
        low = high = self.number(close)
        if s[self.at:self.at + 1] == b"," and low != -2:
            self.at += 1
            low, high = max(low, 0), self.number(close)
        elif low == -1:
            low = -2
        if low == -2 or high == -2:
            raise Error(EBRACE if self.at >= len(s) else BADBR)
        if not s.startswith(close, self.at) or 0 <= high < low:
            raise Error(BADBR)
        self.at += len(close)
        if max(low, high) > DUP_MAX:
            raise Error(ESIZE)
        return low, None if high < 0 else high

    def fold(self, s):
        """As glibc does without the case: everything is a capital letter, the ends of ranges too."""
        if self.flags & ICASE:
            s = {_upper(c) for c in s}
            s = frozenset(c for c in range(256) if _upper(c) in s)
        return s

    def bracket(self):
        s, out, first = self.src, set(), True
        inverse = s[self.at:self.at + 1] == b"^"
        self.at += inverse
        if self.at >= len(s):
            raise Error(BADPAT)

        def element():
            """One end of a range, or a class."""
            c = s[self.at:self.at + 1]
            if not c:
                raise Error(EBRACK)
            kind = s[self.at + 1:self.at + 2]
            if c == b"[" and kind and kind in b":.=":
                end = s.find(kind + b"]", self.at + 2)
                if end < 0:
                    raise Error(EBRACK)
                name = s[self.at + 2:end]
                self.at = end + 2
                if kind == b":":
                    name = name.decode("latin1")
                    if self.flags & ICASE and name in ("upper", "lower"):
                        name = "alpha"
                    if name not in CLASSES:
                        raise Error(ECTYPE)
                    return CLASSES[name]
                if len(name) != 1:
                    raise Error(ECOLLATE)
                return name[0] if kind == b"." else frozenset(name)
            self.at += 1
            return c[0]
        while first or s[self.at:self.at + 1] != b"]":
            first = False
            a = element()
            if s[self.at:self.at + 1] == b"-" and s[self.at + 1:self.at + 2] != b"]":
                self.at += 1
                b = element()
                if self.flags & ICASE and not isinstance(a, frozenset) and not isinstance(b, frozenset):
                    a, b = _upper(a), _upper(b)
                if isinstance(a, frozenset) or isinstance(b, frozenset) or a > b:
                    raise Error(ERANGE)
                out.update(range(a, b + 1))
            elif isinstance(a, frozenset):
                out |= a
            else:
                out.add(a)
        self.at += 1
        out = self.fold(frozenset(out))
        if inverse:
            out = ALL - out - ({10} if self.flags & NEWLINE else set())
        return out


# ---------------------------------------------------------------- the automaton
# node: ("set", bytes, next) ("split", first, second) ("at", kind, next) ("mark", slot, next)
#       ("back", n, next) ("turn", slot, next, again) ("end",)
# A repetition takes an empty turn only as its first one: (a*)* on "b" has the group (0, 0), and
# (a|)* on "a" has (0, 1).  "mark" has put down where the turn began, "again" that it is not the first.

class Regex:
    def __init__(self, src, flags):
        p = _Parser(src, flags)
        tree = p.alternatives(0)
        self.flags, self.groups, self.back = flags, p.groups, p.back
        self.nodes, self.slots, self.context = [("end",)], 2 * p.groups + 2, False
        self.first = self._node(tree, 0)
        self.tree, self.last = tree, None               # last: the first node of the reversed one
        self.table = {}                 # (nodes, what was before) -> state: a list of 257 steps
        self.literal = self._literal(tree) if not flags & ICASE else None
        self.starts = self._starts()

    def _add(self, *node):
        if len(self.nodes) >= STATES_MAX:
            raise Error(ESPACE)
        self.nodes.append(node)
        return len(self.nodes) - 1

    def _node(self, t, after, back=False):
        """The nodes of the tree with `after` behind them; the first one.  back: from right to left."""
        kind = t[0]
        if kind == "set":
            return self._add("set", t[1], after)
        if kind == "at":
            self.context = True
            return self._add("at", t[1], after)
        if kind == "back":
            return self._add("back", t[1], after)
        if kind == "cat":
            for u in t[1] if back else reversed(t[1]):
                after = self._node(u, after, back)
            return after
        if kind == "alt":
            ways = [self._node(u, after, back) for u in t[1]]
            n = ways.pop()
            while ways:
                n = self._add("split", ways.pop(), n)
            return n
        if kind == "group":
            return self._add("mark", 2 * t[1], self._node(t[2], self._add("mark", 2 * t[1] + 1, after), back))
        _, u, low, high = t
        slot = self.slots               # where the turn began, and whether there was one before
        self.slots += 2
        if high is None:
            again = self._add("split", 0, after)
            body = self._add("mark", slot, self._node(u, self._add("turn", slot, again, after), back))
            self.nodes[again] = ("split", body, after)
            after = again
        else:
            end = after
            for _ in range(high - low):
                body = self._add("mark", slot, self._node(u, self._add("turn", slot, after, end), back))
                after = self._add("split", body, end)
        for k in range(low):
            after = self._node(u, after if k else self._add("first", slot, 0, after), back)
        return after if low else self._add("first", slot, -1, after)

    @staticmethod
    def _literal(t):
        ts = t[1] if t[0] == "cat" else [t]
        if ts and all(u[0] == "set" and len(u[1]) == 1 for u in ts):
            return bytes(next(iter(u[1])) for u in ts)
        return None

    def _starts(self):
        """Finds the bytes a match can begin with; None: it can be empty, or begins anywhere."""
        seen, todo, out = {self.first}, [self.first], set()
        while todo:
            n = self.nodes[todo.pop()]
            if n[0] in ("end", "back"):
                return None
            if n[0] == "set":
                out |= n[1]
                continue
            for m in n[1:] if n[0] == "split" else n[2:] if n[0] == "turn" else n[-1:]:
                if m not in seen:
                    seen.add(m)
                    todo.append(m)
        if len(out) > 200:
            return None
        return _re.compile(b"[" + b"".join(b"\\x%02x" % c for c in sorted(out)) + b"]" if out else b"(?!)").finditer

    # ---- what holds between two characters

    def _holds(self, kind, before, after, eflags):
        """before, after: a byte, or None at the end of the text."""
        if kind == "^":
            return not eflags & NOTBOL if before is None else before == 10 and bool(self.flags & NEWLINE)
        if kind == "$":
            return not eflags & NOTEOL if after is None else after == 10 and bool(self.flags & NEWLINE)
        if kind == "`":
            return before is None
        if kind == "'":
            return after is None
        a, b = before in WORD, after in WORD
        return {"<": b and not a, ">": a and not b, "b": a != b, "B": a == b}[kind]

    # ---- the longest match from a place

    def _state(self, nodes, side, eflags, back=False):
        """side: the byte gone over last, None: the edge of the text."""
        if not self.context:
            side = eflags = 0
        elif side is not None:
            side = 95 if side in WORD else 10 if side == 10 else 32
        key = nodes, side, eflags, back
        s = self.table.get(key)
        if s is None:
            if len(self.table) > 2000:
                self.table.clear()
            s = self.table[key] = [None] * 257 + [key]
        return s

    def _step(self, state, c):
        """Over the byte c, 256: the edge of the text -> (the next state or None, a match ends here)."""
        nodes, side, eflags, back = state[257]
        other = None if c == 256 else c
        before, after = (other, side) if back else (side, other)
        seen, todo, out, end = set(nodes), list(nodes), set(), False
        while todo:
            n = self.nodes[todo.pop()]
            kind = n[0]
            if kind == "set":
                if c in n[1]:
                    out.add(n[2])
                continue
            if kind == "end":
                end = True
                continue
            if kind == "at" and not self._holds(n[1], before, after, eflags):
                continue
            for m in n[1:] if kind == "split" else n[2:] if kind == "turn" else n[-1:]:
                if m not in seen:
                    seen.add(m)
                    todo.append(m)
        if back:
            out.add(self.last)          # a match may end at every place
        t = state[c] = self._state(frozenset(out), other, eflags, back) if out else None, end
        return t

    def _longest(self, text, start, stop, eflags):
        """(where the longest match from start ends or -1, where the search for it has stopped)"""
        state = self._state(frozenset((self.first,)), text[start - 1] if start else None, eflags)
        end, i = -1, start
        while state is not None:
            c = text[i] if i < stop else 256
            state, ends = state[c] or self._step(state, c)
            if ends:
                end = i
            i += 1
        return end, i

    def _leftmost(self, text, begin, stop, eflags):
        """The leftmost place from begin where a match begins, or -1."""
        if self.last is None:
            self.last = self._node(self.tree, 0, True)
        state = self._state(frozenset((self.last,)), None, eflags, True)
        found = -1
        for i in range(stop, begin - 1, -1):
            c = text[i - 1] if i else 256
            state, starts = state[c] or self._step(state, c)
            if starts:
                found = i
        return found

    # ---- the groups, and the back references

    def _walk(self, text, start, stop, eflags, want):
        """The slots of the first way from start to want; want None: of the longest one."""
        nodes, best = self.nodes, None
        seen = None if self.back else set()
        todo = [(self.first, start, (-1,) * self.slots)]
        while todo:
            n, i, slots = todo.pop()
            while True:
                node = nodes[n]
                kind = node[0]
                if kind == "set":
                    if i >= stop or text[i] not in node[1]:
                        break
                    n, i = node[2], i + 1
                    continue
                if kind == "end":
                    if want is None:
                        if best is None or i > best[1]:
                            best = slots[:1] + (i,) + slots[2:]
                            if i == stop:
                                return best
                    elif i == want:
                        return slots
                    break
                if seen is not None and kind == "split":
                    if (n, i) in seen:
                        break
                    seen.add((n, i))
                if kind == "split":
                    todo.append((node[2], i, slots))
                    n = node[1]
                elif kind == "mark":
                    slots = slots[:node[1]] + (i,) + slots[node[1] + 1:]
                    n = node[2]
                elif kind == "first":
                    slots = slots[:node[1] + 1] + (node[2],) + slots[node[1] + 2:]
                    n = node[3]
                elif kind == "turn":
                    if slots[node[1]] != i:     # something was taken
                        slots = slots[:node[1] + 1] + (0,) + slots[node[1] + 2:]
                        n = node[2]
                    elif slots[node[1] + 1] < 0:
                        n = node[3]
                    else:
                        break
                elif kind == "at":
                    if not self._holds(node[1], text[i - 1] if i else None, text[i] if i < stop else None, eflags):
                        break
                    n = node[2]
                else:
                    a, b = slots[2 * node[1]:2 * node[1] + 2]
                    if a < 0 or b < 0 or text[i:i + b - a] != text[a:b] or i + b - a > stop:
                        break
                    n, i = node[2], i + b - a
        return best

    def search(self, text, eflags=0, groups=True, begin=0):
        """The leftmost longest match: a list of (from, to) of it and of the groups, or None."""
        stop = len(text)
        if self.literal is not None:
            i = text.find(self.literal, begin)
            return None if i < 0 else [(i, i + len(self.literal))]
        spent = 0
        for start in range(begin, stop + 1) if self.starts is None else map(_re.Match.start, self.starts(text, begin)):
            if self.back:
                slots = self._walk(text, start, stop, eflags, None)
                if slots is None:
                    continue
                end = slots[1]
            else:
                end, i = self._longest(text, start, stop, eflags)
                if end < 0:
                    spent += i - start
                    if spent <= stop - begin + 1000:
                        continue
                    start = self._leftmost(text, start + 1, stop, eflags)
                    if start < 0:
                        return None
                    end = self._longest(text, start, stop, eflags)[0]
                if not groups or not self.groups:
                    return [(start, end)]
                slots = self._walk(text, start, stop, eflags, end)
            return [(start, end)] + [slots[k:k + 2] for k in range(2, 2 * self.groups + 2, 2)]
        return None


@_functools.lru_cache(maxsize=100)
def compile(src, flags=0):
    return Regex(src, flags)
