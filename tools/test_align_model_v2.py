#!/usr/bin/env python3
"""Comprehensive tests for Alignment Model v2 (A1-A7 + Addendum v2) on ASTIR & PCCIR."""

import re
import subprocess
import sys
import tempfile
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import elf_ir
import pccir_to_py

ROOT = Path(__file__).resolve().parent.parent
ASTIR_TCC = ROOT / "astir-tcc"
PCCIR_TCC = ROOT / "pccir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
PCCIR_TO_PY = ROOT / "tools" / "pccir_to_py.py"
PY = sys.executable


def compile_both(tmp: Path, name: str, code: str):
    src = tmp / f"{name}.c"
    src.write_text(code)
    elf = tmp / f"{name}.elf"
    pelf = tmp / f"{name}.pccir"
    r_a = subprocess.run([str(ASTIR_TCC), "-fno-astir-inline", "-I", str(ROOT / "include"), str(src), "-o", str(elf)],
                         capture_output=True, text=True)
    r_p = subprocess.run([str(PCCIR_TCC), "-c", "-I", str(ROOT / "include"), str(src), "-o", str(pelf)],
                         capture_output=True, text=True)
    return r_a, r_p, elf, pelf


def get_py(tmp: Path, name: str, elf: Path, pelf: Path):
    apy = elf_ir.read_elf64_sections(elf.read_bytes())[".pycode"].decode("utf-8")
    ppy = pccir_to_py.materialize_file(str(pelf))
    ppy_path = tmp / f"{name}_pccir.py"
    ppy_path.write_text(ppy)
    return apy, ppy, ppy_path


def run_both(elf: Path, ppy_path: Path):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "tools") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    r_a = subprocess.run([PY, str(ELF_RUN), str(elf)], capture_output=True, text=True, env=env)
    r_p = subprocess.run([PY, str(ppy_path)], capture_output=True, text=True, env=env)
    return r_a, r_p


def fn_body(py_src: str, fn_name: str) -> str:
    m = re.search(rf"^def {re.escape(fn_name)}\(.*?\n((?:[ \t]+.*\n|\n)*)", py_src, re.M)
    assert m, f"Function {fn_name} not found in:\n{py_src}"
    return m.group(1)


def assert_compile_error(tmp: Path, name: str, code: str, substr: str):
    r_a, r_p, _, _ = compile_both(tmp, name, code)
    assert r_a.returncode != 0, f"ASTIR {name}: expected compile error ({substr!r}), got rc=0"
    assert r_p.returncode != 0, f"PCCIR {name}: expected compile error ({substr!r}), got rc=0"
    assert substr in r_a.stderr, f"ASTIR {name}: expected {substr!r} in:\n{r_a.stderr}"
    assert substr in r_p.stderr, f"PCCIR {name}: expected {substr!r} in:\n{r_p.stderr}"


