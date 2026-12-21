#!/usr/bin/env python3
"""Comprehensive regression suite for ASTIR logical ops (&&, ||, !, ?:)
and short-circuit semantics, verified against gcc and PCCIR."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import pccir_to_py  # noqa: E402

ASTIR_TCC = ROOT / "astir-tcc"
PCCIR_TCC = ROOT / "pccir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
LIBPY_ROOT = Path(os.environ["LIBPY_ROOT"]) if os.environ.get("LIBPY_ROOT") else ROOT.parent / "libpy_repo"


def run_gcc(src: str, td: Path, name: str) -> int:
    cfile = td / f"{name}_gcc.c"
    exe = td / f"{name}_gcc.bin"
    cfile.write_text(src, encoding="utf-8")
    r = subprocess.run(["cc", "-O0", "-w", str(cfile), "-o", str(exe)], capture_output=True, text=True)
    assert r.returncode == 0, f"gcc compile failed for {name}: {r.stderr}"
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=5)
    return run.returncode


def run_astir(src: str, td: Path, name: str) -> int:
    cfile = td / f"{name}_astir.c"
    exe = td / f"{name}_astir.elf"
    cfile.write_text(src, encoding="utf-8")
    r = subprocess.run([str(ASTIR_TCC), str(cfile), "-o", str(exe)], capture_output=True, text=True)
    assert r.returncode == 0, f"astir-tcc compile failed for {name}: {r.stderr}"
    run = subprocess.run([sys.executable, str(ELF_RUN), str(exe)], capture_output=True, text=True, timeout=5)
    assert not run.stderr.strip(), f"astir runtime stderr for {name}: {run.stderr}"
    return run.returncode


def run_pccir(src: str, td: Path, name: str) -> int:
    cfile = td / f"{name}_pccir.c"
    obj = td / f"{name}_pccir.o"
    py = td / f"{name}_pccir.py"
    cfile.write_text(src, encoding="utf-8")
    r = subprocess.run([str(PCCIR_TCC), "-c", str(cfile), "-o", str(obj)], capture_output=True, text=True)
    assert r.returncode == 0, f"pccir-tcc compile failed for {name}: {r.stderr}"
    py_src = pccir_to_py.materialize_file(str(obj))
    py.write_text(py_src, encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(LIBPY_ROOT.resolve()) + os.pathsep + str(ROOT / "tools")
    run = subprocess.run([sys.executable, str(py)], capture_output=True, text=True, timeout=5, env=env)
    assert not run.stderr.strip(), f"pccir runtime stderr for {name}: {run.stderr}"
    return run.returncode


CASES = [
    # 1. &&, ||, ! as values: return, assignment, call argument, initializer element
    ("values_return_assign_arg_init", r"""
static int take2(int a, int b) { return a * 10 + b; }
static int ret_and(int a, int b) { return a && b; }
static int ret_or(int a, int b) { return a || b; }
static int ret_not(int a) { return !a; }
static int ret_not_cmp(int a, int b) { return !(a == b); }
static int ret_dbl_not_cmp(int a, int b) { return !!(a == b); }
int main(void) {
    int x = 5, y = 0, z = 7;
    int a1 = (x && z);
    int a2 = (x && y);
    int o1 = (y || z);
    int o2 = (y || 0);
    int n1 = !y;
    int n2 = !x;
    int n3 = !(x == z);
    int n4 = !(x == 5);
    int arr[4] = { x && z, y || z, !y, !(x < z) };
    int s = 0;
    s += ret_and(3, 4) * 1;
    s += ret_and(3, 0) * 2;
    s += ret_or(0, 9) * 4;
    s += ret_or(0, 0) * 8;
    s += ret_not(0) * 16;
    s += ret_not(5) * 32;
    s += ret_not_cmp(2, 3) * 64;
    s += ret_dbl_not_cmp(2, 2) * 128;
    s += take2(a1, o1) + take2(a2, o2) + n1 + n2 + n3 + n4;
    s += arr[0] + arr[1]*2 + arr[2]*4 + arr[3]*8;
    return s & 255;
}
"""),

    # 2. In conditions: if, while, for, do, ?:
    ("conds_if_while_for_do_ternary", r"""
int main(void) {
    int a = 3, b = 5, acc = 0;
    if (a > 0 && b > 0) acc += 1;
    if (a < 0 || b == 5) acc += 2;
    if (!(a == b)) acc += 4;
    if (0 && a) acc += 100;
    if (1 || b) acc += 8;

    int i = 0, j = 4;
    while (i < 3 && j > 1) {
        acc += 1;
        i++;
        j--;
    }

    int k;
    for (k = 0; k < 5 && (k != 3); k++) {
        acc += 2;
    }

    int d = 0;
    do {
        d++;
        acc += 1;
    } while (d < 3 && d != 2);

    int t1 = (a < b && b == 5) ? 10 : 20;
    int t2 = (a > b || b == 0) ? 30 : 40;
    acc += t1 + t2;
    return acc & 255;
}
"""),

    # 3. Left-hand side effects preserved (call, ++, assignment)
    ("lhs_side_effects", r"""
static int g = 0;
static int bump(int v) { g += v; return v; }
int main(void) {
    int x = 0, r = 0;
    if (bump(3) && g == 3) r += 1;
    if (++x && x == 1) r += 2;
    int t = 0;
    if ((t = 4) && t == 4) r += 4;
    int v1 = (bump(5) && g == 8);
    int v2 = (bump(0) || g == 8);
    int v3 = (++x && x == 2);
    int v4 = ((t = 0) || t == 0);
    return (r + v1*8 + v2*16 + v3*32 + v4*64 + g) & 255;
}
"""),

    # 4. Short-circuiting: RHS not executed (0 && put(1), 1 || put(1), p && p->x with p == NULL)
    ("short_circuit_no_rhs", r"""
