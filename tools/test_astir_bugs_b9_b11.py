#!/usr/bin/env python3
"""Tests for Block B ASTIR fixes: B9 (mutable static double), B10 (local static const), B11 (L.<N>, empty body, Python keywords)."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASTIR_TCC = ROOT / "astir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
PY = sys.executable


def run_astir(tmp: Path, name: str, code: str) -> subprocess.CompletedProcess:
    src = tmp / f"{name}.c"
    elf = tmp / f"{name}.elf"
    src.write_text(code, encoding="utf-8")
    r_c = subprocess.run([str(ASTIR_TCC), str(src), "-o", str(elf)],
                         capture_output=True, text=True)
    assert r_c.returncode == 0, f"ASTIR compile failed for {name}:\n{r_c.stderr}"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "tools") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return subprocess.run([PY, str(ELF_RUN), str(elf)],
                          capture_output=True, text=True, env=env)


def main():
    with tempfile.TemporaryDirectory(prefix="test_b9_b11_") as td:
        tmp = Path(td)

        # B9: mutable static double/float arrays must NOT be constant-folded to initial bytes
        r = run_astir(tmp, "b9_mutable_double", """
        static double d[2] = {1.5, 2.5};
        static float f[2] = {3.25f, 4.5f};
        int main(void) {
            if (d[0] != 1.5 || d[1] != 2.5) return 1;
            d[0] = 7.0;
            d[1] = -9.5;
            if (d[0] != 7.0 || d[1] != -9.5) return 2;
            if (f[0] != 3.25f || f[1] != 4.5f) return 3;
            f[0] = 11.25f;
            if (f[0] != 11.25f) return 4;
            return 42;
        }
        """)
        assert r.returncode == 42, f"B9 failed: rc={r.returncode}\n{r.stderr}"
        print("PASS B9: mutable static double/float not constant-folded")

        # B10: function-local static const in .data.ro materialized without NameError
        r = run_astir(tmp, "b10_local_static_const", """
        int f(void) {
            static const int x = 8;
            return *(const int *)&x;
        }
        int g(void) {
            static const double pi_approx = 3.5;
            return (int)(*(const double *)&pi_approx * 2.0);
        }
        int main(void) {
            return (f() == 8 && g() == 7) ? 42 : 1;
        }
        """)
        assert r.returncode == 42, f"B10 failed: rc={r.returncode}\n{r.stderr}"
        print("PASS B10: function-local static const materialized in .data.ro")

        # B11: L.<N> string literals, empty function bodies, and Python keywords as C identifiers
        r = run_astir(tmp, "b11_compile_blockers", """
        void empty_void(void) {}
        void empty_with_params(int in, int from) {}
        int kw_calc(int in, int from, int lambda) {
            int pass = in + from;
            int def = lambda;
            empty_void();
            empty_with_params(pass, def);
            return pass + def;
        }
        int main(void) {
            const char *s1 = "hello";
            const char *s2 = "world";
            if (s1[0] != 'h' || s1[4] != 'o') return 1;
            if (s2[0] != 'w' || s2[4] != 'd') return 2;
            return kw_calc(10, 20, 12);
        }
        """)
        assert r.returncode == 42, f"B11 failed: rc={r.returncode}\n{r.stderr}"
        print("PASS B11: L.<N> rodata labels, empty function body pass, Python keyword escaping")

    print("ALL test_astir_bugs_b9_b11 PASSED")


if __name__ == "__main__":
    main()