def test_a1_a2_errors(tmp: Path):
    cases = [
        # A1: lowering alignment via directive -> compile error
        ("a1_typedef_int_1", "typedef int __attribute__((aligned(1))) u1; int main(void){return 0;}",
         "cannot be less than natural alignment"),
        ("a1_typedef_int_2", "typedef int __attribute__((aligned(2))) u2; int main(void){return 0;}",
         "cannot be less than natural alignment"),
        ("a1_typedef_ll_4", "typedef long long __attribute__((aligned(4))) ll4; int main(void){return 0;}",
         "cannot be less than natural alignment"),
        ("a1_var_int_1", "int x __attribute__((aligned(1))); int main(void){return x;}",
         "cannot be less than natural alignment"),
        ("a1_var_int_2", "int x __attribute__((aligned(2))); int main(void){return x;}",
         "cannot be less than natural alignment"),
        ("a1_alignas_1", "_Alignas(1) int x; int main(void){return x;}",
         "cannot be less than natural alignment"),
        ("a1_field_int_1", "struct S { int x __attribute__((aligned(1))); }; int main(void){return 0;}",
         "cannot be less than natural alignment"),
        ("a1_field_int_2", "struct S { int x __attribute__((aligned(2))); }; int main(void){return 0;}",
         "cannot be less than natural alignment"),
        # A2: scalar typedef raising alignment -> compile error
        ("a2_typedef_int_8", "typedef int __attribute__((aligned(8))) i8; int main(void){return 0;}",
         "on scalar typedef is not supported"),
        ("a2_typedef_dbl_16", "typedef double __attribute__((aligned(16))) d16; int main(void){return 0;}",
         "on scalar typedef is not supported"),
        ("a2_typedef_ptr_16", "typedef void * __attribute__((aligned(16))) p16; int main(void){return 0;}",
         "on scalar typedef is not supported"),
        # Addendum v2: packed on struct/union typedef after definition -> compile error
        ("a3_struct_typedef_packed",
         "struct S { char c; int i; }; typedef struct S SP __attribute__((packed)); int main(void){return 0;}",
         "packed must be specified in the "),
        ("a3_anon_struct_typedef_packed",
         "typedef struct { char c; int i; } AP __attribute__((packed)); int main(void){return 0;}",
         "packed must be specified in the "),
        ("a3_union_typedef_packed",
         "union U { char c; int i; }; typedef union U UP __attribute__((packed)); int main(void){return 0;}",
         "packed must be specified in the "),
        # A4: non-zero integer constant -> ptr has A=1 -> p.4 error when assigned to int*
        ("a4_int_const_nonzero",
         "int main(void) { int *p = (int *)1000; return p != 0; }",
         "assignment discards alignment"),
        # A5: N not multiple of alignof(T) for typed ptr -> compile error
        ("a5_bad_n_ll",
         "long long *f(long long *p) { return __builtin_assume_aligned(p, 4); } int main(void){return 0;}",
         "multiple of target type alignment"),
        ("a5_bad_n_struct",
         "struct S { long long a; int b; }; struct S *f(struct S __unaligned *p) { return __builtin_require_aligned(p, 4); } int main(void){return 0;}",
         "assignment discards alignment"),
    ]
    for name, code, substr in cases:
        assert_compile_error(tmp, name, code, substr)
    print(f"PASS test_a1_a2_errors ({len(cases)}/{len(cases)} compile errors verified on ASTIR & PCCIR)")


