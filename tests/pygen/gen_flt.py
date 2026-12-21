#!/usr/bin/env python3
"""Float gate for pygen stage 6: float and double x operators x boundary values
(signed zeros, subnormals, extremes, inf, NaN), conversions to and from every
integer type, float through memory, calls and `...`, against gcc on x86-64
(SSE, FLT_EVAL_METHOD 0).

Each case is a small C function; the reference driver (gcc) calls them over the
value grid and prints the result bits, flt_check.py calls the same functions from
the materialized Python module.  UB is left out: a float converted to an integer
type that cannot hold its truncated value (C11 6.3.1.4).

    gen_flt.py <out_dir>    ->  flt.c, flt_lib.c, flt_ref.c, flt_cases.py
"""
import math
import os
import struct
import sys

INF = math.inf
NAN = math.nan


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0] if abs(x) < 3.4e38 or x != x else \
        __import__("array").array("f", [x])[0]


VD = [0.0, -0.0, 1.0, -1.0, 0.5, 0.1, -2.5, 3.0, 7.75, -100.25, 1e10, 123456789.125,
      4294967295.5, -2147483648.75, 9007199254740993.0, 1e300, -1e300, 1e-300,
      5e-324, 2.2250738585072014e-308, 1.7976931348623157e308, INF, -INF, NAN]
VF = [f32(x) for x in (0.0, -0.0, 1.0, -1.0, 0.5, 0.1, -2.5, 3.0, 7.75, -100.25, 1e10,
                       123456.789, 16777217.0, 65535.5, -32768.5, 3.4e38, -3.4e38, 1e-38,
                       1e-45, 1.1754942e-38, INF, -INF, NAN)]
T = {"f": ("float", VF), "d": ("double", VD)}
IT = [("signed char", 8, 1), ("unsigned char", 8, 0), ("short", 16, 1),
      ("unsigned short", 16, 0), ("int", 32, 1), ("unsigned", 32, 0),
      ("long long", 64, 1), ("unsigned long long", 64, 0), ("_Bool", 1, 0)]


