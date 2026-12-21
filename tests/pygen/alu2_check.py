#!/usr/bin/env python3
"""Compare the materialized alu2 module with the gcc reference output.
usage: alu2_check.py <dir with alu2.py, alu2_cases.py, ref.txt>"""
import importlib.util
import sys
from collections import Counter

d = sys.argv[1]
sys.path.insert(0, d)
import alu2_cases  # noqa: E402
spec = importlib.util.spec_from_file_location("alu2", d + "/alu2.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def vals(bits, s):
    if s:
        mn, mx = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
        return [0, 1, -1, 2, -2, 3, 7, -7, mx, mn, mx - 1, mn + 1]
    mx = (1 << bits) - 1
    return [0, 1, 2, 3, 7, mx, mx - 1, 1 << (bits - 1), (1 << (bits - 1)) - 1]


kinds = {fn: (kind, k) for fn, kind, k in alu2_cases.CASES}
bad = Counter()
example = {}
n = 0
for line in open(d + "/ref.txt"):
    fn, i, j, want = line.split()
    i, j, want = int(i), int(j), int(want, 16)
    kind, k = kinds[fn]
    _, bits, s = alu2_cases.T[k]
    v = vals(bits, s)
    f = getattr(m, fn)
    if kind in ("bin", "div"):
        got = f(v[i], v[j])
    elif kind in ("shr", "shl"):
        got = f(v[i], j)
    else:
        got = f(v[i])
    got = int(got) & 0xFFFFFFFFFFFFFFFF
    n += 1
    if got != want:
        bad[fn] += 1
        example.setdefault(fn, (i, j, want, got))
miss = sum(bad.values())
for fn, c in bad.most_common(30):
    i, j, w, g = example[fn]
    print(f"  {fn}: {c} wrong, e.g. i={i} j={j} want {w:x} got {g:x}")
print(("PASS" if not miss else "FAIL") + f" alu2: {n - miss}/{n}")
sys.exit(1 if miss else 0)
