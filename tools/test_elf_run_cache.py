#!/usr/bin/env python3
"""Tests for tools/elf_run.py marshal bytecode cache and ELF_RUN_STATS."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASTIR = ROOT / "astir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
PACK_PYZ = ROOT / "tools" / "pack_pyz.py"
LIBPY_ROOT = Path(os.environ.get("LIBPY_ROOT", str(ROOT.parent / "libpy_repo"))).resolve()
LIBPY_INC = LIBPY_ROOT / "libpy" / "include"

BASE_ENV = dict(os.environ, LIBPY_ROOT=str(LIBPY_ROOT), PYTHONPATH=f"{LIBPY_ROOT}:{ROOT / 'tools'}")


def run(cmd, *, cwd=None, env=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise AssertionError(
            f"Command failed (rc={r.returncode}): {' '.join(map(str, cmd))}\n"
            f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
        )
    return r


def parse_load_ms(stderr: str) -> float:
    m = re.search(r"load=([0-9.]+)ms", stderr)
    assert m, f"Missing load=...ms in stderr:\n{stderr}"
    return float(m.group(1))


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cache_dir = tmp / "pyc_cache"

        # 1. Cache MISS -> HIT on simple static ELF
        c1 = tmp / "ret42.c"
        c1.write_text("int main(void) { return 42; }\n")
        elf1 = tmp / "ret42.elf"
        run([str(ASTIR), "-nostdlib", "-o", str(elf1), str(c1)], cwd=ROOT)

        env = dict(BASE_ENV, ELF_RUN_CACHE_DIR=str(cache_dir), ELF_RUN_STATS="1")
        env.pop("ELF_RUN_NO_CACHE", None)
        env.pop("PYTHONDONTWRITEBYTECODE", None)

        r1 = run([sys.executable, str(ELF_RUN), str(elf1)], env=env, check=False)
        assert r1.returncode == 42, r1.returncode
        assert "cache=MISS " in r1.stderr, r1.stderr
        pyc_files = list(cache_dir.glob("*.pyc"))
        assert len(pyc_files) == 1, f"expected 1 .pyc file, got {pyc_files}"

        r2 = run([sys.executable, str(ELF_RUN), str(elf1)], env=env, check=False)
        assert r2.returncode == 42, r2.returncode
        assert "cache=HIT " in r2.stderr, r2.stderr
        print("PASS Test 1: cache MISS -> HIT on static ELF")

        # 2. Cache invalidation when .pycode changes
        c1.write_text("int main(void) { return 77; }\n")
        run([str(ASTIR), "-nostdlib", "-o", str(elf1), str(c1)], cwd=ROOT)
        r3 = run([sys.executable, str(ELF_RUN), str(elf1)], env=env, check=False)
        assert r3.returncode == 77, r3.returncode
        assert "cache=MISS " in r3.stderr, r3.stderr
        assert len(list(cache_dir.glob("*.pyc"))) == 2
        print("PASS Test 2: cache invalidates on modified .pycode")

        # 3. ELF_RUN_NO_CACHE=1 and python3 -B (dont_write_bytecode)
        env_off = dict(env, ELF_RUN_NO_CACHE="1")
        r_off = run([sys.executable, str(ELF_RUN), str(elf1)], env=env_off, check=False)
        assert r_off.returncode == 77 and "cache=OFF " in r_off.stderr, r_off.stderr

        cache_nw = tmp / "pyc_nowrite"
        env_nw = dict(env, ELF_RUN_CACHE_DIR=str(cache_nw))
        r_nw = run([sys.executable, "-B", str(ELF_RUN), str(elf1)], env=env_nw, check=False)
        assert r_nw.returncode == 77 and "cache=MISS(nowrite) " in r_nw.stderr, r_nw.stderr
        assert not cache_nw.exists() or len(list(cache_nw.glob("*.pyc"))) == 0
        print("PASS Test 3: ELF_RUN_NO_CACHE=1 and python3 -B respected")

        # 4. Optimize level (-O) separation in cache key
        r_opt1 = run([sys.executable, "-O", str(ELF_RUN), str(elf1)], env=env, check=False)
        assert r_opt1.returncode == 77 and "cache=MISS " in r_opt1.stderr, r_opt1.stderr
        r_opt2 = run([sys.executable, "-O", str(ELF_RUN), str(elf1)], env=env, check=False)
        assert r_opt2.returncode == 77 and "cache=HIT " in r_opt2.stderr, r_opt2.stderr
        print("PASS Test 4: python3 -O uses separate cache key (MISS -> HIT)")

        # 5. Debug line info (-g / #@line) preserved across marshal cache HIT
        c_dbg = tmp / "dbg_crash.c"
        c_dbg.write_text(
            "int boom(int a, int b) {\n"
            "    return a / b;\n"
            "}\n"
            "int main(void) {\n"
            "    return boom(10, 0);\n"
            "}\n"
        )
        elf_dbg = tmp / "dbg_crash.elf"
        run([str(ASTIR), "-g", "-nostdlib", "-o", str(elf_dbg), str(c_dbg)], cwd=ROOT)
        rd1 = run([sys.executable, str(ELF_RUN), str(elf_dbg)], env=env, check=False)
        rd2 = run([sys.executable, str(ELF_RUN), str(elf_dbg)], env=env, check=False)
        assert rd1.returncode != 0 and rd2.returncode != 0
        assert "cache=MISS " in rd1.stderr and "cache=HIT " in rd2.stderr
        assert "dbg_crash.c" in rd1.stderr and "line 2" in rd1.stderr, rd1.stderr
        assert "dbg_crash.c" in rd2.stderr and "line 2" in rd2.stderr, rd2.stderr
        print("PASS Test 5: -g C debug filename & line numbers preserved on cache HIT")

        # 6. Large binary (astir-tcc.pyz) speedup on cache HIT under python3 -I
        tcc_elf = tmp / "astir_static.elf"
        run([
            str(ASTIR), "-static", "-nostdinc",
            f"-I{LIBPY_INC}", f"-I{ROOT / 'include'}", f"-I{ROOT}",
            "-DTCC_TARGET_ASTIR", "-DONE_SOURCE=1",
            "-DCONFIG_TCC_STATIC", "-DCONFIG_TCC_BACKTRACE=0",
            "-DCONFIG_TCC_BCHECK=0", "-DCONFIG_TCC_SEMLOCK=0",
            "-o", str(tcc_elf), str(ROOT / "tcc.c"),
        ], cwd=ROOT)
        tcc_pyz = tmp / "astir-tcc.pyz"
        run([sys.executable, str(PACK_PYZ), str(tcc_elf), "-o", str(tcc_pyz), "--libpy", str(LIBPY_ROOT)])

        iso_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "ELF_RUN_CACHE_DIR": str(tmp / "pyz_cache"),
            "ELF_RUN_STATS": "1",
        }
        rp1 = run([sys.executable, "-I", str(tcc_pyz), "-v"], cwd=tmp, env=iso_env)
        rp2 = run([sys.executable, "-I", str(tcc_pyz), "-v"], cwd=tmp, env=iso_env)
        assert "cache=MISS " in rp1.stderr and "cache=HIT " in rp2.stderr
        ms_miss = parse_load_ms(rp1.stderr)
        ms_hit = parse_load_ms(rp2.stderr)
        speedup = ms_miss / max(ms_hit, 0.001)
        assert ms_hit < ms_miss / 5.0, f"expected >=5x load speedup, got {ms_miss:.2f}ms -> {ms_hit:.2f}ms"
        print(
            f"PASS Test 6: astir-tcc.pyz load speedup: {ms_miss:.1f}ms (MISS) -> "
            f"{ms_hit:.1f}ms (HIT), {speedup:.1f}x faster"
        )

    print("ALL test_elf_run_cache TESTS PASSED!")


if __name__ == "__main__":
    main()
