#!/usr/bin/env python3
"""Tests for link-time per-object uniqueness of local symbols (STB_LOCAL, static vars/funcs,
_SWT_ switch tables, L.<N> literals, static inline in shared .h) on BOTH ASTIR and PCCIR."""
import os
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASTIR_TCC = ROOT / "astir-tcc"
PCCIR_TCC = ROOT / "pccir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
PCCIR_TO_PY = ROOT / "tools" / "pccir_to_py.py"
TCC_AR = ROOT / "tools" / "tcc_ar.py"
TCC_INC = ROOT / "include"


def find_libpy_inc() -> Path:
    env = os.environ.get("LIBPY_ROOT")
    if env:
        p = Path(env) / "libpy" / "include"
        if p.is_dir():
            return p
    for cand in [ROOT.parent / "libpy_repo" / "libpy" / "include", ROOT / "libpy" / "include"]:
        if cand.is_dir():
            return cand
    raise RuntimeError("libpy/include not found")


LIBPY_INC = find_libpy_inc()
PY_ENV = dict(os.environ, PYTHONPATH=str((ROOT / "tools").resolve()))


def extract_pycode(epath: Path) -> str:
    data = epath.read_bytes()
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    shstr_off = struct.unpack_from("<Q", data, e_shoff + e_shstrndx * e_shentsize + 24)[0]
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh_name = struct.unpack_from("<I", data, off)[0]
        end = data.index(b"\x00", shstr_off + sh_name)
        if data[shstr_off + sh_name : end] == b".pycode":
            foff, fsz = struct.unpack_from("<QQ", data, off + 24)
            return data[foff : foff + fsz].decode("utf-8", "replace")
    return ""


def check_clean_python(backend: str, py_code: str, ctx: str):
    assert not re.search(r"_L[0-9A-F]{8}_", py_code), f"{backend}/{ctx}: legacy _L<8hex>_ found!"
    assert not re.search(r"_O\d+_", py_code), f"{backend}/{ctx}: legacy _O<n>_ found!"
    assert not re.search(r"~[A-Za-z_]", py_code), f"{backend}/{ctx}: unexpanded ~name found!"


def run_elf(backend: str, elf_path: Path):
    if backend == "astir":
        pycode = extract_pycode(elf_path)
        check_clean_python(backend, pycode, elf_path.name)
        return subprocess.run([sys.executable, str(ELF_RUN), str(elf_path)],
                              capture_output=True, text=True)
    py_code = subprocess.check_output(
        [sys.executable, str(PCCIR_TO_PY), str(elf_path)], text=True
    )
    check_clean_python(backend, py_code, elf_path.name)
    py_path = elf_path.with_suffix(".py")
    py_path.write_text(py_code)
    return subprocess.run([sys.executable, str(py_path)],
                          capture_output=True, text=True, env=PY_ENV)


