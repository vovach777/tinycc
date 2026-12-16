#!/usr/bin/env python3
"""Compile-time alignment-check and PCCIR codegen tests for VT_RALIGN_* / __unaligned."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import elf_ir  # noqa: E402

PCCIR_TCC = ROOT / "pccir-tcc"

PREAMBLE = """
typedef int __attribute__((aligned(1))) int_u;
typedef int __attribute__((aligned(2))) int_a2;
typedef long long __attribute__((aligned(4))) ll_a4;

#pragma pack(push, 1)
struct P1 { char a; int b; long long c; int arr[3]; };
#pragma pack(pop)

#pragma pack(push, 2)
struct P2 { char a; int b; long long c; };
#pragma pack(pop)

#pragma pack(push, 4)
struct P4 { int a; long long b; };
#pragma pack(pop)

struct __attribute__((packed)) AttrP {
    char a;
    int __attribute__((aligned(4))) b;
};

struct Inner { int x; int y; };
#pragma pack(push, 1)
struct Outer { char c; struct Inner in; };
#pragma pack(pop)
"""

MUST_FAIL = [
    ("pack1_to_int_ptr", "void f(struct P1 *s) { int *p = &s->b; (void)p; }"),
    ("pack1_to_int_a2_ptr", "void f(struct P1 *s) { int_a2 *p = &s->b; (void)p; }"),
    ("pack2_to_int_ptr", "void f(struct P2 *s) { int *p = &s->b; (void)p; }"),
    ("pack4_to_ll_ptr", "void f(struct P4 *s) { long long *p = &s->b; (void)p; }"),
    ("kw_unaligned_to_int_ptr", "void f(int __unaligned *u) { int *p = u; (void)p; }"),
    ("typedef_u_to_int_ptr", "void f(int_u *u) { int *p = u; (void)p; }"),
    ("pack1_array_decay_to_int_ptr", "void f(struct P1 *s) { int *p = s->arr; (void)p; }"),
    ("pack1_nested_struct_to_ptr", "void f(struct Outer *o) { struct Inner *p = &o->in; (void)p; }"),
    ("pack1_arg_to_int_ptr", "void g(int *p); void f(struct P1 *s) { g(&s->b); }"),
    ("pack1_return_int_ptr", "int *f(struct P1 *s) { return &s->b; }"),
    ("ralign_merge_1_and_2_to_2", "void f(__unaligned int_a2 *m) { int_a2 *p = m; (void)p; }"),
]

MUST_PASS = [
    ("pack2_to_int_a2_and_u_and_void", """
        void f(struct P2 *s) {
            int_a2 *p1 = &s->b;
            int_u *p2 = &s->b;
            void *p3 = &s->b;
            short *p4 = (short *)&s->b;
            (void)p1; (void)p2; (void)p3; (void)p4;
        }
    """),
    ("pack4_ll_to_ll_a4_and_int", """
        void f(struct P4 *s) {
            ll_a4 *p1 = &s->b;
            void *p2 = &s->b;
            int *p3 = (int *)&s->b;
            (void)p1; (void)p2; (void)p3;
        }
    """),
    ("attr_packed_with_field_aligned4", """
        void f(struct AttrP *s) {
            int *p = &s->b;
            (void)p;
        }
    """),
    ("normal_to_unaligned_and_explicit_cast", """
        void f(int *n, struct P1 *s) {
            int __unaligned *u1 = n;
            int_u *u2 = n;
            int_a2 *u3 = n;
            int *e = (int *)&s->b;
            (void)u1; (void)u2; (void)u3; (void)e;
        }
    """),
    ("unaligned_ptr_qualifier_after_star", """
        void f(int * __unaligned p) { (void)p; }
    """),
]


def compile_snippet(work: Path, name: str, body: str):
    src = work / f"{name}.c"
    obj = work / f"{name}.o"
    src.write_text(PREAMBLE + "\n" + body + "\n", encoding="utf-8")
    r = subprocess.run(
        [str(PCCIR_TCC), "-nostdinc", f"-I{ROOT / 'include'}", "-c", str(src), "-o", str(obj)],
        capture_output=True, text=True, timeout=10,
    )
    return r, obj


def main() -> int:
    if not PCCIR_TCC.is_file():
        print(f"SKIP test_vt_unaligned: {PCCIR_TCC} not built")
        return 0

    failed = []
    passed = 0
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        for name, body in MUST_FAIL:
            r, _ = compile_snippet(work, name, body)
            if r.returncode == 0 or "assignment discards alignment" not in r.stderr:
                failed.append((name, f"expected alignment error, got rc={r.returncode} stderr={r.stderr.strip()!r}"))
            else:
                passed += 1

        for name, body in MUST_PASS:
            r, _ = compile_snippet(work, name, body)
            if r.returncode != 0:
                failed.append((name, f"expected compile pass, got rc={r.returncode} stderr={r.stderr.strip()!r}"))
            else:
                passed += 1

        # Verify unaligned PCCIR load/store uses OP_STASG (opcode 50) while aligned does not
        r, obj = compile_snippet(work, "ir_check_u", """
            int rd_u(int __unaligned *p) { return *p; }
            void wr_u(int __unaligned *p, int v) { *p = v; }
        """)
        r2, obj2 = compile_snippet(work, "ir_check_a", """
            int rd_a(int *p) { return *p; }
            void wr_a(int *p, int v) { *p = v; }
        """)
        if r.returncode != 0 or r2.returncode != 0:
            failed.append(("ir_check", f"compile failed: {r.stderr.strip()} {r2.stderr.strip()}"))
        else:
            _, ir_u = elf_ir.decode_elf_file(str(obj))
            _, ir_a = elf_ir.decode_elf_file(str(obj2))
            u_cnt = sum(1 for ln in ir_u.splitlines() if ln.startswith('" 50 '))
            a_cnt = sum(1 for ln in ir_a.splitlines() if ln.startswith('" 50 '))
            if u_cnt < 2 or a_cnt != 0:
                failed.append(("ir_check", f"expected >=2 OP_STASG(50) for unaligned and 0 for aligned, got u={u_cnt} a={a_cnt}"))
            else:
                passed += 1

    total = len(MUST_FAIL) + len(MUST_PASS) + 1
    print(f"test_vt_unaligned: {passed}/{total} PASS")
    for name, msg in failed:
        print(f"  FAIL {name}: {msg}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
