#!/usr/bin/env python3
"""Tests for Block D: D13 (ASTIR &local scalar via synthetic frame) and D14 (implicit libc linking)."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASTIR_TCC = ROOT / "astir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
PY = sys.executable

sys.path.insert(0, str(ROOT / "tools"))
import elf_ir  # noqa: E402
import elf_run as elf_run_mod  # noqa: E402


def run_elf(elf: Path) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "tools") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return subprocess.run([PY, str(ELF_RUN), str(elf)], capture_output=True, text=True, env=env)


def test_d13_local_addr(tmp: Path):
    code = r"""
    void add_to(int *p, int delta) {
        *p = *p + delta;
    }

    int check_same_ptr(int *a, int *b) {
        if (a != b) return 0;
        *a = *a + 10;
        *b = *b + 5;
        return 1;
    }

    void scale_double(double *dp) {
        *dp = *dp * 2.0 + 1.0;
    }

    int rec_sum(int n) {
        int acc = n;
        if (n <= 0) return 0;
        add_to(&acc, rec_sum(n - 1));
        return acc;
    }

    int take_param_addr(int p) {
        add_to(&p, 7);
        return p;
    }

    int main(void) {
        int x = 10;
        add_to(&x, 5);
        if (x != 15) return 1;

        /* f(&x, &x) must pass the exact same address */
        if (!check_same_ptr(&x, &x)) return 2;
        if (x != 30) return 3;

        /* double local &d */
        double d = 3.5;
        scale_double(&d);
        if (d != 8.0) return 4;

        /* recursion: sum(1..6) = 21 */
        if (rec_sum(6) != 21) return 5;

        /* parameter address taken */
        if (take_param_addr(35) != 42) return 6;

        return 42;
    }
    """
    src = tmp / "d13.c"
    elf = tmp / "d13.elf"
    src.write_text(code, encoding="utf-8")
    r_c = subprocess.run([str(ASTIR_TCC), "-nostdlib", str(src), "-o", str(elf)],
                         capture_output=True, text=True)
    assert r_c.returncode == 0, f"D13 compile failed:\n{r_c.stderr}"
    r_r = run_elf(elf)
    assert r_r.returncode == 42, f"D13 run failed: rc={r_r.returncode}\n{r_r.stderr}"
    print("PASS D13: f(&x), f(&x, &x), double &d, recursion, &param all passed")


def test_d14_implicit_libc(tmp: Path):
    # Ensure libpy_c.so and libpy_c.a exist
    assert (ROOT / "libpy_c.so").is_file(), "libpy_c.so not built"
    assert (ROOT / "libpy_c.a").is_file(), "libpy_c.a not built"

    code = r"""
    void *malloc(unsigned long n);
    void free(void *p);
    int main(void) {
        int *p = (int *)malloc(16);
        if (!p) return 1;
        p[0] = 20;
        p[1] = 22;
        int s = p[0] + p[1];
        free(p);
        return s;
    }
    """
    src = tmp / "d14.c"
    src.write_text(code, encoding="utf-8")

    # 1. Default dynamic link: implicit libpy_c.so (no -l flag!)
    elf_dyn = tmp / "d14_dyn.elf"
    r1 = subprocess.run([str(ASTIR_TCC), str(src), "-o", str(elf_dyn)],
                        capture_output=True, text=True)
    assert r1.returncode == 0, f"D14 dyn compile failed:\n{r1.stderr}"
    needed_dyn = elf_run_mod.read_dt_needed(elf_ir.read_elf64_sections(elf_dyn.read_bytes()))
    assert any("libpy_c.so" in n for n in needed_dyn), f"Expected libpy_c.so in DT_NEEDED, got {needed_dyn}"
    rr1 = run_elf(elf_dyn)
    assert rr1.returncode == 42, f"D14 dyn run failed: rc={rr1.returncode}\n{rr1.stderr}"

    # 2. -static: implicit libpy_c.a (no DT_NEEDED!)
    elf_st = tmp / "d14_static.elf"
    r2 = subprocess.run([str(ASTIR_TCC), "-static", str(src), "-o", str(elf_st)],
                        capture_output=True, text=True)
    assert r2.returncode == 0, f"D14 static compile failed:\n{r2.stderr}"
    needed_st = elf_run_mod.read_dt_needed(elf_ir.read_elf64_sections(elf_st.read_bytes()))
    assert needed_st == [], f"Expected no DT_NEEDED for -static, got {needed_st}"
    rr2 = run_elf(elf_st)
    assert rr2.returncode == 42, f"D14 static run failed: rc={rr2.returncode}\n{rr2.stderr}"

    # 3. -nostdlib: no implicit libc (malloc not linked -> NameError; pure crt0 still works)
    elf_ns = tmp / "d14_nostdlib.elf"
    r3 = subprocess.run([str(ASTIR_TCC), "-nostdlib", str(src), "-o", str(elf_ns)],
                        capture_output=True, text=True)
    assert r3.returncode == 0, f"D14 nostdlib compile failed:\n{r3.stderr}"
    needed_ns = elf_run_mod.read_dt_needed(elf_ir.read_elf64_sections(elf_ns.read_bytes()))
    assert needed_ns == [], f"Expected no DT_NEEDED for -nostdlib, got {needed_ns}"
    rr3 = run_elf(elf_ns)
    assert rr3.returncode != 0 and "NameError" in rr3.stderr, (
        f"Expected NameError for malloc under -nostdlib, got rc={rr3.returncode} stderr={rr3.stderr}"
    )

    # Pure crt0 program under -nostdlib still works
    src_pure = tmp / "d14_pure.c"
    elf_pure = tmp / "d14_pure.elf"
    src_pure.write_text("int main(void) { return 42; }\n", encoding="utf-8")
    r4 = subprocess.run([str(ASTIR_TCC), "-nostdlib", str(src_pure), "-o", str(elf_pure)],
                        capture_output=True, text=True)
    assert r4.returncode == 0
    rr4 = run_elf(elf_pure)
    assert rr4.returncode == 42

    print("PASS D14: implicit libpy_c.so (default), libpy_c.a (-static), disabled (-nostdlib), crt0 always up")


def main():
    with tempfile.TemporaryDirectory(prefix="test_d13_d14_") as td:
        tmp = Path(td)
        test_d13_local_addr(tmp)
        test_d14_implicit_libc(tmp)
    print("ALL test_runtime_d13_d14 PASSED")


if __name__ == "__main__":
    main()
