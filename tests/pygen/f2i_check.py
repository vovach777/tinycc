#!/usr/bin/env python3
"""float -> integer out of range (UB, C11 6.3.1.4), pymat --float-cast=trap|sat|wrap.
trap: traps exactly where gcc's -fsanitize=float-cast-overflow reports, else gcc's value;
sat: the nearest limit, NaN is 0; wrap: modulo 2^N, inf and NaN raise.
usage: f2i_check.py <tmpdir> <cc> <py-tcc> <pymat command...>"""
import math
import os
import struct
import subprocess
import sys

t, cc, pytcc, pymat = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
TYPES = {"i8": ("signed char", 8, 1), "u8": ("unsigned char", 8, 0), "i16": ("short", 16, 1),
         "u16": ("unsigned short", 16, 0), "i32": ("int", 32, 1), "u32": ("unsigned", 32, 0),
         "i64": ("long", 64, 1), "u64": ("unsigned long", 64, 0)}
vals = {0.0, 0.5, 300.7, 1e10, 1e20, 1e300, 5e-324, math.inf}
for n in (7, 8, 15, 16, 31, 32, 63, 64):
    p = 2.0 ** n
    vals |= {p, p - 1, p - 0.5, p + 0.5, p + 1, math.nextafter(p, 0), math.nextafter(p, math.inf)}
vals = sorted(vals | {-v for v in vals}) + [math.nan]


def lit(v):
    return ("-" if v < 0 else "") + "1e999" if math.isinf(v) else "nan()" if v != v else v.hex()


src = ["double nan(void) { double z = 0; return z / z; }"]
for k, (c, n, s) in TYPES.items():
    src += [f"{c} d_{k}(double x) {{ return x; }}", f"{c} f_{k}(float x) {{ return x; }}",
            f"void u_{k}(double x) {{ ({c})x; }}"]       # the value is not used
K = [(k, v) for k in TYPES for v in (300.7, -1.0, 1e10, 1e20, -1e20)]
for i, (k, v) in enumerate(K):                           # constants: not folded away
    src.append(f"{TYPES[k][0]} k{i}(void) {{ return ({TYPES[k][0]}){v!r}; }}")
open(f"{t}/f2i.c", "w").write("\n".join(src) + "\nint main(void) { return 0; }\n")

# gcc: every conversion is a place of its own (a place reports once), the sanitizer's
# reports go in between
drv = ["int printf(const char *, ...);", "int fflush(void *);", "int dup2(int, int);",
       "double nan(void) { volatile double z = 0; return z / z; }",
       "int main(void) {", "dup2(1, 2);"]
calls = [(f"{p}_{k}", k, v) for k in TYPES for p in "df" for v in vals]
for i, (fn, k, v) in enumerate(calls):
    ft = "double" if fn[0] == "d" else "float"
    drv.append(f'{{ volatile {ft} x = {lit(v)}; {TYPES[k][0]} r = x; printf("%d %lu\\n", {i}, (unsigned long)r); fflush(0); }}')
open(f"{t}/f2i_ref.c", "w").write("\n".join(drv + ["return 0; }"]) + "\n")
subprocess.run([cc, "-w", "-O0", "-fsanitize=float-cast-overflow", f"{t}/f2i_ref.c", "-o", f"{t}/f2i_ref"],
               check=True)
env = dict(os.environ, UBSAN_OPTIONS="report_error_type=0")
ref, ub = {}, False
for line in subprocess.run([f"{t}/f2i_ref"], capture_output=True, text=True, env=env).stdout.splitlines():
    if "outside the range" in line:
        ub = True
    elif line[:1].isdigit() and len(line.split()) == 2:
        i, r = map(int, line.split())
        ref[i], ub = "UB" if ub else r, False

subprocess.run([pytcc, "-nostdlib", f"{t}/f2i.c", "-o", f"{t}/f2i.elf"], check=True)
mods = {}
for how, flag in (("trap", "-fsanitize=float-cast-overflow"), ("sat", "--float-cast=sat"),
                  ("wrap", "--float-cast=wrap")):
    subprocess.run(pymat + [flag, f"{t}/f2i.elf", "-o", f"{t}/f2i_{how}.py"], check=True)
    mods[how] = {"__name__": "f2i"}
    exec(open(f"{t}/f2i_{how}.py").read(), mods[how])


def want(how, k, v):
    _, n, s = TYPES[k]
    lo, hi = (-(1 << n - 1), (1 << n - 1) - 1) if s else (0, (1 << n) - 1)
    if how == "sat":
        return 0 if v != v else hi if v >= hi + 1 else lo if v <= lo - 1 else int(v)
    if not math.isfinite(v):
        return "UB"
    r = int(v)
    if how == "trap" and not lo <= r <= hi:
        return "UB"
    r &= (1 << n) - 1
    return r - (1 << n) if s and r >> n - 1 else r


def call(m, fn, *a):
    try:
        return m[fn](*a)
    except (SystemExit, OverflowError, ValueError):
        return "UB"


def f32(v):
    try:
        return struct.unpack("f", struct.pack("f", v))[0]
    except OverflowError:
        return math.copysign(math.inf, v)


n = bad = ubs = 0


def check(tag, got, exp):
    global n, bad
    n += 1
    if got != exp:
        bad += 1
        if bad <= 10:
            print(f"  {tag}: want {exp} got {got}")


assert len(ref) == len(calls), (len(ref), len(calls))
for i, (fn, k, v) in enumerate(calls):
    x = f32(v) if fn[0] == "f" else v
    r = call(mods["trap"], fn, x)
    check(f"trap {fn}({x!r}) vs gcc", r if r == "UB" else r & 2 ** 64 - 1, ref[i])
    ubs += ref[i] == "UB"
    for how in mods:
        check(f"{how} {fn}({x!r})", call(mods[how], fn, x), want(how, k, x))
    if fn[0] == "d":
        check(f"trap u_{k}({x!r}), unused", call(mods["trap"], "u_" + k, x) == "UB", ref[i] == "UB")
for i, (k, v) in enumerate(K):
    for how in mods:
        check(f"{how} ({k}){v!r} constant", call(mods[how], f"k{i}"), want(how, k, v))
print(f"{'FAIL' if bad else 'PASS'} f2i: {n - bad}/{n}, {ubs} of {len(calls)} conversions UB for gcc")
sys.exit(bad != 0)
