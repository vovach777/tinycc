#!/usr/bin/env python3
"""Tests for BUGREPORT v2 + align-provenance v6:
  - Defect 1: bare void* has A=1; `int *p = (int*)v` is a compile error (p.4),
    while `*(int*)v` poisons to `int __unaligned *` -> ldu_i32 / M.rd_u_i32 and
    reads exact bytes at OFF=0,1,2,4 in both ASTIR and PCCIR (FIXED).
  - Defect 2: single process memory (LibPy FlatMemory) & crt0 intrinsics in elf_run (FIXED).
  - Defect 3: void* alignment provenance (a4_imm/a8_imm aligned; a4_var/a8_var/u1_launder
    p.4 compile error; u1_launder_imm -> ldu_i32 / M.rd_u_i32) (FIXED).
  - Defect 4: ASTIR __unaligned & packed struct -> ldu_*/stu_* (FIXED).
  - Item 5: no redundant wrap/mask on loads, params, or in-range constants in PCCIR (FIXED).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
TINYCC_DIR = TOOLS_DIR.parent
sys.path.insert(0, str(TOOLS_DIR))

import crt0
import elf_ir
import elf_run
import pccir_to_py

REPRO_ERR_C = """\
unsigned char buf[16] = {0x11,0x22,0x33,0x44,0x55,0x66,0x77,0x88,
                         0x99,0xaa,0xbb,0xcc,0xdd,0xee,0xff,0x00};
int rd_void(void *v){ int *p = (int *)v; return *p; }
int main(void){ return (rd_void(buf + 1) >> 8) & 0xff; }
"""

REPRO_DEREF_C = """\
unsigned char buf[16] = {0x11,0x22,0x33,0x44,0x55,0x66,0x77,0x88,
                         0x99,0xaa,0xbb,0xcc,0xdd,0xee,0xff,0x00};
int rd_void(void *v){ return *(int *)v; }
int main(void){ return (rd_void(buf + OFF) >> (8*BYTE)) & 0xff; }
"""

ASTIR_UNALIGNED_C = """\
struct __attribute__((packed)) P { unsigned char tag; int x; };
unsigned char buf[16] = {0x11,0x22,0x33,0x44,0x55,0x66,0x77,0x88,
                         0x99,0xaa,0xbb,0xcc,0xdd,0xee,0xff,0x00};
