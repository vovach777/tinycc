#!/usr/bin/env python3
"""Standalone tests for the 6 defects from 2026-12-17_request_argon_py_fnptr_crt0_v2.md."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import elf_ir  # noqa: E402
import elf_run  # noqa: E402
import pccir_to_py  # noqa: E402

ASTIR_TCC = str(ROOT / "astir-tcc")
PCCIR_TCC = str(ROOT / "pccir-tcc")


def test_1_astir_fnptr_in_memory(tmp: Path) -> None:
    """Defect 1.1: ASTIR function pointers in arrays and structs."""
    c = tmp / "fnptr_mem.c"
    elf = tmp / "fnptr_mem.elf"
    c.write_text(
        "static int add1(int x){ return x + 1; }\n"
        "static int dbl(int x){ return x * 2; }\n"
        "struct ops { int (*op)(int); };\n"
        "int (*tab[2])(int) = { add1, dbl };\n"
        "int main(void){\n"
        "    struct ops o;\n"
        "    o.op = dbl;\n"
        "    return tab[0](tab[1](10)) + o.op(1);\n"
        "}\n",
        encoding="utf-8",
    )
    r = subprocess.run([ASTIR_TCC, str(c), "-o", str(elf)], capture_output=True, text=True)
    assert r.returncode == 0, f"astir-tcc failed: {r.stderr}"
    run = subprocess.run([sys.executable, str(ROOT / "tools" / "elf_run.py"), str(elf)], capture_output=True, text=True)
    assert run.returncode == 23, f"expected rc=23, got rc={run.returncode}, stderr={run.stderr!r}"


def test_2_pccir_cross_module_fnptr(tmp: Path) -> None:
    """Defect 1.2: PCCIR function pointer passed between two independently materialized modules."""
    ca = tmp / "mod_a.c"
    cb = tmp / "mod_b.c"
    oa = tmp / "mod_a.o"
    ob = tmp / "mod_b.o"
    ca.write_text(
        "typedef int (*fn_t)(int);\n"
        "static int a_fn(int x) { return x + 10; }\n"
        "fn_t get_a(void) { return a_fn; }\n"
        "int call_from_a(fn_t f, int x) { return f(x); }\n",
        encoding="utf-8",
    )
    cb.write_text(
        "typedef int (*fn_t)(int);\n"
        "static int b_fn(int x) { return x * 3; }\n"
        "fn_t get_b(void) { return b_fn; }\n"
        "int call_from_b(fn_t f, int x) { return f(x); }\n",
        encoding="utf-8",
    )
    subprocess.check_call([PCCIR_TCC, "-c", str(ca), "-o", str(oa)])
    subprocess.check_call([PCCIR_TCC, "-c", str(cb), "-o", str(ob)])

    pya = tmp / "mod_a.py"
    pyb = tmp / "mod_b.py"
    pya.write_text(pccir_to_py.materialize_file(str(oa)), encoding="utf-8")
    pyb.write_text(pccir_to_py.materialize_file(str(ob)), encoding="utf-8")

    # Run in a clean subprocess with LIBPY_ROOT / ../libpy_repo on PYTHONPATH
    env = os.environ.copy()
    for cand in (env.get("LIBPY_ROOT", ""), str(ROOT.parent / "libpy_repo"), str(ROOT.parent / "libpy")):
        if cand and os.path.isdir(os.path.join(cand, "libpy")):
            env["PYTHONPATH"] = os.path.abspath(cand) + os.pathsep + str(ROOT / "tools")
            break
    driver = (
        f"import sys; sys.path.insert(0, {str(tmp)!r});\n"
        "import mod_a, mod_b\n"
        "fa = mod_a._get_a()\n"
        "fb = mod_b._get_b()\n"
        "r1 = mod_b._call_from_b(fa, 7)\n"
        "r2 = mod_a._call_from_a(fb, 7)\n"
        "assert r1 == 17, f'expected a_fn(7)==17, got {r1}'\n"
        "assert r2 == 21, f'expected b_fn(7)==21, got {r2}'\n"
    )
    run = subprocess.run([sys.executable, "-c", driver], env=env, capture_output=True, text=True)
    assert run.returncode == 0, f"cross-module fnptr failed:\n{run.stderr}"


def test_3_astir_asm_input_single_eval(tmp: Path) -> None:
    """Defect 1.3: ASTIR __asm__ must evaluate input operand once even when referenced twice."""
    c = tmp / "asm_once.c"
    elf = tmp / "asm_once.elf"
    c.write_text(
        "__asm__(\"_calls = 0\");\n"
        "int tick(void) { __asm__(\"global _calls; _calls += 1\"); return 10; }\n"
        "int main(void) {\n"
        "    int x = 0;\n"
        "    int c = 0;\n"
        "    __asm__(\"%0 = %1 + %1\" : \"=r\"(x) : \"r\"(tick()));\n"
        "    __asm__(\"%0 = _calls\" : \"=r\"(c));\n"
        "    return x + c * 100;\n"
        "}\n",
        encoding="utf-8",
    )
    r = subprocess.run([ASTIR_TCC, str(c), "-o", str(elf)], capture_output=True, text=True)
    assert r.returncode == 0, f"astir-tcc failed: {r.stderr}"
    run = subprocess.run([sys.executable, str(ROOT / "tools" / "elf_run.py"), str(elf)], capture_output=True, text=True)
    assert run.returncode == 120, f"expected rc=120 (x=20, calls=1), got rc={run.returncode}, stderr={run.stderr!r}"


def test_4_elf_ir_decodes_air_py_stmt(tmp: Path) -> None:
    """Defect 1.4: tools/elf_ir.py must decode AIR tag 0x1d (__asm__ inside function)."""
    c = tmp / "with_asm.c"
    o = tmp / "with_asm.o"
    c.write_text(
        "int main(void) {\n"
        "    int x = 0;\n"
        "    __asm__(\"x = 7\");\n"
        "    return x;\n"
        "}\n",
        encoding="utf-8",
    )
    subprocess.check_call([ASTIR_TCC, "-c", str(c), "-o", str(o)])
    sec_name, decoded = elf_ir.decode_elf_file(str(o))
    assert sec_name == ".astir" and "x = 7" in decoded, f"unexpected decode output: {decoded!r}"


def test_5_elf_run_dlclose_cleans_exports(tmp: Path) -> None:
    """Defect 1.5: dlclose in tools/elf_run.py must remove module exports from ns and dlsym."""
    c = tmp / "plug.c"
    o = tmp / "plug.o"
    so = tmp / "libplug.so"
    c.write_text("int plug_val(void) { return 42; }\n", encoding="utf-8")
    subprocess.check_call([ASTIR_TCC, "-c", str(c), "-o", str(o)])
    subprocess.check_call([ASTIR_TCC, "-shared", str(o), "-o", str(so)])

    loader = elf_run.ElfLoader([str(tmp)])
    h = loader.dlopen(str(so))
    assert h != 0, f"dlopen failed: {loader.dlerror()}"
    fn = loader.dlsym(h, "plug_val")
    assert callable(fn) and fn() == 42
    assert loader.dlsym(0, "plug_val") is fn
    assert loader.dlclose(h) == 0
    assert "plug_val" not in loader.ns, "plug_val leaked in loader.ns after dlclose"
    assert loader.dlsym(0, "plug_val") is None, "dlsym(0, 'plug_val') still resolves after dlclose"
    assert loader.dlsym(h, "plug_val") is None, "dlsym(h, 'plug_val') still resolves after dlclose"


def test_6_test_elf_ir_honors_libpy_root(tmp: Path) -> None:
    """Defect 1.6: tools/test_elf_ir.py must respect LIBPY_ROOT env var."""
    src = (ROOT / "tools" / "test_elf_ir.py").read_text(encoding="utf-8")
    assert "LIBPY_ROOT" in src, "tools/test_elf_ir.py does not reference LIBPY_ROOT"
    fake_root = tmp / "custom_libpy_root"
    (fake_root / "libpy").mkdir(parents=True)
    (fake_root / "libpy" / "process.py").write_text("# stub\n", encoding="utf-8")

    spec = importlib.util.spec_from_file_location("test_elf_ir_mod", str(ROOT / "tools" / "test_elf_ir.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert hasattr(mod, "find_libpy_root"), "test_elf_ir.py should expose find_libpy_root()"
    old = os.environ.get("LIBPY_ROOT")
    try:
        os.environ["LIBPY_ROOT"] = str(fake_root)
        got = mod.find_libpy_root()
        assert os.path.realpath(got) == os.path.realpath(str(fake_root)), f"expected {fake_root}, got {got}"
    finally:
        if old is None:
            os.environ.pop("LIBPY_ROOT", None)
        else:
            os.environ["LIBPY_ROOT"] = old


TESTS = [
    ("1.1 ASTIR fnptr in memory", test_1_astir_fnptr_in_memory),
    ("1.2 PCCIR cross-module fnptr", test_2_pccir_cross_module_fnptr),
    ("1.3 ASTIR __asm__ single eval", test_3_astir_asm_input_single_eval),
    ("1.4 elf_ir AIR tag 0x1d", test_4_elf_ir_decodes_air_py_stmt),
    ("1.5 elf_run dlclose cleanup", test_5_elf_run_dlclose_cleans_exports),
    ("1.6 test_elf_ir LIBPY_ROOT", test_6_test_elf_ir_honors_libpy_root),
]


def main() -> None:
    passed = 0
    failed = 0
    with tempfile.TemporaryDirectory(prefix="tcc_defects_v2_") as td:
        tmp = Path(td)
        for label, fn in TESTS:
            sub = tmp / label.split()[0].replace(".", "_")
            sub.mkdir(parents=True, exist_ok=True)
            try:
                fn(sub)
                print(f"PASS {label}")
                passed += 1
            except Exception as exc:
                print(f"FAIL {label}: {type(exc).__name__}: {exc}")
                failed += 1
    print(f"test_defects_v2: {passed}/{len(TESTS)} PASS, {failed} FAIL")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