def test_a3_addendum_v2(tmp: Path):
    code = r"""
    #include <stddef.h>
    #include <stdalign.h>

    /* Scalar packed typedefs -> alias for __unaligned */
    typedef unsigned int U32u __attribute__((packed));
    typedef double D64u __attribute__((packed));
    typedef int * PtrU __attribute__((packed));

    /* enum __attribute__((packed)) -> GCC min-size (sizeof == 1), NOT poisoned! */
    enum __attribute__((packed)) Color { RED = 0, GREEN = 1, BLUE = 2 };

    /* packed inside struct definition -> valid */
    typedef struct __attribute__((packed)) { char c; int i; } AQ;

    /* Normal (non-packed) struct accessed via __unaligned * */
    struct S { char c; int i; long long ll; };

    /* Both positions of __unaligned: pointer inside pack(1) */
    #pragma pack(push, 1)
    struct P1Ptr { char pad; int *p; };
    #pragma pack(pop)

    unsigned int read_u32u(U32u *p) { return *p; }
    double read_d64u(D64u *p) { return *p; }
    int read_ptr_u(PtrU *p) { return **p; }
    int read_color(enum Color *c) { return (int)*c; }
    int read_s_unaligned(struct S __unaligned *s) { return s->i; }
    void write_s_unaligned(struct S __unaligned *s, int v) { s->i = v; }
    int read_s_cleared(struct S __unaligned *s) {
        struct S *a = __builtin_require_aligned(s, _Alignof(struct S));
        return a->i;
    }
    int read_p1ptr(struct P1Ptr *s) {
        int * __unaligned *pp = &s->p;
        int *q = *pp;
        return *q;
    }

    int main(void) {
        static unsigned char buf[64];
        int i;
        for (i = 0; i < 64; i++) buf[i] = 0;

        /* 1. sizeof checks */
        _Static_assert(sizeof(enum Color) == 1, "enum packed sizeof");
        _Static_assert(sizeof(AQ) == 5, "AQ sizeof");
        _Static_assert(sizeof(struct S) == 16, "struct S sizeof");
        _Static_assert(offsetof(struct S, i) == 4, "struct S offsetof i");

        /* 2. enum packed works without poisoning */
        static enum Color col[1];
        col[0] = BLUE;
        if (read_color(col) != 2) return 5;

        /* 3. Scalar packed typedefs at unaligned offset +1 */
        U32u *pu = (U32u *)(buf + 1);
        *pu = 0x12345678u;
        if (read_u32u(pu) != 0x12345678u) return 6;

        D64u *pd = (D64u *)(buf + 9);
        *pd = 3.25;
        if (read_d64u(pd) != 3.25) return 7;

        static int target[1];
        target[0] = 77;
        PtrU *pp = (PtrU *)(buf + 21);
        *pp = target;
        if (read_ptr_u(pp) != 77) return 8;

        /* 4. struct S __unaligned * at unaligned offset +1 */
        struct S __unaligned *su = (struct S __unaligned *)(buf + 33);
        write_s_unaligned(su, 12345);
        if (read_s_unaligned(su) != 12345) return 9;

        /* 5. struct S __unaligned * cleared with require_aligned on aligned struct */
        static struct S s_aligned = { 'x', 54321, 999999LL };
        if (read_s_cleared(&s_aligned) != 54321) return 10;

        /* 6. Pointer field inside pack(1) */
        static struct P1Ptr p1p;
        p1p.pad = 1;
        p1p.p = target;
        if (read_p1ptr(&p1p) != 77) return 11;

        return 42;
    }
    """
    r_a, r_p, elf, pelf = compile_both(tmp, "a3_addendum", code)
    assert r_a.returncode == 0, f"ASTIR a3_addendum failed:\n{r_a.stderr}"
    assert r_p.returncode == 0, f"PCCIR a3_addendum failed:\n{r_p.stderr}"
    apy, ppy, ppy_path = get_py(tmp, "a3_addendum", elf, pelf)

    # Verify ldu_* for unaligned/packed typedefs and struct S __unaligned *, fast path for cleared & enum
    assert "ldu_u32" in fn_body(apy, "read_u32u")
    assert "ldu_f64" in fn_body(apy, "read_d64u")
    assert "ldu_i32" in fn_body(apy, "read_s_unaligned")
    assert "stu_i32" in fn_body(apy, "write_s_unaligned")
    assert "ldu_i32" not in fn_body(apy, "read_s_cleared")
    assert "ldu_" not in fn_body(apy, "read_color")

    ra, rp = run_both(elf, ppy_path)
    assert ra.returncode == 42, f"ASTIR a3_addendum rc={ra.returncode}\n{ra.stderr}"
    assert rp.returncode == 42, f"PCCIR a3_addendum rc={rp.returncode}\n{rp.stderr}"

    # Verify poisoning errors on &su->i and U32u * -> unsigned int *
    assert_compile_error(tmp, "a3_su_field_err",
        "struct S { char c; int i; }; int *f(struct S __unaligned *s) { return &s->i; } int main(void){return 0;}",
        "assignment discards alignment")
    assert_compile_error(tmp, "a3_u32u_err",
        "typedef unsigned int U32u __attribute__((packed)); unsigned int *f(U32u *p) { return p; } int main(void){return 0;}",
        "assignment discards alignment")
    print("PASS test_a3_addendum_v2 (ASTIR & PCCIR)")


