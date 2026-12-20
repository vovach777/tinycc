#!/usr/bin/env python3
"""Self-hosting gate for astir-tcc compiled by astir-tcc running in Python:
  Default (fast, ~2s, in `make test`):
    Stage 0 (native astir-tcc) compiles & links tcc.c (-DTCC_TARGET_ASTIR) -> astir_s1.elf.
    Stage 1 (elf_run.py astir_s1.elf) compiles & links hello.c -> hello_s1.o, hello_s1.elf;
    verifies hello_s1.o == hello_nat.o and hello_s1.elf == hello_nat.elf byte-for-byte,
    and runs hello_s1.elf (rc=42).
  With `--full` (`make test-self-host`, ~3.5m):
    Also runs Stage 2 (elf_run.py astir_s1.elf compiles & links tcc.c -> astir_s2.o, astir_s2.elf)
    and verifies Stage 1 == Stage 2 byte-for-byte fixed point for both .o and .elf.
"""
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASTIR = ROOT / "astir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
LIBPY_ROOT = Path(os.environ.get("LIBPY_ROOT", str(ROOT.parent / "libpy_repo"))).resolve()
ENV = dict(os.environ, LIBPY_ROOT=str(LIBPY_ROOT), PYTHONPATH=f"{LIBPY_ROOT}:{ROOT / 'tools'}")

SELF_CFLAGS = [
    "-c",
    "-nostdinc",
    f"-I{ROOT}",
    f"-I{ROOT / 'include'}",
    f"-I{LIBPY_ROOT / 'libpy' / 'include'}",
    "-DONE_SOURCE=1",
    "-DCONFIG_TCC_STATIC",
    "-DCONFIG_TCC_BACKTRACE=0",
    "-DCONFIG_TCC_BCHECK=0",
    "-DCONFIG_TCC_SEMLOCK=0",
    "-DTCC_TARGET_ASTIR",
]


def run_cmd(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, env=ENV, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError(
            f"Command failed (rc={r.returncode}): {' '.join(map(str, cmd))}\n"
            f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
        )
    return r


def md5_file(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


def main():
    full_bootstrap = "--full" in sys.argv[1:]
    with tempfile.TemporaryDirectory(prefix="astir_self_host_") as td:
        tmp = Path(td)

        # Stage 0 -> Stage 1 (native astir-tcc compiles & links itself)
        t0 = time.monotonic()
        s1_o = tmp / "astir_s1.o"
        s1_elf = tmp / "astir_s1.elf"
        run_cmd([str(ASTIR), *SELF_CFLAGS, str(ROOT / "tcc.c"), "-o", str(s1_o)], cwd=ROOT)
        run_cmd([str(ASTIR), str(s1_o), "-o", str(s1_elf)], cwd=ROOT)
        t_s1 = time.monotonic() - t0
        print(
            f"Stage 1 built: s1.o={s1_o.stat().st_size} B ({md5_file(s1_o)}), "
            f"s1.elf={s1_elf.stat().st_size} B ({md5_file(s1_elf)}) in {t_s1:.2f}s"
        )

        # Stage 1 compiles & links hello.c -> byte-for-byte identical .o & .elf, rc=42
        hello_c = tmp / "hello.c"
        hello_c.write_text("int main(void) { return 42; }\n")
        hello_nat_o = tmp / "hello_nat.o"
        hello_nat_elf = tmp / "hello_nat.elf"
        hello_s1_o = tmp / "hello_s1.o"
        hello_s1_elf = tmp / "hello_s1.elf"

        run_cmd([str(ASTIR), "-c", str(hello_c), "-o", str(hello_nat_o)], cwd=ROOT)
        run_cmd([str(ASTIR), str(hello_nat_o), "-o", str(hello_nat_elf)], cwd=ROOT)

        t0 = time.monotonic()
        run_cmd([sys.executable, str(ELF_RUN), str(s1_elf), "-c", str(hello_c), "-o", str(hello_s1_o)], cwd=ROOT)
        run_cmd([sys.executable, str(ELF_RUN), str(s1_elf), str(hello_s1_o), "-o", str(hello_s1_elf)], cwd=ROOT)
        t_h = time.monotonic() - t0

        assert hello_nat_o.read_bytes() == hello_s1_o.read_bytes(), "Self-host hello.o mismatch!"
        assert hello_nat_elf.read_bytes() == hello_s1_elf.read_bytes(), "Self-host hello.elf mismatch!"
        r_run = run_cmd([sys.executable, str(ELF_RUN), str(hello_s1_elf)], cwd=ROOT, check=False)
        assert r_run.returncode == 42, f"hello_s1.elf returned {r_run.returncode}, expected 42"
        print(
            f"PASS Self-Host Stage 1 hello: .o ({hello_s1_o.stat().st_size} B) & "
            f".elf ({hello_s1_elf.stat().st_size} B) byte-for-byte identical, rc=42 ({t_h:.2f}s)"
        )

        if full_bootstrap:
            # Stage 1 -> Stage 2: Python astir-tcc compiles & links itself -> fixed point!
            t0 = time.monotonic()
            s2_o = tmp / "astir_s2.o"
            s2_elf = tmp / "astir_s2.elf"
            run_cmd([sys.executable, str(ELF_RUN), str(s1_elf), *SELF_CFLAGS, str(ROOT / "tcc.c"), "-o", str(s2_o)], cwd=ROOT)
            run_cmd([sys.executable, str(ELF_RUN), str(s1_elf), str(s2_o), "-o", str(s2_elf)], cwd=ROOT)
            t_s2 = time.monotonic() - t0

            assert s1_o.read_bytes() == s2_o.read_bytes(), (
                f"Self-host Stage 2 .o mismatch: s1={md5_file(s1_o)} != s2={md5_file(s2_o)}"
            )
            assert s1_elf.read_bytes() == s2_elf.read_bytes(), (
                f"Self-host Stage 2 .elf mismatch: s1={md5_file(s1_elf)} != s2={md5_file(s2_elf)}"
            )
            print(
                f"PASS Self-Host Stage 2 FIXED POINT: "
                f"s1.o == s2.o ({s2_o.stat().st_size} B, md5={md5_file(s2_o)}) & "
                f"s1.elf == s2.elf ({s2_elf.stat().st_size} B, md5={md5_file(s2_elf)}) in {t_s2:.2f}s"
            )


if __name__ == "__main__":
    main()
