#!/usr/bin/env python3
"""Regression tests for the 7 ASTIR defects uncovered while bringing up TinyCC in Python."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASTIR = ROOT / "astir-tcc"
ELF_RUN = ROOT / "tools" / "elf_run.py"
LIBPY_ROOT = Path(os.environ.get("LIBPY_ROOT", str(ROOT.parent / "libpy_repo"))).resolve()
ENV = dict(os.environ, LIBPY_ROOT=str(LIBPY_ROOT), PYTHONPATH=f"{LIBPY_ROOT}:{ROOT / 'tools'}")


def run_cmd(cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, env=ENV, capture_output=True, text=True)


def run_both(name, code, expected_rc=0, expected_out=None):
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        src = tmp / f"{name}.c"
        src.write_text(code)

        # Native gcc reference
        gexe = tmp / "g.out"
        r = run_cmd(["gcc", "-w", "-O0", str(src), "-o", str(gexe)])
        assert r.returncode == 0, f"{name}: gcc compile failed:\n{r.stderr}"
        gr = run_cmd([str(gexe)])
        assert gr.returncode == expected_rc, f"{name}: gcc rc={gr.returncode}, expected {expected_rc}"
        if expected_out is not None:
            assert gr.stdout == expected_out, f"{name}: gcc stdout={gr.stdout!r}, expected {expected_out!r}"

        # ASTIR compile + run
        aelf = tmp / "a.elf"
        r = run_cmd([
            str(ASTIR), "-fno-astir-inline", "-w", "-nostdinc",
            f"-I{ROOT / 'include'}", f"-I{LIBPY_ROOT / 'libpy' / 'include'}",
            str(src), "-o", str(aelf),
        ])
        assert r.returncode == 0, f"{name}: astir compile failed:\n{r.stderr}"
        ar = run_cmd([sys.executable, str(ELF_RUN), str(aelf)])
        assert not ar.stderr.strip(), f"{name}: astir stderr:\n{ar.stderr}"
        assert ar.returncode == gr.returncode, f"{name}: astir rc={ar.returncode} != gcc rc={gr.returncode}"
        assert ar.stdout == gr.stdout, f"{name}: astir stdout={ar.stdout!r} != gcc stdout={gr.stdout!r}"
    print(f"PASS {name} (rc={expected_rc})")


def main():
    # Defect 1: Runtime helper / builtin name shadowing (local variable named `ptr`, `i32`, `len`)
    run_both("d1_runtime_name_shadowing", """
#include <stdio.h>
struct S { int a; int b; };
int f(struct S *p) {
    int *ptr = &p->b;
    int i32 = 10;
    int len = 5;
    return *ptr + i32 + len;
}
int main(void) {
    struct S s = { 7, 27 };
    return f(&s);
}
""", expected_rc=42)

    # Defect 2: va_start / va_arg / vsnprintf variadic forwarding
    run_both("d2_va_start_vsnprintf", """
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
static int fmt(char *buf, int sz, const char *f, ...) {
    va_list ap;
    int n;
    va_start(ap, f);
    n = vsnprintf(buf, sz, f, ap);
    va_end(ap);
    return n;
}
static int sum_va(int count, ...) {
    va_list ap;
    int total = 0, i;
    va_start(ap, count);
    for (i = 0; i < count; i++)
        total += va_arg(ap, int);
    va_end(ap);
    return total;
}
int main(void) {
    char buf[64];
    fmt(buf, sizeof(buf), "%s=%d", "ans", sum_va(4, 10, 11, 12, 9));
    printf("%s\\n", buf);
    return strcmp(buf, "ans=42") == 0 ? 42 : 1;
}
""", expected_rc=42, expected_out="ans=42\n")

    # Defect 3: Global/memory post-increment aliasing (tok_ident++)
    run_both("d3_global_postinc", """
struct Tok { int id; };
static int tok_ident = 10;
static void assign_tok(struct Tok *ts) {
    ts->id = tok_ident++;
}
int main(void) {
    struct Tok a, b;
    assign_tok(&a);
    assign_tok(&b);
    /* a.id must be 10, b.id must be 11, tok_ident must be 12 */
    return (a.id == 10 && b.id == 11 && tok_ident == 12) ? 42 : (a.id * 100 + b.id);
}
""", expected_rc=42)

    # Defect 4: Untyped temp stack slot reuse (double temp followed by pointer temp in same expr/func)
    run_both("d4_temp_slot_type_reuse", """
static int use_both(unsigned long long u, int *arr) {
    double d = (double)u;
    int *p = arr + 1;
    int v = (int)d + *p;
    return v;
}
int main(void) {
    int a[3] = { 10, 32, 99 };
    return use_both(10ULL, a);
}
""", expected_rc=42)

    # Defect 5: Double-call in flush_pending_calls_except (*(unsigned char *)f() = 0)
    run_both("d5_flush_pending_calls_double_call", """
