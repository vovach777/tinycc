#!/usr/bin/env python3
"""Comprehensive tests for alignment provenance v6 + align builtins v1 on BOTH ASTIR and PCCIR.

Covers:
  - Alignment A on pointer types including void* (int*->void* keeps A=4; bare void* has A=1).
  - Cast to T* when A >= alignof(T) -> aligned T*; A < alignof(T) -> poisoned T __unaligned * -> ldu_*/stu_*.
  - Assigning poisoned/under-aligned ptr to T* -> compile error citing single-pass, __typeof__,
    __builtin_require_aligned / __builtin_assume_aligned.
  - malloc() -> void* with A = max_align_t (8); p + k lowers A; &x gives alignof(x).
  - Three builtins (pointer first, power-of-2 constant N second):
      __builtin_assume_aligned(p, N [, misalign]) -> void* with A = max(A(p), eff_N), NO runtime check.
      __builtin_require_aligned(p, N)             -> void* with A = max(A(p), N), runtime check + CAlignError.
      __builtin_is_aligned(p, N)                  -> _Bool, runtime check (folds to 1 when A >= N).
  - Vladimir's 3 real-world examples (load_header_from_so, read_magic, add_arrays) on aligned & unaligned addrs.
  - Rules 1-5: N validation, N=4096, N=32768 (> 16384 cap), const/volatile preservation,
    GCC 3rd arg misalign, constant folding at A >= N with side-effect preservation, no fold to 0 at A < N,
    old names removed.
  - __builtin_offsetof (normal, packed, nested, _Static_assert).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
TINYCC_DIR = TOOLS_DIR.parent
sys.path.insert(0, str(TOOLS_DIR))

import elf_ir
import pccir_to_py

ENV = os.environ.copy()
ENV["PYTHONPATH"] = str(TOOLS_DIR) + (
    os.pathsep + ENV["PYTHONPATH"] if ENV.get("PYTHONPATH") else ""
)


def compile_and_get_py(
    tmp: Path, name: str, code: str, extra_flags: list[str] | None = None
) -> tuple[str, str, Path, Path, str, str]:
    flags = extra_flags or []
    src = tmp / f"{name}.c"
    src.write_text(code, encoding="utf-8")

    elf = tmp / f"{name}.elf"
    r_a = subprocess.run(
        [str(TINYCC_DIR / "astir-tcc"), "-fno-astir-inline", *flags, str(src), "-o", str(elf)],
        capture_output=True, text=True,
    )
    assert r_a.returncode == 0, f"ASTIR compile failed for {name}:\n{r_a.stderr}"
    astir_py = elf_ir.read_elf64_sections(elf.read_bytes())[".pycode"].decode("utf-8")

    obj = tmp / f"{name}.o"
    r_p = subprocess.run(
        [str(TINYCC_DIR / "pccir-tcc"), "-c", *flags, str(src), "-o", str(obj)],
        capture_output=True, text=True,
    )
    assert r_p.returncode == 0, f"PCCIR compile failed for {name}:\n{r_p.stderr}"
    pccir_py = pccir_to_py.materialize_file(str(obj))
    pccir_py_path = tmp / f"{name}_pccir.py"
    pccir_py_path.write_text(pccir_py, encoding="utf-8")
    return astir_py, pccir_py, elf, pccir_py_path, r_a.stderr, r_p.stderr


def run_both(elf: Path, pccir_py_path: Path) -> tuple[subprocess.CompletedProcess, subprocess.CompletedProcess]:
    r_a = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "elf_run.py"), str(elf)],
        capture_output=True, text=True, env=ENV,
    )
    r_p = subprocess.run(
        [sys.executable, str(pccir_py_path)],
        capture_output=True, text=True, env=ENV,
    )
    return r_a, r_p


def fn_body(py: str, name: str) -> str:
    m = re.search(rf"^def {name}\b.*?(?=^def |\Z)", py, re.M | re.S)
    assert m, f"Function {name} not found in:\n{py}"
    return m.group(0)


def expect_compile_error(tmp: Path, name: str, code: str, substrs: list[str] | None = None) -> None:
    src = tmp / f"{name}.c"
    src.write_text(code, encoding="utf-8")
    for compiler in ("pccir-tcc", "astir-tcc"):
        r = subprocess.run(
            [str(TINYCC_DIR / compiler), "-c", str(src), "-o", str(tmp / f"{name}_{compiler}.o")],
            capture_output=True, text=True,
        )
        assert r.returncode != 0, f"{compiler}: expected compile error for {name}, got rc=0"
        for sub in (substrs or []):
            assert sub in r.stderr, f"{compiler}: missing {sub!r} in stderr for {name}:\n{r.stderr}"


def test_core_provenance_and_codegen(tmp: Path) -> None:
    code = """
    typedef unsigned long size_t;
    void *malloc(size_t n);
    void free(void *p);

    int a4_imm(int *p) { return *(int *)(void *)p; }
    long long a8_imm(long long *p) { return *(long long *)(void *)p; }
    int u1_launder_imm(int __unaligned *p) { return *(int *)(void *)p; }
    long long a4_to_a8(int *p) { return *(long long *)p; }
    long long a4_to_a8_void(int *p) { return *(long long *)(void *)p; }
    int defect1_deref(void *v) { return *(int *)v; }

    int malloc_aligned(void) {
        int *p = malloc(16);
        p[0] = 123456;
        int v = p[0];
        free(p);
        return v;
    }

    int malloc_plus4_aligned(void) {
        void *base = malloc(16);
        int v = *(int *)(malloc(16) + 4);
        free(base);
        return v;
    }

    int malloc_plus1_unaligned(void) {
        return *(int *)(malloc(16) + 1);
    }

    int ptr_arith_void_const1(int *p) {
        return *(int *)((void *)p + 1);
    }

    int ptr_arith_void_const4(long long *p) {
        return *(int *)((void *)p + 4);
    }

    long long ptr_arith_void_const4_to_i64(long long *p) {
        return *(long long *)((void *)p + 4);
    }

    int ptr_arith_void_var(int *p, int k) {
        return *(int *)((void *)p + k);
    }

    int g_x = 77;
    int addr_of_local(void) {
        return *(int *)(void *)&g_x;
    }

    int main(void) {
        int arr[4] = {0x11223344, 0x55667788, 0x01020304, 0x05060708};
        int ok = 1;
        ok &= (a4_imm(arr) == 0x11223344);
        ok &= (a4_to_a8(arr) == (long long)0x5566778811223344ULL);
        ok &= (a4_to_a8_void(arr) == (long long)0x5566778811223344ULL);
        ok &= (u1_launder_imm((int __unaligned *)((char *)arr + 1)) == 0x88112233);
        ok &= (defect1_deref((char *)arr + 1) == 0x88112233);
        ok &= (malloc_aligned() == 123456);
        ok &= (ptr_arith_void_const1(arr) == 0x88112233);
        ok &= (ptr_arith_void_var(arr, 1) == 0x88112233);
        ok &= (addr_of_local() == 77);
        return ok ? 42 : 1;
    }
    """
    apy, ppy, elf, ppy_path, _, _ = compile_and_get_py(tmp, "core_prov", code)

    for fn, atok, ptok in [
        ("a4_imm", "ld_i32(", "M.i32["),
        ("a8_imm", "ld_i64(", "M.i64["),
        ("malloc_aligned", "ld_i32(", "M.i32["),
        ("malloc_plus4_aligned", "ld_i32(", "M.i32["),
        ("ptr_arith_void_const4", "ld_i32(", "M.i32["),
        ("addr_of_local", "ld_i32(", "M.i32["),
    ]:
        ab = fn_body(apy, fn)
        pb = fn_body(ppy, f"_{fn}")
        assert atok in ab and "ldu_" not in ab, f"ASTIR {fn} expected aligned {atok}:\n{ab}"
        assert ptok in pb and "M.rd_u_" not in pb and "mem_copy" not in pb, (
            f"PCCIR {fn} expected aligned {ptok}:\n{pb}"
        )

    for fn, atok, ptok in [
        ("u1_launder_imm", "ldu_i32(", "M.rd_u_i32("),
        ("a4_to_a8", "ldu_i64(", "M.rd_u_i64("),
        ("a4_to_a8_void", "ldu_i64(", "M.rd_u_i64("),
        ("defect1_deref", "ldu_i32(", "M.rd_u_i32("),
        ("malloc_plus1_unaligned", "ldu_i32(", "M.rd_u_i32("),
        ("ptr_arith_void_const1", "ldu_i32(", "M.rd_u_i32("),
        ("ptr_arith_void_const4_to_i64", "ldu_i64(", "M.rd_u_i64("),
        ("ptr_arith_void_var", "ldu_i32(", "M.rd_u_i32("),
    ]:
        ab = fn_body(apy, fn)
        pb = fn_body(ppy, f"_{fn}")
        assert atok in ab, f"ASTIR {fn} expected unaligned {atok}:\n{ab}"
        assert ptok in pb, f"PCCIR {fn} expected unaligned {ptok}:\n{pb}"

    r_p = subprocess.run([sys.executable, str(ppy_path)], capture_output=True, text=True, env=ENV)
    assert r_p.returncode == 42, f"PCCIR core_prov failed: rc={r_p.returncode}\n{r_p.stderr}"
    print("PASS core_provenance_and_codegen (ASTIR & PCCIR)")


def test_p4_compile_errors(tmp: Path) -> None:
    p4_subs = [
        "assignment discards alignment",
        "single-pass",
        "__typeof__",
        "__builtin_require_aligned",
        "__builtin_assume_aligned",
    ]
    cases = [
        ("err_a4_var", "int f(int *p) { void *v = p; int *q = (int *)v; return *q; }\n"),
        ("err_u1_launder", "int f(int __unaligned *p) { void *v = p; int *q = (int *)v; return *q; }\n"),
        ("err_defect1_assign", "int f(void *v) { int *p = (int *)v; return *p; }\n"),
        ("err_bare_void_implicit", "int f(void *v) { int *p = v; return *p; }\n"),
        ("err_a4_to_a8_assign", "long long f(int *p) { long long *q = (long long *)p; return *q; }\n"),
        ("err_ptr_arith_assign", "int f(int *p) { int *q = (int *)((void *)p + 1); return *q; }\n"),
        ("err_nonconst_int_assign", "int f(long a) { int *q = (int *)a; return *q; }\n"),
        ("err_malloc_plus1_assign", "void *malloc(unsigned long); int f(void) { int *q = (int *)(malloc(16) + 1); return *q; }\n"),
    ]
    for name, code in cases:
        expect_compile_error(tmp, name, code, p4_subs)
    print(f"PASS p4_compile_errors ({len(cases)}/8 cases rejected with updated message on ASTIR & PCCIR)")


def test_vladimir_three_examples(tmp: Path) -> None:
    """All 3 examples from Vladimir's design: load_header_from_so, read_magic, add_arrays."""
    code = """
    typedef unsigned long size_t;
    typedef unsigned long long uint64_t;
    typedef int int32_t;

    typedef struct {
        uint64_t magic;
        int32_t  count;
        int32_t  flags;
    } Header;

    unsigned char g_raw_buf[64];
    int g_a[4] = {10, 20, 30, 40};
    int g_b[4] = {1, 2, 3, 4};

    /* Mock dlsym returning either aligned or unaligned pointer into g_raw_buf */
    void *mock_dlsym(void *so_handle, const char *name) {
        long off = (long)so_handle;
        (void)name;
        int base = 0;
        while (!__builtin_is_aligned(g_raw_buf + base, _Alignof(Header)))
            base++;
        return g_raw_buf + base + off;
    }

    Header *load_header_from_so(void *so_handle) {
        void *raw = mock_dlsym(so_handle, (const char *)0);
        if (!raw) return (void *)0;
        return __builtin_require_aligned(raw, _Alignof(Header));
    }

    uint64_t read_magic(const void *buf) {
        if (__builtin_is_aligned(buf, _Alignof(Header))) {
            const Header *h = __builtin_assume_aligned(buf, _Alignof(Header));
            return h->magic;
        }
        return ((const Header *)buf)->magic;
    }

    void add_arrays(void *dst_raw, const void *src_raw, size_t n) {
        int *dst = __builtin_assume_aligned(dst_raw, _Alignof(int));
        const int *src = __builtin_assume_aligned(src_raw, _Alignof(int));
        for (size_t i = 0; i < n; i++)
            dst[i] = dst[i] + src[i];
    }

    int main(void) {
        int ok = 1;
        /* 1. load_header_from_so on aligned offset (off = 0) */
        Header *h = load_header_from_so((void *)0);
        h->magic = 0x1122334455667788ULL;
        h->count = 7;
        h->flags = 3;

        /* 2. read_magic on aligned ptr -> fast branch */
        ok &= (read_magic(h) == 0x1122334455667788ULL);

        /* 2b. read_magic on unaligned ptr (+1 byte) -> safe ldu_u64 branch */
        unsigned char *ub = (unsigned char *)h + 1;
        /* Bytes at +1..+8 are: 77 66 55 44 33 22 11 07 (little-endian: 0x0711223344556677) */
        ok &= (read_magic(ub) == 0x0711223344556677ULL);

        /* 3. add_arrays via __builtin_assume_aligned */
        add_arrays(g_a, g_b, 4);
        ok &= (g_a[0] == 11 && g_a[1] == 22 && g_a[2] == 33 && g_a[3] == 44);

        return ok ? 42 : 1;
    }
    """
    apy, ppy, elf, ppy_path, aerr, perr = compile_and_get_py(tmp, "vlad_examples", code)
    # No qualifier warnings on const void* -> const Header* / const int*
    assert "discards qualifiers" not in aerr and "discards qualifiers" not in perr, (
        f"Unexpected qualifier warning:\nASTIR: {aerr}\nPCCIR: {perr}"
    )
    # Check codegen: read_magic has both aligned (M.u64 / ld_u64) AND unaligned (M.rd_u_u64 / ldu_u64)
    pb_rm = fn_body(ppy, "_read_magic")
    ab_rm = fn_body(apy, "read_magic")
    assert "M.u64[" in pb_rm and "M.rd_u_u64(" in pb_rm, f"PCCIR read_magic:\n{pb_rm}"
    assert "ld_u64(" in ab_rm and "ldu_u64(" in ab_rm, f"ASTIR read_magic:\n{ab_rm}"
    # add_arrays uses aligned loads/stores and ZERO runtime align checks
    pb_aa = fn_body(ppy, "_add_arrays")
    ab_aa = fn_body(apy, "add_arrays")
    assert "align_cast" not in pb_aa and "M.rd_u_" not in pb_aa and "M.i32[" in pb_aa
    assert "__tcc_align_" not in ab_aa and "ldu_" not in ab_aa

    r_a, r_p = run_both(elf, ppy_path)
    assert r_a.returncode == 42, f"ASTIR vlad_examples failed: rc={r_a.returncode}\n{r_a.stderr}"
    assert r_p.returncode == 42, f"PCCIR vlad_examples failed: rc={r_p.returncode}\n{r_p.stderr}"

    # Now test load_header_from_so on UNALIGNED address (off = 1) -> MUST crash with CAlignError!
    code_trap = code.replace("load_header_from_so((void *)0);", "load_header_from_so((void *)1);")
    _, _, elf_t, ppy_t, _, _ = compile_and_get_py(tmp, "vlad_examples_trap", code_trap)
    ra_t, rp_t = run_both(elf_t, ppy_t)
    assert ra_t.returncode != 0 and "CAlignError" in ra_t.stderr, f"ASTIR trap failed: {ra_t.stderr}"
    assert rp_t.returncode != 0 and "CAlignError" in rp_t.stderr, f"PCCIR trap failed: {rp_t.stderr}"
    print("PASS vladimir_three_examples (aligned + unaligned + CAlignError trap, ASTIR & PCCIR)")


