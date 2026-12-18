#!/usr/bin/env python3
"""Compile-time alignment-check, _Alignof, and PCCIR codegen tests for VT_RALIGN_* / __unaligned."""

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import elf_ir  # noqa: E402

PCCIR_TCC = ROOT / "pccir-tcc"

PREAMBLE = """
#include <stdalign.h>

typedef int __attribute__((aligned(1))) int_u;
typedef int __attribute__((aligned(2))) int_a2;
typedef long long __attribute__((aligned(4))) ll_a4;
typedef int __attribute__((aligned(8))) int_a8;
typedef int __attribute__((aligned(16))) int_a16;

#pragma pack(push, 1)
struct P1 {
    char a;
    int b;
    long long c;
    double d;
    float f;
    void *ptr;
    int arr[3];
};
#pragma pack(pop)

#pragma pack(push, 2)
struct P2 {
    char a;
    unsigned short u16;
    int b;
    long long c;
};
struct P2Z {
    int a;
    char b;
};
union U2 {
    char c[6];
    int i;
};
#pragma pack(pop)

#pragma pack(push, 4)
struct P4 {
    int a;
    float f;
    long long b;
};
struct P4Z {
    long long a;
    int b;
};
#pragma pack(pop)

struct __attribute__((packed)) AttrP {
    char a;
    int __attribute__((aligned(4))) b;
};

struct NormFP {
    char a;
    int __attribute__((packed)) b;
    int c;
};

struct Inner { int x; int y; };
#pragma pack(push, 1)
struct Outer { char c; struct Inner in; };
#pragma pack(pop)

struct P1 g_p1;
struct P2 g_p2;
int g_norm;
int __unaligned *g_u;
"""

MUST_FAIL = [
    ("pack1_to_int_ptr", "void f(struct P1 *s) { int *p = &s->b; (void)p; }"),
    ("pack1_to_int_a2_ptr", "void f(struct P1 *s) { int_a2 *p = &s->b; (void)p; }"),
    ("pack2_to_int_ptr", "void f(struct P2 *s) { int *p = &s->b; (void)p; }"),
    ("pack2_zero_offset_int_ptr", "void f(struct P2Z *s) { int *p = &s->a; (void)p; }"),
    ("pack2_ll_to_ll_a4_ptr", "void f(struct P2 *s) { ll_a4 *p = &s->c; (void)p; }"),
    ("pack4_to_ll_ptr", "void f(struct P4 *s) { long long *p = &s->b; (void)p; }"),
    ("pack4_zero_offset_ll_ptr", "void f(struct P4Z *s) { long long *p = &s->a; (void)p; }"),
    ("pack1_double_to_double_ptr", "void f(struct P1 *s) { double *p = &s->d; (void)p; }"),
    ("pack1_float_to_float_ptr", "void f(struct P1 *s) { float *p = &s->f; (void)p; }"),
    ("pack1_ptr_field_to_pp", "void f(struct P1 *s) { void **pp = &s->ptr; (void)pp; }"),
    ("pack2_union_int_ptr", "void f(union U2 *u) { int *p = &u->i; (void)p; }"),
    ("normal_struct_field_packed", "void f(struct NormFP *s) { int *p = &s->b; (void)p; }"),
    ("kw_unaligned_to_int_ptr", "void f(int __unaligned *u) { int *p = u; (void)p; }"),
    ("typedef_u_to_int_ptr", "void f(int_u *u) { int *p = u; (void)p; }"),
    ("const_does_not_mask_ralign", "void f(struct P1 *s) { const int *p = &s->b; (void)p; }"),
    ("volatile_does_not_mask_ralign", "void f(struct P1 *s) { volatile int *p = &s->b; (void)p; }"),
    ("pack1_array_decay_to_int_ptr", "void f(struct P1 *s) { int *p = s->arr; (void)p; }"),
    ("pack1_nested_struct_to_ptr", "void f(struct Outer *o) { struct Inner *p = &o->in; (void)p; }"),
    ("pack1_nested_dot_field_to_ptr", "void f(struct Outer *o) { int *p = &o->in.x; (void)p; }"),
    ("unaligned_struct_arrow_field_to_ptr", "void f(struct Inner __unaligned *pin) { int *p = &pin->x; (void)p; }"),
    ("pack1_arg_to_int_ptr", "void g(int *p); void f(struct P1 *s) { g(&s->b); }"),
    ("pack1_return_int_ptr", "int *f(struct P1 *s) { return &s->b; }"),
    ("static_init_to_int_ptr", "static int *gp = &g_p1.b;"),
    ("ternary_norm_then_pack1_to_int_ptr", "int *f(int c) { return c ? &g_norm : &g_p1.b; }"),
    ("ternary_pack1_then_norm_to_int_ptr", "int *f(int c) { return c ? &g_p1.b : &g_norm; }"),
    ("multilevel_unaligned_to_aligned_pp", "void f(int __unaligned **pp) { int **q = pp; (void)q; }"),
    ("multilevel_aligned_to_unaligned_pp", "void f(int **pp) { int __unaligned **q = pp; (void)q; }"),
    ("ralign_merge_1_and_2_to_2", "void f(__unaligned int_a2 *m) { int_a2 *p = m; (void)p; }"),
    ("typeof_preserves_ralign", "void f(struct P1 *s) { __typeof__(s->b) *p = &s->b; int *q = p; (void)q; }"),
    ("cross_pack1_int_to_short_ptr", "void f(struct P1 *s) { short *p = &s->b; (void)p; }"),
    ("cross_pack2_ll_to_int_ptr", "void f(struct P2 *s) { int *p = &s->c; (void)p; }"),
    ("explicit_cast_to_a2_still_fails_int", "void f(struct P1 *s) { int *q = (int_a2 *)&s->b; (void)q; }"),
    ("cast_strip_const_keeps_unaligned", "void f(const int __unaligned *cu) { int *q = (int __unaligned *)cu; (void)q; }"),
    ("cast_raw_to_unaligned_struct_field_fail", "void f(unsigned char *raw) { int *p = &((struct Inner __unaligned *)(raw + 1))->y; (void)p; }"),
    ("int_cast_to_int_ptr_fail", "void f(long addr) { int *p = (int *)addr; (void)p; }"),
    ("int32_cast_to_int_ptr_fail", "void f(int addr) { int *p = (int *)addr; (void)p; }"),
    ("int_cast_to_a2_ptr_fail", "void f(long addr) { int_a2 *p = (int_a2 *)addr; (void)p; }"),
    ("int_const_1001_cast_to_int_ptr_fail", "void f(void) { int *p = (int *)0x1001; (void)p; }"),
    ("int_const_1002_cast_to_int_ptr_fail", "void f(void) { int *p = (int *)0x1002; (void)p; }"),
    ("int_const_1004_cast_to_ll_ptr_fail", "void f(void) { long long *p = (long long *)0x1004; (void)p; }"),
]