def test_a4_a5_a6_a7(tmp: Path):
    code = r"""
    #include <stddef.h>
    #include <stdalign.h>

    /* A4: Typed pointer provenance & casts */
    int cast_char_plus4_fast(int *a) {
        return *(int *)((char *)a + 4);
    }
    int cast_short_fast(int *a) {
        return *(int *)(short *)a;
    }
    int cast_char_plus1_slow(int *a) {
        return *(int *)((char *)a + 1);
    }
    int arith_const_even(void *a) {
        /* (int*)assume(a, 8) has A=8; +2 -> gcd(8, 8) = 8; +1 -> gcd(8, 4) = 4 */
        int ok = 1;
        ok &= __builtin_is_aligned(((int *)__builtin_assume_aligned(a, 8)) + 0, 8);
        ok &= __builtin_is_aligned(((int *)__builtin_assume_aligned(a, 8)) + 2, 8);
        ok &= __builtin_is_aligned(((int *)__builtin_assume_aligned(a, 8)) + 1, 4);
        return ok;
    }
    int arith_var_k(void *a, int k) {
        return __builtin_is_aligned(((int *)__builtin_assume_aligned(a, 8)) + k, 4);
    }

    /* A5: assume_aligned / require_aligned return arg pointer type, strip target __unaligned, keep const */
    int test_a5_typed(const int __unaligned *cu, int *a) {
        const int *c1 = __builtin_assume_aligned(cu, 4);
        const int *c2 = __builtin_require_aligned(cu, 4);
        int ok = (*c1 == *c2);
        ok &= __builtin_is_aligned(__builtin_assume_aligned(a, 8), 8);
        return ok;
    }

    /* A6: &obj uses object's declared alignment; array decay stays element align */
    int test_a6_alignas_obj(void) {
        static _Alignas(8) char b[16];
        b[0] = 7;
        long long *lp = (void *)&b;
        int ok = __builtin_is_aligned(&b, 8);
        ok &= (lp != 0);
        return ok;
    }

    /* A7: ternary ?: merges A symmetrically */
    int test_a7_ternary(int cond, void *raw) {
        int ok = __builtin_is_aligned(cond ? __builtin_assume_aligned(raw, 8) : __builtin_assume_aligned(raw, 4), 4);
        ok &= __builtin_is_aligned(cond ? __builtin_assume_aligned(raw, 4) : __builtin_assume_aligned(raw, 8), 4);
        return ok;
    }

    int main(void) {
        static _Alignas(16) int arr[4] = { 10, 20, 30, 40 };
        int *nullp = (int *)0;
        if (nullp != 0) return 1;
        if (cast_char_plus4_fast(arr) != 20) return 2;
        if (cast_short_fast(arr) != 10) return 3;
        (void)cast_char_plus1_slow(arr);
        if (!arith_const_even((char *)arr)) return 4;
        if (!arith_var_k((char *)arr, 1)) return 5;
        if (!test_a5_typed(arr, arr)) return 6;
        if (!test_a6_alignas_obj()) return 7;
        if (!test_a7_ternary(1, arr)) return 8;
        if (!test_a7_ternary(0, arr)) return 9;
        return 42;
    }
    """
    r_a, r_p, elf, pelf = compile_both(tmp, "a4_to_a7", code)
    assert r_a.returncode == 0, f"ASTIR a4_to_a7 failed:\n{r_a.stderr}"
    assert r_p.returncode == 0, f"PCCIR a4_to_a7 failed:\n{r_p.stderr}"
    apy, ppy, ppy_path = get_py(tmp, "a4_to_a7", elf, pelf)

    # Verify fast path vs slow path
    assert "ldu_i32" not in fn_body(apy, "cast_char_plus4_fast")
    assert "ldu_i32" not in fn_body(apy, "cast_short_fast")
    assert "ldu_i32" in fn_body(apy, "cast_char_plus1_slow")
    # Verify folding in A4/A6/A7
    assert "align_check" not in fn_body(apy, "arith_const_even")
    assert "align_check" not in fn_body(apy, "arith_var_k")
    assert "align_check" not in fn_body(apy, "test_a6_alignas_obj")
    assert "align_check" not in fn_body(apy, "test_a7_ternary")

    ra, rp = run_both(elf, ppy_path)
    assert ra.returncode == 42, f"ASTIR a4_to_a7 rc={ra.returncode}\n{ra.stderr}"
    assert rp.returncode == 42, f"PCCIR a4_to_a7 rc={rp.returncode}\n{rp.stderr}"

    # Verify A6 array decay stays A=1 -> p.4 error
    assert_compile_error(tmp, "a6_decay_err",
        "int main(void) { _Alignas(8) char b[16]; void *v = b; long long *lp = v; return lp != 0; }",
        "assignment discards alignment")
    # Verify A7 ternary merges symmetrically to A=4 (cannot assign to long long* in either order)
    assert_compile_error(tmp, "a7_sym_1",
        "long long *f(int c, void *r) { return c ? __builtin_assume_aligned(r, 8) : __builtin_assume_aligned(r, 4); } int main(void){return 0;}",
        "assignment discards alignment")
    assert_compile_error(tmp, "a7_sym_2",
        "long long *f(int c, void *r) { return c ? __builtin_assume_aligned(r, 4) : __builtin_assume_aligned(r, 8); } int main(void){return 0;}",
        "assignment discards alignment")
    # Verify A5 const preservation warning on typed ptr
    code_cw = "int *f(const int __unaligned *cu) { return __builtin_assume_aligned(cu, 4); } int main(void){return 0;}"
    ra_cw, rp_cw, _, _ = compile_both(tmp, "a5_const_warn", code_cw)
    assert ra_cw.returncode == 0 and "discards qualifiers" in ra_cw.stderr, ra_cw.stderr
    assert rp_cw.returncode == 0 and "discards qualifiers" in rp_cw.stderr, rp_cw.stderr

    print("PASS test_a4_a5_a6_a7 (ASTIR & PCCIR)")