int u1_var(int __unaligned *p) { void *v = p; int __unaligned *q = (int __unaligned *)v; return *q; }
int u1_imm(int __unaligned *p) { return *(int __unaligned *)(void *)p; }
void u1_st(int __unaligned *p, int val) { *p = val; }
int rd_packed(struct P *s) { return s->x; }
void wr_packed(struct P *s, int v) { s->x = v; }
int main(void) {
    int a = u1_var((int __unaligned *)(buf + 1));
    int b = u1_imm((int __unaligned *)(buf + 2));
    u1_st((int __unaligned *)(buf + 1), 0x12345678);
    int c = u1_var((int __unaligned *)(buf + 1));
    struct P *ps = (struct P *)buf;
    int d = rd_packed(ps);
    wr_packed(ps, 0x01020304);
    int e = rd_packed(ps);
    return (a == 0x55443322) + (b == 0x66554433) + (c == 0x12345678) + (d == 0x12345678) + (e == 0x01020304);
}
"""

VOIDPTR_VALID_C = """\
typedef long long i64;
int a4_imm(int *p) { return *(int *)(void *)p; }
i64 a8_imm(i64 *p) { return *(i64 *)(void *)p; }
int u1_launder_imm(int __unaligned *p) { return *(int *)(void *)p; }
int main(void) { return 0; }
"""

VOIDPTR_ERR_CASES = [
    ("a4_var", "int a4_var(int *p) { void *v = p; int *q = (int *)v; return *q; }\n"),
    ("a8_var", "typedef long long i64; i64 a8_var(i64 *p) { void *v = p; i64 *q = (i64 *)v; return *q; }\n"),
    ("u1_launder", "int u1_launder(int __unaligned *p) { void *v = p; int *q = (int *)v; return *q; }\n"),
]


def _check_single_memory_and_crt0_intrinsics() -> None:
    import libpy
    from libpy.process import FlatMemory

    assert not hasattr(elf_run, "FlatMemoryFabric"), (
        "Defect 2: elf_run still defines FlatMemoryFabric"
    )
    rt = libpy.get_runtime()
    assert isinstance(crt0.M, FlatMemory), f"crt0.M is {type(crt0.M)}, expected LibPy FlatMemory"
    assert crt0.M is rt.mem, "crt0.M is not libpy.get_runtime().mem"
    assert crt0._heap is rt.heap, "crt0._heap is not libpy.get_runtime().heap"

    loader = elf_run.ElfLoader(["."])
    assert loader.ns.get("M") is rt.mem
    assert loader.ns.get("builtin_mem") is rt.mem.buf
    assert loader.ns.get("builtin_malloc") == rt.heap.malloc
    assert loader.ns.get("builtin_free") == rt.heap.free
    assert loader.ns.get("builtin_realloc") == rt.heap.realloc

    for ty in ("i8", "u8", "i16", "u16", "i32", "u32", "i64", "u64", "f32", "f64"):
        assert loader.ns[f"ld_{ty}"] is getattr(crt0, f"ld_{ty}")
        assert loader.ns[f"load_{ty}"] is getattr(crt0, f"ld_{ty}")
        assert loader.ns[f"st_{ty}"] is getattr(crt0, f"st_{ty}")
        assert loader.ns[f"ldu_{ty}"] is getattr(crt0, f"ldu_{ty}")
        assert loader.ns[f"stu_{ty}"] is getattr(crt0, f"stu_{ty}")
    assert loader.ns["ld_ptr"] is crt0.ld_u64
    assert loader.ns["st_ptr"] is crt0.st_u64
    assert loader.ns["ldu_ptr"] is crt0.ldu_u64
    assert loader.ns["stu_ptr"] is crt0.stu_u64
    assert loader.ns["__tcc_align_check"] is crt0.align_check
    assert loader.ns["__tcc_align_cast"] is crt0.align_cast
    print("PASS Defect2: single_memory_and_crt0_intrinsics (LibPy FlatMemory + crt0)")


def _check_cross_chain_shared_memory() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="test_shared_mem_"))
    try:
        astir_c = tmp / "writer.c"
        astir_elf = tmp / "writer.elf"
        astir_c.write_text(
            "void write_magic(long addr, int val) { *(int *)addr = val; }\n"
            "int main(void) { return 0; }\n",
            encoding="utf-8",
        )
        subprocess.check_call([str(TINYCC_DIR / "astir-tcc"), "-fno-astir-inline", str(astir_c), "-o", str(astir_elf)])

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
        assert pccir_ns["M"] is loader.ns.get("M") is crt0.M

        addr = crt0._heap.malloc(16)
        try:
            write_magic(addr, 0x13572468)
            got = read_magic(addr)
            assert got == 0x13572468, f"Expected 0x13572468 across chains, got 0x{got:x}"
        finally:
            crt0._heap.free(addr)
        print("PASS Defect2: cross_chain_shared_memory (ASTIR write -> PCCIR read)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _check_astir_unaligned() -> None:
    """Defect 4: ASTIR emits ldu_*/stu_* for __unaligned and packed struct fields."""
    tmp = Path(tempfile.mkdtemp(prefix="test_astir_unal_"))
    try:
        src = tmp / "u.c"
        elf = tmp / "u.elf"
        src.write_text(ASTIR_UNALIGNED_C, encoding="utf-8")
        subprocess.check_call([str(TINYCC_DIR / "astir-tcc"), "-fno-astir-inline", str(src), "-o", str(elf)])
        py = elf_ir.read_elf64_sections(elf.read_bytes())[".pycode"].decode("utf-8")
        # The unaligned intrinsics may appear as calls or as LibPy's inline bodies (.pyabi).
        assert "ldu_i32(" in py or "M.rd_u_i32(" in py, f"Expected ldu_i32 in ASTIR .pycode:\n{py}"
        assert "stu_i32(" in py or "M.wr_u_i32(" in py, f"Expected stu_i32 in ASTIR .pycode:\n{py}"
        assert "ld_i32(" not in py and "M.i32[" not in py, f"Unexpected aligned ld_i32 in __unaligned code:\n{py}"
        assert "st_i32(" not in py, f"Unexpected aligned st_i32 in __unaligned code:\n{py}"
        rc = subprocess.call([sys.executable, str(TOOLS_DIR / "elf_run.py"), str(elf)])
        assert rc == 5, f"ASTIR __unaligned + packed test expected rc=5, got {rc}"
        print("PASS Defect4: ASTIR __unaligned & packed -> ldu_*/stu_* (5/5)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _check_voidptr_roundtrip_and_no_read_masks() -> None:
    """Defect 3 (FIXED) + Item 5 (no redundant read masks in PCCIR)."""
    tmp = Path(tempfile.mkdtemp(prefix="test_voidptr_rt_"))
    try:
        # 1. Valid immediate roundtrips: a4_imm/a8_imm aligned; u1_launder_imm -> ldu
        src = tmp / "rt.c"
        obj = tmp / "rt.o"
        elf = tmp / "rt.elf"
        src.write_text(VOIDPTR_VALID_C, encoding="utf-8")
        subprocess.check_call([str(TINYCC_DIR / "pccir-tcc"), "-c", str(src), "-o", str(obj)])
        py = pccir_to_py.materialize_file(str(obj))

        def _fn_body(text: str, name: str) -> str:
            m = re.search(rf"^def {name}\b.*?(?=^def |\Z)", text, re.M | re.S)
            assert m, f"Function {name} not found in:\n{text}"
            return m.group(0)

        b_a4_imm = _fn_body(py, "_a4_imm")
        b_a8_imm = _fn_body(py, "_a8_imm")
        b_u1_imm = _fn_body(py, "_u1_launder_imm")

        # Item 5: no redundant mask on param or M.i32 load in a4_imm
        assert "t1 = p8\n" in b_a4_imm, f"Item 5: redundant param mask in a4_imm:\n{b_a4_imm}"
        assert "M.i32[(t1) >> 2]" in b_a4_imm and "_crt0.mem_copy(" not in b_a4_imm and "M.rd_u_" not in b_a4_imm, (
            f"Defect 3: a4_imm must use aligned M.i32:\n{b_a4_imm}"
        )
        assert "M.i64[(t1) >> 3]" in b_a8_imm and "_crt0.mem_copy(" not in b_a8_imm and "M.rd_u_" not in b_a8_imm, (
            f"Defect 3: a8_imm must use aligned M.i64:\n{b_a8_imm}"
        )
        assert "M.rd_u_i32(" in b_u1_imm and "M.i32[" not in b_u1_imm, (
            f"Defect 3: u1_launder_imm must use M.rd_u_i32:\n{b_u1_imm}"
        )
        print("PASS Item5: no redundant wrap/mask on param/load in PCCIR a4_imm")

        # ASTIR must match identically
        subprocess.check_call([str(TINYCC_DIR / "astir-tcc"), "-fno-astir-inline", str(src), "-o", str(elf)])
        apy = elf_ir.read_elf64_sections(elf.read_bytes())[".pycode"].decode("utf-8")
        assert "ld_i32(" in _fn_body(apy, "a4_imm") and "ldu_i32(" not in _fn_body(apy, "a4_imm")
        assert "ld_i64(" in _fn_body(apy, "a8_imm") and "ldu_i64(" not in _fn_body(apy, "a8_imm")
        assert "ldu_i32(" in _fn_body(apy, "u1_launder_imm")

        # 2. Invalid variable assignments (a4_var, a8_var, u1_launder) -> p.4 compile error in BOTH chains
        for name, code in VOIDPTR_ERR_CASES:
            cpath = tmp / f"{name}.c"
            cpath.write_text(code, encoding="utf-8")
            for compiler in ("pccir-tcc", "astir-tcc"):
                r = subprocess.run(
                    [str(TINYCC_DIR / compiler), "-c", str(cpath), "-o", str(tmp / f"{name}.o")],
                    capture_output=True, text=True,
                )
                assert r.returncode != 0 and "assignment discards alignment" in r.stderr, (
                    f"Defect 3 ({compiler}): {name} expected p.4 error, got rc={r.returncode} stderr={r.stderr!r}"
                )
        print("PASS Defect3: void* alignment provenance (a4_imm/a8_imm aligned; a4_var/a8_var/u1_launder err p.4; u1_launder_imm ldu)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _run_repro_both_chains(off: int) -> tuple[list[int], list[int]]:
    tmp = Path(tempfile.mkdtemp(prefix=f"test_align_off{off}_"))
    try:
        src = tmp / "c.c"
        src.write_text(REPRO_DEREF_C, encoding="utf-8")
        astir_bytes: list[int] = []
        pccir_bytes: list[int] = []
        env = os.environ.copy()
        env["PYTHONPATH"] = str(TOOLS_DIR) + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
        )
        for byte_idx in range(4):
            defs = [f"-DOFF={off}", f"-DBYTE={byte_idx}"]
            elf_path = tmp / f"c_{byte_idx}.elf"
            subprocess.check_call(
                [str(TINYCC_DIR / "astir-tcc"), *defs, str(src), "-o", str(elf_path)]
            )
            rc_a = subprocess.call([sys.executable, str(TOOLS_DIR / "elf_run.py"), str(elf_path)], env=env)
            astir_bytes.append(rc_a)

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
    # 1. `int *p = (int *)v` from bare void* MUST be a p.4 compile error in both chains
    tmp = Path(tempfile.mkdtemp(prefix="test_defect1_err_"))
    try:
        src = tmp / "err.c"
        src.write_text(REPRO_ERR_C, encoding="utf-8")
        for compiler in ("pccir-tcc", "astir-tcc"):
            r = subprocess.run(
                [str(TINYCC_DIR / compiler), "-c", str(src), "-o", str(tmp / "err.o")],
                capture_output=True, text=True,
            )
            assert r.returncode != 0 and "assignment discards alignment" in r.stderr, (
                f"Defect 1 ({compiler}): expected p.4 error for `int *p = (int *)v`, got rc={r.returncode} stderr={r.stderr!r}"
            )
        print("PASS Defect1: `int *p = (int *)v` rejected with p.4 compile error (ASTIR & PCCIR)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 2. `*(int *)v` uses ldu_i32 / M.rd_u_i32 and returns exact bytes at OFF=0, 1, 2, 4
    expected = {
        0: [0x11, 0x22, 0x33, 0x44],
        1: [0x22, 0x33, 0x44, 0x55],
        2: [0x33, 0x44, 0x55, 0x66],
        4: [0x55, 0x66, 0x77, 0x88],
    }
    for off in (0, 1, 2, 4):
        ab, pb = _run_repro_both_chains(off)
        a_hex = " ".join(f"{b:02x}" for b in ab)
        p_hex = " ".join(f"{b:02x}" for b in pb)
        assert ab == pb == expected[off], (
            f"Defect 1 at OFF={off}: expected {expected[off]}, ASTIR=[{a_hex}] PCCIR=[{p_hex}]"
        )
        print(f"PASS Defect1 repro OFF={off}: ASTIR=[{a_hex}] PCCIR=[{p_hex}]")


def main() -> None:
    _check_single_memory_and_crt0_intrinsics()
    _check_cross_chain_shared_memory()
    _check_astir_unaligned()
    _check_voidptr_roundtrip_and_no_read_masks()
    _check_repro_alignment_table()
    print("ALL align_and_two_memories checks PASSED (Defects 1, 2, 3, 4 & Item 5 ALL FIXED)")


if __name__ == "__main__":
    main()
