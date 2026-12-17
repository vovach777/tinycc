#!/usr/bin/env python3
"""Tests for C23 nullptr / nullptr_t and strict no-zero-exemption integer->pointer taint."""

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PCCIR_TCC = ROOT / "pccir-tcc"

PRE = """
#include <stddef.h>
#include <stdbool.h>
"""

MUST_PASS = [
    ("nullptr_basic_and_stddef", """
        _Static_assert(sizeof(nullptr) == 8, "sizeof nullptr");
        _Static_assert(sizeof(nullptr_t) == 8, "sizeof nullptr_t");
        _Static_assert(_Alignof(nullptr_t) == 8, "alignof nullptr_t");
        void f(void) {
            nullptr_t n = nullptr;
            int *p1 = nullptr;
            int *p2 = NULL;
            int *p3 = n;
            void *vp = nullptr;
            int __unaligned *up = nullptr;
            bool b1 = nullptr;
            bool b2 = n;
            int eq = (p1 == nullptr) + (p2 == NULL) + (vp == n);
            (void)p3; (void)up; (void)b1; (void)b2; (void)eq;
        }
    """),
    ("int_const_zero_to_unaligned_ok", """
        void f(void) {
            int __unaligned *u0 = (int *)0;
            int __unaligned *u4 = (int *)0x1004;
            void *v0 = (void *)0;
            char *c0 = (char *)0;
            (void)u0; (void)u4; (void)v0; (void)c0;
        }
    """),
]

MUST_FAIL = [
    ("int_cast_zero_to_int_ptr_fail", "void f(void) { int *p = (int *)0; (void)p; }", "assignment discards alignment"),
    ("int_cast_1004_to_int_ptr_fail", "void f(void) { int *p = (int *)0x1004; (void)p; }", "assignment discards alignment"),
    ("int_cast_1008_to_ll_ptr_fail", "void f(void) { long long *p = (long long *)0x1008; (void)p; }", "assignment discards alignment"),
    ("nullptr_to_int_fail", "void f(void) { int x = nullptr; (void)x; }", "cannot convert nullptr"),
    ("null_macro_to_int_fail", "void f(void) { int x = NULL; (void)x; }", "cannot convert nullptr"),
    ("nullptr_var_to_long_fail", "void f(void) { nullptr_t n = nullptr; long x = n; (void)x; }", "cannot convert nullptr"),
    ("nullptr_to_double_fail", "void f(void) { double d = nullptr; (void)d; }", "cannot convert nullptr"),
]


def main() -> int:
    if not PCCIR_TCC.is_file():
        print(f"SKIP test_nullptr23: {PCCIR_TCC} not built")
        return 0

    passed = 0
    failed = []
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        for name, body in MUST_PASS:
            src = work / f"{name}.c"
            obj = work / f"{name}.o"
            src.write_text(PRE + "\n" + body + "\n", encoding="utf-8")
            r = subprocess.run(
                [str(PCCIR_TCC), "-nostdinc", f"-I{ROOT / 'include'}", "-c", str(src), "-o", str(obj)],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode != 0:
                failed.append((name, f"expected pass, got rc={r.returncode} stderr={r.stderr.strip()!r}"))
            else:
                passed += 1

        for name, body, expect_err in MUST_FAIL:
            src = work / f"{name}.c"
            obj = work / f"{name}.o"
            src.write_text(PRE + "\n" + body + "\n", encoding="utf-8")
            r = subprocess.run(
                [str(PCCIR_TCC), "-nostdinc", f"-I{ROOT / 'include'}", "-c", str(src), "-o", str(obj)],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode == 0 or expect_err not in r.stderr:
                failed.append((name, f"expected {expect_err!r}, got rc={r.returncode} stderr={r.stderr.strip()!r}"))
            else:
                passed += 1

    total = len(MUST_PASS) + len(MUST_FAIL)
    print(f"test_nullptr23: {passed}/{total} PASS")
    for name, msg in failed:
        print(f"  FAIL {name}: {msg}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
