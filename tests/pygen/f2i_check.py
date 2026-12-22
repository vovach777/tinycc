#!/usr/bin/env python3
"""float -> integer out of range (UB, C11 6.3.1.4).  Default: a trap, exactly where gcc's
-fsanitize=float-cast-overflow reports; -fsaturating-float-cast: the nearest limit, NaN
is 0.  A constant and a value at run time have the same outcome: a constant expression
does not compile where the conversion would trap, or is folded to the same limit.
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


def lit(v, const=0):
    if v != v:
        return "(0.0 / 0.0)" if const else "nan()"
    return ("-" if v < 0 else "") + "1e999" if math.isinf(v) else v.hex()


src = ["double nan(void) { double z = 0; return z / z; }"]
for k, (c, n, s) in TYPES.items():
    src += [f"{c} d_{k}(double x) {{ return x; }}", f"{c} f_{k}(float x) {{ return x; }}",
            f"void u_{k}(double x) {{ ({c})x; }}"]       # the value is not used
K = [(k, v) for k in TYPES for v in vals]
for i, (k, v) in enumerate(K):                           # a constant in code
    src.append(f"{TYPES[k][0]} k{i}(void) {{ return ({TYPES[k][0]}){lit(v, 1)}; }}")
src += ["int dead(void) { if (0) return (int)1e10; return sizeof((int)1e10); }",
        "int dead2 = 0 ? (int)1e10 : 7;"]               # never evaluated: no error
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

SAT = "-fsaturating-float-cast"
mods = {}
for how, flag in (("trap", []), ("sat", [SAT])):
    subprocess.run([pytcc, "-nostdlib", *flag, f"{t}/f2i.c", "-o", f"{t}/f2i.elf"], check=True)
    subprocess.run(pymat + [f"{t}/f2i.elf", "-o", f"{t}/f2i_{how}.py"], check=True)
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
    return r if lo <= r <= hi else "UB"


def call(m, fn, *a):
    try:
        return m[fn](*a)
    except SystemExit as e:
        assert "(UB, C11 6.3.1.4)" in str(e), e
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
        check(f"{how} ({k}){v!r} constant in code", call(mods[how], f"k{i}"), want(how, k, v))
for how in mods:
    check(f"{how} dead", call(mods[how], "dead"), 4)

# constant expressions: _Static_assert compares with the limit; a trap is a compile error
exprs = []
for k, v in K:
    w = want("sat", k, v)
    w = f"{w}ul" if w >= 0 else f"({w + 1}l - 1)"
    exprs.append((k, v, f"_Static_assert(({TYPES[k][0]}){lit(v, 1)} == ({TYPES[k][0]}){w}, \"value\");\n"
                        f"{TYPES[k][0]} g{len(exprs)} = ({TYPES[k][0]}){lit(v, 1)};\n"))


def compiles(text, *flag):
    open(f"{t}/f2i_k.c", "w").write(text)
    p = subprocess.run([pytcc, *flag, "-c", f"{t}/f2i_k.c", "-o", f"{t}/f2i_k.o"],
                       capture_output=True, text=True)
    return "ok" if not p.returncode else "UB" if "(UB, C11 6.3.1.4)" in p.stderr else p.stderr


check("sat constant expressions", compiles("".join(e for _, _, e in exprs), SAT), "ok")
for k, v, e in exprs:
    exp = "UB" if want("trap", k, v) == "UB" else "ok"
    check(f"trap ({k}){v!r} in _Static_assert", compiles(e.split("\n")[0]), exp)
    check(f"trap ({k}){v!r} in an initializer", compiles(e.split("\n")[1]), exp)
print(f"{'FAIL' if bad else 'PASS'} f2i: {n - bad}/{n}, {ubs} of {len(calls)} conversions UB for gcc")
sys.exit(bad != 0)
