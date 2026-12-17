#!/usr/bin/env python3
"""Tests for BUGREPORT: unaligned access in PCCIR (Defect 1) and two memories in elf_run (Defect 2).

Checks:
  1. Single process memory (LibPy FlatMemory) & crt0 intrinsics in elf_run (no FlatMemoryFabric).
  2. Shared memory identity across ASTIR + elf_run and PCCIR + crt0 in the same process.
  3. Minimal reproducer from BUGREPORT (rd_void(buf + OFF)) across both ASTIR + elf_run
     and PCCIR + crt0 for OFF in (0, 1, 2, 4) and BYTE in (0..3):
     - OFF=0, 4: exact bytes match native x86.
     - OFF=1, 2: both chains agree (same crt0.ld_i32 intrinsic) and currently exhibit
       Defect 1 (silent neighbor word 11 22 33 44) pending Vladimir's decision on where
       to trap unaligned pointer access.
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

import crt0
import elf_run
import pccir_to_py

REPRO_C = """\
unsigned char buf[16] = {0x11,0x22,0x33,0x44,0x55,0x66,0x77,0x88,
                         0x99,0xaa,0xbb,0xcc,0xdd,0xee,0xff,0x00};
int rd_void(void *v){ int *p = (int *)v; return *p; }
int main(void){ return (rd_void(buf + OFF) >> (8*BYTE)) & 0xff; }
"""


def _check_single_memory_and_crt0_intrinsics() -> None:
    import libpy
    from libpy.process import FlatMemory

    # 1. FlatMemoryFabric must be gone from elf_run
    assert not hasattr(elf_run, "FlatMemoryFabric"), (
        "Defect 2: elf_run still defines FlatMemoryFabric"
    )

    # 2. crt0 must be backed by LibPy's process-wide FlatMemory
    rt = libpy.get_runtime()
    assert isinstance(crt0.M, FlatMemory), f"crt0.M is {type(crt0.M)}, expected LibPy FlatMemory"
    assert crt0.M is rt.mem, "crt0.M is not libpy.get_runtime().mem"
    assert crt0._heap is rt.heap, "crt0._heap is not libpy.get_runtime().heap"

    # 3. ElfLoader must bind to the exact same LibPy FlatMemory & crt0 intrinsics
    loader = elf_run.ElfLoader(["."])
    assert loader.ns.get("M") is rt.mem, "ElfLoader.ns['M'] is not LibPy FlatMemory"
    assert loader.ns.get("builtin_mem") is rt.mem.buf, (
        "ElfLoader.ns['builtin_mem'] is not LibPy FlatMemory.buf"
    )
    assert loader.ns.get("builtin_malloc") == rt.heap.malloc, (
        "ElfLoader.ns['builtin_malloc'] is not LibPy TLSFHeap.malloc"
    )
    assert loader.ns.get("builtin_free") == rt.heap.free, (
        "ElfLoader.ns['builtin_free'] is not LibPy TLSFHeap.free"
    )
    assert loader.ns.get("builtin_realloc") == rt.heap.realloc, (
        "ElfLoader.ns['builtin_realloc'] is not LibPy TLSFHeap.realloc"
    )

    # 4. All ld_*, st_*, load_* in ElfLoader.ns must point directly to crt0 intrinsics
    for ty in ("i8", "u8", "i16", "u16", "i32", "u32", "i64", "u64", "f32", "f64"):
        assert loader.ns[f"ld_{ty}"] is getattr(crt0, f"ld_{ty}"), (
            f"ElfLoader.ns['ld_{ty}'] is not crt0.ld_{ty}"
        )
        assert loader.ns[f"load_{ty}"] is getattr(crt0, f"ld_{ty}"), (
            f"ElfLoader.ns['load_{ty}'] is not crt0.ld_{ty}"
        )
        assert loader.ns[f"st_{ty}"] is getattr(crt0, f"st_{ty}"), (
            f"ElfLoader.ns['st_{ty}'] is not crt0.st_{ty}"
        )
    assert loader.ns["ld_ptr"] is crt0.ld_u64, "ld_ptr is not crt0.ld_u64"
    assert loader.ns["load_ptr"] is crt0.ld_u64, "load_ptr is not crt0.ld_u64"
    assert loader.ns["st_ptr"] is crt0.st_u64, "st_ptr is not crt0.st_u64"
    print("PASS single_memory_and_crt0_intrinsics (LibPy FlatMemory + crt0 ld_*/st_*)")


def _check_cross_chain_shared_memory() -> None:
    """ASTIR + elf_run and PCCIR + crt0 share the exact same LibPy FlatMemory in-process."""
    tmp = Path(tempfile.mkdtemp(prefix="test_shared_mem_"))
    try:
        astir_c = tmp / "writer.c"
        astir_elf = tmp / "writer.elf"
        astir_c.write_text(
            "void write_magic(long addr, int val) { *(int *)addr = val; }\n"
            "int main(void) { return 0; }\n",
            encoding="utf-8",
        )
        subprocess.check_call([str(TINYCC_DIR / "astir-tcc"), str(astir_c), "-o", str(astir_elf)])

        pccir_c = tmp / "reader.c"
        pccir_o = tmp / "reader.o"
        pccir_py = tmp / "reader.py"
        pccir_c.write_text(
            "int read_magic(long addr) { return *(int *)addr; }\n"
            "int main(void) { return 0; }\n",
            encoding="utf-8",
        )
        subprocess.check_call([str(TINYCC_DIR / "pccir-tcc"), "-c", str(pccir_c), "-o", str(pccir_o)])
        pccir_py.write_text(pccir_to_py.materialize_file(str(pccir_o)), encoding="utf-8")

        loader = elf_run.ElfLoader([str(tmp)])
        loader.load_elf(str(astir_elf))
        write_magic = loader.ns["write_magic"]

        pccir_ns: dict = {}
        exec(compile(pccir_py.read_text(encoding="utf-8"), str(pccir_py), "exec"), pccir_ns)
        read_magic = pccir_ns["_read_magic"]
        assert pccir_ns["M"] is loader.ns.get("M") is crt0.M, "PCCIR and ASTIR M objects differ"

        addr = crt0._heap.malloc(16)
        try:
            write_magic(addr, 0x13572468)
            got = read_magic(addr)
            assert got == 0x13572468, f"Expected 0x13572468 across chains, got 0x{got:x}"
        finally:
            crt0._heap.free(addr)
        print("PASS cross_chain_shared_memory (ASTIR write -> PCCIR read via same LibPy FlatMemory)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _run_repro_both_chains(off: int) -> tuple[list[int], list[int]]:
    tmp = Path(tempfile.mkdtemp(prefix=f"test_align_off{off}_"))
    try:
        src = tmp / "c.c"
        src.write_text(REPRO_C, encoding="utf-8")
        astir_bytes: list[int] = []
        pccir_bytes: list[int] = []
        env = os.environ.copy()
        env["PYTHONPATH"] = str(TOOLS_DIR) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        for byte_idx in range(4):
            defs = [f"-DOFF={off}", f"-DBYTE={byte_idx}"]
            # ASTIR + elf_run
            elf_path = tmp / f"c_{byte_idx}.elf"
            subprocess.check_call(
                [str(TINYCC_DIR / "astir-tcc"), *defs, str(src), "-o", str(elf_path)]
            )
            rc_a = subprocess.call([sys.executable, str(TOOLS_DIR / "elf_run.py"), str(elf_path)], env=env)
            astir_bytes.append(rc_a)

            # PCCIR + crt0
            obj_path = tmp / f"c_{byte_idx}.o"
            py_path = tmp / f"c_{byte_idx}.py"
            subprocess.check_call(
                [str(TINYCC_DIR / "pccir-tcc"), "-c", *defs, str(src), "-o", str(obj_path)]
            )
            py_path.write_text(pccir_to_py.materialize_file(str(obj_path)), encoding="utf-8")
            rc_p = subprocess.call([sys.executable, str(py_path)], env=env)
            pccir_bytes.append(rc_p)
        return astir_bytes, pccir_bytes
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _check_repro_alignment_table() -> None:
    expected_aligned = {
        0: [0x11, 0x22, 0x33, 0x44],
        4: [0x55, 0x66, 0x77, 0x88],
    }
    for off in (0, 1, 2, 4):
        ab, pb = _run_repro_both_chains(off)
        a_hex = " ".join(f"{b:02x}" for b in ab)
        p_hex = " ".join(f"{b:02x}" for b in pb)
        assert ab == pb, (
            f"Defect 2 divergence at OFF={off}: ASTIR+elf_run=[{a_hex}] vs PCCIR+crt0=[{p_hex}]"
        )
        if off in expected_aligned:
            assert ab == expected_aligned[off], (
                f"OFF={off}: expected {expected_aligned[off]}, got {ab}"
            )
            print(f"PASS repro OFF={off}: ASTIR=[{a_hex}] PCCIR=[{p_hex}]")
        else:
            # Defect 1 (open pending Vladimir's decision on trap site):
            # document current silent-misalign behavior without silently hacking a fix.
            print(f"XFAIL(Defect1-open) repro OFF={off}: ASTIR=[{a_hex}] PCCIR=[{p_hex}] (silent aligned word, awaiting trap-site decision)")


def main() -> None:
    _check_single_memory_and_crt0_intrinsics()
    _check_cross_chain_shared_memory()
    _check_repro_alignment_table()
    print("ALL align_and_two_memories checks PASSED (Defect 2 fixed; Defect 1 reproduced & awaiting decision)")


if __name__ == "__main__":
    main()
