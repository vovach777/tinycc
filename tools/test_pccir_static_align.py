#!/usr/bin/env python3
"""Tests for Block C (C12): PCCIR static data base & per-object alignment (16, 64, 4096, 16384)."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PCCIR_TCC = ROOT / "pccir-tcc"
sys.path.insert(0, str(ROOT / "tools"))
import pccir_to_py  # noqa: E402


def main():
    code = r"""
    

    /* First static object with aligned(16) — previously placed at addr=8! */
    static unsigned char buf16[32] __attribute__((aligned(16))) = {1, 2, 3};
    static unsigned char small_pad[3] = {9, 8, 7};
    static unsigned char buf64[64] __attribute__((aligned(64))) = {4, 5, 6};
    static unsigned char buf4k[16] __attribute__((aligned(4096))) = {7, 8, 9};
    static unsigned char buf16k[16] __attribute__((aligned(16384))) = {10, 11, 12};

    int main(void) {
        if (((unsigned long)buf16 & 15) != 0) return 1;
        if (((unsigned long)buf64 & 63) != 0) return 2;
        if (((unsigned long)buf4k & 4095) != 0) return 3;
        if (((unsigned long)buf16k & 16383) != 0) return 4;
        if (buf16[0] != 1 || buf16[2] != 3) return 5;
        if (small_pad[0] != 9) return 6;
        if (buf64[0] != 4 || buf4k[0] != 7 || buf16k[0] != 10) return 7;
        return 42;
    }
    """
    with tempfile.TemporaryDirectory(prefix="test_c12_") as td:
        tmp = Path(td)
        src = tmp / "c12.c"
        obj = tmp / "c12.o"
        ppy = tmp / "c12.py"
        src.write_text(code, encoding="utf-8")
        r = subprocess.run([str(PCCIR_TCC), "-I", str(ROOT / "include"), "-c", str(src), "-o", str(obj)],
                           capture_output=True, text=True)
        assert r.returncode == 0, f"pccir-tcc failed:\n{r.stderr}"
        ppy.write_text(pccir_to_py.materialize_file(str(obj)), encoding="utf-8")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "tools") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        rr = subprocess.run([sys.executable, str(ppy)], capture_output=True, text=True, env=env)
        assert rr.returncode == 42, f"PCCIR c12 failed: rc={rr.returncode}\n{rr.stderr}"
    print("PASS C12: PCCIR static data aligned(16/64/4096/16384) verified")


if __name__ == "__main__":
    main()
