#!/usr/bin/env python3
"""Regression tests for §1 (static symbol collisions in PCCIR & ASTIR) and §5 (implicit libpy_c without -B)."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PCCIR = ROOT / "pccir-tcc"
ASTIR = ROOT / "astir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
LIBPY_ROOT = Path(os.environ.get("LIBPY_ROOT", str(ROOT.parent / "libpy_repo"))).resolve()
ENV = dict(os.environ, LIBPY_ROOT=str(LIBPY_ROOT), PYTHONPATH=f"{LIBPY_ROOT}:{ROOT / 'tools'}")


def run_cmd(cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, env=ENV, capture_output=True, text=True)


def run_gcc(srcs, tmp):
    exe = tmp / "g.out"
    r = run_cmd(["gcc", "-w", "-O0", *[str(s) for s in srcs], "-o", str(exe)])
    assert r.returncode == 0, f"gcc compile failed: {r.stderr}"
    r = run_cmd([str(exe)])
    return r.returncode, r.stdout


def run_pccir(srcs, tmp):
    objs = []
    for i, s in enumerate(srcs):
        o = tmp / f"p_{i}.o"
        r = run_cmd([str(PCCIR), "-w", "-c", str(s), "-o", str(o)])
        assert r.returncode == 0, f"pccir compile failed: {r.stderr}"
        objs.append(o)
    if len(objs) == 1:
        target = objs[0]
        py_code = f"import pccir_to_py; open({str(tmp/'p.py')!r}, 'w').write(pccir_to_py.materialize_file({str(target)!r}))"
    else:
        exe = tmp / "p.elf"
        r = run_cmd([str(PCCIR), "-w", *[str(o) for o in objs], "-o", str(exe)])
        assert r.returncode == 0, f"pccir link failed: {r.stderr}"
        py_code = f"import pccir_to_py; open({str(tmp/'p.py')!r}, 'w').write(pccir_to_py.materialize_file({str(exe)!r}))"
    r = run_cmd([sys.executable, "-c", py_code])
    assert r.returncode == 0, f"pccir materialize failed: {r.stderr}"
    r = run_cmd([sys.executable, str(tmp / "p.py")])
    return r.returncode, r.stdout


def run_astir(srcs, tmp, cwd=None):
    if len(srcs) == 1:
        exe = tmp / "a.elf"
        r = run_cmd([str(ASTIR), "-w", str(srcs[0]), "-o", str(exe)], cwd=cwd)
        assert r.returncode == 0, f"astir compile failed: {r.stderr}"
    else:
        objs = []
        for i, s in enumerate(srcs):
            o = tmp / f"a_{i}.o"
            r = run_cmd([str(ASTIR), "-w", "-c", str(s), "-o", str(o)], cwd=cwd)
            assert r.returncode == 0, f"astir -c failed: {r.stderr}"
            objs.append(o)
        exe = tmp / "a.elf"
        r = run_cmd([str(ASTIR), "-w", *[str(o) for o in objs], "-o", str(exe)], cwd=cwd)
        assert r.returncode == 0, f"astir link failed: {r.stderr}"
    r = run_cmd([sys.executable, str(ELF_RUN), str(exe)], cwd=cwd)
    assert not r.stderr.strip(), f"astir runtime stderr: {r.stderr}"
    return r.returncode, r.stdout


def test_different_functions():
    """Bugreport §1 exact repro: same-named static locals in f() and g()."""
    code = """
static int f(int j) { static signed char v[3] = {0, 1, -1}; return v[j]; }
static int g(int j) { static unsigned char v[3] = {10, 20, 30}; return v[j]; }
int main(void) {
    return (f(0) + f(1) + f(2)) * 10 + g(0) + g(1) + g(2) + 60;
}
"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        s = tmp / "t1.c"
        s.write_text(code)
        grc, _ = run_gcc([s], tmp)
        prc, _ = run_pccir([s], tmp)
        arc, _ = run_astir([s], tmp)
        assert grc == 120, f"expected gcc=120, got {grc}"
        assert prc == grc, f"PCCIR mismatch: {prc} != {grc}"
        assert arc == grc, f"ASTIR mismatch: {arc} != {grc}"
    print("PASS test_different_functions (120)")


def test_different_blocks_and_file_scope():
    """Same-named static locals in different blocks of one function + file-scope static."""
    code = """
static int v = 100;
static int compute(void) {
    int sum = v;
    {
        static int v = 10;
        v += 1;
        sum += v;
    }
    {
        static int v = 20;
        v += 2;
        sum += v;
    }
    return sum;
}
int main(void) {
    int a = compute(); /* 100 + 11 + 22 = 133 */
    int b = compute(); /* 100 + 12 + 24 = 136 */
    return (a + b) & 0xff; /* 269 & 0xff = 13 */
}
"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        s = tmp / "t2.c"
        s.write_text(code)
        grc, _ = run_gcc([s], tmp)
        prc, _ = run_pccir([s], tmp)
        arc, _ = run_astir([s], tmp)
        assert prc == grc, f"PCCIR mismatch: {prc} != {grc}"
        assert arc == grc, f"ASTIR mismatch: {arc} != {grc}"
    print(f"PASS test_different_blocks_and_file_scope ({grc})")


def test_two_translation_units():
    """Same-named file-scope static variables and static functions in two .c TUs linked together."""
    tu_a = """
static int counter = 10;
static int helper(void) {
    static int local = 3;
    local += 1;
    return counter + local;
}
int from_a(void) { return helper(); }
"""
    tu_b = """
static int counter = 50;
static int helper(void) {
    static int local = 7;
    local += 2;
    return counter + local;
}
int from_a(void);
int main(void) {
    return (from_a() + helper() + from_a() + helper()) & 0xff;
}
"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sa = tmp / "tu_a.c"
        sb = tmp / "tu_b.c"
        sa.write_text(tu_a)
        sb.write_text(tu_b)
        grc, _ = run_gcc([sa, sb], tmp)
        prc, _ = run_pccir([sa, sb], tmp)
        arc, _ = run_astir([sa, sb], tmp)
        assert prc == grc, f"PCCIR multi-TU mismatch: {prc} != {grc}"
        assert arc == grc, f"ASTIR multi-TU mismatch: {arc} != {grc}"
    print(f"PASS test_two_translation_units ({grc})")


def test_astir_implicit_libpy_c_from_other_cwd():
    """§5: astir-tcc invoked from another directory without -B must locate libpy_c.so relative to exe."""
    code = """
int printf(const char *fmt, ...);
int main(void) {
    printf("hello %d\\n", 42);
    return 0;
}
"""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        s = tmp / "p.c"
        s.write_text(code)
        rc, out = run_astir([s], tmp, cwd=tmp)
        assert rc == 0, f"rc={rc}"
        assert out.strip() == "hello 42", f"unexpected stdout: {out!r}"
    print("PASS test_astir_implicit_libpy_c_from_other_cwd")


if __name__ == "__main__":
    test_different_functions()
    test_different_blocks_and_file_scope()
    test_two_translation_units()
    test_astir_implicit_libpy_c_from_other_cwd()
    print("ALL STATIC COLLISION & IMPLICIT LIBPY_C TESTS PASSED")
