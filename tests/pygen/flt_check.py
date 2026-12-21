#!/usr/bin/env python3
"""Compare the materialized flt module with the gcc reference output (result bits).
A NaN matches a NaN of the same sign: the payload is not part of the gate.
usage: flt_check.py <dir with flt.py, flt_cases.py, flt_ref.txt>"""
import importlib.util
import os
import struct
import sys
from collections import Counter

d = sys.argv[1]
sys.path.insert(0, d)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flt_cases  # noqa: E402
from gen_flt import T, IT, ivals  # noqa: E402

spec = importlib.util.spec_from_file_location("flt", d + "/flt.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

kinds = {fn: (kind, at, rt) for fn, kind, at, rt in flt_cases.CASES}


def bits(x, rt):
    if rt == "i":
        return int(x) & 0xFFFFFFFFFFFFFFFF
    if rt == "f":
        b = struct.unpack("<I", struct.pack("<f", x))[0]
        if x == x and struct.unpack("<f", struct.pack("<f", x))[0] != x:
            return ("not an f32", x)        # an unrounded value escaped
        return b
    return struct.unpack("<Q", struct.pack("<d", x))[0]


def isnan(b, rt):
    if rt == "f":
        return (b >> 23) & 0xFF == 0xFF and b & 0x7FFFFF
    if rt == "d":
        return (b >> 52) & 0x7FF == 0x7FF and b & 0xFFFFFFFFFFFFF
    return False


bad = Counter()
example = {}
n = 0
for line in open(d + "/flt_ref.txt"):
    fn, i, j, want = line.split()
    i, j, want = int(i), int(j), int(want, 16)
    kind, at, rt = kinds[fn]
    f = getattr(m, fn)
    try:
        if kind == "bin":
            got = f(T[at[0]][1][i], T[at[1]][1][j])
        elif kind in ("un", "toint"):
            got = f(T[at][1][i])
        else:
            _, b_, s = IT[int(at)]
            got = f(ivals(b_, s)[i])
        got = bits(got, rt)
    except Exception as e:      # noqa: BLE001
        got = repr(e)
    n += 1
    if got != want and not (isinstance(got, int) and isnan(got, rt) and isnan(want, rt)
                            and got >> (31 if rt == "f" else 63) == want >> (31 if rt == "f" else 63)):
        bad[fn] += 1
        example.setdefault(fn, (i, j, want, got))
miss = sum(bad.values())
for fn, c in bad.most_common(30):
    i, j, w, g = example[fn]
    print(f"  {fn}: {c} wrong, e.g. i={i} j={j} want {w:x} got {g if not isinstance(g, int) else hex(g)}")
print(("PASS" if not miss else "FAIL") + f" flt: {n - miss}/{n}")
sys.exit(1 if miss else 0)
