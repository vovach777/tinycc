#!/usr/bin/env python3
"""Gate test for:
  1. Triplet (py313-cpython-libpy) in -dumpmachine and -v.
  2. -O1 default enablement of -fastir-stack-mirror and -ffast-float, tri-state CLI order,
     -fstrict-float precedence, and __FLT_EVAL_METHOD__ (1 under fast-float, 0 otherwise).
  3. __SIZEOF_LONG_DOUBLE__ / __LDBL_*__ / <float.h> consistency under astir-tcc.
  4. Clean error handling (no unhandled LongJmp traceback) in self-hosted astir-tcc:
     single error, syntax error, #include error, -Werror vs warning, and libtcc API.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASTIR = ROOT / "astir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
LIBPY_ROOT = Path(os.environ.get("LIBPY_ROOT", str(ROOT.parent / "libpy_repo"))).resolve()
LIBPY_INC = LIBPY_ROOT / "libpy" / "include"
ENV = dict(os.environ, LIBPY_ROOT=str(LIBPY_ROOT), PYTHONPATH=f"{LIBPY_ROOT}:{ROOT / 'tools'}")


def run(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, env=ENV, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError(
            f"Command failed (rc={r.returncode}): {' '.join(map(str, cmd))}\n"
            f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
        )
    return r


def check_triplet():
    r_dm = run([str(ASTIR), "-dumpmachine"])
    assert r_dm.stdout.strip() == "py313-cpython-libpy", f"Unexpected -dumpmachine: {r_dm.stdout!r}"
    r_v = run([str(ASTIR), "-v"])
    assert "py313-cpython-libpy" in r_v.stdout, f"Unexpected -v: {r_v.stdout!r}"
    print("PASS Test 1: triplet py313-cpython-libpy in -dumpmachine and -v")


def check_flag_matrix(tmp: Path):
    # Compile a tiny program that returns __FLT_EVAL_METHOD__ and also exercises a local var (for stack-mirror check)
    src = tmp / "flag_probe.c"
    src.write_text(
        "static void inc(int *p) { *p = *p + 1; }\n"
        "int use_mirror(int a) { int x = a; inc(&x); return x + x; }\n"
        "float f_chain(float a, float b, float c) { return (a + b) * c; }\n"
        "int main(void) { return __FLT_EVAL_METHOD__; }\n"
    )

    # (flags, expected_flt_eval_method, expect_fast_float_ir, expect_stack_mirror_ir)
    cases = [
        (["-O0"], 0, False, False),
        (["-O1"], 1, True, True),
        (["-O2"], 1, True, True),
        (["-Os"], 1, True, True),
        (["-O1", "-fno-fast-float"], 0, False, True),
        (["-fno-fast-float", "-O1"], 0, False, True),
        (["-O1", "-fno-astir-stack-mirror"], 1, True, False),
        (["-fno-astir-stack-mirror", "-O1"], 1, True, False),
        (["-O1", "-fstrict-float"], 0, False, True),
        (["-fstrict-float", "-O1"], 0, False, True),
        (["-ffast-float", "-fstrict-float"], 0, False, False),
        (["-fstrict-float", "-ffast-float"], 0, False, False),
        (["-O0", "-ffast-float"], 1, True, False),
        (["-O0", "-fastir-stack-mirror"], 0, False, True),
        (["-O1", "-fno-fast-float", "-fno-astir-stack-mirror"], 0, False, False),
    ]

    for idx, (flags, exp_eval, exp_ff, exp_sm) in enumerate(cases):
        elf = tmp / f"probe_{idx}.elf"
        run([str(ASTIR), "-fno-astir-inline", *flags, str(src), "-o", str(elf)], cwd=ROOT)
        rr = run([sys.executable, str(ELF_RUN), str(elf)], cwd=ROOT, check=False)
        assert rr.returncode == exp_eval, (
            f"flags={flags}: __FLT_EVAL_METHOD__ returned {rr.returncode}, expected {exp_eval}"
        )
        # Inspect materialized Python source inside .pycode section
        raw = elf.read_bytes().decode("latin-1")
        # Under fast-float, f_chain does not wrap intermediate (a + b) in f32(...)
        has_mid_f32 = "f32((" in raw or "f32(f32(" in raw
        if exp_ff:
            assert not has_mid_f32, f"flags={flags}: unexpected intermediate f32() under fast-float"
        # Under stack-mirror, `return x + x` uses mirrored local directly (no `ld_i32(_af + 0) + ld_i32(_af + 0)`)
        has_double_ld = "ld_i32(_af + 0) + ld_i32(_af + 0)" in raw
        has_mirror_opt = not has_double_ld
        assert has_mirror_opt == exp_sm, (
            f"flags={flags}: stack-mirror active={has_mirror_opt}, expected={exp_sm}"
        )

    print(f"PASS Test 2: {len(cases)} flag-order / -O1 / __FLT_EVAL_METHOD__ / stack-mirror combinations verified")


def check_ldouble_headers(tmp: Path):
    src = tmp / "ldbl_astir.c"
    src.write_text(
        "#include <float.h>\n"
        "#if __SIZEOF_LONG_DOUBLE__ != 8\n#error __SIZEOF_LONG_DOUBLE__\n#endif\n"
        "#if LDBL_MANT_DIG != 53 || __LDBL_MANT_DIG__ != 53\n#error LDBL_MANT_DIG\n#endif\n"
        "#if LDBL_DIG != 15 || __LDBL_DIG__ != 15\n#error LDBL_DIG\n#endif\n"
        "int main(void) { return sizeof(long double) == 8 ? 0 : 1; }\n"
    )
    elf = tmp / "ldbl_astir.elf"
    run([str(ASTIR), "-O1", "-Werror=implicit-function-declaration", "-nostdinc", f"-I{ROOT / 'include'}", f"-I{LIBPY_INC}", str(src), "-o", str(elf)], cwd=ROOT)
    rr = run([sys.executable, str(ELF_RUN), str(elf)], cwd=ROOT)
    assert rr.returncode == 0
    # Verify pccir-tcc host also defines __SIZEOF_LONG_DOUBLE__ == 8 and <float.h> LDBL_* == double
    pccir_o = tmp / "ldbl_pccir.o"
    run([str(ROOT / "pccir-tcc"), "-c", "-nostdinc", f"-I{ROOT / 'include'}", f"-I{LIBPY_INC}", str(src), "-o", str(pccir_o)], cwd=ROOT)
    print("PASS Test 3: astir-tcc & pccir-tcc __SIZEOF_LONG_DOUBLE__ == 8 and <float.h> LDBL_* == double")


def check_longjmp_compile_errors(tmp: Path):
    # Build a self-hosted astir-tcc (-O1) and verify all error paths return cleanly without Traceback
    s1_elf = tmp / "astir_self.elf"
    run([
        str(ASTIR), "-O1", "-Werror=implicit-function-declaration", "-static", "-nostdinc",
        f"-I{LIBPY_INC}", f"-I{ROOT / 'include'}", f"-I{ROOT}",
        "-DTCC_TARGET_ASTIR", str(ROOT / "tcc.c"), "-o", str(s1_elf),
    ], cwd=ROOT)

    def run_self(args):
        return run([sys.executable, str(ELF_RUN), str(s1_elf), *args], cwd=tmp, check=False)

    # 4a. Single compile error
    e1 = tmp / "e1.c"
    e1.write_text("int main(){ return x; }\n")
    r1 = run_self([str(e1), "-o", str(tmp / "e1.elf")])
    assert r1.returncode == 1, f"e1 expected rc=1, got {r1.returncode}"
    assert "error:" in r1.stderr and "Traceback" not in r1.stderr and "LongJmp" not in r1.stderr, r1.stderr

    # 4b. Syntax error
    e2 = tmp / "e2.c"
    e2.write_text("int main( { return 0; }\n")
    r2 = run_self([str(e2), "-o", str(tmp / "e2.elf")])
    assert r2.returncode == 1 and "error:" in r2.stderr and "Traceback" not in r2.stderr, r2.stderr

    # 4c. #include error
    e3 = tmp / "e3.c"
    e3.write_text('#include "definitely_missing_header_12345.h"\nint main(){ return 0; }\n')
    r3 = run_self([str(e3), "-o", str(tmp / "e3.elf")])
    assert r3.returncode == 1 and "error:" in r3.stderr and "Traceback" not in r3.stderr, r3.stderr

    # 4d. -Werror vs plain warning
    w1 = tmp / "w1.c"
    w1.write_text("#warning test_warn\nint main(){ return 0; }\n")
    rw_err = run_self(["-Werror", str(w1), "-o", str(tmp / "w1_err.elf")])
    assert rw_err.returncode == 1 and "error:" in rw_err.stderr and "Traceback" not in rw_err.stderr, rw_err.stderr
    rw_ok = run_self([str(w1), "-o", str(tmp / "w1_ok.elf")])
    assert rw_ok.returncode == 0 and "warning:" in rw_ok.stderr, rw_ok.stderr

    # 4e. libtcc API (tcc_compile_string error -> -1, tcc_delete, then valid compile -> 0)
    lt_c = tmp / "libtcc_err.c"
    lt_c.write_text(
        '#include <stdio.h>\n'
        '#include "libtcc.h"\n'
        'int main(void) {\n'
        '    TCCState *s = tcc_new();\n'
        '    if (!s) return 2;\n'
        '    tcc_set_output_type(s, TCC_OUTPUT_OBJ);\n'
        '    int r1 = tcc_compile_string(s, "int f(){ return nope; }\\n");\n'
        '    tcc_delete(s);\n'
        '    TCCState *s2 = tcc_new();\n'
        '    tcc_set_output_type(s2, TCC_OUTPUT_OBJ);\n'
        '    int r2 = tcc_compile_string(s2, "int f(){ return 7; }\\n");\n'
        '    tcc_delete(s2);\n'
        '    return (r1 == -1 && r2 == 0) ? 0 : 1;\n'
        '}\n'
    )
    lt_o = tmp / "libtcc_err.o"
    core_o = tmp / "libtcc_core.o"
    lt_elf = tmp / "libtcc_err.elf"
    run([str(ASTIR), "-O1", "-nostdinc", f"-I{LIBPY_INC}", f"-I{ROOT / 'include'}", f"-I{ROOT}", "-c", str(lt_c), "-o", str(lt_o)], cwd=ROOT)
    run([str(ASTIR), "-O1", "-nostdinc", f"-I{LIBPY_INC}", f"-I{ROOT / 'include'}", f"-I{ROOT}", "-DTCC_TARGET_ASTIR", "-c", str(ROOT / "libtcc.c"), "-o", str(core_o)], cwd=ROOT)
    run([str(ASTIR), "-static", str(lt_o), str(core_o), "-o", str(lt_elf)], cwd=ROOT)
    r_lt = run([sys.executable, str(ELF_RUN), str(lt_elf)], cwd=ROOT, check=False)
    assert r_lt.returncode == 0 and "Traceback" not in r_lt.stderr and "LongJmp" not in r_lt.stderr, (
        f"libtcc API test failed rc={r_lt.returncode}: {r_lt.stderr}"
    )
    print("PASS Test 4: LongJmp compile errors (single, syntax, #include, -Werror, libtcc API) all clean")


def main():
    check_triplet()
    with tempfile.TemporaryDirectory(prefix="o1_triplet_lj_") as td:
        tmp = Path(td)
        check_flag_matrix(tmp)
        check_ldouble_headers(tmp)
        check_longjmp_compile_errors(tmp)
        # Test 5: pccir-tcc compiles tcc.c with -Werror=implicit-function-declaration;
        # default astir-tcc still warns (does not error) on user code implicit declarations.
        r_pcc = run([
            str(ROOT / "pccir-tcc"), "-Werror=implicit-function-declaration", "-nostdinc",
            f"-I{LIBPY_INC}", f"-I{ROOT / 'include'}", f"-I{ROOT}",
            "-DTCC_TARGET_ASTIR", "-c", str(ROOT / "tcc.c"), "-o", str(tmp / "pcc_tcc.o"),
        ], cwd=ROOT)
        assert "implicit declaration" not in r_pcc.stderr, r_pcc.stderr
        imp_c = tmp / "imp_user.c"
        imp_c.write_text("int main(void) { return undeclared_fn(); }\n")
        r_warn = run([str(ASTIR), "-c", str(imp_c), "-o", str(tmp / "imp_user.o")], cwd=tmp)
        assert "implicit declaration of function 'undeclared_fn'" in r_warn.stderr, r_warn.stderr
        r_err = run(
            [str(ASTIR), "-Werror=implicit-function-declaration", "-c", str(imp_c), "-o", str(tmp / "imp_err.o")],
            cwd=tmp, check=False,
        )
        assert r_err.returncode != 0 and "error: implicit declaration" in r_err.stderr, r_err.stderr
        print("PASS Test 5: zero implicit declarations (astir-tcc & pccir-tcc), default user warn preserved")


if __name__ == "__main__":
    main()
