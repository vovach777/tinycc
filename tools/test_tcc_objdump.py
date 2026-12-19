#!/usr/bin/env python3
"""Tests for tools/tcc_objdump.py (interleaved C + Python + CPython bytecode listings)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)

import tcc_ar
import tcc_objdump

ASTIR_TCC = os.path.join(ROOT, "astir-tcc")
PCCIR_TCC = os.path.join(ROOT, "pccir-tcc")

HDR = """\
static inline int sq(int x) {
    int y = x * x;
    return y;
}
"""

SRC = """\
#include "math_h.h"
int main(void) {
    int a = 6;
    int b = sq(a);
    return b + 6;
}
"""

LIB_A = """\
int double_it(int x) {
    return x * 2;
}
"""


def run_cmd(cmd: list[str], cwd: str) -> subprocess.CompletedProcess:
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Failed: {' '.join(cmd)}\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}")
    return res


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="tcc_objdump_") as tmp:
        open(os.path.join(tmp, "math_h.h"), "w").write(HDR)
        open(os.path.join(tmp, "demo.c"), "w").write(SRC)
        open(os.path.join(tmp, "lib_a.c"), "w").write(LIB_A)

        # 1. ASTIR -g -> ELF -> -S --py
        run_cmd([ASTIR_TCC, "-g", "demo.c", "-o", "demo_air.elf"], cwd=tmp)
        out_air = tcc_objdump.dump_file(
            os.path.join(tmp, "demo_air.elf"),
            show_source=True,
            show_py=True,
        )
        assert "sq> (math_h.h:1" in out_air, out_air
        assert "math_h.h:2:      int y = x * x;" in out_air, out_air
        assert "; py: y = i32(" in out_air and "x" in out_air, out_air
        assert "BINARY_OP" in out_air, out_air
        assert "<main> (demo.c:2" in out_air, out_air
        assert "demo.c:4:      int b = sq(a);" in out_air, out_air
        assert "sq(a)" in out_air, out_air

        # 2. PCCIR -g -> ELF -> -S --py and -t (syms)
        run_cmd([PCCIR_TCC, "-g", "demo.c", "-o", "demo_pir.elf"], cwd=tmp)
        out_pir = tcc_objdump.dump_file(
            os.path.join(tmp, "demo_pir.elf"),
            show_source=True,
            show_py=True,
        )
        assert "math_h.h:2:      int y = x * x;" in out_pir, out_pir
        assert "demo.c:4:      int b = sq(a);" in out_pir, out_pir
        assert "; py:" in out_pir, out_pir

        syms_pir = tcc_objdump.dump_file(
            os.path.join(tmp, "demo_pir.elf"),
            syms_only=True,
        )
        assert "_main" in syms_pir and "demo.c:2" in syms_pir, syms_pir
        assert "math_h.h:1" in syms_pir, syms_pir

        # 3. Static archive .a with PCCIR .o -> direct disassembly without linking
        run_cmd([PCCIR_TCC, "-g", "-c", "lib_a.c", "-o", "lib_a.o"], cwd=tmp)
        ar_path = os.path.join(tmp, "liba.a")
        tcc_ar.main(["rcs", ar_path, os.path.join(tmp, "lib_a.o")])
        out_ar = tcc_objdump.dump_file(ar_path, show_source=True, show_py=True, func_filters=["double_it"])
        assert "liba.a(lib_a.o)" in out_ar, out_ar
        assert "lib_a.c:2:      return x * 2;" in out_ar, out_ar
        assert "; py:" in out_ar, out_ar

        # 4. CLI smoke test
        cli = run_cmd(
            [sys.executable, os.path.join(TOOLS, "tcc_objdump.py"), "-S", "--py", "-f", "sq", "demo_air.elf"],
            cwd=tmp,
        )
        assert "sq>" in cli.stdout and "<main>" not in cli.stdout, cli.stdout

    print("test_tcc_objdump: ALL PASS")


if __name__ == "__main__":
    main()
