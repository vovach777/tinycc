#!/usr/bin/env python3
"""Byte-for-byte test for ASTIR variadic printf/sprintf/fprintf/snprintf
(ASTIR == PCCIR == gcc) and main(argc, argv[, envp]) in elf_run.py."""

import os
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
LIBPY_ROOT = Path(os.environ["LIBPY_ROOT"]) if os.environ.get("LIBPY_ROOT") else ROOT.parent / "libpy_repo"
TCC_INC = ROOT / "include"
LIBPY_INC = LIBPY_ROOT / "libpy" / "include"


def run_gcc(src: str, td: Path, name: str, args=None):
    cfile = td / f"{name}_gcc.c"
    exe = td / f"{name}_gcc.bin"
    cfile.write_text(src, encoding="utf-8")
    r = subprocess.run(["cc", "-O0", "-w", str(cfile), "-o", str(exe)], capture_output=True, text=True)
    assert r.returncode == 0, f"gcc compile failed for {name}: {r.stderr}"
    run = subprocess.run([str(exe)] + (args or []), capture_output=True, timeout=5)
    return run.returncode, run.stdout


def run_astir(src: str, td: Path, name: str, args=None):
    cfile = td / f"{name}_astir.c"
    exe = td / f"{name}_astir.elf"
    cfile.write_text(src, encoding="utf-8")
    r = subprocess.run(
        [str(ASTIR_TCC), "-nostdinc", f"-I{TCC_INC}", f"-I{LIBPY_INC}", str(cfile), "-o", str(exe)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, f"astir-tcc compile failed for {name}: {r.stderr}"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(LIBPY_ROOT.resolve()) + os.pathsep + str(ROOT / "tools")
    run = subprocess.run(
        [sys.executable, str(ELF_RUN), str(exe)] + (args or []),
        capture_output=True, timeout=5, env=env,
    )
    assert not run.stderr.strip(), f"astir stderr for {name}: {run.stderr.decode('utf-8', 'replace')}"
    return run.returncode, run.stdout


def run_pccir(src: str, td: Path, name: str, args=None):
    cfile = td / f"{name}_pccir.c"
    obj = td / f"{name}_pccir.o"
    py = td / f"{name}_pccir.py"
    cfile.write_text(src, encoding="utf-8")
    r = subprocess.run(
        [str(PCCIR_TCC), "-nostdinc", f"-I{TCC_INC}", f"-I{LIBPY_INC}", "-c", str(cfile), "-o", str(obj)],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, f"pccir-tcc compile failed for {name}: {r.stderr}"
    py_src = pccir_to_py.materialize_file(str(obj))
    py.write_text(py_src, encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(LIBPY_ROOT.resolve()) + os.pathsep + str(ROOT / "tools")
    run = subprocess.run(
        [sys.executable, str(py)] + (args or []),
        capture_output=True, timeout=5, env=env,
    )
    assert not run.stderr.strip(), f"pccir stderr for {name}: {run.stderr.decode('utf-8', 'replace')}"
    return run.returncode, run.stdout


PRINTF_SRC = r"""
#include <stdio.h>

static char buf[256];
static char sbuf[32];

int main(void) {
    int n1 = printf("int:%d %+d %05d %-5d\n", -42, 7, 13, 9);
    printf("uint:%u hex:%x %X %#x\n", 3000000000u, 0xdeadbeefu, 0xCAFEu, 0x2au);
    printf("long:%ld llong:%lld ull:%llu\n", -123456789012L, -9000000000000000000LL, 18000000000000000000ULL);
    printf("str:%s %.3s %8s %-8s\n", "hello", "abcdef", "hi", "lo");
    printf("chr:%c %3c pct:%%\n", 'A', 'Z');
    printf("star:%*d %.*s %*.*f\n", 6, 42, 4, "world!", 8, 2, 3.14159);
    printf("flt:%f %.2f %.4e %.4g\n", 12.5, -0.25, 1234.5, 0.00125);
    long double ld = 2.5L;
    printf("ldbl:%.2f %.2Lf\n", (double)ld, ld);

    int n2 = sprintf(buf, "sp:%d:%s:%x", 99, "ok", 255);
    printf("sprintf(%d)=[%s]\n", n2, buf);

    int n3 = snprintf(sbuf, 8, "0123456789abcdef");
    printf("snprintf(%d)=[%s]\n", n3, sbuf);

    int n4 = fprintf(stdout, "fp:%d:%d\n", n1, n2);
    printf("n4=%d\n", n4);
    return 0;
}
"""

PTR_SRC = r"""
#include <stdio.h>
int main(void) {
    void *p = (void *)0x1234;
    printf("p=%p\n", p);
    return 0;
}
"""

MAIN_0_SRC = r"""
#include <stdio.h>
int main(void) {
    printf("noargs\n");
    return 7;
}
"""

MAIN_2_SRC = r"""
#include <stdio.h>
int main(int argc, char **argv) {
    int i;
    printf("argc=%d\n", argc);
    for (i = 1; i < argc; i++) {
        printf("arg[%d]=%s\n", i, argv[i]);
    }
    return argc;
}
"""

MAIN_3_SRC = r"""
#include <stdio.h>
int main(int argc, char **argv, char **envp) {
    printf("argc=%d arg1=%s env_ok=%d\n", argc, argc > 1 ? argv[1] : "", envp == 0 || envp != 0);
    return argc + 10;
}
"""


def main() -> int:
    with tempfile.TemporaryDirectory() as td_str:
        td = Path(td_str)

        # 1. Byte-for-byte printf/sprintf/snprintf/fprintf (ASTIR == PCCIR == gcc)
        rc_g, out_g = run_gcc(PRINTF_SRC, td, "printf_all")
        rc_a, out_a = run_astir(PRINTF_SRC, td, "printf_all")
        rc_p, out_p = run_pccir(PRINTF_SRC, td, "printf_all")
        assert rc_a == rc_p == rc_g == 0, f"rc mismatch: gcc={rc_g} astir={rc_a} pccir={rc_p}"
        assert out_a == out_p, f"ASTIR != PCCIR:\nASTIR: {out_a!r}\nPCCIR: {out_p!r}"
        assert out_a == out_g, f"ASTIR != gcc:\nASTIR: {out_a!r}\nGCC:   {out_g!r}"
        print(f"  PASS printf_all byte-for-byte ({len(out_a)} B, ASTIR == PCCIR == gcc)")

        # 2. %p formatting (ASTIR == PCCIR == gcc for non-null fixed address)
        rc_g, out_g = run_gcc(PTR_SRC, td, "printf_ptr")
        rc_a, out_a = run_astir(PTR_SRC, td, "printf_ptr")
        rc_p, out_p = run_pccir(PTR_SRC, td, "printf_ptr")
        assert rc_a == rc_p == rc_g == 0
        assert out_a == out_p == out_g, f"%p mismatch: gcc={out_g!r} astir={out_a!r} pccir={out_p!r}"
        print(f"  PASS printf_ptr byte-for-byte ({out_a.decode().strip()!r}, ASTIR == PCCIR == gcc)")

        # 3. main()
        rc_g, out_g = run_gcc(MAIN_0_SRC, td, "main0")
        rc_a, out_a = run_astir(MAIN_0_SRC, td, "main0")
        rc_p, out_p = run_pccir(MAIN_0_SRC, td, "main0")
        assert (rc_a, out_a) == (rc_p, out_p) == (rc_g, out_g) == (7, b"noargs\n")
        print("  PASS main() (rc=7, ASTIR == PCCIR == gcc)")

        # 4. main(argc, argv)
        cli = ["alpha", "beta", "42"]
        rc_g, out_g = run_gcc(MAIN_2_SRC, td, "main2", cli)
        rc_a, out_a = run_astir(MAIN_2_SRC, td, "main2", cli)
        rc_p, out_p = run_pccir(MAIN_2_SRC, td, "main2", cli)
        assert (rc_a, out_a) == (rc_p, out_p) == (rc_g, out_g), f"main2 mismatch: g={(rc_g,out_g)} a={(rc_a,out_a)} p={(rc_p,out_p)}"
        print(f"  PASS main(argc, argv) (rc={rc_a}, ASTIR == PCCIR == gcc)")

        # 5. main(argc, argv, envp)
        cli3 = ["hello"]
        rc_g, out_g = run_gcc(MAIN_3_SRC, td, "main3", cli3)
        rc_a, out_a = run_astir(MAIN_3_SRC, td, "main3", cli3)
        rc_p, out_p = run_pccir(MAIN_3_SRC, td, "main3", cli3)
        assert (rc_a, out_a) == (rc_p, out_p) == (rc_g, out_g), f"main3 mismatch: g={(rc_g,out_g)} a={(rc_a,out_a)} p={(rc_p,out_p)}"
        print(f"  PASS main(argc, argv, envp) (rc={rc_a}, ASTIR == PCCIR == gcc)")

    print("test_astir_printf_main: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