def test_rules_1_to_5(tmp: Path) -> None:
    """Rules 1-5: max(A,N) both ways, N=4096 & N=32768 (>16384 cap), const/volatile,
    GCC 3rd arg misalign, folding with side-effect preservation, no fold to 0 at A<N,
    invalid N / misalign errors, old names removed."""

    # 1. Runtime & codegen tests for max(A, N), N=4096, N=32768, misalign, folding + side effects
    code = """
    int g_calls = 0;
    int g_arr[4] = {10, 20, 30, 40};
    long long g_ll = 99;

    int *next_ptr(void) {
        g_calls++;
        return g_arr;
    }

    /* Rule 4: A=4 >= N=4 -> is_aligned folds to 1 (no align_check) AND calls next_ptr() */
    int test_fold_is_aligned_side_effect(void) {
        int b = __builtin_is_aligned(next_ptr(), 4);
        return b;
    }

    /* Rule 4: A=4 >= N=4 -> require_aligned folds away runtime align_cast */
    int *test_fold_require(int *p) {
        return __builtin_require_aligned(p, 4);
    }

    /* max(A, N) both directions:
       - bare void* (A=1) + assume(raw, 4) -> A=4
       - void* (A=16384) + assume(hi, 4) -> A=16384 (still folds is_aligned(..., 16384) to 1!)
       - long long* (A=8) + assume(llp, 4) -> A=8 (assignable to long long*) */
    int test_max_both_ways(void *raw, long long *llp) {
        int ok = 1;
        /* A=1 -> A=4 */
        int *p4 = __builtin_assume_aligned(raw, 4);
        (void)p4;
        /* A=8 + N=4 -> max(8, 4) = 8 */
        long long *q8 = __builtin_assume_aligned((void *)llp, 4);
        ok &= (q8 == llp);
        /* A=16384 + N=4 -> max(16384, 4) = 16384 -> folds is_aligned(..., 16384) to 1 */
        ok &= __builtin_is_aligned(__builtin_assume_aligned(__builtin_assume_aligned(raw, 16384), 4), 16384);
        /* N=4096 stored faithfully -> folds is_aligned(..., 4096) to 1 */
        ok &= __builtin_is_aligned(__builtin_assume_aligned(raw, 4096), 4096);
        return ok;
    }

    /* Rule 3: GCC 3rd arg misalign */
    int test_misalign_ok(void *raw) {
        long long *p8 = __builtin_assume_aligned(raw, 8, 0);
        int *p4 = __builtin_assume_aligned(raw, 8, 4);
        short *p2 = __builtin_assume_aligned(raw, 8, 2);
        char *p1 = __builtin_assume_aligned(raw, 8, 3);
        return (p8 != 0) + (p4 != 0) + (p2 != 0) + (p1 != 0);
    }

    /* Rule 1: N = 32768 (> 16384 cap): type stores 16384, runtime checks full 32768! */
    int test_large_N(void) {
        int ok = 1;
        long a_16k = 0x4000; /* 16384-aligned, NOT 32768-aligned */
        long a_64k = 0x10000; /* 32768-aligned */
        ok &= (__builtin_is_aligned(a_16k, 16384) == 1);
        ok &= (__builtin_is_aligned(a_16k, 32768) == 0);
        ok &= (__builtin_is_aligned(a_64k, 32768) == 1);
        void *v = __builtin_require_aligned(a_64k, 32768);
        ok &= ((long)v == a_64k);
        /* Also test dynamic (non-const) variable holding 0x4000 vs 0x10000 */
        volatile long dyn16 = 0x4000;
        volatile long dyn64 = 0x10000;
        long d16 = dyn16;
        long d64 = dyn64;
        ok &= (__builtin_is_aligned(d16, 16384) == 1);
        ok &= (__builtin_is_aligned(d16, 32768) == 0);
        ok &= (__builtin_is_aligned(d64, 32768) == 1);
        /* Even after assume(d16, 32768), stored A is capped at 16384 so is_aligned(..., 32768) STILL checks runtime! */
        ok &= (__builtin_is_aligned(__builtin_assume_aligned(d16, 32768), 32768) == 0);
        return ok;
    }

    /* Rule 4: A < N MUST NOT fold to 0 (bare void* can be aligned at runtime) */
    int test_no_fold_zero(void *v) {
        return __builtin_is_aligned(v, 4);
    }

    int main(void) {
        int ok = 1;
        g_calls = 0;
        int b = test_fold_is_aligned_side_effect();
        ok &= (b == 1 && g_calls == 1);

        int *p = test_fold_require(g_arr);
        ok &= (p == g_arr && *p == 10);

        ok &= (test_max_both_ways(g_arr, &g_ll) == 1);
        ok &= (test_misalign_ok(g_arr) == 4);
        ok &= (test_large_N() == 1);
        ok &= (test_no_fold_zero(g_arr) == 1);
        ok &= (test_no_fold_zero((char *)g_arr + 1) == 0);
        return ok ? 42 : 1;
    }
    """
    apy, ppy, elf, ppy_path, _, _ = compile_and_get_py(tmp, "rules_1_4", code)

    # Verify folding actually removed runtime checks in generated Python!
    assert "align_check" not in fn_body(apy, "test_fold_is_aligned_side_effect")
    assert "next_ptr()" in fn_body(apy, "test_fold_is_aligned_side_effect")
    assert "& 3" not in fn_body(ppy, "_test_fold_is_aligned_side_effect")
    assert "_next_ptr()" in fn_body(ppy, "_test_fold_is_aligned_side_effect")

    assert "align_cast" not in fn_body(apy, "test_fold_require")
    assert "align_cast" not in fn_body(ppy, "_test_fold_require")

    r_a, r_p = run_both(elf, ppy_path)
    assert r_a.returncode == 42, f"ASTIR rules_1_4 failed: rc={r_a.returncode}\n{r_a.stderr}"
    assert r_p.returncode == 42, f"PCCIR rules_1_4 failed: rc={r_p.returncode}\n{r_p.stderr}"

    # 2. require_aligned(0x4000, 32768) MUST trap with CAlignError (proving full N=32768 runtime check)
    code_trap_32k = """
    int main(void) {
        volatile long x = 0x4000;
        void *p = __builtin_require_aligned((long)x, 32768);
        return p != 0;
    }
    """
    _, _, elf_32k, ppy_32k, _, _ = compile_and_get_py(tmp, "trap_32k", code_trap_32k)
    ra_32k, rp_32k = run_both(elf_32k, ppy_32k)
    assert ra_32k.returncode != 0 and "CAlignError" in ra_32k.stderr
    assert rp_32k.returncode != 0 and "CAlignError" in rp_32k.stderr

    # 3. Rule 2: const qualifier preserved -> assigning to non-const emits qualifier warning!
    code_const_warn = """
    int *bad_drop_const(const void *cv) {
        return __builtin_assume_aligned(cv, 4);
    }
    int main(void) { return 0; }
    """
    _, _, _, _, aerr_cw, perr_cw = compile_and_get_py(tmp, "const_warn", code_const_warn)
    assert "discards qualifiers" in aerr_cw and "discards qualifiers" in perr_cw, (
        f"Expected qualifier warning for const void* -> int*:\nASTIR: {aerr_cw}\nPCCIR: {perr_cw}"
    )

    # 4. Compile errors for invalid N, invalid misalign, under-aligned misalign, and removed old names
    err_cases = [
        ("err_n_zero_assume", "void *f(void *p) { return __builtin_assume_aligned(p, 0); }\n", ["power of two"]),
        ("err_n_zero_req", "void *f(void *p) { return __builtin_require_aligned(p, 0); }\n", ["power of two"]),
        ("err_n_zero_is", "int f(void *p) { return __builtin_is_aligned(p, 0); }\n", ["power of two"]),
        ("err_n_not_pow2", "void *f(void *p) { return __builtin_assume_aligned(p, 3); }\n", ["power of two"]),
        ("err_n_neg", "void *f(void *p) { return __builtin_require_aligned(p, -4); }\n", ["power of two"]),
        ("err_n_nonconst", "void *f(void *p, int n) { return __builtin_assume_aligned(p, n); }\n", ["constant"]),
        ("err_n_nonconst_is", "int f(void *p, int n) { return __builtin_is_aligned(p, n); }\n", ["constant"]),
        ("err_mis_nonconst", "void *f(void *p, int m) { return __builtin_assume_aligned(p, 8, m); }\n", ["constant"]),
        ("err_mis_oob", "void *f(void *p) { return __builtin_assume_aligned(p, 8, 8); }\n", ["misalignment"]),
        ("err_mis_neg", "void *f(void *p) { return __builtin_assume_aligned(p, 8, -1); }\n", ["misalignment"]),
        ("err_mis_on_req", "void *f(void *p) { return __builtin_require_aligned(p, 8, 4); }\n", None),
        ("err_mis_a4_to_i64", "long long *f(void *p) { return __builtin_assume_aligned(p, 8, 4); }\n", ["assignment discards alignment"]),
        ("err_mis_a2_to_i32", "int *f(void *p) { return __builtin_assume_aligned(p, 8, 2); }\n", ["assignment discards alignment"]),
        ("err_old_is_aligned_p", "int f(void *p) { return __builtin_is_aligned_p(int, p); }\n", None),
        ("err_old_unsafe_cast", "int *f(void *p) { return __builtin_unsafe_align_cast(int *, p); }\n", None),
    ]
    for name, csrc, subs in err_cases:
        expect_compile_error(tmp, name, csrc, subs)
    print(f"PASS rules_1_to_5 (max(A,N), 4096/32768, const, misalign, fold+side-effect, {len(err_cases)} error cases, ASTIR & PCCIR)")