def test_typeof_provenance_and_162_negatives(tmp: Path):
    # 1. Negative compile-error tests migrated from tests/tests2/162_vt_unaligned.c
    migrated_162_cases = [
        ("m162_int_a2", "typedef int __attribute__((aligned(2))) int_a2; int main(void){return 0;}"),
        ("m162_ll_a4", "typedef long long __attribute__((aligned(4))) ll_a4; int main(void){return 0;}"),
        ("m162_dbl_u", "typedef double __attribute__((aligned(1))) dbl_u; int main(void){return 0;}"),
        ("m162_flt_u", "typedef float __attribute__((aligned(1))) flt_u; int main(void){return 0;}"),
    ]
    for name, code in migrated_162_cases:
        assert_compile_error(tmp, name, code, "cannot be less than natural alignment")

    # 2. __typeof__ of pointers carrying alignment provenance A (must NOT trigger A1)
    code = r"""
    #include <stddef.h>
    #include <stdalign.h>

    int typeof_void_p(int *p) {
        __typeof__((void *)p) v = p;
        int *q = v;
        return *q;
    }

    int typeof_static_arr(void) {
        static int a[4] = { 11, 22, 33, 44 };
        __typeof__((void *)a) v = a;
        int *q = v;
        return *q;
    }

    int typeof_char_p(int *p) {
        __typeof__((char *)p) v = (char *)p;
        int *q = (int *)v;
        return *q;
    }

    long long typeof_assume_16(void *raw) {
        __typeof__(__builtin_assume_aligned(raw, 16)) v = __builtin_assume_aligned(raw, 16);
        long long *q = v;
        _Static_assert(_Alignof(v) == _Alignof(void *), "v align must be pointer align");
        return *q;
    }

    int typeof_typed_ptrs(int *pi, long long *pl) {
        __typeof__(pi) vi = pi;
        __typeof__(pl) vl = pl;
        __typeof__(&vi) pvi = &vi;
        int *q = *pvi;
        return *q + (int)*vl;
    }

    int main(void) {
        static int x[2] = { 10, 20 };
        static long long y[2] = { 30, 40 };
        if (typeof_void_p(x) != 10) return 1;
        if (typeof_static_arr() != 11) return 2;
        if (typeof_char_p(x) != 10) return 3;
        if (typeof_assume_16((void *)y) != 30) return 4;
        if (typeof_typed_ptrs(x, y) != 40) return 5;
        return 42;
    }
    """
    r_a, r_p, elf, pelf = compile_both(tmp, "typeof_prov", code)
    assert r_a.returncode == 0, f"ASTIR typeof_prov failed:\n{r_a.stderr}"
    assert r_p.returncode == 0, f"PCCIR typeof_prov failed:\n{r_p.stderr}"
    apy, ppy, ppy_path = get_py(tmp, "typeof_prov", elf, pelf)

    # Verify fast path (no ldu_i32 on ASTIR or PCCIR, M.i32 on PCCIR)
    assert "ld_i32" in fn_body(apy, "typeof_void_p") and "ldu_i32" not in fn_body(apy, "typeof_void_p")
    assert "ld_i32" in fn_body(apy, "typeof_char_p") and "ldu_i32" not in fn_body(apy, "typeof_char_p")
    assert "M.i32" in fn_body(ppy, "_typeof_void_p") and "ldu_i32" not in fn_body(ppy, "_typeof_void_p")
    assert "M.i32" in fn_body(ppy, "_typeof_char_p") and "ldu_i32" not in fn_body(ppy, "_typeof_char_p")

    ra, rp = run_both(elf, ppy_path)
    assert ra.returncode == 42, f"ASTIR typeof_prov rc={ra.returncode}\n{ra.stderr}"
    assert rp.returncode == 42, f"PCCIR typeof_prov rc={rp.returncode}\n{rp.stderr}"

    # 3. v++ on void* with A=8 still triggers p.4 error
    assert_compile_error(tmp, "typeof_v_inc_err",
        "int f(long long *p) { __typeof__((void *)p) v = p; v++; return v != 0; } int main(void){return 0;}",
        "assignment discards alignment")

    print("PASS test_typeof_provenance_and_162_negatives (ASTIR & PCCIR)")


def main():
    with tempfile.TemporaryDirectory(prefix="test_align_v2_") as td:
        tmp = Path(td)
        test_a1_a2_errors(tmp)
        test_a3_addendum_v2(tmp)
        test_a4_a5_a6_a7(tmp)
        test_typeof_provenance_and_162_negatives(tmp)
    print("ALL test_align_model_v2 PASSED")


if __name__ == "__main__":
    main()