static unsigned char buf[8];
static int calls = 0;
static void *alloc_byte(int n) {
    void *p = &buf[calls];
    calls += n;
    return p;
}
int main(void) {
    *(unsigned char *)alloc_byte(1) = 42;
    return (calls == 1 && buf[0] == 42) ? 42 : (calls * 100 + buf[0]);
}
""", expected_rc=42)

    # Defect 6: if/else with label/goto inside switch (sw_stk.nest missed IF_COND/WHILE_COND/FOR_COND)
    run_both("d6_if_else_label_inside_switch", """
static int f(int k, int flag) {
    int r = 0;
    switch (k) {
    case 1:
        if (flag) {
            r = 10;
            goto done_case;
        done_case:
            r += 32;
        } else {
            r = 99;
        }
        break;
    default:
        r = 7;
        break;
    }
    return r;
}
int main(void) {
    return (f(1, 1) == 42 && f(1, 0) == 99 && f(2, 0) == 7) ? 42 : 1;
}
""", expected_rc=42)

    # Defect 7: Chained assignment with function call (a = b = f()) calling f() twice
    run_both("d7_chained_assign_call", """
struct Pair { long long v1; long long v2; };
static int calls = 0;
static long long next_val(void) {
    calls++;
    return 20 + calls;
}
int main(void) {
    struct Pair p = { 0, 0 };
    p.v1 = p.v2 = next_val();
    /* next_val() must be called ONCE -> calls == 1, v1 == v2 == 21 */
    return (calls == 1 && p.v1 == 21 && p.v2 == 21) ? 42 : (calls * 100 + (int)p.v1);
}
""", expected_rc=42)

    # Defect 8: Non-variadic function with local variable containing "_va_buf"
    run_both("d8_va_buf_false_positive", """
static int helper(int x) {
    int func_uses_va_buf = x + 10;
    return func_uses_va_buf;
}
int main(void) {
    return helper(32);
}
""", expected_rc=42)

    # Defect 9: Bitfield in boolean condition / logical && (sv_to_expr VT_BITFIELD)
    run_both("d9_bitfield_in_cond", """
struct Attr {
    unsigned short aligned : 5;
    unsigned short packed : 1;
    unsigned short addrtaken : 1;
};
struct Node {
    int id;
    struct Attr a;
};
static int check(struct Node *n) {
    int r = 0;
    if (n && n->a.aligned) {
        r = 1 << (n->a.aligned - 1);
    } else {
        r = 42;
    }
    return r;
}
int main(void) {
    struct Node n1 = { 1, { 0, 0, 1 } }; /* aligned==0, addrtaken==1 */
    struct Node n2 = { 2, { 4, 0, 1 } }; /* aligned==4 -> 1<<3 == 8 */
    return (check(&n1) == 42 && check(&n2) == 8) ? 42 : 1;
}
""", expected_rc=42)

    # Test 10: Redundant type-wrapper elision preserves exact C overflow/narrowing semantics
    # and does not emit redundant i32(const), T(T(...)), T(ld_T(...)), or u32(ld_u16(...)).
    wrap_src = """
#include <stdint.h>
struct BF { unsigned short a : 5; int b : 6; };
static int work(struct BF *p, int *arr) {
    int x = 42;
    int y = x;
    int64_t z = y;
    uint32_t u = (uint32_t)y;
    int32_t s = (int32_t)0x80000000u;
    uint8_t b = (uint8_t)(x + 250);
    int v = arr[0];
    int bf = p->a + p->b;
    uint32_t q = u / 3u;
    int32_t sh = s >> 31;
    return (int)(z + (int64_t)q + (int64_t)b + (int64_t)v + (int64_t)bf + (int64_t)sh);
}
int main(void) {
    struct BF bf = { 17, -5 };
    int arr[2] = { 10, 20 };
    /* 42 + 14 + 36 + 10 + 12 + (-1) = 113 */
    return work(&bf, arr) == 113 ? 42 : 1;
}
"""
    run_both("d10_wrapper_elision_semantics", wrap_src, expected_rc=42)
    with tempfile.TemporaryDirectory() as td:
        cfile = os.path.join(td, "wrap.c")
        efile = os.path.join(td, "wrap.elf")
        with open(cfile, "w") as f:
            f.write(wrap_src)
        subprocess.run([str(ASTIR), "-fno-astir-inline", "-D__x86_64__", "-Iinclude", "-I/usr/include/x86_64-linux-gnu", "-o", efile, cfile], check=True)
        with open(efile, "rb") as f:
            data = f.read()
        import struct, re
        e_shoff = struct.unpack_from("<Q", data, 40)[0]
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
        shstr_off = struct.unpack_from("<Q", data, e_shoff + e_shstrndx * e_shentsize + 24)[0]
        pycode = ""
        for i in range(e_shnum):
            off = e_shoff + i * e_shentsize
            sh_name, _, _, _, sh_offset, sh_size = struct.unpack_from("<IIQQQQ", data, off)
            end = data.index(b"\x00", shstr_off + sh_name)
            if data[shstr_off + sh_name:end] == b".pycode":
                pycode = data[sh_offset:sh_offset + sh_size].decode("utf-8", "replace")
                break
        assert "i32(42)" not in pycode, f"redundant i32(42) in pycode:\n{pycode}"
        assert "i32(x)" not in pycode, f"redundant i32(x) in pycode:\n{pycode}"
        assert "i64(y)" not in pycode, f"redundant i64(y) in pycode:\n{pycode}"
        assert not re.search(r"\bu32\(ld_u16\([^)]+\)\)", pycode), f"redundant u32(ld_u16(...)) in pycode:\n{pycode}"
        assert "v = ld_i32(arr)" in pycode, f"expected clean v = ld_i32(arr) in pycode:\n{pycode}"

    # Test 11: double -> unsigned long long (native gen_cvt_ftoi, > 2^31) & qsort on both ASTIR and PCCIR
    run_both("d11_ftoi_u64_and_qsort", """
