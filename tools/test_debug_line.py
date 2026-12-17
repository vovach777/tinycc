#!/usr/bin/env python3
"""Tests for -g C debug line info -> Python co_filename & co_linetable (ASTIR & PCCIR).

Verifies:
  1. Single TU with included header.h (static inline helper) + foo.c (main):
     - main.__code__.co_filename ends with foo.c, helper.__code__.co_filename ends with header.h
     - co_lines() maps bytecode instructions to exact C line numbers
     - Runtime traceback (ZeroDivisionError) reports exact foo.c:<line> and header.h:<line>
     - Normal execution returns expected value
  2. Separate compilation (-g -c a.c + -g -c b.c -> link):
     - Functions from a.c report a.c, functions from b.c report b.c
  3. Without -g:
     - Zero #@line markers emitted in .pycode (ASTIR) and materialized .py (PCCIR)
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)

import crt0
from elf_ir import decode_astir_section, decode_pccir_section, read_elf64_sections
from elf_run import ElfLoader
import pccir_to_py

ASTIR_TCC = os.path.join(ROOT, "astir-tcc")
PCCIR_TCC = os.path.join(ROOT, "pccir-tcc")

HEADER_H = """\
/* line 1 */
/* line 2 */
static inline int sq_div(int x, int d) {
    int r = x * x;
    return r / d;
}
"""
# In HEADER_H:
# line 3: def sq_div
# line 4: int r = x * x;
# line 5: return r / d;

FOO_C = """\
#include "header.h"

int run_case(int d) {
    int a = 6;
    int b = sq_div(a, d);
    return b + 30;
}