MUST_PASS = [
    ("pack2_uint16_not_tainted", """
        void f(struct P2 *s) {
            unsigned short *ps = &s->u16;
            (void)ps;
        }
    """),
    ("pack4_int_and_float_not_tainted", """
        void f(struct P4 *s) {
            int *pi = &s->a;
            float *pf = &s->f;
            (void)pi; (void)pf;
        }
    """),
    ("pack1_char_not_tainted", """
        void f(struct P1 *s) {
            char *pc = &s->a;
            (void)pc;
        }
    """),
    ("normal_struct_nonpacked_field_ok", """
        void f(struct NormFP *s) {
            int *pc = &s->c;
            (void)pc;
        }
    """),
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
    ("const_volatile_unaligned_ok", """
        void f(struct P1 *s) {
            const int __unaligned *p1 = &s->b;
            volatile int __unaligned *p2 = &s->b;
            (void)p1; (void)p2;
        }
    """),
    ("pack1_ptr_field_unaligned_pp_ok", """
        void f(struct P1 *s) {
            void * __unaligned *pp = &s->ptr;
            (void)pp;
        }
    """),
    ("ternary_to_unaligned_both_orders", """
        int __unaligned *f1(int c) { return c ? &g_norm : &g_p1.b; }
        int __unaligned *f2(int c) { return c ? &g_p1.b : &g_norm; }
    """),
    ("normal_to_unaligned_and_explicit_cast", """
        void f(int *n, struct P1 *s) {
            int __unaligned *u1 = n;
            int_u *u2 = n;
            int_a2 *u3 = n;
            int *e = __builtin_require_aligned(&s->b, _Alignof(int));
            (void)u1; (void)u2; (void)u3; (void)e;
        }
    """),
    ("unaligned_ptr_qualifier_after_star", """
        void f(int * __unaligned p) { (void)p; }
    """),
    ("alignof_static_asserts", """
        _Static_assert(_Alignof(int) == 4, "_Alignof int");
        _Static_assert(alignof(int) == 4, "alignof int");
        _Static_assert(_Alignof(int_u) == 1, "int_u");
        _Static_assert(_Alignof(int_a2) == 2, "int_a2");
        _Static_assert(_Alignof(ll_a4) == 4, "ll_a4");
        _Static_assert(_Alignof(int __unaligned) == 1, "kw");
        _Static_assert(_Alignof(struct P1) == 1, "P1");
        _Static_assert(_Alignof(struct P2) == 2, "P2");
        _Static_assert(_Alignof(struct P4) == 4, "P4");
        _Static_assert(__alignof__(g_p2.u16) == 2, "p2.u16");
        _Static_assert(__alignof__(g_p2.b) == 2, "p2.b");
        _Static_assert(__alignof__(g_p2.c) == 2, "p2.c");
        _Static_assert(__alignof__(*g_u) == 1, "*g_u");
    """),
    ("cross_pack2_int_to_short_and_pack4_ll_to_int_implicit", """
        void f(struct P2 *s2, struct P4 *s4) {
            short *ps = &s2->b;
            int *pi = &s4->b;
            (void)ps; (void)pi;
        }
    """),
    ("explicit_cast_to_a2_assign_a2_ok", """
        void f(struct P1 *s) {
            int_a2 *q = __builtin_require_aligned(&s->b, 2);
            (void)q;
        }
    """),
    ("cast_void_char_intptr_roundtrip", """
        void f(struct P1 *s, long addr) {
            void *vp = &s->b;
            int __unaligned *u1 = vp;
            unsigned char *ucp = (unsigned char *)&s->b;
            long a = (long)&s->b;
            int __unaligned *u2 = (int __unaligned *)addr;
            (void)u1; (void)ucp; (void)a; (void)u2;
        }
    """),
    ("cast_strip_const_to_unaligned_ok", """
        void f(const int __unaligned *cu) {
            int __unaligned *u = (int __unaligned *)cu;
            (void)u;
        }
    """),
    ("cast_raw_to_unaligned_struct_ok", """
        int f(unsigned char *raw) {
            return ((struct Inner __unaligned *)(raw + 1))->y;
        }
    """),
    ("int_cast_const_aligned_multiples_ok", """
        void f(void) {
            int *p0 = (int *)0;
            int *p0b = 0;
            int *p4 = (int *)0x1004;
            int_a2 *p2 = (int *)0x1002;
            long long *p8 = (long long *)0x1008;
            ll_a4 *p8_4 = (long long *)0x1004;
            (void)p0; (void)p0b; (void)p4; (void)p2; (void)p8; (void)p8_4;
        }
    """),
    ("overaligned_array_valid_cases_ok", """
        struct S8 { _Alignas(8) int x; };
        _Alignas(8) int ok_alignas_arr[4];
        int __attribute__((aligned(8))) ok_attr_arr[4];
        struct S8 ok_s8_arr[4];
        int_a2 ok_a2_arr[4];
        int_u ok_u_arr[4];
        int_a16 *ok_ptr_arr[4];
        int_a8 ok_single_var;
    """),
    ("int_cast_to_unaligned_void_char_ok", """
        void f(long addr) {
            int __unaligned *u1 = (int *)addr;
            int __unaligned *u2 = (int __unaligned *)addr;
            int_u *u3 = (int *)addr;
            void *vp = (void *)addr;
            char *cp = (char *)addr;
            int *via_void = __builtin_require_aligned((void *)addr, _Alignof(int));
            (void)u1; (void)u2; (void)u3; (void)vp; (void)cp; (void)via_void;
        }
    """),
]