#include <stdlib.h>
static unsigned long long cvt(double d) { return d; }
static int cmp_int(const void *a, const void *b) {
    int x = *(const int *)a, y = *(const int *)b;
    return (x > y) - (x < y);
}
int main(void) {
    unsigned long long a = cvt(42.9);
    unsigned long long b = cvt(10000000000.0);
    int arr[4] = { 30, 10, 42, 20 };
    qsort(arr, 4, sizeof(int), cmp_int);
    if (a != 42ULL || b != 10000000000ULL) return 1;
    if (arr[0] != 10 || arr[1] != 20 || arr[2] != 30 || arr[3] != 42) return 2;
    return arr[3];
}
""", expected_rc=42)

    # Test 12: Packed bitfield crossing 32-bit boundary in boolean/short-circuit condition (sv_to_expr VT_BITFIELD auxtype)
    run_both("d12_packed_bitfield_over32", """
struct __attribute__((packed)) S { unsigned a:4; unsigned b:30; };
struct __attribute__((packed)) S2 { unsigned a:4; int b:30; };
static int t1(struct S *p) { return (p && p->b) ? 42 : 1; }
static int t2(struct S2 *p) { return (p && p->b < 0) ? 1 : 0; }
int main(void) {
    struct S s;
    struct S2 s2;
    s.a = 0; s.b = 1u << 29;
    s2.a = 0; s2.b = -5;
    if (t1(&s) != 42) return 1;
    if (t2(&s2) != 1) return 2;
    if ((&s && s.b) ? 0 : 1) return 3;
    return 42;
}
""", expected_rc=42)

    # Test 13: Reading/writing local scalar via its address under another type (*(T*)&local)
    run_both("d13_local_type_pun", """
static int p1(void) { volatile int k = 0; unsigned u = 0xFFFFFFFFu + k; long long r = *(int *)&u; return r == -1 ? 1 : 0; }
static int p2(void) { volatile int k = 0; int i = -1 + k; unsigned long long r = *(unsigned *)&i; return r == 0xFFFFFFFFull ? 1 : 0; }
static int p4(void) { volatile int k = 0; unsigned short u = 0xFFFFu + k; int r = *(short *)&u; return r == -1 ? 1 : 0; }
static int p6(void) { volatile float k = 0; float f = 1.0f + k; unsigned u = *(unsigned *)&f; return u == 0x3f800000u ? 1 : 0; }
static int p_wr(void) { float f = 0.0f; *(unsigned *)&f = 0x3f800000u; return f == 1.0f ? 1 : 0; }
int main(void) {
    if (!p1()) return 1;
    if (!p2()) return 2;
    if (!p4()) return 3;
    if (!p6()) return 4;
    if (!p_wr()) return 5;
    return 42;
}
""", expected_rc=42)

    # Test 14: Type-punning local scalar to struct passed by value (sv_to_expr VT_LOCAL struct)
    run_both("d14_local_scalar_pun_struct", """
struct Pair { unsigned short a; unsigned short b; };
static int sum_pair(struct Pair p) { return p.a + p.b; }
int main(void) {
    unsigned int x = 0x001e000cU; /* a=12, b=30 */
    if (sum_pair(*(struct Pair *)&x) != 42) return 1;
    struct Pair q = { 20, 22 };
    *(struct Pair *)&x = q;
    return sum_pair(*(struct Pair *)&x);
}
""", expected_rc=42)

    # Test 15: Special IEEE-754 float/double literals (+inf, -inf, -0.0, f32 overflow)
    run_both("d15_float_special_literals", """
int main(void) {
    double a = 1e309;
    double b = -1e309;
    float fa = 1e40f;
    float fb = -1e40f;
    double nz = -0.0;
    float fnz = -0.0f;
    unsigned long long dbits = *(unsigned long long *)&nz;
    unsigned int fbits = *(unsigned int *)&fnz;
    if (!(a > 1e300 && b < -1e300)) return 1;
    if (!(fa > 1e30f && fb < -1e30f)) return 2;
    if (!((dbits >> 63) == 1 && (dbits << 1) == 0)) return 3;
    if (!((fbits >> 31) == 1 && (fbits << 1) == 0)) return 4;
    return 42;
}
""", expected_rc=42)

    print("ALL 15 TCC-IN-PYTHON & SELF-HOST DEFECT REGRESSION TESTS PASSED!")


if __name__ == "__main__":
    main()