def test_offsetof(tmp: Path) -> None:
    code = """
    #include <stddef.h>
    struct S { char a; char b; short c; int d; long long e; };
    struct __attribute__((packed)) P { char a; int b; long long c; };
    struct Outer { char tag; struct S inner; };
    int main(void) {
        int ok = 1;
        ok &= (offsetof(struct S, a) == 0);
        ok &= (offsetof(struct S, b) == 1);
        ok &= (offsetof(struct S, c) == 2);
        ok &= (offsetof(struct S, d) == 4);
        ok &= (offsetof(struct S, e) == 8);
        ok &= (offsetof(struct P, a) == 0);
        ok &= (offsetof(struct P, b) == 1);
        ok &= (offsetof(struct P, c) == 5);
        ok &= (offsetof(struct Outer, inner.d) == 12);
        _Static_assert(offsetof(struct S, d) == 4, "S.d");
        _Static_assert(offsetof(struct P, b) == 1, "P.b");
        _Static_assert(offsetof(struct P, c) == 5, "P.c");
        return ok ? 42 : 1;
    }
    """
    _, _, elf, ppy_path, _, _ = compile_and_get_py(
        tmp, "offsetof_test", code, extra_flags=["-I", str(TINYCC_DIR / "include")]
    )
    r_a, r_p = run_both(elf, ppy_path)
    assert r_a.returncode == 42 and r_p.returncode == 42
    print("PASS offsetof (normal, packed, nested, _Static_assert on ASTIR & PCCIR)")


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="test_align_prov_"))
    try:
        test_core_provenance_and_codegen(tmp)
        test_p4_compile_errors(tmp)
        test_vladimir_three_examples(tmp)
        test_rules_1_to_5(tmp)
        test_offsetof(tmp)
        print("ALL test_align_provenance checks PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