struct Node { int x; };
static int calls = 0;
static int put(int v) { calls += v; return v; }
static int deref_test(struct Node *p) {
    int r = (p && p->x == 42);
    int r2 = (!p || p->x == 42);
    return r * 10 + r2;
}
int main(void) {
    int zero = 0, one = 1, side = 0;
    int a = 0 && put(10);
    int b = 1 || put(20);
    int c = zero && put(30);
    int d = one || put(40);
    int e = zero && (++side);
    int f = one || (++side);
    int t1 = zero ? put(50) : 7;
    int t2 = one ? 9 : put(60);
    static struct Node n;
    n.x = 42;
    int p1 = deref_test((struct Node *)0);
    int p2 = deref_test(&n);
    return (calls * 100 + side * 50 + a + b + c + d + e + f + t1 + t2 + p1 + p2) & 255;
}
"""),

    # 5. Nesting & mixing: (a && b) || (c && !d), a && (b || c) && d, arithmetic x + (a && b)
    ("nesting_and_arithmetic", r"""
static int eval(int a, int b, int c, int d) {
    int r1 = (a && b) || (c && !d);
    int r2 = a && (b || c) && d;
    int r3 = 10 + (a && b) * 3 + (c || d) * 5 + (!a) * 7;
    return r1 + r2 * 2 + r3;
}
int main(void) {
    int s = 0;
    s += eval(1, 1, 0, 1);
    s += eval(1, 0, 1, 0);
    s += eval(0, 1, 1, 0);
    s += eval(1, 0, 1, 1);
    s += eval(0, 0, 0, 0);
    return s & 255;
}
"""),

    # 6. Mixing with comma (,) and ternary (?:)
    ("comma_and_ternary_mix", r"""
static int g = 0;
static int put(int v) { g = v; return v; }
int main(void) {
    int r1 = (put(1), g) && g == 1;
    int r2 = (put(0), g) && put(99);
    int g_after_r2 = g;
    int a = 1, b = 1, c = 0, d = 0, e = 1;
    int r3 = a ? (b && c) : (d || e);
    int r4 = 0 ? (b && c) : (d || e);
    int r5 = (a && b) ? (put(5), g) : (put(88), g);
    int r6 = (a && c) ? (put(77), g) : (d || (put(6), g == 6));
    return (r1 + r2*2 + g_after_r2*4 + r3*8 + r4*16 + r5 + r6*32 + g) & 255;
}
"""),

    # 7. Operand types: int, long long, pointer, double, _Bool; result always int 0/1
    ("operand_types_result_0_1", r"""
int main(void) {
    int i_t = 42, i_f = 0;
    long long ll_t = 10000000000LL, ll_f = 0LL;
    int dummy = 9;
    int *p_t = &dummy;
    int *p_f = (int *)0;
    double d_t = 0.25, d_f = 0.0;
    _Bool b_t = 1, b_f = 0;

    int s = 0;
    /* All true combos must yield exactly 1 */
    s += (i_t && ll_t);
    s += (p_t && d_t);
    s += (b_t && i_t);
    s += (ll_f || d_t);
    s += (p_f || b_t);
    s += (!i_f) + (!ll_f) + (!p_f) + (!d_f) + (!b_f);
    /* All false combos must yield exactly 0 */
    s += (i_t && ll_f) * 10;
    s += (p_t && d_f) * 10;
    s += (b_t && b_f) * 10;
    s += (ll_f || p_f) * 10;
    s += (d_f || b_f) * 10;
    s += (!i_t) * 10 + (!ll_t) * 10 + (!p_t) * 10 + (!d_t) * 10 + (!b_t) * 10;
    /* sizeof(a && b) == sizeof(int) */
    s += (sizeof(ll_t && d_t) == sizeof(int)) ? 100 : 0;
    return s & 255;
}
"""),

    # 8a. Verbatim and.c from bugreport (gcc 111)
    ("bugreport_and_c", r"""
static int g;
static int put(int v) { g = v; return 1; }
static int b1(void) { if (put(7) && g == 7) return 1; return 0; }
static int b2(void) { int r = put(8) && g == 8; return r; }
static int b3(void) { return put(9) && g == 9; }
int main(void) { return b1()*100 + b2()*10 + b3(); }
"""),

    # 8b. Verbatim and2.c from bugreport (gcc 87)
    ("bugreport_and2_c", r"""
static int g;
static int put(int v) { g = v; return v; }
int c1(void) { return put(9) && g == 9; }
int c2(void) { return put(9) || g == 0; }
int c3(int a) { return a && put(4); }
int c4(void) { int t = put(3); return t && g == 3; }
int main(void) { return c1()*1000 + c2()*100 + c3(1)*10 + c4(); }
"""),
]


def main() -> int:
    with tempfile.TemporaryDirectory() as td_str:
        td = Path(td_str)
        for name, src in CASES:
            rc_gcc = run_gcc(src, td, name)
            rc_astir = run_astir(src, td, name)
            rc_pccir = run_pccir(src, td, name)
            assert rc_astir == rc_gcc, f"{name}: ASTIR={rc_astir} != gcc={rc_gcc} (PCCIR={rc_pccir})"
            assert rc_pccir == rc_gcc, f"{name}: PCCIR={rc_pccir} != gcc={rc_gcc}"
            print(f"  PASS {name}: gcc={rc_gcc} astir={rc_astir} pccir={rc_pccir}")
    print(f"test_astir_logical_ops: {len(CASES)}/{len(CASES)} PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
