#!/usr/bin/env python3
"""Regression tests for ASTIR/PCCIR binary operations with dereferenced LHS/RHS operands.

Compares both ASTIR (astir-tcc + elf_run.py) and PCCIR (pccir-tcc + pccir_to_py.py)
against native gcc on:
  1. Exact minimal example from BUGREPORT v1 (sub/add/mul/cmp/one/two -> 49).
  2. All binary operators (+ - * / % & | ^ << >>) and comparisons (== != < <= > >=)
     with (load OP load), (load OP scalar), and (scalar OP load).
  3. Types: int, long long, double.
  4. __unaligned pointers and poisoned void* casts (verifying ldu_* in ASTIR .pycode).
"""

import os
import struct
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
TCC_INC = ROOT / "include"


def extract_pycode(elf_path: Path) -> str:
    data = elf_path.read_bytes()
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    shs = [
        struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize)
        for i in range(e_shnum)
    ]
    strtab_off = shs[e_shstrndx][4]
    for sh in shs:
        end = data.index(b"\0", strtab_off + sh[0])
        if data[strtab_off + sh[0] : end] == b".pycode":
            return data[sh[4] : sh[4] + sh[5]].decode("utf-8", "replace")
    return ""


def run_all_three(name: str, c_src: str) -> tuple[int, int, int, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str((ROOT / "tools").resolve())
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        c_file = work / f"{name}.c"
        c_file.write_text(c_src, encoding="utf-8")

        # 1. Native GCC
        gcc_bin = work / f"{name}_gcc"
        r = subprocess.run(
            ["gcc", "-O2", "-D__unaligned=", str(c_file), "-o", str(gcc_bin)],
            capture_output=True, text=True, timeout=10,
        )
        assert r.returncode == 0, f"[{name}] gcc compile failed:\n{r.stderr}"
        gcc_rc = subprocess.run([str(gcc_bin)], timeout=5).returncode

        # 2. ASTIR
        ast_elf = work / f"{name}_ast.elf"
        r = subprocess.run(
            [str(ASTIR_TCC), "-fno-astir-inline", "-nostdinc", f"-I{TCC_INC}", str(c_file), "-o", str(ast_elf)],
            capture_output=True, text=True, timeout=10,
        )
        assert r.returncode == 0, f"[{name}] astir-tcc compile failed:\n{r.stderr}"
        pycode = extract_pycode(ast_elf)
        r_ast = subprocess.run(
            [sys.executable, str(ELF_RUN), str(ast_elf)],
            capture_output=True, text=True, timeout=5, env=env,
        )
        if r_ast.stderr:
            raise AssertionError(f"[{name}] ASTIR stderr:\n{r_ast.stderr}\n.pycode:\n{pycode}")
        ast_rc = r_ast.returncode

        # 3. PCCIR
        pcc_o = work / f"{name}_pcc.o"
        r = subprocess.run(
            [str(PCCIR_TCC), "-nostdinc", f"-I{TCC_INC}", "-c", str(c_file), "-o", str(pcc_o)],
            capture_output=True, text=True, timeout=10,
        )
        assert r.returncode == 0, f"[{name}] pccir-tcc compile failed:\n{r.stderr}"
        py_src = pccir_to_py.materialize_file(str(pcc_o))
        py_file = work / f"{name}_pcc.py"
        py_file.write_text(py_src, encoding="utf-8")
        r_pcc = subprocess.run(
            [sys.executable, str(py_file)],
            capture_output=True, text=True, timeout=5, env=env,
        )
        if r_pcc.stderr:
            raise AssertionError(f"[{name}] PCCIR stderr:\n{r_pcc.stderr}")
        pcc_rc = r_pcc.returncode

    assert ast_rc == gcc_rc, f"[{name}] ASTIR rc={ast_rc} != gcc rc={gcc_rc}\n.pycode:\n{pycode}"
    assert pcc_rc == gcc_rc, f"[{name}] PCCIR rc={pcc_rc} != gcc rc={gcc_rc}"
    return gcc_rc, ast_rc, pcc_rc, pycode


def test_minimal_bugreport():
    src = r"""
int sub(int *a, int *b){ return *a - *b; }
int add(int *p){ return p[0] + p[1]; }
int mul(int *a, int *b){ return *a * *b; }
int cmp(const void *a, const void *b){ return *(const int*)a - *(const int*)b; }
int one(int *a, int k){ return *a - k; }
int two(int k, int *b){ return k - *b; }
static int A[2] = {50, 8};
int main(void){ return sub(&A[0], &A[1]) + add(A) + mul(&A[1], &A[1]) + one(A, 1) + two(100, &A[1]); }
"""
    gcc_rc, ast_rc, pcc_rc, pycode = run_all_three("minimal_bugreport", src)
    assert gcc_rc == 49, f"expected 49, got {gcc_rc}"
    # Verify ASTIR materializes LHS load inside the binary op, not wrapping it
    assert "ld_i32(i32(" not in pycode, f"wrapped LHS load still present:\n{pycode}"
    assert "ldu_i32(i32(" not in pycode, f"wrapped LHS ldu still present:\n{pycode}"
    assert "i32(ld_i32(a) - ld_i32(b))" in pycode, f"missing expected sub IR:\n{pycode}"
    assert "i32(ldu_i32(a) - ldu_i32(b))" in pycode, f"missing expected cmp IR:\n{pycode}"
    print("  PASS minimal_bugreport (gcc=49, astir=49, pccir=49)")


def test_int_all_ops():
    src = r"""
static int A[4] = {100, 7, 3, 100};

int f_add_ll(int *a, int *b) { return *a + *b; }
int f_add_ls(int *a, int k)  { return *a + k; }
int f_add_sl(int k, int *b)  { return k + *b; }

int f_sub_ll(int *a, int *b) { return *a - *b; }
int f_sub_ls(int *a, int k)  { return *a - k; }
int f_sub_sl(int k, int *b)  { return k - *b; }

int f_mul_ll(int *a, int *b) { return *a * *b; }
int f_mul_ls(int *a, int k)  { return *a * k; }
int f_mul_sl(int k, int *b)  { return k * *b; }

int f_div_ll(int *a, int *b) { return *a / *b; }
int f_div_ls(int *a, int k)  { return *a / k; }
int f_div_sl(int k, int *b)  { return k / *b; }

int f_mod_ll(int *a, int *b) { return *a % *b; }
int f_mod_ls(int *a, int k)  { return *a % k; }
int f_mod_sl(int k, int *b)  { return k % *b; }

int f_and_ll(int *a, int *b) { return *a & *b; }
int f_and_ls(int *a, int k)  { return *a & k; }
int f_and_sl(int k, int *b)  { return k & *b; }

int f_or_ll(int *a, int *b)  { return *a | *b; }
int f_or_ls(int *a, int k)   { return *a | k; }
int f_or_sl(int k, int *b)   { return k | *b; }

int f_xor_ll(int *a, int *b) { return *a ^ *b; }
int f_xor_ls(int *a, int k)  { return *a ^ k; }
int f_xor_sl(int k, int *b)  { return k ^ *b; }

int f_shl_ll(int *a, int *b) { return *a << *b; }
int f_shl_ls(int *a, int k)  { return *a << k; }
int f_shl_sl(int k, int *b)  { return k << *b; }

int f_shr_ll(int *a, int *b) { return *a >> *b; }
int f_shr_ls(int *a, int k)  { return *a >> k; }
int f_shr_sl(int k, int *b)  { return k >> *b; }

int f_cmps(int *a, int *b, int k) {
    int r = 0;
    if (*a == *b) r += 1;
    if (*a != *b) r += 2;
    if (*a <  *b) r += 4;
    if (*a <= *b) r += 8;
    if (*a >  *b) r += 16;
    if (*a >= *b) r += 32;
    if (*a == k)  r += 64;
    if (*a >  k)  r += 128;
    if (k <  *b)  r += 256;
    if (k >= *b)  r += 512;
    return r;
}

int main(void) {
    int s = 0;
    s += f_add_ll(&A[0], &A[1]) + f_add_ls(&A[0], 5) + f_add_sl(5, &A[1]);
    s += f_sub_ll(&A[0], &A[1]) + f_sub_ls(&A[0], 5) + f_sub_sl(20, &A[1]);
    s += f_mul_ll(&A[1], &A[2]) + f_mul_ls(&A[1], 4) + f_mul_sl(4, &A[2]);
    s += f_div_ll(&A[0], &A[1]) + f_div_ls(&A[0], 6) + f_div_sl(99, &A[1]);
    s += f_mod_ll(&A[0], &A[1]) + f_mod_ls(&A[0], 6) + f_mod_sl(99, &A[1]);
    s += f_and_ll(&A[0], &A[1]) + f_and_ls(&A[0], 15) + f_and_sl(15, &A[1]);
    s += f_or_ll(&A[0], &A[1])  + f_or_ls(&A[0], 15)  + f_or_sl(15, &A[1]);
    s += f_xor_ll(&A[0], &A[1]) + f_xor_ls(&A[0], 15) + f_xor_sl(15, &A[1]);
    s += f_shl_ll(&A[1], &A[2]) + f_shl_ls(&A[1], 2)  + f_shl_sl(3, &A[2]);
    s += f_shr_ll(&A[0], &A[2]) + f_shr_ls(&A[0], 2)  + f_shr_sl(128, &A[2]);
    s += f_cmps(&A[0], &A[1], 100);
    s += f_cmps(&A[1], &A[0], 10);
    s += f_cmps(&A[0], &A[3], 100);
    return s & 255;
}
"""
    gcc_rc, ast_rc, pcc_rc, pycode = run_all_three("int_all_ops", src)
    assert "ld_i32(i32(" not in pycode
    print(f"  PASS int_all_ops (rc={gcc_rc})")


def test_llong_all_ops():
    src = r"""
static long long L[4] = {100000000000LL, 7000000000LL, 3LL, 100000000000LL};

long long l_add(long long *a, long long *b) { return *a + *b; }
long long l_sub(long long *a, long long *b) { return *a - *b; }
long long l_mul(long long *a, long long *b) { return *a * *b; }
long long l_div(long long *a, long long *b) { return *a / *b; }
long long l_mod(long long *a, long long *b) { return *a % *b; }
long long l_and(long long *a, long long *b) { return *a & *b; }
long long l_or (long long *a, long long *b) { return *a | *b; }
long long l_xor(long long *a, long long *b) { return *a ^ *b; }
long long l_shl(long long *a, long long *b) { return *a << *b; }
long long l_shr(long long *a, long long *b) { return *a >> *b; }
long long l_sub_ls(long long *a, long long k) { return *a - k; }
long long l_sub_sl(long long k, long long *b) { return k - *b; }

int l_cmps(long long *a, long long *b, long long k) {
    int r = 0;
    if (*a == *b) r += 1;
    if (*a != *b) r += 2;
    if (*a <  *b) r += 4;
    if (*a <= *b) r += 8;
    if (*a >  *b) r += 16;
    if (*a >= *b) r += 32;
    if (*a == k)  r += 64;
    if (k  <  *b) r += 128;
    return r;
}

int main(void) {
    long long s = 0;
    s += (l_add(&L[0], &L[1]) >> 30);
    s += (l_sub(&L[0], &L[1]) >> 30);
    s += (l_mul(&L[1], &L[2]) >> 30);
    s += l_div(&L[0], &L[1]);
    s += (l_mod(&L[0], &L[1]) >> 28);
    s += (l_and(&L[0], &L[1]) >> 28);
    s += (l_or (&L[0], &L[1]) >> 30);
    s += (l_xor(&L[0], &L[1]) >> 30);
    s += (l_shl(&L[1], &L[2]) >> 30);
    s += (l_shr(&L[0], &L[2]) >> 30);
    s += (l_sub_ls(&L[0], 1234567890LL) >> 30);
    s += (l_sub_sl(9000000000LL, &L[1]) >> 28);
    s += l_cmps(&L[0], &L[1], 100000000000LL);
    s += l_cmps(&L[1], &L[0], 5000000000LL);
    s += l_cmps(&L[0], &L[3], 100000000000LL);
    return (int)(s & 255);
}
"""
    gcc_rc, ast_rc, pcc_rc, pycode = run_all_three("llong_all_ops", src)
    assert "ld_i64(i64(" not in pycode
    print(f"  PASS llong_all_ops (rc={gcc_rc})")


def test_double_all_ops():
    src = r"""
static double D[4] = {12.5, 2.5, 4.0, 12.5};

double d_add_ll(double *a, double *b) { return *a + *b; }
double d_sub_ll(double *a, double *b) { return *a - *b; }
double d_mul_ll(double *a, double *b) { return *a * *b; }
double d_div_ll(double *a, double *b) { return *a / *b; }
double d_sub_ls(double *a, double k)  { return *a - k; }
double d_sub_sl(double k, double *b)  { return k - *b; }

int d_cmps(double *a, double *b, double k) {
    int r = 0;
    if (*a == *b) r += 1;
    if (*a != *b) r += 2;
    if (*a <  *b) r += 4;
    if (*a <= *b) r += 8;
    if (*a >  *b) r += 16;
    if (*a >= *b) r += 32;
    if (*a == k)  r += 64;
    if (k  <  *b) r += 128;
    return r;
}

int main(void) {
    double acc = 0.0;
    acc += d_add_ll(&D[0], &D[1]);
    acc += d_sub_ll(&D[0], &D[1]);
    acc += d_mul_ll(&D[1], &D[2]);
    acc += d_div_ll(&D[0], &D[1]);
    acc += d_sub_ls(&D[0], 1.5);
    acc += d_sub_sl(20.0, &D[1]);
    int c = d_cmps(&D[0], &D[1], 12.5)
          + d_cmps(&D[1], &D[0], 1.0)
          + d_cmps(&D[0], &D[3], 12.5);
    return ((int)acc + c) & 255;
}
"""
    gcc_rc, ast_rc, pcc_rc, pycode = run_all_three("double_all_ops", src)
    assert "ld_f64((" not in pycode, f"wrapped double LHS load:\n{pycode}"
    print(f"  PASS double_all_ops (rc={gcc_rc})")


def test_unaligned_lhs_rhs():
    src = r"""
static unsigned char BUF[32];

void write_i32_le(unsigned char *p, int v) {
    p[0] = (unsigned char)(v & 255);
    p[1] = (unsigned char)((v >> 8) & 255);
    p[2] = (unsigned char)((v >> 16) & 255);
    p[3] = (unsigned char)((v >> 24) & 255);
}

int u_sub_void(const void *a, const void *b) {
    return *(const int *)a - *(const int *)b;
}

int u_add_qual(int __unaligned *a, int __unaligned *b) {
    return *a + *b;
}

int u_sub_ls(int __unaligned *a, int k) {
    return *a - k;
}

int u_sub_sl(int k, int __unaligned *b) {
    return k - *b;
}

int u_cmp(const void *a, const void *b) {
    int r = 0;
    if (*(const int *)a > *(const int *)b) r += 10;
    if (*(const int *)a != *(const int *)b) r += 5;
    return r;
}

long long u_sub_ll(const void *a, const void *b) {
    return *(const long long *)a - *(const long long *)b;
}

double u_add_dbl(const void *a, const void *b) {
    return *(const double *)a + *(const double *)b;
}

int main(void) {
    /* Place two ints at misaligned offsets +1 and +5 */
    write_i32_le(&BUF[1], 73);
    write_i32_le(&BUF[5], 19);
    /* Place two long longs / doubles at misaligned offsets +9 and +17 */
    *(long long *)&BUF[9] = 1000LL;
    *(long long *)&BUF[17] = 333LL;
    void *pa = (void *)&BUF[1];
    void *pb = (void *)&BUF[5];
    int __unaligned *ua = (int __unaligned *)pa;
    int __unaligned *ub = (int __unaligned *)pb;
    int s = u_sub_void(pa, pb)
          + u_add_qual(ua, ub)
          + u_sub_ls(ua, 10)
          + u_sub_sl(50, ub)
          + u_cmp(pa, pb)
          + (int)(u_sub_ll((void *)&BUF[9], (void *)&BUF[17]) & 255);
    *(double *)&BUF[9] = 6.5;
    *(double *)&BUF[17] = 3.5;
    s += (int)u_add_dbl((void *)&BUF[9], (void *)&BUF[17]);
    return s & 255;
}
"""
    gcc_rc, ast_rc, pcc_rc, pycode = run_all_three("unaligned_lhs_rhs", src)
    assert "ldu_i32(" in pycode, f"expected ldu_i32 in ASTIR .pycode:\n{pycode}"
    assert "ldu_i32(i32(" not in pycode, f"wrapped ldu_i32 in ASTIR .pycode:\n{pycode}"
    assert "ldu_i64(" in pycode, f"expected ldu_i64 in ASTIR .pycode:\n{pycode}"
    assert "ldu_f64(" in pycode, f"expected ldu_f64 in ASTIR .pycode:\n{pycode}"
    print(f"  PASS unaligned_lhs_rhs (rc={gcc_rc})")


def main() -> int:
    print("Running test_astir_lhs_load...")
    test_minimal_bugreport()
    test_int_all_ops()
    test_llong_all_ops()
    test_double_all_ops()
    test_unaligned_lhs_rhs()
    print("ALL test_astir_lhs_load PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
