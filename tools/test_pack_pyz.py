#!/usr/bin/env python3
"""Tests for tools/pack_pyz.py — self-contained pure-Python .pyz bundles (python3 -I & shebang)."""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASTIR = ROOT / "astir-tcc"
PACK_PYZ = ROOT / "tools" / "pack_pyz.py"
ELF_RUN = ROOT / "tools" / "elf_run.py"
LIBPY_ROOT = Path(os.environ.get("LIBPY_ROOT", str(ROOT.parent / "libpy_repo"))).resolve()
LIBPY_INC = LIBPY_ROOT / "libpy" / "include"

ISO_ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
RUN_ENV = dict(os.environ, LIBPY_ROOT=str(LIBPY_ROOT), PYTHONPATH=f"{LIBPY_ROOT}:{ROOT / 'tools'}")


def run(cmd, *, cwd=None, env=None):
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(
            f"Command failed (rc={r.returncode}): {' '.join(map(str, cmd))}\n"
            f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
        )
    return r


def main():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # Test 1: Static C program (printf + malloc + argv) -> .pyz -> python3 -I & ./shebang
        demo_c = tmp / "demo.c"
        demo_c.write_text(
            '#include <stdio.h>\n'
            '#include <stdlib.h>\n'
            '#include <string.h>\n'
            'int main(int argc, char **argv) {\n'
            '    int *buf = (int *)malloc(16);\n'
            '    buf[0] = 20; buf[1] = 22;\n'
            '    printf("argc=%d arg1=%s sum=%d\\n", argc, argc > 1 ? argv[1] : "none", buf[0] + buf[1]);\n'
            '    free(buf);\n'
            '    return 0;\n'
            '}\n'
        )
        demo_gcc = tmp / "demo_gcc"
        run(["gcc", "-O2", str(demo_c), "-o", str(demo_gcc)])
        ref_out = run([str(demo_gcc), "hello"]).stdout

        demo_elf = tmp / "demo_static.elf"
        run([
            str(ASTIR), "-static", "-nostdinc",
            f"-I{LIBPY_INC}", f"-I{ROOT / 'include'}",
            "-o", str(demo_elf), str(demo_c),
        ], cwd=ROOT)

        demo_pyz = tmp / "demo_static.pyz"
        run([sys.executable, str(PACK_PYZ), str(demo_elf), "-o", str(demo_pyz), "--libpy", str(LIBPY_ROOT)])

        out_iso = run([sys.executable, "-I", str(demo_pyz), "hello"], cwd=tmp, env=ISO_ENV).stdout
        assert out_iso == ref_out, f"static .pyz mismatch: {out_iso!r} != {ref_out!r}"
        out_sh = run([str(demo_pyz), "hello"], cwd=tmp, env=ISO_ENV).stdout
        assert out_sh == ref_out, f"static .pyz shebang mismatch: {out_sh!r} != {ref_out!r}"
        print(f"PASS Test 1: static demo.pyz ({demo_pyz.stat().st_size} B, python3 -I & ./shebang == gcc)")

        # Test 2: Dynamic C program with bundled --so libpy_c.so -> python3 -I
        dyn_elf = tmp / "demo_dyn.elf"
        run([
            str(ASTIR), "-nostdinc",
            f"-I{LIBPY_INC}", f"-I{ROOT / 'include'}",
            "-o", str(dyn_elf), str(demo_c),
        ], cwd=ROOT)
        dyn_pyz = tmp / "demo_dyn.pyz"
        run([
            sys.executable, str(PACK_PYZ), str(dyn_elf), "-o", str(dyn_pyz),
            "--libpy", str(LIBPY_ROOT), "--so", str(ROOT / "libpy_c.so"),
        ])
        out_dyn = run([sys.executable, "-I", str(dyn_pyz), "hello"], cwd=tmp, env=ISO_ENV).stdout
        assert out_dyn == ref_out, f"dynamic .pyz mismatch: {out_dyn!r} != {ref_out!r}"
        print(f"PASS Test 2: dynamic demo_dyn.pyz ({dyn_pyz.stat().st_size} B, --so libpy_c.so, python3 -I == gcc)")

        # Test 3: Static self-hosted astir-tcc.pyz with bundled /__pyz__/ VFS headers + libpy_c.a
        tcc_elf = tmp / "astir_static.elf"
        run([
            str(ASTIR), "-static", "-nostdinc",
            f"-I{LIBPY_INC}", f"-I{ROOT / 'include'}", f"-I{ROOT}",
            "-O1", "-Werror=implicit-function-declaration", "-DTCC_TARGET_ASTIR", '-DCONFIG_TCCDIR="/__pyz__"',
            "-o", str(tcc_elf), str(ROOT / "tcc.c"),
        ], cwd=ROOT)
        tcc_pyz = tmp / "astir-tcc.pyz"
        run([
            sys.executable, str(PACK_PYZ), str(tcc_elf), "-o", str(tcc_pyz),
            "--libpy", str(LIBPY_ROOT),
            "--sysinc-tcc", str(ROOT / "include"),
            "--syslib", str(ROOT / "libpy_c.a"),
        ])
        pyz_sz = tcc_pyz.stat().st_size
        assert pyz_sz < 450_000, f"astir-tcc.pyz unexpectedly large: {pyz_sz} B"

        t0 = time.perf_counter()
        rv = run([sys.executable, "-I", str(tcc_pyz), "-v"], cwd=tmp, env=ISO_ENV)
        assert "tcc version" in rv.stdout and "astir" in rv.stdout, rv.stdout

        hello_c = tmp / "hello.c"
        hello_c.write_text("int main(void) { return 42; }\n")
        hello_elf = tmp / "hello.elf"
        run([str(tcc_pyz), "-nostdlib", "-o", str(hello_elf), str(hello_c)], cwd=tmp, env=ISO_ENV)
        dt = time.perf_counter() - t0
        r_run = subprocess.run([sys.executable, str(ELF_RUN), str(hello_elf)], env=RUN_ENV)
        assert r_run.returncode == 42, f"hello.elf rc={r_run.returncode}"
        print(f"PASS Test 3: static astir-tcc.pyz ({pyz_sz} B, python3 -I -v & compile hello.c -> rc=42 in {dt:.2f}s)")

        # Test 4: Zero-flag isolated compilation using bundled /__pyz__/include & /__pyz__/libpy_c.a,
        # stdatomic.h unsupported-platform #error stub, and --with-sdk header separation.
        iso_dir = tmp / "iso"
        iso_dir.mkdir()
        std_c = iso_dir / "std_demo.c"
        std_c.write_text(
            '#include <stdio.h>\n'
            '#include <stdlib.h>\n'
            '#include <string.h>\n'
            '#include <math.h>\n'
            '#include <float.h>\n'
            '#include <stdint.h>\n'
            '#include <stdalign.h>\n'
            '#include <sys/types.h>\n'
            '#if !defined(__STDC_NO_ATOMICS__) || !defined(__STDC_NO_THREADS__)\n'
            '#error "expected __STDC_NO_ATOMICS__ and __STDC_NO_THREADS__"\n'
            '#endif\n'
            'int main(void) {\n'
            '    uint64_t x = (uint64_t)alignof(double);\n'
            '    printf("ok:%lu:%.2f:%d:%zu\\n", (unsigned long)x, sqrt(9.0), LDBL_MANT_DIG, sizeof(long double));\n'
            '    return 0;\n'
            '}\n'
        )
        std_elf = iso_dir / "std_demo.elf"
        run([sys.executable, "-I", str(tcc_pyz), str(std_c), "-o", str(std_elf)], cwd=iso_dir, env=ISO_ENV)
        std_out = run([sys.executable, str(ELF_RUN), str(std_elf)], cwd=iso_dir, env=RUN_ENV).stdout
        assert std_out == "ok:8:3.00:53:8\n", f"unexpected std_demo output: {std_out!r}"

        # stdatomic.h must fail cleanly with explicit platform-unsupported #error
        atom_c = iso_dir / "atom.c"
        atom_c.write_text("#include <stdatomic.h>\nint main(void) { return 0; }\n")
        r_atom = subprocess.run(
            [sys.executable, "-I", str(tcc_pyz), str(atom_c), "-o", str(iso_dir / "atom.elf")],
            cwd=iso_dir, env=ISO_ENV, capture_output=True, text=True,
        )
        assert r_atom.returncode != 0, "expected stdatomic.h to fail"
        assert "<stdatomic.h> is not supported yet on py313-cpython-libpy" in r_atom.stderr, r_atom.stderr
        assert "Traceback" not in r_atom.stderr, r_atom.stderr

        # Default .pyz excludes SDK headers (libpy_asm.h)
        sdk_c = iso_dir / "sdk_demo.c"
        sdk_c.write_text(
            '#include <libpy_asm.h>\n'
            'int main(void) {\n'
            '    long p = py_malloc(8);\n'
            '    py_store_i32(p, 77);\n'
            '    int v = py_load_i32(p);\n'
            '    py_free(p);\n'
            '    return v;\n'
            '}\n'
        )
        r_nosdk = subprocess.run(
            [sys.executable, "-I", str(tcc_pyz), str(sdk_c), "-o", str(iso_dir / "sdk_no.elf")],
            cwd=iso_dir, env=ISO_ENV, capture_output=True, text=True,
        )
        assert r_nosdk.returncode != 0, "expected libpy_asm.h to be absent without --with-sdk"
        assert "libpy_asm.h" in r_nosdk.stderr, r_nosdk.stderr

        # Repack with --with-sdk -> libpy_asm.h compiles & runs
        tcc_sdk_pyz = tmp / "astir-tcc-sdk.pyz"
        run([
            sys.executable, str(PACK_PYZ), str(tcc_elf), "-o", str(tcc_sdk_pyz),
            "--libpy", str(LIBPY_ROOT),
            "--sysinc-tcc", str(ROOT / "include"),
            "--with-sdk",
            "--syslib", str(ROOT / "libpy_c.a"),
        ])
        sdk_elf = iso_dir / "sdk_demo.elf"
        run([sys.executable, "-I", str(tcc_sdk_pyz), str(sdk_c), "-o", str(sdk_elf)], cwd=iso_dir, env=ISO_ENV)
        r_sdk_run = subprocess.run([sys.executable, str(ELF_RUN), str(sdk_elf)], cwd=iso_dir, env=RUN_ENV)
        assert r_sdk_run.returncode == 77, f"sdk_demo.elf rc={r_sdk_run.returncode}"
        print(
            f"PASS Test 4: zero-flag bundled /__pyz__/ headers + libpy_c.a, stdatomic.h stub, "
            f"--with-sdk ({tcc_sdk_pyz.stat().st_size} B, rc=77)"
        )

    print("ALL test_pack_pyz TESTS PASSED!")


if __name__ == "__main__":
    main()