int main(void) {
    return run_case(3);
}
"""
# In FOO_C:
# line 3: int run_case(int d)
# line 4: int a = 6;
# line 5: int b = sq_div(a, d);
# line 6: return b + 30;
# line 9: int main(void)
# line 10: return run_case(3);

MOD_A_C = """\
/* mod_a line 1 */
int add_one(int x) {
    return x + 1;
}
"""

BRANCH_C = """\
int branch_div(int n, int d) {
    int acc = 0;
    int i = 0;
    while (i < n) {
        if (i == 2) {
            acc = acc + (100 / d);
        } else {
            acc = acc + i;
        }
        i = i + 1;
    }
    return acc;
}
int main(void) {
    return branch_div(4, 2);
}
"""
# line 6: acc = acc + (100 / d);

MOD_B_C = """\
/* mod_b line 1 */
extern int add_one(int x);
int call_add(int x) {
    return add_one(x) * 2;
}
int main(void) {
    return call_add(20);
}
"""


def run_cmd(cmd: list[str], cwd: str) -> None:
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}")


def find_fn_by_suffix(ns: dict, suffix: str):
    for k, v in ns.items():
        if callable(v) and hasattr(v, "__code__") and (k == suffix or k.endswith("_" + suffix) or k == "_" + suffix):
            return k, v
    raise AssertionError(f"Function matching {suffix!r} not found in keys: {sorted(ns.keys())}")


def test_astir_debug_lines(tmp: str) -> None:
    elf_g = os.path.join(tmp, "foo_astir_g.elf")
    elf_nog = os.path.join(tmp, "foo_astir_nog.elf")

    run_cmd([ASTIR_TCC, "-g", "foo.c", "-o", elf_g], cwd=tmp)
    run_cmd([ASTIR_TCC, "foo.c", "-o", elf_nog], cwd=tmp)

    # 1. Without -g: no #@line markers
    secs_nog = read_elf64_sections(open(elf_nog, "rb").read())
    py_nog = secs_nog[".pycode"].decode("utf-8")
    assert "#@line " not in py_nog, f"Unexpected #@line without -g:\n{py_nog}"

    # 2. With -g: AIR_LINE decodes cleanly and #@line markers are present
    secs_g = read_elf64_sections(open(elf_g, "rb").read())
    air_txt = decode_astir_section(secs_g[".astir"])
    assert "LINE " in air_txt, f"Expected LINE records in decoded .astir:\n{air_txt}"
    py_g = secs_g[".pycode"].decode("utf-8")
    assert "#@line " in py_g, f"Expected #@line markers in .pycode:\n{py_g}"

    # 3. Load via ElfLoader (uses crt0.compile_c_py)
    loader = ElfLoader([tmp])
    loader.load_elf(elf_g)
    main_fn = loader.ns["main"]
    run_case_fn = loader.ns["run_case"]
    _, sq_fn = find_fn_by_suffix(loader.ns, "sq_div")

    assert main_fn() == 42, f"Expected 42, got {main_fn()}"
    assert main_fn.__code__.co_filename.endswith("foo.c"), f"main co_filename={main_fn.__code__.co_filename!r}"
    assert run_case_fn.__code__.co_filename.endswith("foo.c"), f"run_case co_filename={run_case_fn.__code__.co_filename!r}"
    assert sq_fn.__code__.co_filename.endswith("header.h"), f"sq_div co_filename={sq_fn.__code__.co_filename!r}"

    sq_lines = {ln for _, _, ln in sq_fn.__code__.co_lines() if ln is not None}
    rc_lines = {ln for _, _, ln in run_case_fn.__code__.co_lines() if ln is not None}
    assert 5 in sq_lines, f"Expected C line 5 in sq_div co_lines, got {sq_lines}"
    assert 5 in rc_lines, f"Expected C line 5 in run_case co_lines, got {rc_lines}"

    # 4. Traceback on division by zero reports exact foo.c:5 and header.h:5
    try:
        run_case_fn(0)
        raise AssertionError("Expected ZeroDivisionError")
    except ZeroDivisionError as exc:
        tb = traceback.extract_tb(exc.__traceback__)
        c_frames = [(os.path.basename(f.filename), f.name, f.lineno) for f in tb if f.filename.endswith((".c", ".h"))]
        assert ("foo.c", "run_case", 5) in c_frames, f"ASTIR traceback missing foo.c:5: {c_frames}"
        assert any(fn == "header.h" and ln == 5 for fn, _, ln in c_frames), f"ASTIR traceback missing header.h:5: {c_frames}"

    print("[PASS] ASTIR -g: foo.c + header.h co_filename, co_linetable, traceback, no-g clean")


def test_pccir_debug_lines(tmp: str) -> None:
    elf_g = os.path.join(tmp, "foo_pccir_g.elf")
    elf_nog = os.path.join(tmp, "foo_pccir_nog.elf")

    run_cmd([PCCIR_TCC, "-g", "foo.c", "-o", elf_g], cwd=tmp)
    run_cmd([PCCIR_TCC, "foo.c", "-o", elf_nog], cwd=tmp)

    # 1. Without -g: no #@line markers
    py_nog = pccir_to_py.materialize_file(elf_nog)
    assert "#@line " not in py_nog, "Unexpected #@line in PCCIR without -g"

    # 2. With -g: $ @line pragmas present in .pccir and #@line in materialized .py
    secs_g = read_elf64_sections(open(elf_g, "rb").read())
    pir_txt = decode_pccir_section(secs_g[".pccir"])
    assert "$ @fline " in pir_txt and "$ @line " in pir_txt, f"Missing @fline/@line in .pccir:\n{pir_txt[:600]}"
    py_g = pccir_to_py.materialize_file(elf_g)
    assert "#@line " in py_g, "Missing #@line in materialized PCCIR Python"

    # 3. Execute via pccir_to_py.exec_module (uses crt0.compile_c_py)
    ns = pccir_to_py.exec_module(py_g, default_filename=elf_g)
    main_fn = ns["_main"]
    run_case_fn = ns["_run_case"]
    _, sq_fn = find_fn_by_suffix(ns, "sq_div")

    assert main_fn() == 42, f"Expected 42, got {main_fn()}"
    assert main_fn.__code__.co_filename.endswith("foo.c"), f"main co_filename={main_fn.__code__.co_filename!r}"
    assert run_case_fn.__code__.co_filename.endswith("foo.c"), f"run_case co_filename={run_case_fn.__code__.co_filename!r}"
    assert sq_fn.__code__.co_filename.endswith("header.h"), f"sq_div co_filename={sq_fn.__code__.co_filename!r}"

    sq_lines = {ln for _, _, ln in sq_fn.__code__.co_lines() if ln is not None}
    rc_lines = {ln for _, _, ln in run_case_fn.__code__.co_lines() if ln is not None}
    assert 5 in sq_lines, f"Expected C line 5 in PCCIR sq_div co_lines, got {sq_lines}"
    assert 5 in rc_lines, f"Expected C line 5 in PCCIR run_case co_lines, got {rc_lines}"

    # 4. Traceback on division by zero reports exact foo.c:5 and header.h:5
    try:
        run_case_fn(0)
        raise AssertionError("Expected ZeroDivisionError")
    except ZeroDivisionError as exc:
        tb = traceback.extract_tb(exc.__traceback__)
        c_frames = [(os.path.basename(f.filename), f.name, f.lineno) for f in tb if f.filename.endswith((".c", ".h"))]
        assert ("foo.c", "_run_case", 5) in c_frames, f"PCCIR traceback missing foo.c:5: {c_frames}"
        assert any(fn == "header.h" and ln == 5 for fn, _, ln in c_frames), f"PCCIR traceback missing header.h:5: {c_frames}"

    print("[PASS] PCCIR -g: foo.c + header.h co_filename, co_linetable, traceback, no-g clean")


def test_separate_compilation_debug_lines(tmp: str) -> None:
    # ASTIR separate compilation
    run_cmd([ASTIR_TCC, "-g", "-c", "mod_a.c", "-o", "mod_a_air.o"], cwd=tmp)
    run_cmd([ASTIR_TCC, "-g", "-c", "mod_b.c", "-o", "mod_b_air.o"], cwd=tmp)
    run_cmd([ASTIR_TCC, "mod_a_air.o", "mod_b_air.o", "-o", "sep_air.elf"], cwd=tmp)

    loader = ElfLoader([tmp])
    loader.load_elf(os.path.join(tmp, "sep_air.elf"))
    assert loader.ns["main"]() == 42
    assert loader.ns["add_one"].__code__.co_filename.endswith("mod_a.c")
    assert loader.ns["call_add"].__code__.co_filename.endswith("mod_b.c")
    assert loader.ns["main"].__code__.co_filename.endswith("mod_b.c")

    # PCCIR separate compilation
    run_cmd([PCCIR_TCC, "-g", "-c", "mod_a.c", "-o", "mod_a_pir.o"], cwd=tmp)
    run_cmd([PCCIR_TCC, "-g", "-c", "mod_b.c", "-o", "mod_b_pir.o"], cwd=tmp)
    run_cmd([PCCIR_TCC, "mod_a_pir.o", "mod_b_pir.o", "-o", "sep_pir.elf"], cwd=tmp)

    py_src = pccir_to_py.materialize_file(os.path.join(tmp, "sep_pir.elf"))
    ns = pccir_to_py.exec_module(py_src, default_filename="sep_pir.elf")
    assert ns["_main"]() == 42
    assert ns["_add_one"].__code__.co_filename.endswith("mod_a.c")
    assert ns["_call_add"].__code__.co_filename.endswith("mod_b.c")
    assert ns["_main"].__code__.co_filename.endswith("mod_b.c")

    print("[PASS] Separate compilation -g: mod_a.c & mod_b.c per-function co_filename (ASTIR & PCCIR)")


def test_branched_debug_lines(tmp: str) -> None:
    # ASTIR branched (while + if/else)
    run_cmd([ASTIR_TCC, "-g", "branch.c", "-o", "branch_air.elf"], cwd=tmp)
    loader = ElfLoader([tmp])
    loader.load_elf(os.path.join(tmp, "branch_air.elf"))
    assert loader.ns["main"]() == 54  # 0 + 1 + 50 + 3
    try:
        loader.ns["branch_div"](4, 0)
        raise AssertionError("Expected ZeroDivisionError in ASTIR branch_div")
    except ZeroDivisionError as exc:
        tb = traceback.extract_tb(exc.__traceback__)
        c_frames = [(os.path.basename(f.filename), f.lineno) for f in tb if f.filename.endswith(".c")]
        assert ("branch.c", 6) in c_frames, f"ASTIR branch traceback missing branch.c:6: {c_frames}"

    # PCCIR branched (CFG blocks)
    run_cmd([PCCIR_TCC, "-g", "branch.c", "-o", "branch_pir.elf"], cwd=tmp)
    py_src = pccir_to_py.materialize_file(os.path.join(tmp, "branch_pir.elf"))
    ns = pccir_to_py.exec_module(py_src, default_filename="branch_pir.elf")
    assert ns["_main"]() == 54
    try:
        ns["_branch_div"](4, 0)
        raise AssertionError("Expected ZeroDivisionError in PCCIR branch_div")
    except ZeroDivisionError as exc:
        tb = traceback.extract_tb(exc.__traceback__)
        c_frames = [(os.path.basename(f.filename), f.lineno) for f in tb if f.filename.endswith(".c")]
        assert ("branch.c", 6) in c_frames, f"PCCIR branch traceback missing branch.c:6: {c_frames}"

    print("[PASS] Branched CFG -g: while + if/else traceback branch.c:6 (ASTIR & PCCIR)")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="tcc_dbgline_") as tmp:
        open(os.path.join(tmp, "header.h"), "w").write(HEADER_H)
        open(os.path.join(tmp, "foo.c"), "w").write(FOO_C)
        open(os.path.join(tmp, "mod_a.c"), "w").write(MOD_A_C)
        open(os.path.join(tmp, "mod_b.c"), "w").write(MOD_B_C)
        open(os.path.join(tmp, "branch.c"), "w").write(BRANCH_C)

        test_astir_debug_lines(tmp)
        test_pccir_debug_lines(tmp)
        test_separate_compilation_debug_lines(tmp)
        test_branched_debug_lines(tmp)

    print("ALL DEBUG LINE TESTS PASSED")


if __name__ == "__main__":
    main()