IR_CHECKS = [
    (
        "ir_kw_unaligned_vs_aligned",
        "int rd_u(int __unaligned *p) { return *p; }\nvoid wr_u(int __unaligned *p, int v) { *p = v; }",
        "int rd_a(int *p) { return *p; }\nvoid wr_a(int *p, int v) { *p = v; }",
    ),
    (
        "ir_pack2_int_vs_u16",
        "int rd_b(struct P2 *s) { return s->b; }\nvoid wr_b(struct P2 *s, int v) { s->b = v; }",
        "unsigned short rd_u16(struct P2 *s) { return s->u16; }\nvoid wr_u16(struct P2 *s, unsigned short v) { s->u16 = v; }",
    ),
    (
        "ir_pack4_ll_vs_int",
        "long long rd_ll(struct P4 *s) { return s->b; }\nvoid wr_ll(struct P4 *s, long long v) { s->b = v; }",
        "int rd_i(struct P4 *s) { return s->a; }\nvoid wr_i(struct P4 *s, int v) { s->a = v; }",
    ),
    (
        "ir_explicit_cast_add_vs_strip_via_var",
        "int rd_cu(int *p) { return *(int __unaligned *)p; }\nvoid wr_cu(int *p, int v) { *(int __unaligned *)p = v; }",
        "int rd_ca(int __unaligned *u) { int *q = __builtin_assume_aligned(u, _Alignof(int)); return *q; }\nvoid wr_ca(int __unaligned *u, int v) { int *q = __builtin_assume_aligned(u, _Alignof(int)); *q = v; }",
    ),
    (
        "ir_immediate_cast_deref_stays_safe",
        "int rd_imm(int __unaligned *u) { return *(int *)u; }\nvoid wr_imm(int __unaligned *u, int v) { *(int *)u = v; }",
        "int rd_ok(int *p) { return *p; }\nvoid wr_ok(int *p, int v) { *p = v; }",
    ),
    (
        "ir_raw_cast_unaligned_struct",
        "int rd_s(unsigned char *raw) { return ((struct Inner __unaligned *)(raw + 1))->y; }\nvoid wr_s(unsigned char *raw, int v) { ((struct Inner __unaligned *)(raw + 1))->y = v; }",
        "int rd_sa(struct Inner *p) { return p->y; }\nvoid wr_sa(struct Inner *p, int v) { p->y = v; }",
    ),
    (
        "ir_int_cast_to_unaligned_ptr",
        "int rd_i(long a) { int __unaligned *p = (int *)a; return *p; }\nvoid wr_i(long a, int v) { int __unaligned *p = (int *)a; *p = v; }",
        "int rd_a(int *p) { return *p; }\nvoid wr_a(int *p, int v) { *p = v; }",
    ),
    (
        "ir_const_mmio_unaligned_vs_aligned",
        "int rd_u(void) { return *(int *)0x1002; }\nvoid wr_u(int v) { *(int *)0x1002 = v; }",
        "int rd_a(void) { return *(int *)0x1004; }\nvoid wr_a(int v) { *(int *)0x1004 = v; }",
    ),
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


def count_stasg(obj: Path) -> int:
    _, ir = elf_ir.decode_elf_file(str(obj))
    return sum(1 for ln in ir.splitlines() if ln.startswith('" 50 '))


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

        for name, unal_src, al_src in IR_CHECKS:
            r1, obj1 = compile_snippet(work, f"{name}_u", unal_src)
            r2, obj2 = compile_snippet(work, f"{name}_a", al_src)
            if r1.returncode != 0 or r2.returncode != 0:
                failed.append((name, f"compile failed: {r1.stderr.strip()} {r2.stderr.strip()}"))
                continue
            u_cnt = count_stasg(obj1)
            a_cnt = count_stasg(obj2)
            if u_cnt < 2 or a_cnt != 0:
                failed.append((name, f"expected >=2 OP_STASG(50) for unaligned and 0 for aligned, got u={u_cnt} a={a_cnt}"))
            else:
                passed += 1

        overaligned_array_fail = [
            ("overaligned_typedef_array_fail", "int_a8 bad_arr[4];"),
            ("overaligned_typedef_array_2d_fail", "int_a8 bad_2d[2][4];"),
            ("overaligned_typedef_ptr_to_array_fail", "int_a8 (*bad_p)[4];"),
            ("overaligned_typedef_array_typedef_fail", "typedef int_a8 bad_arr_t[4];"),
        ]
        for name, body in overaligned_array_fail:
            r, _ = compile_snippet(work, name, body)
            if r.returncode == 0 or "alignment of array elements is greater than element size" not in r.stderr:
                failed.append((name, f"expected array align>size error, got rc={r.returncode} stderr={r.stderr.strip()!r}"))
            else:
                passed += 1

    total = len(MUST_FAIL) + len(MUST_PASS) + len(IR_CHECKS) + 4
    print(f"test_vt_unaligned: {passed}/{total} PASS")
    for name, msg in failed:
        print(f"  FAIL {name}: {msg}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
