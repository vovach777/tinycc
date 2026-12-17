#!/usr/bin/env python3
"""Regression runner for curated tests/tests2/*.c against .expect files using tools/pccir_to_py.py."""

import os
import sys
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import pccir_to_py  # noqa: E402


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

    libpy_root = find_libpy_root()
    if libpy_root is None:
        print("SKIP test_tests2: ../libpy_repo not found (set LIBPY_ROOT)")
        return 0

    tcc_inc = ROOT / "include"
    libpy_inc = libpy_root / "libpy" / "include"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(libpy_root.resolve()) + os.pathsep + str(Path(__file__).resolve().parent)

    passed = 0
    failed = []
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        for c in tests:
            exp = (t2 / f"{c.stem}.expect").read_text(encoding="utf-8", errors="replace")
            obj = work / f"{c.stem}.o"
            py_out = work / f"{c.stem}.py"

            r1 = subprocess.run(
                [str(pccir_tcc), "-nostdinc", f"-I{tcc_inc}", f"-I{libpy_inc}", "-c", str(c), "-o", str(obj)],
                capture_output=True, text=True, errors="replace", timeout=10,
            )
            if r1.returncode != 0:
                failed.append((c.name, f"compile rc={r1.returncode}: {r1.stderr.strip()}"))
                continue

            try:
                py_src = pccir_to_py.materialize_file(str(obj))
            except Exception as exc:
                failed.append((c.name, f"pccir_to_py err: {exc}"))
                continue
            py_out.write_text(py_src, encoding="utf-8")

            r_run = subprocess.run(
                [sys.executable, str(py_out)],
                cwd=str(work), capture_output=True, text=True, errors="replace", timeout=5, env=env,
            )
            if r_run.returncode != 0:
                failed.append((c.name, f"run rc={r_run.returncode}: {r_run.stderr.strip()}"))
                continue
            if r_run.stdout != exp:
                failed.append((c.name, f"mismatch got={r_run.stdout[:80]!r} exp={exp[:80]!r}"))
                continue
            passed += 1

    print(f"tests2 (pccir -> pccir_to_py): {passed}/{len(tests)} PASS")
    for name, msg in failed:
        print(f"  FAIL {name}: {msg}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
