#!/usr/bin/env python3
"""Tests for the Function Pointer Model (section 2) and decorator-driven crt0.py (section 3)."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import crt0  # noqa: E402
import elf_run  # noqa: E402
import pccir_to_py  # noqa: E402

ASTIR_TCC = str(ROOT / "astir-tcc")
PCCIR_TCC = str(ROOT / "pccir-tcc")


def _libpy_env() -> dict:
    env = os.environ.copy()
    parts = [str(ROOT / "tools")]
    for cand in (env.get("LIBPY_ROOT", ""), str(ROOT.parent / "libpy_repo"), str(ROOT.parent / "libpy")):
        if cand and os.path.isdir(os.path.join(cand, "libpy")):
            parts.insert(0, os.path.abspath(cand))
            break
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def test_astir_fnptr_casts_cmp_null_and_miss(tmp: Path) -> None:
    """Test object <-> int casts (void*/long), comparisons p==f/p==0/if(p), and miss error."""
    c = tmp / "fnptr_model.c"
    elf = tmp / "fnptr_model.elf"
    c.write_text(
        "static int inc(int x) { return x + 1; }\n"
        "static int dec(int x) { return x - 1; }\n"
        "int (*gtab[2])(int) = { inc, dec };\n"
        "int main(void) {\n"
        "    int (*p)(int) = inc;\n"
        "    int (*q)(int) = 0;\n"
        "    int score = 0;\n"
        "    if (p) score = score + 1;\n"
        "    if (!q) score = score + 2;\n"
        "    if (p == inc) score = score + 4;\n"
        "    if (p == gtab[0]) score = score + 8;\n"
        "    if (q == 0) score = score + 16;\n"
        "    void *vp = (void *)dec;\n"
        "    int (*p2)(int) = (int (*)(int))vp;\n"
        "    if (p2 == dec) score = score + 32;\n"
        "    long addr = (long)p;\n"
        "    int (*p3)(int) = (int (*)(int))addr;\n"
        "    return score + p2(10) + p3(10);\n"  # 63 + 9 + 11 = 83
        "}\n",
        encoding="utf-8",
    )
    subprocess.check_call([ASTIR_TCC, str(c), "-o", str(elf)])
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "elf_run.py"), str(elf)], capture_output=True, text=True)
    assert r.returncode == 83, f"expected rc=83, got rc={r.returncode}, stderr={r.stderr!r}"

    # Invalid address miss must raise CInvalidFnPtrError with address, never KeyError/TypeError
    bad_c = tmp / "bad_fnptr.c"
    bad_elf = tmp / "bad_fnptr.elf"
    bad_c.write_text(
        "int main(void) {\n"
        "    long bogus = 0xdeadbeef;\n"
        "    int (*fp)(int) = (int (*)(int))bogus;\n"
        "    return fp(1);\n"
        "}\n",
        encoding="utf-8",
    )
    subprocess.check_call([ASTIR_TCC, str(bad_c), "-o", str(bad_elf)])
    r2 = subprocess.run([sys.executable, str(ROOT / "tools" / "elf_run.py"), str(bad_elf)], capture_output=True, text=True)
    assert r2.returncode != 0
    assert "CInvalidFnPtrError" in r2.stderr and "0xdeadbeef" in r2.stderr, r2.stderr


def test_dlclose_clears_fn_registry(tmp: Path) -> None:
    """dlclose must purge entries from _FN whose __globals__ is the closed module namespace."""
    c = tmp / "plug_fn.c"
    o = tmp / "plug_fn.o"
    so = tmp / "libplug_fn.so"
    c.write_text("int plug_double(int x) { return x * 2; }\n", encoding="utf-8")
    subprocess.check_call([ASTIR_TCC, "-c", str(c), "-o", str(o)])
    subprocess.check_call([ASTIR_TCC, "-shared", str(o), "-o", str(so)])

    loader = elf_run.ElfLoader([str(tmp)])
    h = loader.dlopen(str(so))
    fn = loader.dlsym(h, "plug_double")
    addr = crt0.fn_to_addr(fn)
    assert addr != 0 and crt0.addr_to_fn(addr) is fn
    assert crt0.fn_call(addr, 21) == 42

    assert loader.dlclose(h) == 0
    try:
        crt0.addr_to_fn(addr)
        raise AssertionError("Expected CInvalidFnPtrError after dlclose")
    except crt0.CInvalidFnPtrError as err:
        assert err.addr == addr


def test_crt0_decorator_inline_vs_call_and_purity(tmp: Path) -> None:
    """Materializer reads @intrinsic(mode=...) and @pure/@const (memory ops: from the memory
    owner libpy/memops.py; others: from crt0.py) to switch inline vs call."""
    spec_default = pccir_to_py.load_crt0()
    assert spec_default.intrinsics["ld.i32"].mode == "inline"
    assert spec_default.intrinsics["ld.i32"].pure is True
    assert spec_default.intrinsics["ld.i32"].const is False
    assert spec_default.intrinsics["st.i32"].mode == "inline"
    assert spec_default.intrinsics["st.i32"].pure is False
    assert spec_default.intrinsics["int.tdiv"].mode == "call"
    assert spec_default.intrinsics["int.tdiv"].const is True
    assert spec_default.intrinsics["int.tdiv"].pure is True

    # Flip ld.i32 and st.i32 from mode="inline" to mode="call" in a temporary copy of the
    # memory owner's intrinsics (libpy/memops.py)
    memops_src = Path(crt0._memops.__file__).read_text(encoding="utf-8")
    flipped_src = (
        memops_src
        .replace('@intrinsic("ld.i32", mode="inline")', '@intrinsic("ld.i32", mode="call")', 1)
        .replace('@intrinsic("st.i32", mode="inline")', '@intrinsic("st.i32", mode="call")', 1)
    )
    memops_call = tmp / "memops_call.py"
    memops_call.write_text(flipped_src, encoding="utf-8")
    spec_call = pccir_to_py.load_crt0(memops_path=str(memops_call))
    assert spec_call.intrinsics["ld.i32"].mode == "call"
    assert spec_call.intrinsics["st.i32"].mode == "call"

    c = tmp / "sum_arr.c"
    o = tmp / "sum_arr.o"
    c.write_text(
        "int a[4] = {10, 20, 30, 40};\n"
        "int main(void) {\n"
        "    a[2] = a[2] + 5;\n"
        "    return a[0] + a[1] + a[2] + a[3];\n"  # 105
        "}\n",
        encoding="utf-8",
    )
    subprocess.check_call([PCCIR_TCC, "-c", str(c), "-o", str(o)])

    py_inline = pccir_to_py.materialize_file(str(o), abi=spec_default)
    py_call = pccir_to_py.materialize_file(str(o), abi=spec_call)

    assert "M.i32[" in py_inline and "_crt0.ld_i32(" not in py_inline and "_crt0.st_i32(" not in py_inline
    assert "_crt0.ld_i32(" in py_call and "_crt0.st_i32(" in py_call and "M.i32[" not in py_call

    env = _libpy_env()
    for name, src_py in (("inline.py", py_inline), ("call.py", py_call)):
        fp = tmp / name
        fp.write_text(src_py, encoding="utf-8")
        r = subprocess.run([sys.executable, str(fp)], env=env, capture_output=True, text=True)
        assert r.returncode == 105, f"{name}: expected rc=105, got rc={r.returncode}, stderr={r.stderr!r}"


def test_pccir_null_fnptr_raises_custom_error(tmp: Path) -> None:
    """PCCIR calling NULL or invalid fnptr raises CInvalidFnPtrError (never KeyError/TypeError)."""
    c = tmp / "pccir_bad_fp.c"
    o = tmp / "pccir_bad_fp.o"
    c.write_text(
        "int main(void) {\n"
        "    int (*fp)(int) = (int (*)(int))0x123456;\n"
        "    return fp(1);\n"
        "}\n",
        encoding="utf-8",
    )
    subprocess.check_call([PCCIR_TCC, "-c", str(c), "-o", str(o)])
    py = tmp / "pccir_bad_fp.py"
    py.write_text(pccir_to_py.materialize_file(str(o)), encoding="utf-8")
    r = subprocess.run([sys.executable, str(py)], env=_libpy_env(), capture_output=True, text=True)
    assert r.returncode != 0
    assert "CInvalidFnPtrError" in r.stderr and "0x123456" in r.stderr, r.stderr


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="tcc_fnptr_crt0_") as td:
        tmp = Path(td)
        test_astir_fnptr_casts_cmp_null_and_miss(tmp)
        test_dlclose_clears_fn_registry(tmp)
        test_crt0_decorator_inline_vs_call_and_purity(tmp)
        test_pccir_null_fnptr_raises_custom_error(tmp)
    print("test_fnptr_crt0: 4/4 PASS")


if __name__ == "__main__":
    main()
