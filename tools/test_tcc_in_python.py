#!/usr/bin/env python3
"""Gate test for TinyCC (astir-tcc-port) compiled by astir-tcc (-O1) running in Python:
  - Uses tinycc_port/configure to generate unified config.h (CONFIG_TRIPLET, CONFIG_OS_RELEASE,
    CONFIG_TCC_PREDEFS, CONFIG_TCC_BACKTRACE=0, CONFIG_TCC_BCHECK=0, CONFIG_TCC_SEMLOCK=0)
    plus ONE_SOURCE=1, CONFIG_TCC_STATIC=1, and TCC_USING_DOUBLE_FOR_LDOUBLE=1 (no manual -D).
  - Milestone 1: hello.c -> hello.o byte-for-byte identical to ordinary native tcc, links & runs (rc=42).
  - Milestone 1b: #include <stdio.h> works without extra -I flags.
  - Milestone 1c: TCC_USING_DOUBLE_FOR_LDOUBLE (sizeof(long double)==8, __SIZEOF_LONG_DOUBLE__==8,
    LDBL_MANT_DIG==53, <float.h> agrees with __LDBL_*__ predefined macros).
  - Milestone 2: tcc.c -> tcc.o byte-for-byte identical to ordinary native tcc.
  - Milestone 3: compile error returns rc=1 with clean diagnostic (no Python LongJmp traceback).
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASTIR = ROOT / "astir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
GEN_TCCDEFS = ROOT / "tools" / "gen_tccdefs.py"
LIBPY_ROOT = Path(os.environ.get("LIBPY_ROOT", str(ROOT.parent / "libpy_repo"))).resolve()
ENV = dict(os.environ, LIBPY_ROOT=str(LIBPY_ROOT), PYTHONPATH=f"{LIBPY_ROOT}:{ROOT / 'tools'}")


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


def prepare_port_sources(tmp: Path) -> Path:
    """Locate astir-tcc-port sources (env var, ../tinycc_port, or git archive)."""
    candidates = []
    if os.environ.get("TCC_PORT_DIR"):
        candidates.append(Path(os.environ["TCC_PORT_DIR"]).resolve())
    candidates.append((ROOT.parent / "tinycc_port").resolve())

    for cand in candidates:
        if (cand / "tcc.c").is_file() and (cand / "include" / "tccdefs.h").is_file():
            return cand

    # Fallback: export from git ref astir-tcc-port or origin/astir-tcc-port
    port_dir = tmp / "tcc_port_src"
    port_dir.mkdir(parents=True, exist_ok=True)
    for ref in ("astir-tcc-port", "origin/astir-tcc-port"):
        chk = run_cmd(["git", "rev-parse", "--verify", ref], cwd=ROOT, check=False)
        if chk.returncode == 0:
            tar_path = tmp / "port.tar"
            run_cmd(["git", "archive", "--format=tar", "-o", str(tar_path), ref], cwd=ROOT)
            shutil.unpack_archive(str(tar_path), str(port_dir))
            tar_path.unlink()
            return port_dir

    raise AssertionError(
        "astir-tcc-port sources not found (checked TCC_PORT_DIR, ../tinycc_port, "
        "and git refs astir-tcc-port / origin/astir-tcc-port)"
    )


def prepare_configured_tree(port_dir: Path, build_dir: Path, *, ldouble_as_double: bool) -> None:
    """Configure an out-of-tree build via tinycc_port/configure and generate tccdefs_.h."""
    build_dir.mkdir(parents=True, exist_ok=True)
    run_cmd([
        "sh", str(port_dir / "configure"),
        "--config-backtrace=no",
        "--config-bcheck=no",
        "--config-semlock=0",
        "--config-predefs=yes",
    ], cwd=build_dir)

    cfg = (build_dir / "config.h").read_text(encoding="utf-8")
    extra = [
        "\n/* Unified single-source static config (no manual -D flags) */",
        "#ifndef ONE_SOURCE",
        "#define ONE_SOURCE 1",
        "#endif",
        "#ifndef CONFIG_TCC_STATIC",
        "#define CONFIG_TCC_STATIC 1",
        "#endif",
    ]
    if ldouble_as_double:
        extra.append("#define TCC_USING_DOUBLE_FOR_LDOUBLE 1")
    (build_dir / "config.h").write_text(cfg + "\n".join(extra) + "\n", encoding="utf-8")

    run_cmd([
        sys.executable, str(GEN_TCCDEFS),
        str(port_dir / "include" / "tccdefs.h"),
        str(build_dir / "tccdefs_.h"),
    ])


def main():
    with tempfile.TemporaryDirectory(prefix="tcc_in_py_") as td:
        tmp = Path(td)
        port_dir = prepare_port_sources(tmp)

        # Configure two trees:
        #   - nat_cfg: ordinary native tcc (standard x86-64 long double)
        #   - py_cfg:  tcc-in-Python (TCC_USING_DOUBLE_FOR_LDOUBLE=1)
        nat_cfg = tmp / "nat_cfg"
        py_cfg = tmp / "py_cfg"
        prepare_configured_tree(port_dir, nat_cfg, ldouble_as_double=False)
        prepare_configured_tree(port_dir, py_cfg, ldouble_as_double=True)

        # 1. Build native tcc reference binaries (no manual -D flags):
        #    - tcc_native:      ordinary x86-64 native tcc (standard 80-bit long double)
        #    - tcc_native_ldbl: native tcc with TCC_USING_DOUBLE_FOR_LDOUBLE=1
        tcc_native = tmp / "tcc_native"
        run_cmd([
            "cc", "-O2", f"-I{nat_cfg}", f"-I{port_dir}",
            str(port_dir / "tcc.c"), "-lm", "-ldl", "-o", str(tcc_native),
        ])
        tcc_native_ldbl = tmp / "tcc_native_ldbl"
        run_cmd([
            "cc", "-O2", f"-I{py_cfg}", f"-I{port_dir}",
            str(port_dir / "tcc.c"), "-lm", "-ldl", "-o", str(tcc_native_ldbl),
        ])

        # 2. Build tcc_py.elf via astir-tcc -O1 (no manual -D flags; config from py_cfg/config.h)
        t0 = time.monotonic()
        tcc_py_o = tmp / "tcc_py.o"
        tcc_py_elf = tmp / "tcc_py.elf"
        run_cmd([
            str(ASTIR), "-O1", "-c", "-nostdinc",
            f"-I{py_cfg}", f"-I{port_dir}",
            f"-I{ROOT / 'include'}", f"-I{LIBPY_ROOT / 'libpy' / 'include'}",
            str(port_dir / "tcc.c"), "-o", str(tcc_py_o),
        ])
        run_cmd([str(ASTIR), "-O1", str(tcc_py_o), "-o", str(tcc_py_elf)])
        t_build = time.monotonic() - t0
        print(f"Built tcc_py.elf (-O1, {tcc_py_elf.stat().st_size} B) in {t_build:.2f}s")

        # 3. Milestone 1: hello.c -> hello.o byte-for-byte identical to ordinary native tcc, rc=42
        hello_c = tmp / "hello.c"
        hello_c.write_text("int main(void) { return 42; }\n")
        hello_native_o = tmp / "hello_native.o"
        hello_py_o = tmp / "hello_py.o"

        run_cmd([str(tcc_native), f"-B{port_dir}", "-c", str(hello_c), "-o", str(hello_native_o)])
        t0 = time.monotonic()
        run_cmd([
            sys.executable, str(ELF_RUN), str(tcc_py_elf),
            f"-B{port_dir}", "-c", str(hello_c), "-o", str(hello_py_o),
        ])
        t_m1 = time.monotonic() - t0

        b_nat = hello_native_o.read_bytes()
        b_py = hello_py_o.read_bytes()
        assert b_nat == b_py, (
            f"Milestone 1 mismatch: native={len(b_nat)} B ({md5_file(hello_native_o)}) "
            f"!= py={len(b_py)} B ({md5_file(hello_py_o)})"
        )
        hello_bin = tmp / "hello_bin"
        run_cmd(["cc", str(hello_py_o), "-o", str(hello_bin)])
        r_run = run_cmd([str(hello_bin)], check=False)
        assert r_run.returncode == 42, f"Milestone 1 binary returned {r_run.returncode}, expected 42"
        print(
            f"PASS Milestone 1: hello.o byte-for-byte identical to ordinary native tcc "
            f"({len(b_py)} B, md5={md5_file(hello_py_o)}, rc=42, {t_m1:.2f}s)"
        )

        # 3b. Milestone 1b: #include <stdio.h> works without extra -I flags
        stdio_c = tmp / "stdio_test.c"
        stdio_c.write_text(
            "#include <stdio.h>\n"
            "int main(void) { printf(\"stdio-ok:%d\\n\", 123); return 0; }\n"
        )
        stdio_o = tmp / "stdio_test.o"
        stdio_bin = tmp / "stdio_test"
        run_cmd([
            sys.executable, str(ELF_RUN), str(tcc_py_elf),
            f"-B{port_dir}", "-c", str(stdio_c), "-o", str(stdio_o),
        ])
        run_cmd(["cc", str(stdio_o), "-o", str(stdio_bin)])
        r_stdio = run_cmd([str(stdio_bin)])
        assert r_stdio.stdout.strip() == "stdio-ok:123", f"Unexpected output: {r_stdio.stdout!r}"
        print("PASS Milestone 1b: #include <stdio.h> compiles without extra -I flags")

        # 3c. Milestone 1c: TCC_USING_DOUBLE_FOR_LDOUBLE consistency (<float.h> & predefined macros)
        ldbl_c = tmp / "ldbl_test.c"
        ldbl_c.write_text(
            "#include <float.h>\n"
            "#if __SIZEOF_LONG_DOUBLE__ != 8\n#error __SIZEOF_LONG_DOUBLE__ != 8\n#endif\n"
            "#if LDBL_MANT_DIG != 53 || __LDBL_MANT_DIG__ != 53\n#error LDBL_MANT_DIG != 53\n#endif\n"
            "#if LDBL_DIG != 15 || __LDBL_DIG__ != 15\n#error LDBL_DIG != 15\n#endif\n"
            "#if LDBL_MIN_EXP != (-1021) || __LDBL_MIN_EXP__ != (-1021)\n#error LDBL_MIN_EXP\n#endif\n"
            "#if LDBL_MAX_EXP != 1024 || __LDBL_MAX_EXP__ != 1024\n#error LDBL_MAX_EXP\n#endif\n"
            "#if LDBL_MIN_10_EXP != (-307) || __LDBL_MIN_10_EXP__ != (-307)\n#error LDBL_MIN_10_EXP\n#endif\n"
            "#if LDBL_MAX_10_EXP != 308 || __LDBL_MAX_10_EXP__ != 308\n#error LDBL_MAX_10_EXP\n#endif\n"
            "int main(void) {\n"
            "    if (sizeof(long double) != 8) return 1;\n"
            "    if (sizeof(long double) != sizeof(double)) return 2;\n"
            "    long double a = 1.5L, b = 2.25L;\n"
            "    if (a + b != 3.75L) return 3;\n"
            "    return 0;\n"
            "}\n"
        )
        ldbl_o = tmp / "ldbl_test.o"
        ldbl_bin = tmp / "ldbl_test"
        run_cmd([
            sys.executable, str(ELF_RUN), str(tcc_py_elf),
            f"-B{port_dir}", "-c", str(ldbl_c), "-o", str(ldbl_o),
        ])
        run_cmd(["cc", str(ldbl_o), "-o", str(ldbl_bin)])
        r_ldbl = run_cmd([str(ldbl_bin)])
        assert r_ldbl.returncode == 0
        print("PASS Milestone 1c: sizeof(long double)==8, LDBL_MANT_DIG==53, <float.h> == __LDBL_*__")

        # 4. Milestone 2: tcc.c -> tcc.o byte-for-byte identical to native tcc (with TCC_USING_DOUBLE_FOR_LDOUBLE, no extra -I!)
        #    (tcc.c itself uses `long double` in CValue/write_ldouble, so its .o reflects sizeof(long double)==8.)
        tcc_self_native_o = tmp / "tcc_self_native.o"
        tcc_self_py_o = tmp / "tcc_self_py.o"
        common_self_args = [
            f"-B{port_dir}",
            "-c",
            f"-I{py_cfg}",
            f"-I{port_dir}",
            str(port_dir / "tcc.c"),
        ]
        run_cmd([str(tcc_native_ldbl), *common_self_args, "-o", str(tcc_self_native_o)])
        t0 = time.monotonic()
        run_cmd([
            sys.executable, str(ELF_RUN), str(tcc_py_elf),
            *common_self_args, "-o", str(tcc_self_py_o),
        ])
        t_m2 = time.monotonic() - t0

        b_nat2 = tcc_self_native_o.read_bytes()
        b_py2 = tcc_self_py_o.read_bytes()
        assert b_nat2 == b_py2, (
            f"Milestone 2 mismatch: native={len(b_nat2)} B ({md5_file(tcc_self_native_o)}) "
            f"!= py={len(b_py2)} B ({md5_file(tcc_self_py_o)})"
        )
        print(
            f"PASS Milestone 2: tcc.o byte-for-byte identical to native tcc (TCC_USING_DOUBLE_FOR_LDOUBLE) "
            f"({len(b_py2)} B, md5={md5_file(tcc_self_py_o)}, {t_m2:.2f}s)"
        )

        # 5. Milestone 3: compile error returns rc=1 with clean diagnostic (no LongJmp traceback)
        err_c = tmp / "err.c"
        err_c.write_text("int main(){ return x; }\n")
        r_err = run_cmd([
            sys.executable, str(ELF_RUN), str(tcc_py_elf),
            f"-B{port_dir}", "-c", str(err_c), "-o", str(tmp / "err.o"),
        ], check=False)
        assert r_err.returncode == 1, f"Expected rc=1, got {r_err.returncode}"
        assert "error:" in r_err.stderr and "Traceback" not in r_err.stderr and "LongJmp" not in r_err.stderr, (
            f"Unexpected stderr on compile error:\n{r_err.stderr}"
        )
        print(f"PASS Milestone 3: compile error handled cleanly (rc=1, {r_err.stderr.strip()!r})")


if __name__ == "__main__":
    main()
