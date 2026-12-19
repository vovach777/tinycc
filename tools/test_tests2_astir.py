#!/usr/bin/env python3
"""Gate runner for tests/tests2/*.c via ASTIR + elf_run.py, with:
  1. Verification against .expect files.
  2. Explicit known-failures allowlist (tests/tests2/astir_known_failures.txt):
     - New failure not in the list -> FAIL (red).
     - Listed test that now passes -> FAIL (signal to remove from list).
  3. Differential check ASTIR vs PCCIR on every tests2 test compiled by both
     backends (stdout + exit code): mismatch -> FAIL unless the known-failures
     entry explicitly contains 'расходится, причина'.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import pccir_to_py  # noqa: E402


def find_libpy_root() -> Path | None:
    env = os.environ.get("LIBPY_ROOT")
    if env and (Path(env) / "libpy").is_dir():
        return Path(env)
    for cand in (ROOT.parent / "libpy_repo", ROOT.parent / "libpy"):
        if (cand / "libpy").is_dir():
            return cand
    return None


def load_known_failures(path: Path) -> dict[str, str]:
    known: dict[str, str] = {}
    if not path.is_file():
        return known
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "|" not in line:
            raise ValueError(f"{path}:{lineno}: expected '<test.c> | <reason>'")
        name, reason = line.split("|", 1)
        name = name.strip()
        reason = reason.strip()
        if not name or not reason:
            raise ValueError(f"{path}:{lineno}: empty name or reason")
        known[name] = reason
    return known


def main() -> int:
    t2 = ROOT / "tests" / "tests2"
    tests = sorted(p for p in t2.glob("*.c") if (t2 / f"{p.stem}.expect").exists())
    if not tests:
        print("No tests found in tests/tests2")
        return 1

    astir_tcc = ROOT / "astir-tcc"
    pccir_tcc = ROOT / "pccir-tcc"
    elf_run = ROOT / "tools" / "elf_run.py"
    if not astir_tcc.is_file() or not pccir_tcc.is_file():
        print("SKIP test_tests2_astir: astir-tcc or pccir-tcc not built")
        return 0

    libpy_root = find_libpy_root()
    if libpy_root is None:
        print("SKIP test_tests2_astir: ../libpy_repo not found (set LIBPY_ROOT)")
        return 0

    known_path = t2 / "astir_known_failures.txt"
    known = load_known_failures(known_path)

    tcc_inc = ROOT / "include"
    libpy_inc = libpy_root / "libpy" / "include"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(libpy_root.resolve()) + os.pathsep + str(ROOT / "tools")

    passed = 0
    expected_failures = 0
    unexpected_failures: list[tuple[str, str]] = []
    unexpected_passes: list[str] = []
    diff_failures: list[tuple[str, str]] = []
    diff_checked = 0

    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        for c in tests:
            exp = (t2 / f"{c.stem}.expect").read_text(encoding="utf-8", errors="replace")
            exe = work / f"{c.stem}.elf"
            obj = work / f"{c.stem}.o"
            py_out = work / f"{c.stem}.py"

            # 1. Compile with ASTIR
            r_astir_cc = subprocess.run(
                [str(astir_tcc), "-nostdinc", f"-I{tcc_inc}", f"-I{libpy_inc}", str(c), "-o", str(exe)],
                capture_output=True, text=True, errors="replace", timeout=10,
            )
            astir_compiled = (r_astir_cc.returncode == 0)

            # 2. Run ASTIR if compiled
            astir_ok = False
            astir_fail_reason = ""
            astir_rc = None
            astir_out = None
            if not astir_compiled:
                err = r_astir_cc.stderr.strip().splitlines()[-1] if r_astir_cc.stderr.strip() else f"rc={r_astir_cc.returncode}"
                astir_fail_reason = f"compile: {err}"
            else:
                try:
                    r_astir_run = subprocess.run(
                        [sys.executable, str(elf_run), str(exe)],
                        cwd=str(work), capture_output=True, text=True, errors="replace", timeout=5, env=env,
                    )
                    astir_rc = r_astir_run.returncode
                    astir_out = r_astir_run.stdout
                    if astir_rc != 0:
                        err = r_astir_run.stderr.strip().splitlines()[-1] if r_astir_run.stderr.strip() else f"rc={astir_rc}"
                        astir_fail_reason = f"run: {err}"
                    elif astir_out != exp:
                        astir_fail_reason = f"mismatch got={astir_out[:60]!r} exp={exp[:60]!r}"
                    else:
                        astir_ok = True
                except subprocess.TimeoutExpired:
                    astir_rc = -1
                    astir_out = ""
                    astir_fail_reason = "run: timeout >5s"

            # 3. Differential check ASTIR vs PCCIR whenever both compile
            if astir_compiled:
                r_pccir_cc = subprocess.run(
                    [str(pccir_tcc), "-nostdinc", f"-I{tcc_inc}", f"-I{libpy_inc}", "-c", str(c), "-o", str(obj)],
                    capture_output=True, text=True, errors="replace", timeout=10,
                )
                if r_pccir_cc.returncode == 0:
                    diff_checked += 1
                    py_src = pccir_to_py.materialize_file(str(obj))
                    py_out.write_text(py_src, encoding="utf-8")
                    r_pccir_run = subprocess.run(
                        [sys.executable, str(py_out)],
                        cwd=str(work), capture_output=True, text=True, errors="replace", timeout=5, env=env,
                    )
                    pccir_rc = r_pccir_run.returncode
                    pccir_out = r_pccir_run.stdout
                    if (astir_rc != pccir_rc) or (astir_out != pccir_out):
                        reason = known.get(c.name, "")
                        if "расходится, причина" not in reason:
                            diff_failures.append((
                                c.name,
                                f"ASTIR(rc={astir_rc}, out={str(astir_out)[:50]!r}) != PCCIR(rc={pccir_rc}, out={pccir_out[:50]!r})",
                            ))

            # 4. Gate accounting against known_failures
            if astir_ok:
                passed += 1
                if c.name in known:
                    unexpected_passes.append(c.name)
            else:
                if c.name in known:
                    expected_failures += 1
                else:
                    unexpected_failures.append((c.name, astir_fail_reason))

    # Check stale entries in known_failures
    test_names = {c.name for c in tests}
    stale = sorted(name for name in known if name not in test_names)

    print(
        f"tests2 (astir -> elf_run): {passed}/{len(tests)} PASS, "
        f"{expected_failures} known failures, {diff_checked} differential checks vs PCCIR"
    )
    ok = True
    if unexpected_failures:
        ok = False
        print("UNEXPECTED FAILURES (not in astir_known_failures.txt):")
        for name, msg in unexpected_failures:
            print(f"  FAIL {name}: {msg}")
    if unexpected_passes:
        ok = False
        print("UNEXPECTED PASSES (remove from astir_known_failures.txt):")
        for name in unexpected_passes:
            print(f"  XPASS {name}")
    if diff_failures:
        ok = False
        print("DIFFERENTIAL MISMATCHES (ASTIR != PCCIR without 'расходится, причина'):")
        for name, msg in diff_failures:
            print(f"  DIFF {name}: {msg}")
    if stale:
        ok = False
        print("STALE ENTRIES in astir_known_failures.txt:")
        for name in stale:
            print(f"  STALE {name}")

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
