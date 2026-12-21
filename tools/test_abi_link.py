#!/usr/bin/env python3
"""Contract and link-time validation tests for tools/pccir_to_py.py.

The single contract source is tools/crt0.py: CRT0_ABI_VERSION, CRT0_INIT,
CRT0_SYMS / CRT0_FNS tables, and @intrinsic / @pure / @const decorators.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import pccir_to_py as m  # noqa: E402

TCC = str(ROOT / "pccir-tcc")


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
    spec = m.load_crt0()
    del spec.ops["st.i32"]
    expect_abi_error(lambda: m.materialize_file(str(o), abi=spec), "st.i32", "missing op template")


def _mock_crt0(version: str = "CRT0_ABI_VERSION = 3", inits: str = 'CRT0_INIT = ["import os"]',
               syms: str = "CRT0_SYMS = {}", extra: str = "") -> str:
    return "\n".join(line for line in (version, inits, syms, extra) if line) + "\n"


def test_contract_format_rejections(tmp: Path) -> None:
    cases = [
        ("no_version", _mock_crt0(version=""), "missing CRT0_ABI_VERSION"),
        ("bad_init", _mock_crt0(inits='CRT0_INIT = "not-a-list"'), "CRT0_INIT must be a list of strings"),
        ("bad_syms", _mock_crt0(syms='CRT0_SYMS = ["not", "a", "dict"]'), "CRT0_SYMS must be a dict"),
        ("bad_mode", _mock_crt0(extra='@intrinsic("ld.i32", mode="sideways")\ndef ld_i32(a):\n    return a\n'), "invalid mode"),
        ("multi_stmt_inline", _mock_crt0(extra='@intrinsic("ld.i32")\ndef ld_i32(a):\n    x = a\n    return x\n'), "single statement"),
    ]
    for name, text, expected in cases:
        p = tmp / f"{name}.py"
        p.write_text(text, encoding="utf-8")
        expect_abi_error(lambda path=str(p): m.load_crt0(path), expected, name)


def test_materializer_purity_and_contract_completeness() -> None:
    src = (ROOT / "tools" / "pccir_to_py.py").read_text(encoding="utf-8")
    for forbidden in (r"\b_lrt\b", r"\bM\.", r"\b_heap\b", r"\b_io\b", r"\b_lc\b", r"\b_lm\b"):
        assert not re.search(forbidden, src), f"Forbidden LibPy token {forbidden} found in tools/pccir_to_py.py"

    spec = m.load_crt0()
    assert spec.version > 0 and spec.source_path.endswith("crt0.py")
    assert spec.syms and spec.fns, "crt0.py must provide CRT0_SYMS / CRT0_FNS tables"
    types = ("i8", "u8", "i16", "u16", "i32", "u32", "i64", "u64", "f32", "f64")
    required = {f"{prefix}.{t}" for prefix in ("ld", "st", "ldu", "stu", "asg") for t in types}
    required |= {
        "mem.alloc", "mem.free", "mem.copy", "mem.put_bytes", "mem.put_raw", "mem.close", "mem.mkargv",
        "fn.to_addr", "fn.from_addr", "fn.resolve", "flt.f32", "int.tdiv", "int.tmod", "sj.exc",
    }
    missing = required - set(spec.ops)
    assert not missing, f"crt0.py contract is missing ops: {sorted(missing)}"


def test_mock_foreign_crt0(tmp: Path) -> None:
    """Prove the materializer works with a completely foreign (non-LibPy) crt0 contract."""
    mock = tmp / "mock_crt0.py"
    mock.write_text("\n".join([
        "CRT0_ABI_VERSION = 3",
        'CRT0_INIT = ["import struct as _st", "_MEM = bytearray(65536)"]',
        "CRT0_SYMS = {}",
        "CRT0_FNS = {}",
        'def intrinsic(op, *, mode="inline", pure=False, const=False):',
        "    def deco(fn):",
        "        return fn",
        "    return deco",
        '@intrinsic("ld.i32")',
        "def ld_i32(a):",
        "    return _st.unpack_from('<i', _MEM, a)[0]",
        '@intrinsic("st.i32")',
        "def st_i32(a, v):",
        "    _st.pack_into('<i', _MEM, a, v)",
        '@intrinsic("ldu.i32")',
        "def ldu_i32(a):",
        "    return _st.unpack_from('<i', _MEM, a)[0]",
        '@intrinsic("stu.i32")',
        "def stu_i32(a, v):",
        "    _st.pack_into('<i', _MEM, a, v)",
        '@intrinsic("asg.i32")',
        "def asg_i32(a, v):",
        "    return _st.pack_into('<i', _MEM, a, v) or v",
        '@intrinsic("mem.reserve")',
        "def mem_reserve(n):",
        "    return None",
        '@intrinsic("mem.set_brk")',
        "def mem_set_brk(n):",
        "    return None",
        '@intrinsic("mem.alloc")',
        "def mem_alloc(n):",
        "    return 0",
        '@intrinsic("mem.free")',
        "def mem_free(a):",
        "    return None",
        '@intrinsic("mem.put_bytes")',
        "def mem_put_bytes(a, b, v):",
        "    _MEM[a:b] = v",
        '@intrinsic("mem.put_raw")',
        "def mem_put_raw(a, b, v):",
        "    _MEM[a:b] = bytes(v)",
        '@intrinsic("mem.close")',
        "def mem_close():",
        "    return None",
    ]) + "\n", encoding="utf-8")
    o = compile_c(
        "int arr[4] = {10, 20, 30, 40};\n"
        "int main(void) { int s = 0, i; for (i = 0; i < 4; i++) s += arr[i]; return s; }\n",
        tmp,
        "mock",
    )
    py_path = tmp / "mock.py"
    py_path.write_text(m.materialize_file(str(o), abi=m.load_crt0(str(mock))), encoding="utf-8")
    r = subprocess.run([sys.executable, str(py_path)], capture_output=True, text=True)
    assert r.returncode == 100, f"expected rc=100 from mock crt0, got rc={r.returncode} stderr={r.stderr!r}"


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="tcc_abi_test_") as td:
        tmp = Path(td)
        test_unresolved_external_symbol(tmp)
        test_missing_op_template(tmp)
        test_contract_format_rejections(tmp)
        test_materializer_purity_and_contract_completeness()
        test_mock_foreign_crt0(tmp)
    print("test_abi_link: 5/5 PASS")


if __name__ == "__main__":
    main()
