#!/usr/bin/env python3
"""Comprehensive tests for alignment provenance v6 (items 1-6) on BOTH ASTIR and PCCIR.

Covers:
  1. Alignment A on pointer types including void* (int*->void* keeps A=4; bare void* has A=1).
  2. Cast to T* when A >= alignof(T) -> aligned T*, clamped to alignof(T).
  3. Cast to T* when A < alignof(T) -> poisoned T __unaligned * -> ldu_* / stu_*.
  4. Assigning poisoned T __unaligned * (or under-aligned void*) to T* -> compile error
     citing single-pass compiler + __typeof__ advice + "assignment discards alignment".
  5. malloc() returns void* aligned to max_align_t (8 on ASTIR & PCCIR).
  6. Pointer arithmetic (p + k / p - k) lowers A; &x gives alignof(x).
  7. Explicit builtins:
     - __builtin_is_aligned_p(type, expr) -> bool (0/1), inlined in PCCIR, works with __typeof__.
     - __builtin_unsafe_align_cast(ptr_type, expr) -> T* with runtime check (CAlignError on miss,
       from pointer or integer, works with __typeof__).
  8. __builtin_offsetof (normal & packed structs, nested fields, _Static_assert).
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


def compile_and_get_py(tmp: Path, name: str, code: str, extra_flags: list[str] | None = None) -> tuple[str, str, Path, Path]:
    flags = extra_flags or []
    src = tmp / f"{name}.c"
    src.write_text(code, encoding="utf-8")

    elf = tmp / f"{name}.elf"
    r_a = subprocess.run(
        [str(TINYCC_DIR / "astir-tcc"), *flags, str(src), "-o", str(elf)],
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
    return astir_py, pccir_py, elf, pccir_py_path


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


def expect_p4_error(tmp: Path, name: str, code: str) -> None:
    src = tmp / f"{name}.c"
    src.write_text(code, encoding="utf-8")
    for compiler in ("pccir-tcc", "astir-tcc"):
        r = subprocess.run(
            [str(TINYCC_DIR / compiler), "-c", str(src), "-o", str(tmp / f"{name}_{compiler}.o")],
            capture_output=True, text=True,
        )
        assert r.returncode != 0, f"{compiler}: expected p.4 error for {name}, got rc=0"
        assert "assignment discards alignment" in r.stderr, f"{compiler}: missing 'assignment discards alignment' in:\n{r.stderr}"
        assert "single-pass" in r.stderr and "__typeof__" in r.stderr, (
            f"{compiler}: missing single-pass / __typeof__ guidance in:\n{r.stderr}"
        )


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
    apy, ppy, elf, ppy_path = compile_and_get_py(tmp, "core_prov", code)

    # Check aligned vs unaligned codegen in BOTH chains
    # Aligned functions:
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

    # Unaligned functions:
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

    # Run PCCIR (has LibPy malloc); ASTIR also has crt0._heap.malloc via libpy or fallback
    r_p = subprocess.run([sys.executable, str(ppy_path)], capture_output=True, text=True, env=ENV)
    assert r_p.returncode == 42, f"PCCIR core_prov failed: rc={r_p.returncode}\n{r_p.stderr}"
    print("PASS core_provenance_and_codegen (ASTIR & PCCIR)")


def test_p4_compile_errors(tmp: Path) -> None:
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
        expect_p4_error(tmp, name, code)
    print(f"PASS p4_compile_errors ({len(cases)}/8 cases rejected on both ASTIR & PCCIR)")


def test_builtins_check_and_unsafe_cast(tmp: Path) -> None:
    # 1. Valid runtime tests: __builtin_is_aligned_p + __builtin_unsafe_align_cast (aligned path, int, typeof)
    code_ok = """
    unsigned char buf[32];
    int main(void) {
        unsigned char *base = buf;
        /* Find a 8-byte aligned offset inside buf */
        int off = 0;
        while (!__builtin_is_aligned_p(long long, base + off))
            off++;
        void *v_aligned = base + off;
        void *v_unal1 = base + off + 1;
        void *v_unal2 = base + off + 2;
        long addr_aligned = (long)v_aligned;

        int ok = 1;
        ok &= (__builtin_is_aligned_p(int, v_aligned) == 1);
        ok &= (__builtin_is_aligned_p(long long, v_aligned) == 1);
        ok &= (__builtin_is_aligned_p(int, v_unal1) == 0);
        ok &= (__builtin_is_aligned_p(short, v_unal1) == 0);
        ok &= (__builtin_is_aligned_p(short, v_unal2) == 1);
        ok &= (__builtin_is_aligned_p(int, v_unal2) == 0);
        ok &= (__builtin_is_aligned_p(int, addr_aligned) == 1);
        ok &= (__builtin_is_aligned_p(int, addr_aligned + 1) == 0);

        /* Safe to assign __builtin_unsafe_align_cast result to normal int* without p.4 error */
        int *p = __builtin_unsafe_align_cast(int *, v_aligned);
        *p = 0x12345678;
        ok &= (*p == 0x12345678);

        /* Works with __typeof__ */
        __typeof__(p) p2 = __builtin_unsafe_align_cast(__typeof__(p), addr_aligned);
        ok &= (*p2 == 0x12345678);
        ok &= (__builtin_is_aligned_p(__typeof__(*p), v_aligned) == 1);
        ok &= (__builtin_is_aligned_p(__typeof__(*p), v_unal1) == 0);

        /* NULL passes alignment check */
        int *np = __builtin_unsafe_align_cast(int *, (void *)0);
        ok &= (np == 0);

        return ok ? 42 : 1;
    }
    """
    apy, ppy, elf, ppy_path = compile_and_get_py(tmp, "builtins_ok", code_ok)
    # PCCIR should inline align.check (no call to align_check) and call _crt0.align_cast
    assert "_crt0.align_check" not in ppy, f"Expected align.check inlined in PCCIR:\n{ppy}"
    assert "_crt0.align_cast(" in ppy, f"Expected _crt0.align_cast call in PCCIR:\n{ppy}"
    # ASTIR should use __tcc_align_check / __tcc_align_cast
    assert "__tcc_align_check(" in apy and "__tcc_align_cast(" in apy

    r_a, r_p = run_both(elf, ppy_path)
    assert r_a.returncode == 42, f"ASTIR builtins_ok failed: rc={r_a.returncode}\n{r_a.stderr}"
    assert r_p.returncode == 42, f"PCCIR builtins_ok failed: rc={r_p.returncode}\n{r_p.stderr}"

    # 2. Unaligned pointer passed to __builtin_unsafe_align_cast -> raises CAlignError (non-zero crash)
    code_trap_ptr = """
    unsigned char buf[16];
    int main(void) {
        int off = 0;
        while (!__builtin_is_aligned_p(int, buf + off))
            off++;
        int *p = __builtin_unsafe_align_cast(int *, buf + off + 1);
        return *p;
    }
    """
    _, _, elf_tp, ppy_tp = compile_and_get_py(tmp, "builtins_trap_ptr", code_trap_ptr)
    ra_tp, rp_tp = run_both(elf_tp, ppy_tp)
    assert ra_tp.returncode != 0 and "CAlignError" in ra_tp.stderr, (
        f"ASTIR trap_ptr expected CAlignError, got rc={ra_tp.returncode} stderr={ra_tp.stderr!r}"
    )
    assert rp_tp.returncode != 0 and "CAlignError" in rp_tp.stderr, (
        f"PCCIR trap_ptr expected CAlignError, got rc={rp_tp.returncode} stderr={rp_tp.stderr!r}"
    )

    # 3. Unaligned integer passed to __builtin_unsafe_align_cast -> raises CAlignError
    code_trap_int = """
    int main(void) {
        long bad_addr = 0x1003;
        int *p = __builtin_unsafe_align_cast(int *, bad_addr);
        return p != 0;
    }
    """
    _, _, elf_ti, ppy_ti = compile_and_get_py(tmp, "builtins_trap_int", code_trap_int)
    ra_ti, rp_ti = run_both(elf_ti, ppy_ti)
    assert ra_ti.returncode != 0 and "CAlignError" in ra_ti.stderr
    assert rp_ti.returncode != 0 and "CAlignError" in rp_ti.stderr
    print("PASS builtins_check_and_unsafe_cast (aligned, unaligned ptr/int -> CAlignError, __typeof__, ASTIR & PCCIR)")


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
    _, _, elf, ppy_path = compile_and_get_py(tmp, "offsetof_test", code, extra_flags=["-I", str(TINYCC_DIR / "include")])
    r_a, r_p = run_both(elf, ppy_path)
    assert r_a.returncode == 42 and r_p.returncode == 42
    print("PASS offsetof (normal, packed, nested, _Static_assert on ASTIR & PCCIR)")


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="test_align_prov_"))
    try:
        test_core_provenance_and_codegen(tmp)
        test_p4_compile_errors(tmp)
        test_builtins_check_and_unsafe_cast(tmp)
        test_offsetof(tmp)
        print("ALL test_align_provenance checks PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
