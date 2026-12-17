#!/usr/bin/env python3
"""ABI contract and link-time validation tests for tools/pccir_to_py.py."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import pccir_to_py as m  # noqa: E402

TCC = str(ROOT / "pccir-tcc")
ABI_H = ROOT / "include" / "libpy_abi.h"


def compile_c(src: str, tmp: Path, name: str = "t") -> Path:
    c_path = tmp / f"{name}.c"
    o_path = tmp / f"{name}.o"
    c_path.write_text(src, encoding="utf-8")
    r = subprocess.run([TCC, "-c", str(c_path), "-o", str(o_path)], capture_output=True, text=True)
    assert r.returncode == 0, f"pccir-tcc failed:\n{r.stderr}"
    return o_path


def expect_abi_error(fn, substr: str, label: str) -> None:
    try:
        fn()
    except m.AbiLinkError as err:
        assert substr in str(err), f"{label}: expected {substr!r} in {err!r}"
        return
    raise AssertionError(f"{label}: expected AbiLinkError containing {substr!r}, but succeeded")


def test_unresolved_external_symbol(tmp: Path) -> None:
    o = compile_c("extern int foo_unknown(int x); int main(void) { return foo_unknown(7); }\n", tmp, "undef")
    expect_abi_error(lambda: m.materialize_file(str(o)), "_foo_unknown", "unresolved C symbol")
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "pccir_to_py.py"), str(o)], capture_output=True, text=True)
    assert r.returncode == 1 and "ABI link error" in r.stderr and "_foo_unknown" in r.stderr, r.stderr


def test_missing_op_template(tmp: Path) -> None:
    o = compile_c("int g; int main(void) { g = 42; return g; }\n", tmp, "missop")
    stripped = "\n".join(
        ln for ln in ABI_H.read_text(encoding="utf-8").splitlines()
        if not ln.startswith("#pragma pyabi op st.i32")
    )
    bad_abi = tmp / "no_st_i32.h"
    bad_abi.write_text(stripped + "\n", encoding="utf-8")
    abi = m.load_abi(str(bad_abi))
    expect_abi_error(lambda: m.materialize_file(str(o), abi=abi), "st.i32", "missing op template")


def test_format_rejections(tmp: Path) -> None:
    cases = [
        ("multiline", '#pragma pyabi version 1\n#pragma pyabi op st.i32 "a = 1\\nb = 2"\n', "single-line"),
        ("indented", '#pragma pyabi version 1\n#pragma pyabi op st.i32 "  a = 1"\n', "leading indentation"),
        ("no_version", '#pragma pyabi op st.i32 "a = 1"\n', "missing '#pragma pyabi version"),
        ("malformed", '#pragma pyabi version 1\n#pragma pyabi bogus foo "bar"\n', "malformed #pragma pyabi"),
    ]
    for name, text, expected in cases:
        p = tmp / f"{name}.h"
        p.write_text(text, encoding="utf-8")
        expect_abi_error(lambda path=str(p): m.load_abi(path), expected, name)


def test_materializer_purity_and_store_contract() -> None:
    src = (ROOT / "tools" / "pccir_to_py.py").read_text(encoding="utf-8")
    for forbidden in (r"\b_lrt\b", r"\bM\.", r"\b_heap\b", r"\b_io\b", r"\b_lc\b", r"\b_lm\b"):
        assert not re.search(forbidden, src), f"Forbidden LibPy token {forbidden} found in tools/pccir_to_py.py"

    for lineno, ln in enumerate(ABI_H.read_text(encoding="utf-8").splitlines(), 1):
        s = ln.strip()
        if s.startswith("#pragma pyabi op ") and any(k in s for k in (" st.", " stu.", " asg.")):
            assert "&" not in s and "%" not in s.replace("%a", "").replace("%v", ""), (
                f"Masking found in store op at libpy_abi.h:{lineno}: {s}"
            )


def test_mock_non_libpy_abi(tmp: Path) -> None:
    """Prove pccir_to_py.py works with a completely foreign (non-LibPy) ABI resource."""
    mock_abi = tmp / "mock_abi.h"
    mock_abi.write_text(
        '\n'.join([
            '#pragma pyabi version 1',
            '#pragma pyabi init "import struct as _st"',
            '#pragma pyabi init "_MEM = bytearray(65536)"',
            '#pragma pyabi op ld.i32 "_st.unpack_from(\'<i\', _MEM, %a)[0]"',
            '#pragma pyabi op st.i32 "_st.pack_into(\'<i\', _MEM, %a, %v)"',
            '#pragma pyabi op ldu.i32 "_st.unpack_from(\'<i\', _MEM, %a)[0]"',
            '#pragma pyabi op stu.i32 "_st.pack_into(\'<i\', _MEM, %a, %v)"',
            '#pragma pyabi op asg.i32 "(lambda a, v: (_st.pack_into(\'<i\', _MEM, a, v), v)[1])(%a, %v)"',
            '#pragma pyabi op mem.reserve "None"',
            '#pragma pyabi op mem.set_brk "None"',
            '#pragma pyabi op mem.alloc "0"',
            '#pragma pyabi op mem.free "None"',
            '#pragma pyabi op mem.put_bytes "_MEM[%a:%b] = %v"',
            '#pragma pyabi op mem.put_raw "_MEM[%a:%b] = bytes(%v)"',
            '#pragma pyabi op mem.close "None"',
        ]) + '\n',
        encoding="utf-8",
    )
    o = compile_c(
        "int arr[4] = {10, 20, 30, 40};\n"
        "int main(void) { int s = 0, i; for (i = 0; i < 4; i++) s += arr[i]; return s; }\n",
        tmp,
        "mock",
    )
    py_path = tmp / "mock.py"
    py_path.write_text(m.materialize_file(str(o), abi=m.load_abi(str(mock_abi))), encoding="utf-8")
    r = subprocess.run([sys.executable, str(py_path)], capture_output=True, text=True)
    assert r.returncode == 100, f"expected rc=100 from mock ABI, got rc={r.returncode} stderr={r.stderr!r}"


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="tcc_abi_test_") as td:
        tmp = Path(td)
        test_unresolved_external_symbol(tmp)
        test_missing_op_template(tmp)
        test_format_rejections(tmp)
        test_materializer_purity_and_store_contract()
        test_mock_non_libpy_abi(tmp)
    print("test_abi_link: 8/8 PASS")


if __name__ == "__main__":
    main()
