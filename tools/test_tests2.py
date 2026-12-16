#!/usr/bin/env python3
"""Regression runner for curated tests/tests2/*.c against .expect files."""

import os
import sys
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import elf_ir  # noqa: E402


def find_libpy_root() -> Path | None:
    env = os.environ.get("LIBPY_ROOT")
    if env and (Path(env) / "libpy").is_dir():
        return Path(env)
    cand = ROOT.parent / "libpy_repo"
    if (cand / "libpy").is_dir():
        return cand
    cand2 = ROOT.parent / "libpy"
    if (cand2 / "libpy").is_dir():
        return cand2
    return None


def find_cc2() -> Path | None:
    env = os.environ.get("PCC_CC2")
    if env and Path(env).is_file():
        return Path(env)
    for name in ("cc2.python.exe", "cc2.python"):
        cand = ROOT.parent / "pcc" / name
        if cand.is_file():
            return cand
    return None


def main() -> int:
    t2 = ROOT / "tests" / "tests2"
    tests = sorted(p for p in t2.glob("*.c") if (t2 / f"{p.stem}.expect").exists())
    if not tests:
        print("No tests found in tests/tests2")
        return 1

    pccir_tcc = ROOT / "pccir-tcc"
    if not pccir_tcc.is_file():
        print(f"SKIP test_tests2: {pccir_tcc} not built")
        return 0

    cc2 = find_cc2()
    if cc2 is None:
        print("SKIP test_tests2: ../pcc/cc2.python[.exe] not found (set PCC_CC2)")
        return 0

    libpy_root = find_libpy_root()
    if libpy_root is None:
        print("SKIP test_tests2: ../libpy_repo not found (set LIBPY_ROOT)")
        return 0

    tcc_inc = ROOT / "include"
    libpy_inc = libpy_root / "libpy" / "include"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(libpy_root.resolve())

    passed = 0
    failed = []
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        for c in tests:
            exp = (t2 / f"{c.stem}.expect").read_text(encoding="utf-8", errors="replace")
            obj = work / f"{c.stem}.o"
            ir_txt = work / f"{c.stem}.pccir"
            py_out = work / f"{c.stem}.py"

            r1 = subprocess.run(
                [str(pccir_tcc), "-nostdinc", f"-I{tcc_inc}", f"-I{libpy_inc}", "-c", str(c), "-o", str(obj)],
                capture_output=True, text=True, timeout=10,
            )
            if r1.returncode != 0:
                failed.append((c.name, f"compile rc={r1.returncode}: {r1.stderr.strip()}"))
                continue

            _, text = elf_ir.decode_elf_file(str(obj))
            ir_txt.write_text(text, encoding="utf-8")

            r_cc2 = subprocess.run(
                [str(cc2), "-use-libpy", str(ir_txt)],
                capture_output=True, text=True, timeout=10,
            )
            if r_cc2.returncode != 0:
                failed.append((c.name, f"cc2 rc={r_cc2.returncode}: {r_cc2.stderr.strip()}"))
                continue
            py_out.write_text(r_cc2.stdout, encoding="utf-8")

            r_run = subprocess.run(
                [sys.executable, str(py_out)],
                cwd=str(work), capture_output=True, text=True, timeout=5, env=env,
            )
            if r_run.returncode != 0:
                failed.append((c.name, f"run rc={r_run.returncode}: {r_run.stderr.strip()}"))
                continue
            if r_run.stdout != exp:
                failed.append((c.name, f"mismatch got={r_run.stdout[:80]!r} exp={exp[:80]!r}"))
                continue
            passed += 1

    print(f"tests2 (pccir -> cc2.python): {passed}/{len(tests)} PASS")
    for name, msg in failed:
        print(f"  FAIL {name}: {msg}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