def test_example1_same_basename_different_dirs_and_archive():
    u1_src = """
static int v = 10;
static int sw(int x){ switch(x){ case 1: return 100; case 2: return 200; } return 0; }
int fa(void){ return v + sw(1); }
"""
    u2_src = """
static int v = 20;
static int sw(int x){ switch(x){ case 5: return 1; case 7: return 2; case 9: return 3; } return 9; }
int fb(void){ return v + sw(7); }
"""
    m_src = """
int fa(void); int fb(void);
int main(void){ return fa() + fb(); }
"""
    with tempfile.TemporaryDirectory(prefix="local_uniq_ex1_") as td:
        p = Path(td)
        (p / "d1").mkdir()
        (p / "d2").mkdir()
        (p / "d1/u.c").write_text(u1_src)
        (p / "d2/u.c").write_text(u2_src)
        (p / "m.c").write_text(m_src)

        gcc_bin = p / "ex1_gcc"
        subprocess.check_call(["gcc", "-O0", "-w", str(p / "d1/u.c"), str(p / "d2/u.c"), str(p / "m.c"),
                               "-o", str(gcc_bin)])
        gr = subprocess.run([str(gcc_bin)], capture_output=True, text=True)
        assert gr.returncode == 132, f"gcc expected 132, got {gr.returncode}"

        for backend, tcc in [("astir", ASTIR_TCC), ("pccir", PCCIR_TCC)]:
            inc = ["-I", str(TCC_INC), "-I", str(LIBPY_INC)]
            subprocess.check_call([str(tcc)] + inc + ["-c", "u.c", "-o", "../u1.o"], cwd=str(p / "d1"))
            subprocess.check_call([str(tcc)] + inc + ["-c", "u.c", "-o", "../u2.o"], cwd=str(p / "d2"))
            subprocess.check_call([str(tcc)] + inc + ["-c", "m.c", "-o", "m.o"], cwd=str(p))

            # Separate link in both orders
            for tag, objs in [("u1_u2", ["u1.o", "u2.o", "m.o"]), ("u2_u1", ["u2.o", "u1.o", "m.o"])]:
                elf = p / f"{backend}_{tag}.elf"
                subprocess.check_call([str(tcc)] + inc + objs + ["-o", str(elf)], cwd=str(p))
                rr = run_elf(backend, elf)
                assert rr.returncode == gr.returncode, (
                    f"{backend}/{tag}: expected {gr.returncode}, got {rr.returncode}"
                )

            # Archive .a containing two identically named u.o members
            subprocess.check_call([str(tcc)] + inc + ["-c", "u.c", "-o", "u.o"], cwd=str(p / "d1"))
            subprocess.check_call([str(tcc)] + inc + ["-c", "u.c", "-o", "u.o"], cwd=str(p / "d2"))
            lib_a = p / f"lib_{backend}.a"
            subprocess.check_call([sys.executable, str(TCC_AR), "rcs", str(lib_a),
                                   str(p / "d1/u.o"), str(p / "d2/u.o")])
            elf_ar = p / f"{backend}_ar.elf"
            subprocess.check_call([str(tcc)] + inc + ["m.o", str(lib_a), "-o", str(elf_ar)], cwd=str(p))
            rr_ar = run_elf(backend, elf_ar)
            assert rr_ar.returncode == gr.returncode, (
                f"{backend}/archive_same_name: expected {gr.returncode}, got {rr_ar.returncode}"
            )
    print("  [PASS] example1_same_basename_different_dirs_and_archive (ASTIR & PCCIR == gcc 132)")


def test_example2_same_file_different_defines():
    same_src = """
static int v = V;
static int sw(int x){ switch(x){ case 1: return 100+V; case 7: return 200+V; } return 0; }
int F(void){ return v + sw(7); }
"""
    m_src = """
int fa(void); int fb(void);
int main(void){ return fa() + fb(); }
"""
    with tempfile.TemporaryDirectory(prefix="local_uniq_ex2_") as td:
        p = Path(td)
        (p / "same.c").write_text(same_src)
        (p / "m.c").write_text(m_src)

        subprocess.check_call(["gcc", "-O0", "-w", "-c", "-DV=1", "-DF=fa", "same.c", "-o", "g1.o"], cwd=str(p))
        subprocess.check_call(["gcc", "-O0", "-w", "-c", "-DV=2", "-DF=fb", "same.c", "-o", "g2.o"], cwd=str(p))
        subprocess.check_call(["gcc", "-O0", "-w", "g1.o", "g2.o", "m.c", "-o", "ex2_gcc"], cwd=str(p))
        gr = subprocess.run([str(p / "ex2_gcc")], capture_output=True, text=True)
        assert gr.returncode == 150, f"gcc expected 150, got {gr.returncode}"

        for backend, tcc in [("astir", ASTIR_TCC), ("pccir", PCCIR_TCC)]:
            inc = ["-I", str(TCC_INC), "-I", str(LIBPY_INC)]
            subprocess.check_call([str(tcc)] + inc + ["-c", "-DV=1", "-DF=fa", "same.c", "-o", "s1.o"], cwd=str(p))
            subprocess.check_call([str(tcc)] + inc + ["-c", "-DV=2", "-DF=fb", "same.c", "-o", "s2.o"], cwd=str(p))
            subprocess.check_call([str(tcc)] + inc + ["-c", "m.c", "-o", "m.o"], cwd=str(p))

            for tag, objs in [("s1_s2", ["s1.o", "s2.o", "m.o"]), ("s2_s1", ["s2.o", "s1.o", "m.o"])]:
                elf = p / f"{backend}_{tag}.elf"
                subprocess.check_call([str(tcc)] + inc + objs + ["-o", str(elf)], cwd=str(p))
                rr = run_elf(backend, elf)
                assert rr.returncode == gr.returncode, (
                    f"{backend}/{tag}: expected {gr.returncode}, got {rr.returncode}"
                )
    print("  [PASS] example2_same_file_different_defines (ASTIR & PCCIR == gcc 150)")