def ivals(bits, s):
    if bits == 1:
        return [0, 1]
    if s:
        mn, mx = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
        return [0, 1, -1, 2, -7, 100, mx, mn, mx - 1, mn + 1, mx // 3]
    mx = (1 << bits) - 1
    return [0, 1, 2, 7, 100, mx, mx - 1, 1 << (bits - 1), (1 << (bits - 1)) + 1, mx // 3]


def flit(x, k):
    if x != x:
        return "__builtin_nan(\"\")" if k == "d" else "__builtin_nanf(\"\")"
    if x in (INF, -INF):
        return ("-" if x < 0 else "") + ("__builtin_inf()" if k == "d" else "__builtin_inff()")
    return f"({float.hex(x)}{'f' if k == 'f' else ''})"


def ilit(x, bits, s):
    if x == -(1 << 63):
        return "(-9223372036854775807LL-1)"
    if bits == 64:
        return f"{x}{'LL' if s else 'ULL'}"
    return str(x)


def fits(x, bits, s):
    """C11 6.3.1.4: the truncated value must be representable (no UB)."""
    if x != x or x in (INF, -INF):
        return False
    if bits == 1:
        return True                     # _Bool: x != 0
    t = math.trunc(x)
    lo, hi = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if s else (0, (1 << bits) - 1)
    return lo <= t <= hi


BIN = [("add", "+"), ("sub", "-"), ("mul", "*"), ("div", "/")]
CMP = [("eq", "=="), ("ne", "!="), ("lt", "<"), ("le", "<="), ("gt", ">"), ("ge", ">=")]

HEAD = r"""
typedef __builtin_va_list va_list;
static volatile double vd[4];
static volatile float vf[4];
struct fs { char c; float f; double d; short s; };
static struct fs gs;
static double vsum(int n, ...)
{
    va_list ap;
    double s = 0;
    __builtin_va_start(ap, n);
    while (n--)
        s = s * 2 + __builtin_va_arg(ap, double);
    __builtin_va_end(ap);
    return s;
}
static float hf(float x, double y, int k) { return k ? x * (float)y : x - (float)y; }
static double hd(double x, float y) { return x * 0.5 + y; }
"""


def main(out):
    src = [HEAD]
    cases = []      # (func, kind, arg types, result type)
    for k, (t, _) in T.items():
        for nm, op in BIN:
            src.append(f"{t} {nm}_{k}({t} a, {t} b) {{ return a {op} b; }}")
            src.append(f"{t} {nm}v_{k}({t} a, {t} b) {{ {t} r; r = a {op} b; return r; }}")
            src.append(f"{t} {nm}c_{k}({t} a, {t} b) {{ {t} c = a; c {op}= b; return c; }}")
            src.append(f"{t} {nm}k_{k}({t} a, {t} b) {{ return (a {op} b) {op} a; }}")
            cases += [(f"{nm}{v}_{k}", "bin", k + k, k) for v in ("", "v", "c", "k")]
        for nm, op in CMP:
            src.append(f"int {nm}_{k}({t} a, {t} b) {{ return a {op} b; }}")
            src.append(f"int {nm}b_{k}({t} a, {t} b) {{ if (a {op} b) return 3; return 5; }}")
            cases += [(f"{nm}_{k}", "bin", k + k, "i"), (f"{nm}b_{k}", "bin", k + k, "i")]
        src.append(f"{t} neg_{k}({t} a) {{ return -a; }}")
        src.append(f"int lnot_{k}({t} a) {{ return !a; }}")
        src.append(f"int cond_{k}({t} a) {{ return a ? 1 : 2; }}")
        src.append(f"int and_{k}({t} a, {t} b) {{ return a && b; }}")
        src.append(f"{t} mem_{k}({t} a) {{ v{k}[1] = a; return v{k}[1] * 2; }}")
        src.append(f"{t} st_{k}({t} a, {t} b) {{ gs.{k} = a * b; gs.s = 7; return gs.{k}; }}")
        src.append(f"{t} ptr_{k}({t} a, {t} b) {{ {t} x[2], *p = x; "
                   f"x[0] = a; x[1] = b; p[1] += *p; return p[0] - p[1]; }}")
        cases += [(f"neg_{k}", "un", k, k), (f"lnot_{k}", "un", k, "i"),
                  (f"cond_{k}", "un", k, "i"), (f"and_{k}", "bin", k + k, "i"),
                  (f"mem_{k}", "un", k, k), (f"st_{k}", "bin", k + k, k),
                  (f"ptr_{k}", "bin", k + k, k)]
        for n, (it, bits, s) in enumerate(IT):
            src.append(f"{it} cv_{k}_{n}({t} a) {{ return ({it})a; }}")
            src.append(f"{t} ci_{n}_{k}({it} a) {{ return a; }}")
            cases += [(f"cv_{k}_{n}", "toint", k, "i"), (f"ci_{n}_{k}", "fromint", str(n), k)]
    # mixed float/double, float <-> double, calls, `...`
    for nm, op in BIN:
        src.append(f"double {nm}_fd(float a, double b) {{ return a {op} b; }}")
        src.append(f"float {nm}_fdf(float a, double b) {{ float r = a {op} b; return r; }}")
        cases += [(f"{nm}_fd", "bin", "fd", "d"), (f"{nm}_fdf", "bin", "fd", "f")]
    src.append("float d2f(double a) { return a; }")
    src.append("double f2d(float a) { return a; }")
    src.append("float call_f(float a, double b) { return hf(a, b, 1) + hf(b, a, 0); }")
    src.append("double call_d(float a, double b) { return hd(b, a) - hd(a, b); }")
    src.append("double va_fd(float a, double b) { return vsum(3, a, b, a * b); }")
    src.append("double va_i(float a, double b) { return vsum(2, a, (double)(int)7) + b; }")
    cases += [("d2f", "un", "d", "f"), ("f2d", "un", "f", "d"), ("call_f", "bin", "fd", "f"),
              ("call_d", "bin", "fd", "d"), ("va_fd", "bin", "fd", "d"),
              ("va_i", "bin", "fd", "d")]

    lib = "\n".join(src) + "\n"
    with open(os.path.join(out, "flt.c"), "w") as f:
        f.write(lib + "int main(void)\n{\n    return 0;\n}\n")
    with open(os.path.join(out, "flt_lib.c"), "w") as f:
        f.write(lib)

    drv = ["int printf(const char *, ...);", "void *memcpy(void *, const void *, unsigned long);",
           '#include "flt_lib.c"',
           "static unsigned long long bd(double x) { unsigned long long u; memcpy(&u, &x, 8); return u; }",
           "static unsigned long long bf(float x) { unsigned u; memcpy(&u, &x, 4); return u; }",
           "int main(void)", "{"]
    wrap = {"d": "bd", "f": "bf", "i": "(unsigned long long)(long long)"}

    def call(fn, args, rt):
        return f"{wrap[rt]}({fn}({', '.join(args)}))"

    for fn, kind, at, rt in cases:
        def emit(i, j, args):
            drv.append(f'    printf("{fn} {i} {j} %llx\\n", {call(fn, args, rt)});')
        if kind == "bin":
            va, vb = T[at[0]][1], T[at[1]][1]
            for i, a in enumerate(va):
                for j, b in enumerate(vb):
                    emit(i, j, [flit(a, at[0]), flit(b, at[1])])
        elif kind == "un":
            for i, a in enumerate(T[at][1]):
                emit(i, 0, [flit(a, at)])
        elif kind == "toint":
            _, bits, s = IT[int(fn.split("_")[2])]
            for i, a in enumerate(T[at][1]):
                if fits(a, bits, s):
                    emit(i, 0, [flit(a, at)])
        else:
            _, bits, s = IT[int(at)]
            for i, a in enumerate(ivals(bits, s)):
                emit(i, 0, [ilit(a, bits, s)])
    drv += ["    return 0;", "}"]
    with open(os.path.join(out, "flt_ref.c"), "w") as f:
        f.write("\n".join(drv) + "\n")
    with open(os.path.join(out, "flt_cases.py"), "w") as f:
        f.write(f"CASES = {cases!r}\n")


if __name__ == "__main__":
    main(sys.argv[1])
