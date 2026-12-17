#!/usr/bin/env python3
"""Tests for tools/tcc_ar.py:
  1. Upstream TCC / GNU ar interoperability (tcc_ar.py <-> system ar t/x).
  2. Selective linking via `/` symbol index in both astir-tcc and pccir-tcc.
  3. Long member filenames (>15 chars via GNU `//` table).
  4. In-memory ArArchive API (direct sandbox / virtual-folder reads, zero disk I/O).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
TINYCC_DIR = TOOLS_DIR.parent
sys.path.insert(0, str(TOOLS_DIR))

import pccir_to_py
from tcc_ar import ArArchive


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="test_tcc_ar_"))
    try:
        a_c = tmp / "alpha_math.c"
        b_c = tmp / "very_long_member_name_unused.c"
        m_c = tmp / "main.c"
        a_c.write_text("int add_ten(int x) { return x + 10; }\n", encoding="utf-8")
        b_c.write_text("int never_called(int x) { return x * 99; }\n", encoding="utf-8")
        m_c.write_text("int add_ten(int); int main(void) { return add_ten(32); }\n", encoding="utf-8")

        env = os.environ.copy()
        env["PYTHONPATH"] = str(TOOLS_DIR) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )

        for chain, tcc_bin in [("astir", TINYCC_DIR / "astir-tcc"), ("pccir", TINYCC_DIR / "pccir-tcc")]:
            ao = tmp / f"{chain}_alpha_math.o"
            bo = tmp / f"{chain}_very_long_member_name_unused.o"
            mo = tmp / f"{chain}_main.o"
            lib_py = tmp / f"lib{chain}_py.a"
            lib_sys = tmp / f"lib{chain}_sys.a"
            exe_py = tmp / f"app_{chain}_py.elf"
            exe_sys = tmp / f"app_{chain}_sys.elf"

            subprocess.check_call([str(tcc_bin), "-c", str(a_c), "-o", str(ao)])
            subprocess.check_call([str(tcc_bin), "-c", str(b_c), "-o", str(bo)])
            subprocess.check_call([str(tcc_bin), "-c", str(m_c), "-o", str(mo)])

            # 1. Create archive with tools/tcc_ar.py rcs
            subprocess.check_call(
                [sys.executable, str(TOOLS_DIR / "tcc_ar.py"), "rcs", str(lib_py), str(ao), str(bo)]
            )

            # 2. Verify system `ar t` reads our archive (including long >15-char member name)
            sys_t = subprocess.check_output(["ar", "t", str(lib_py)], text=True).splitlines()
            assert sys_t == [ao.name, bo.name], f"system ar t mismatch: {sys_t}"

            # 3. Verify `tcc_ar.py t` reads archive created by system `ar rcs`
            subprocess.check_call(["ar", "rcs", str(lib_sys), str(ao), str(bo)])
            py_t = subprocess.check_output(
                [sys.executable, str(TOOLS_DIR / "tcc_ar.py"), "t", str(lib_sys)], text=True
            ).splitlines()
            assert py_t == [ao.name, bo.name], f"tcc_ar t mismatch on system ar: {py_t}"

            # 4. Link with both archives using tcc_load_archive / tcc_load_alacarte
            subprocess.check_call([str(tcc_bin), str(mo), str(lib_py), "-o", str(exe_py)])
            subprocess.check_call([str(tcc_bin), str(mo), str(lib_sys), "-o", str(exe_sys)])

            # 5. Execute linked binaries
            for tag, exe in [("tcc_ar.py", exe_py), ("system ar", exe_sys)]:
                if chain == "astir":
                    rc = subprocess.call(
                        [sys.executable, str(TOOLS_DIR / "elf_run.py"), str(exe)], env=env
                    )
                else:
                    py_out = tmp / f"{exe.stem}.py"
                    py_out.write_text(pccir_to_py.materialize_file(str(exe)), encoding="utf-8")
                    rc = subprocess.call([sys.executable, str(py_out)], env=env)
                assert rc == 42, f"{chain} ({tag}) expected rc=42, got {rc}"

            # 6. In-memory ArArchive API (sandbox / virtual folder, zero disk I/O)
            mem_ar = ArArchive.build([(ao.name, ao.read_bytes()), (bo.name, bo.read_bytes())])
            raw_bytes = mem_ar.to_bytes(create_index=True)
            parsed = ArArchive.from_bytes(raw_bytes)
            assert [n for n, _ in parsed.members] == [ao.name, bo.name]
            hit = parsed.lookup("add_ten")
            assert hit is not None and hit[0] == ao.name and hit[1] == ao.read_bytes()
            hit2 = parsed.lookup("never_called")
            assert hit2 is not None and hit2[0] == bo.name and hit2[1] == bo.read_bytes()
            assert parsed.lookup("does_not_exist") is None

            print(f"PASS tcc_ar ({chain}): tcc_ar.py <-> system ar, long names, link+run rc=42, in-memory API")

        # 7. Extract test (`tcc_ar.py x`)
        ext_dir = tmp / "extracted"
        ext_dir.mkdir()
        subprocess.check_call(
            [sys.executable, str(TOOLS_DIR / "tcc_ar.py"), "x", str(tmp / "libastir_py.a")],
            cwd=str(ext_dir),
        )
        assert (ext_dir / "astir_alpha_math.o").read_bytes() == (tmp / "astir_alpha_math.o").read_bytes()
        assert (
            (ext_dir / "astir_very_long_member_name_unused.o").read_bytes()
            == (tmp / "astir_very_long_member_name_unused.o").read_bytes()
        )
        print("PASS tcc_ar extract (x): byte-identical members")
        print("test_tcc_ar: ALL PASS")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