def test_shared_header_static_inline_switch_and_fnptr_and_literals():
    hdr_src = """
static inline int hsw(int x) {
    switch (x) {
        case 1: return 10 + BASE;
        case 2: return 20 + BASE;
        default: return 3 + BASE;
    }
}
"""
    u1_src = """
#define BASE 1
#include "common.h"
static int helper(int x) { return hsw(x) + 1; }
static int (*fp)(int) = helper;
static const char *tag = "TU_ONE";
int get_a(void) { return fp(1) + tag[3]; }
"""
    u2_src = """
#define BASE 50
#include "common.h"
static int helper(int x) { return hsw(x) + 2; }
static int (*fp)(int) = helper;
static const char *tag = "TU_TWO";
int get_b(void) { return fp(2) + tag[3]; }
"""
    m_src = """
int get_a(void); int get_b(void);
int main(void) { return (get_a() + get_b()) & 255; }
"""
    with tempfile.TemporaryDirectory(prefix="local_uniq_hdr_") as td:
        p = Path(td)
        (p / "common.h").write_text(hdr_src)
        (p / "d1").mkdir()
        (p / "d2").mkdir()
        (p / "d1/u.c").write_text(u1_src)
        (p / "d2/u.c").write_text(u2_src)
        (p / "m.c").write_text(m_src)

        gcc_bin = p / "hdr_gcc"
        subprocess.check_call(["gcc", "-O0", "-w", "-I", str(p),
                               str(p / "d1/u.c"), str(p / "d2/u.c"), str(p / "m.c"),
                               "-o", str(gcc_bin)])
        gr = subprocess.run([str(gcc_bin)], capture_output=True, text=True)

        for backend, tcc in [("astir", ASTIR_TCC), ("pccir", PCCIR_TCC)]:
            inc = ["-I", str(TCC_INC), "-I", str(LIBPY_INC), "-I", str(p)]
            subprocess.check_call([str(tcc)] + inc + ["-c", "u.c", "-o", "../u1.o"], cwd=str(p / "d1"))
            subprocess.check_call([str(tcc)] + inc + ["-c", "u.c", "-o", "../u2.o"], cwd=str(p / "d2"))
            subprocess.check_call([str(tcc)] + inc + ["-c", "m.c", "-o", "m.o"], cwd=str(p))

            for tag, objs in [("u1_u2", ["u1.o", "u2.o", "m.o"]), ("u2_u1", ["u2.o", "u1.o", "m.o"])]:
                elf = p / f"{backend}_{tag}.elf"
                subprocess.check_call([str(tcc)] + inc + objs + ["-o", str(elf)], cwd=str(p))
                rr = run_elf(backend, elf)
                assert rr.returncode == gr.returncode, (
                    f"{backend}/{tag}: expected {gr.returncode}, got {rr.returncode}"
                )
    print(f"  [PASS] shared_header_static_inline_switch_and_fnptr_and_literals (ASTIR & PCCIR == gcc {gr.returncode})")


if __name__ == "__main__":
    print("Running test_local_symbol_uniqueness...")
    test_example1_same_basename_different_dirs_and_archive()
    test_example2_same_file_different_defines()
    test_shared_header_static_inline_switch_and_fnptr_and_literals()
    print("ALL test_local_symbol_uniqueness PASSED")
