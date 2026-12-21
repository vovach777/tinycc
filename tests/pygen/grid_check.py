#!/usr/bin/env python3
"""Call every function of the materialized ctl module over the value grid and
compare with the gcc reference.  usage: grid_check.py <mod.py> <ref.txt>"""
import importlib.util
import sys
from collections import Counter

spec = importlib.util.spec_from_file_location("ctl", sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
bad, n, ex = Counter(), 0, {}
for line in open(sys.argv[2]):
    fn, a, b, want = line.split()
    a, b, want = int(a), int(b), int(want)
    got = getattr(m, fn)(a, b)
    n += 1
    if int(got) != want:
        bad[fn] += 1
        ex.setdefault(fn, (a, b, want, got))
for fn, c in bad.most_common():
    print(f"  {fn}: {c} wrong, e.g. a={ex[fn][0]} b={ex[fn][1]} want {ex[fn][2]} got {ex[fn][3]}")
miss = sum(bad.values())
print(("PASS" if not miss else "FAIL") + f" {__import__("os").path.basename(sys.argv[1])[:-3]}: {n - miss}/{n}")
sys.exit(1 if miss else 0)
