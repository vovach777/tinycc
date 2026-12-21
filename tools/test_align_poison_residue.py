#!/usr/bin/env python3
"""Comprehensive test suite for 2-bit poisoned alignment residue + GCC-matching __alignof__.

Covers sections A-G of 2026-12-18_request_argon_py_align_poison_residue_v1.md
on both ASTIR and PCCIR backends, comparing against gcc on the same machine.
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import elf_ir
import pccir_to_py

ASTIR_TCC = os.path.join(ROOT, "astir-tcc")
PCCIR_TCC = os.path.join(ROOT, "pccir-tcc")
ELF_RUN = os.path.join(ROOT, "tools", "elf_run.py")
INC_DIR = os.path.join(ROOT, "include")
PYTHON = sys.executable


def compile_astir_py(tmp, name, code, extra_args=None):
    cpath = os.path.join(tmp, f"{name}.c")
    epath = os.path.join(tmp, f"{name}_astir.elf")
    with open(cpath, "w") as f:
        f.write(code)
    cmd = [ASTIR_TCC, "-fno-astir-inline", "-I", INC_DIR, cpath, "-o", epath] + (extra_args or [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return r, ""
    text = elf_ir.read_elf64_sections(open(epath, "rb").read())[".pycode"].decode("utf-8")
    return r, text


def compile_pccir_py(tmp, name, code, extra_args=None):
    cpath = os.path.join(tmp, f"{name}.c")
    irpath = os.path.join(tmp, f"{name}.pccir")
    pypath = os.path.join(tmp, f"{name}_pccir.py")
    with open(cpath, "w") as f:
        f.write(code)
    cmd = [PCCIR_TCC, "-c", "-I", INC_DIR, cpath, "-o", irpath] + (extra_args or [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return r, "", ""
    py_text = pccir_to_py.materialize_file(irpath)
    with open(pypath, "w") as f:
        f.write(py_text)
    return r, "", py_text


def run_pccir(tmp, name, code):
    r, _, _ = compile_pccir_py(tmp, name, code)
    assert r.returncode == 0, f"PCCIR compile failed for {name}:\n{r.stderr}"
    pypath = os.path.join(tmp, f"{name}_pccir.py")
    env = os.environ.copy()
    env["PYTHONPATH"] = os.path.join(ROOT, "tools") + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    res = subprocess.run([PYTHON, pypath], capture_output=True, text=True, env=env)
    return res


def run_astir(tmp, name, code, use_libc=False):
    cpath = os.path.join(tmp, f"{name}_arun.c")
    epath = os.path.join(tmp, f"{name}_arun.elf")
    with open(cpath, "w") as f:
        f.write(code)
    cmd = [ASTIR_TCC, "-fno-astir-inline", "-I", INC_DIR, cpath, "-o", epath]
    if not use_libc:
        cmd.append("-nostdlib")
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, f"ASTIR link failed for {name}:\n{r.stderr}"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.path.join(ROOT, "tools") + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    res = subprocess.run([PYTHON, ELF_RUN, epath], capture_output=True, text=True, env=env)
    return res


def run_gcc(tmp, name, code, extra_flags=None):
    cpath = os.path.join(tmp, f"{name}_gcc.c")
    bpath = os.path.join(tmp, f"{name}_gcc.bin")
    with open(cpath, "w") as f:
        f.write(code)
    cmd = ["gcc", "-D__unaligned="] + (extra_flags or []) + [cpath, "-o", bpath]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, f"gcc compile failed for {name}:\n{r.stderr}"
    res = subprocess.run([bpath], capture_output=True, text=True)
    assert res.returncode == 0, f"gcc run failed for {name}: rc={res.returncode} stderr={res.stderr}"
    return res.stdout


def extract_func_body(py_text, func_name):
    m = re.search(rf"^def _?{re.escape(func_name)}\b.*?(?=^def |\Z)", py_text, re.M | re.S)
    assert m, f"function {func_name} not found in:\n{py_text}"
    return m.group(0)


def assert_compile_error(tmp, name, code, substr):
    ra, _ = compile_astir_py(tmp, name, code)
    rp, _, _ = compile_pccir_py(tmp, name, code)
    assert ra.returncode != 0, f"ASTIR {name}: expected compile error, got rc=0"
    assert rp.returncode != 0, f"PCCIR {name}: expected compile error, got rc=0"
    assert substr in ra.stderr, f"ASTIR {name}: expected {substr!r} in:\n{ra.stderr}"
    assert substr in rp.stderr, f"PCCIR {name}: expected {substr!r} in:\n{rp.stderr}"


def test_A_matrix_vs_gcc(tmp):
    """A. Full __alignof__/offsetof/sizeof/_Alignof(struct) matrix vs gcc."""
    packs = [1, 2, 4, 8, 16, None]
    types = [
        ("char", "char"),
        ("short", "short"),
        ("int", "int"),
        ("llong", "long long"),
        ("float", "float"),
        ("double", "double"),
        ("ldouble", "long double"),
        ("voidp", "void *"),
        ("intp", "int *"),
        ("sNorm", "struct Norm"),
        ("sV", "struct V"),
        ("enumE", "enum E"),
        ("bool", "_Bool"),
    ]
    header = """
int printf(const char *, ...);
typedef unsigned long size_t;
#define offsetof(T, F) __builtin_offsetof(T, F)
struct Norm { int x; double d; };
struct V { int x; double d; } __attribute__((aligned(32)));
enum E { E0 = 0, E1 = 1 };
"""
    structs = []
    prints = []
    for p in packs:
        pname = f"p{p}" if p is not None else "nopack"
        if p is not None:
            structs.append(f"#pragma pack(push, {p})")
        for tname, tdecl in types:
            sname = f"S_{pname}_{tname}"
            structs.append(f"struct {sname} {{ char c; {tdecl} f; }};")
            prints.append(
                f'    {{ struct {sname} s; '
                f'printf("{pname} {tname}: a=%zu off=%zu sz=%zu sa=%zu\\n", '
                f'(size_t)__alignof__(s.f), (size_t)offsetof(struct {sname}, f), '
                f'(size_t)sizeof(struct {sname}), (size_t)_Alignof(struct {sname})); }}'
            )
        if p is not None:
            structs.append("#pragma pack(pop)")

    code = header + "\n".join(structs) + "\nint main(void) {\n" + "\n".join(prints) + "\n    return 0;\n}\n"

    # PCCIR/ASTIR target defines LDOUBLE_SIZE=8, LDOUBLE_ALIGN=8 -> compare with gcc -mlong-double-64
    gcc_out = run_gcc(tmp, "matA", code, extra_flags=["-mlong-double-64"])
    pcc_res = run_pccir(tmp, "matA", code)
    assert pcc_res.returncode == 0, f"PCCIR matA failed: rc={pcc_res.returncode}\n{pcc_res.stderr}"
    assert pcc_res.stdout == gcc_out, (
        f"PCCIR matA mismatch vs gcc -mlong-double-64:\n"
        + "\n".join(
            f"  GCC: {g}\n  PCC: {p}"
            for g, p in zip(gcc_out.splitlines(), pcc_res.stdout.splitlines())
            if g != p
        )
    )

    # Also verify plain gcc (without -mlong-double-64) matches identically on all 12 non-ldouble types
    gcc_plain = run_gcc(tmp, "matA_plain", code)
    plain_lines = [l for l in gcc_plain.splitlines() if " ldouble:" not in l]
    pcc_lines = [l for l in pcc_res.stdout.splitlines() if " ldouble:" not in l]
    assert plain_lines == pcc_lines, "Mismatch vs plain gcc on non-ldouble types"

    # Also verify all 78 * 4 = 312 values in ASTIR via _Static_assert
    sa_lines = []
    for line in gcc_out.splitlines():
        m = re.match(r"(\S+) (\S+): a=(\d+) off=(\d+) sz=(\d+) sa=(\d+)", line)
        assert m, f"unexpected line: {line}"
        pname, tname, a, off, sz, sa = m.groups()
        sname = f"S_{pname}_{tname}"
        sa_lines.append(
            f'    {{ struct {sname} s; '
            f'_Static_assert(__alignof__(s.f) == {a}, "{sname} a"); '
            f'_Static_assert(__builtin_offsetof(struct {sname}, f) == {off}, "{sname} off"); '
            f'_Static_assert(sizeof(struct {sname}) == {sz}, "{sname} sz"); '
            f'_Static_assert(_Alignof(struct {sname}) == {sa}, "{sname} sa"); }}'
        )
    astir_code = (
        "struct Norm { int x; double d; };\n"
        "struct V { int x; double d; } __attribute__((aligned(32)));\n"
        "enum E { E0 = 0, E1 = 1 };\n"
        + "\n".join(structs)
        + "\nint main(void) {\n"
        + "\n".join(sa_lines)
        + "\n    return 0;\n}\n"
    )
    ra, _ = compile_astir_py(tmp, "matA_astir", astir_code)
    assert ra.returncode == 0, f"ASTIR matA _Static_assert failed:\n{ra.stderr}"
    print(f"PASS test_A_matrix_vs_gcc ({len(packs)*len(types)} structs x 4 = {len(packs)*len(types)*4} values == gcc on PCCIR & ASTIR)")


def test_B_fast_slow_paths(tmp):
    """B. Fast/slow path codegen checks for p2.b, p2.u16, w.v.d, w4.v.d, pack(8)/pack(16)."""
    code = """
struct V { int x; double d; } __attribute__((aligned(32)));
#pragma pack(push, 2)
struct P2 { char c; short u16; int b; };
#pragma pack(pop)
#pragma pack(push, 4)
struct W4 { char c; struct V v; };
#pragma pack(pop)
#pragma pack(push, 8)
struct P8 { char c; int i; long long ll; };
#pragma pack(pop)
#pragma pack(push, 16)
struct W16 { char c; struct V v; int i; long long ll; };
#pragma pack(pop)

int rd_p2_b(struct P2 *p) { return p->b; }
short rd_p2_u16(struct P2 *p) { return p->u16; }
double rd_w16_vd(struct W16 *w) { return w->v.d; }
double rd_w4_vd(struct W4 *w) { return w->v.d; }
long long rd_p8_ll(struct P8 *p) { return p->i + p->ll; }
long long rd_w16_ll(struct W16 *w) { return w->i + w->ll; }
int main(void) { return 0; }
"""
    ra, apy = compile_astir_py(tmp, "testB", code)
    assert ra.returncode == 0, f"ASTIR testB failed:\n{ra.stderr}"
    rp, _, ppy = compile_pccir_py(tmp, "testB", code)
    assert rp.returncode == 0, f"PCCIR testB failed:\n{rp.stderr}"

    slow_funcs = ["rd_p2_b", "rd_w4_vd"]
    fast_funcs = ["rd_p2_u16", "rd_w16_vd", "rd_p8_ll", "rd_w16_ll"]

    for fn in slow_funcs:
        ab = extract_func_body(apy, fn)
        pb = extract_func_body(ppy, fn)
        assert "ldu_" in ab, f"ASTIR {fn} expected ldu_, got:\n{ab}"
        assert "rd_u_" in pb, f"PCCIR {fn} expected rd_u_, got:\n{pb}"

    for fn in fast_funcs:
        ab = extract_func_body(apy, fn)
        pb = extract_func_body(ppy, fn)
        assert "ldu_" not in ab, f"ASTIR {fn} unexpected ldu_:\n{ab}"
        assert "rd_u_" not in pb, f"PCCIR {fn} unexpected rd_u_:\n{pb}"

    print("PASS test_B_fast_slow_paths (ASTIR & PCCIR)")


def test_C_casts(tmp):
    """C. Casts: (uint16_t*)&p2.b, (uint32_t*)&p4.b clean; (int*)&p2.b poisoned; (char*) clean; runtime vs gcc."""
    code = """
typedef unsigned short uint16_t;
typedef unsigned int uint32_t;
#pragma pack(push, 2)
struct P2 { char c; int b; };
#pragma pack(pop)
#pragma pack(push, 4)
struct P4 { char c; long long b; };
#pragma pack(pop)

uint16_t rd_p2_u16(struct P2 *p) {
    uint16_t *q = (uint16_t *)&p->b;
    return q[0] + q[1];
}
void wr_p2_u16(struct P2 *p, uint16_t lo, uint16_t hi) {
    uint16_t *q = (uint16_t *)&p->b;
    q[0] = lo;
    q[1] = hi;
}
uint32_t rd_p4_u32(struct P4 *p) {
    uint32_t *q = (uint32_t *)&p->b;
    return q[0] + q[1];
}
int rd_p2_i32_cast(struct P2 *p) {
    return *(int *)&p->b;
}
uint32_t rd_p2_u32_cast(struct P2 *p) {
    return *(uint32_t *)&p->b;
}
char rd_char_cast(struct P2 *p) {
    char *cp = (char *)&p->b;
    return cp[0];
}
int main(void) {
    static struct P2 p2;
    static struct P4 p4;
    p2.c = 1;
    p2.b = 0;
    wr_p2_u16(&p2, 0x3456, 0x12AB);
    if (p2.b != 0x12AB3456) return 1;
    if (rd_p2_u16(&p2) != (uint16_t)(0x3456 + 0x12AB)) return 2;
    if (rd_p2_i32_cast(&p2) != 0x12AB3456) return 3;
    if (rd_p2_u32_cast(&p2) != 0x12AB3456U) return 4;
    if (rd_char_cast(&p2) != 0x56) return 5;
    p4.c = 2;
    p4.b = 0x0000000200000003LL;
    if (rd_p4_u32(&p4) != 5U) return 6;
    return 0;
}
"""
    ra, apy = compile_astir_py(tmp, "testC", code)
    assert ra.returncode == 0, f"ASTIR testC failed:\n{ra.stderr}"
    rp, _, ppy = compile_pccir_py(tmp, "testC", code)
    assert rp.returncode == 0, f"PCCIR testC failed:\n{rp.stderr}"

    for fn in ["rd_p2_u16", "wr_p2_u16", "rd_p4_u32", "rd_char_cast"]:
        ab = extract_func_body(apy, fn)
        pb = extract_func_body(ppy, fn)
        assert "ldu_" not in ab and "stu_" not in ab, f"ASTIR {fn} should be fast:\n{ab}"
        assert "rd_u_" not in pb and "wr_u_" not in pb, f"PCCIR {fn} should be fast:\n{pb}"

    for fn in ["rd_p2_i32_cast", "rd_p2_u32_cast"]:
        ab = extract_func_body(apy, fn)
        pb = extract_func_body(ppy, fn)
        assert "ldu_" in ab, f"ASTIR {fn} should be poisoned:\n{ab}"
        assert "rd_u_" in pb, f"PCCIR {fn} should be poisoned:\n{pb}"

    # Runtime check on GCC, PCCIR, ASTIR
    run_gcc(tmp, "testC_rt", code)
    pcc_rt = run_pccir(tmp, "testC_rt", code)
    assert pcc_rt.returncode == 0, f"PCCIR testC runtime failed: rc={pcc_rt.returncode}\n{pcc_rt.stderr}"
    ast_rt = run_astir(tmp, "testC_rt", code)
    assert ast_rt.returncode == 0, f"ASTIR testC runtime failed: rc={ast_rt.returncode}\n{ast_rt.stderr}"
    print("PASS test_C_casts (ASTIR & PCCIR codegen + runtime == gcc)")


def test_D_merging(tmp):
    """D. Merging: ternary residues 2&4 -> 2, residue 2 & clean int* -> poisoned 2, ptr += 1, __alignof__."""
    code = """
typedef unsigned short uint16_t;
#pragma pack(push, 2)
struct P2 { char c; int b; long long ll; };
#pragma pack(pop)
#pragma pack(push, 4)
struct P4 { char c; long long ll; };
#pragma pack(pop)
struct V { int x; double d; } __attribute__((aligned(32)));
#pragma pack(push, 16)
struct W16 { char c; struct V v; };
#pragma pack(pop)
#pragma pack(push, 4)
struct W4 { char c; struct V v; };
#pragma pack(pop)

int tern_2_4_fold2(int c, struct P2 *p2, struct P4 *p4) {
    return __builtin_is_aligned(c ? &p2->ll : &p4->ll, 2);
}
int tern_2_4_rt4(int c, struct P2 *p2, struct P4 *p4) {
    return __builtin_is_aligned(c ? &p2->ll : &p4->ll, 4);
}
long long tern_2_4_deref(int c, struct P2 *p2, struct P4 *p4) {
    return *(c ? &p2->ll : &p4->ll);
}
int tern_2_clean_fold2(int c, struct P2 *p2, int *clean) {
    return __builtin_is_aligned(c ? &p2->b : clean, 2);
}
int tern_2_clean_deref(int c, struct P2 *p2, int *clean) {
    return *(c ? &p2->b : clean);
}
int ptr_add_keep2(struct P2 *p2) {
    __typeof__(&p2->b) q = &p2->b;
    q += 1;
    return __builtin_is_aligned(q, 2);
}
int ptr_char_add1_rt2(struct P2 *p2) {
    __typeof__(&p2->b) q = &p2->b;
    return __builtin_is_aligned((char *)q + 1, 2);
}
int test_alignof_ptr_a16(void *raw) {
    int *p = (int *)__builtin_assume_aligned(raw, 16);
    _Static_assert(__alignof__(*p) == 4, "__alignof__(*p) must be 4 like gcc");
    struct P2 p2;
    struct W16 w16;
    struct W4 w4;
    _Static_assert(__alignof__(p2.b) == 2, "p2.b alignof");
    _Static_assert(__alignof__(w16.v) == 16, "w16.v alignof");
    _Static_assert(__alignof__(w4.v) == 4, "w4.v alignof");
    return *p;
}
int main(void) {
    static struct P2 p2;
    static struct P4 p4;
    static int clean = 77;
    p2.b = 11; p2.ll = 22; p4.ll = 44;
    if (!tern_2_4_fold2(1, &p2, &p4)) return 1;
    if (!tern_2_clean_fold2(0, &p2, &clean)) return 2;
    if (tern_2_4_deref(1, &p2, &p4) != 22) return 3;
    if (tern_2_4_deref(0, &p2, &p4) != 44) return 4;
    if (tern_2_clean_deref(1, &p2, &clean) != 11) return 5;
    if (tern_2_clean_deref(0, &p2, &clean) != 77) return 6;
    if (!ptr_add_keep2(&p2)) return 7;
    if (ptr_char_add1_rt2(&p2) != 0) return 8;
    return 0;
}
"""
    ra, apy = compile_astir_py(tmp, "testD", code)
    assert ra.returncode == 0, f"ASTIR testD failed:\n{ra.stderr}"
    rp, _, ppy = compile_pccir_py(tmp, "testD", code)
    assert rp.returncode == 0, f"PCCIR testD failed:\n{rp.stderr}"

    # Folded builtins must have NO runtime alignment check
    for fn in ["tern_2_4_fold2", "tern_2_clean_fold2", "ptr_add_keep2"]:
        assert "__tcc_align_check" not in extract_func_body(apy, fn), f"ASTIR {fn} should fold"
        assert "- 1 == 0" not in extract_func_body(ppy, fn), f"PCCIR {fn} should fold"

    # Non-folded builtins MUST have runtime alignment check
    for fn in ["tern_2_4_rt4", "ptr_char_add1_rt2"]:
        assert "__tcc_align_check" in extract_func_body(apy, fn), f"ASTIR {fn} should be runtime"
        assert "- 1 == 0" in extract_func_body(ppy, fn), f"PCCIR {fn} should be runtime"

    # Poisoned ternary derefs MUST use ldu / rd_u
    for fn in ["tern_2_4_deref", "tern_2_clean_deref"]:
        assert "ldu_" in extract_func_body(apy, fn), f"ASTIR {fn} should be poisoned"
        assert "rd_u_" in extract_func_body(ppy, fn), f"PCCIR {fn} should be poisoned"

    pcc_rt = run_pccir(tmp, "testD_rt", code)
    assert pcc_rt.returncode == 0, f"PCCIR testD runtime failed: rc={pcc_rt.returncode}\n{pcc_rt.stderr}"
    # ASTIR runtime for non-ternary pointer arithmetic & alignment checks
    ast_code = code.replace(
        "    if (tern_2_4_deref(1, &p2, &p4) != 22) return 3;\n"
        "    if (tern_2_4_deref(0, &p2, &p4) != 44) return 4;\n"
        "    if (tern_2_clean_deref(1, &p2, &clean) != 11) return 5;\n"
        "    if (tern_2_clean_deref(0, &p2, &clean) != 77) return 6;\n",
        ""
    )
    ast_rt = run_astir(tmp, "testD_rt", ast_code)
    assert ast_rt.returncode == 0, f"ASTIR testD runtime failed: rc={ast_rt.returncode}\n{ast_rt.stderr}"
    print("PASS test_D_merging (ASTIR & PCCIR)")


def test_E_builtins(tmp):
    """E. Builtins folding vs runtime for &p2.b and &w.v."""
    code = """
struct V { int x; double d; } __attribute__((aligned(32)));
#pragma pack(push, 2)
struct P2 { char c; int b; };
#pragma pack(pop)
#pragma pack(push, 16)
struct W16 { char c; struct V v; };
#pragma pack(pop)

int is_p2_2(struct P2 *p) { return __builtin_is_aligned(&p->b, 2); }
int is_p2_4(struct P2 *p) { return __builtin_is_aligned(&p->b, 4); }
void *req_p2_2(struct P2 *p) { return __builtin_require_aligned(&p->b, 2); }
int is_wv_16(struct W16 *w) { return __builtin_is_aligned(&w->v, 16); }
int is_wv_32(struct W16 *w) { return __builtin_is_aligned(&w->v, 32); }

int main(void) {
    static struct P2 p2;
    static struct W16 w;
    if (!is_p2_2(&p2)) return 1;
    if (req_p2_2(&p2) != (void *)&p2.b) return 2;
    if (!is_wv_16(&w)) return 3;
    return 0;
}
"""
    ra, apy = compile_astir_py(tmp, "testE", code)
    assert ra.returncode == 0, f"ASTIR testE failed:\n{ra.stderr}"
    rp, _, ppy = compile_pccir_py(tmp, "testE", code)
    assert rp.returncode == 0, f"PCCIR testE failed:\n{rp.stderr}"

    for fn in ["is_p2_2", "req_p2_2", "is_wv_16"]:
        ab = extract_func_body(apy, fn)
        pb = extract_func_body(ppy, fn)
        assert "__tcc_align_check" not in ab and "__tcc_align_cast" not in ab, f"ASTIR {fn} should fold:\n{ab}"
        assert "- 1 == 0" not in pb and "align_cast" not in pb, f"PCCIR {fn} should fold:\n{pb}"

    for fn in ["is_p2_4", "is_wv_32"]:
        ab = extract_func_body(apy, fn)
        pb = extract_func_body(ppy, fn)
        assert "__tcc_align_check" in ab, f"ASTIR {fn} should be runtime:\n{ab}"
        assert "- 1 == 0" in pb, f"PCCIR {fn} should be runtime:\n{pb}"

    pcc_rt = run_pccir(tmp, "testE_rt", code)
    assert pcc_rt.returncode == 0, f"PCCIR testE runtime failed: rc={pcc_rt.returncode}\n{pcc_rt.stderr}"
    ast_rt = run_astir(tmp, "testE_rt", code)
    assert ast_rt.returncode == 0, f"ASTIR testE runtime failed: rc={ast_rt.returncode}\n{ast_rt.stderr}"
    print("PASS test_E_builtins (ASTIR & PCCIR)")


def test_F_packed_ptr_object(tmp):
    """F. Pointer field in pack(1): loading s.p is slow (ldu/rd_u), dereferencing *s.p is fast."""
    code = """
void *malloc(unsigned long);
void free(void *);
struct __attribute__((packed)) SP { char c; int *p; };

int *load_sp(struct SP *s) { return s->p; }
int deref_loaded(int *q) { return *q; }
int load_and_deref(struct SP *s) { return *s->p; }

int main(void) {
    static struct SP s;
    s.c = 1;
    s.p = (int *)malloc(sizeof(int));
    if (!s.p) return 1;
    *s.p = 123456;
    if (load_and_deref(&s) != 123456) return 2;
    free(s.p);
    return 0;
}
"""
    ra, apy = compile_astir_py(tmp, "testF", code)
    assert ra.returncode == 0, f"ASTIR testF failed:\n{ra.stderr}"
    rp, _, ppy = compile_pccir_py(tmp, "testF", code)
    assert rp.returncode == 0, f"PCCIR testF failed:\n{rp.stderr}"

    # load_sp: slow path (ldu_u64 / rd_u_u64 or rd_u_i64)
    ab_sp = extract_func_body(apy, "load_sp")
    pb_sp = extract_func_body(ppy, "load_sp")
    assert "ldu_" in ab_sp, f"ASTIR load_sp should use ldu_:\n{ab_sp}"
    assert "rd_u_" in pb_sp, f"PCCIR load_sp should use rd_u_:\n{pb_sp}"

    # load_and_deref: 64-bit pointer load is slow (ldu_u64/ldu_i64 / rd_u_u64/rd_u_i64),
    # 32-bit int deref is FAST (ld_i32 / M.i32, NO ldu_i32 / rd_u_i32)!
    ab_ld = extract_func_body(apy, "load_and_deref")
    pb_ld = extract_func_body(ppy, "load_and_deref")
    assert "ldu_ptr" in ab_ld or "ldu_i64" in ab_ld or "ldu_u64" in ab_ld, f"ASTIR load_and_deref should slow-load s->p:\n{ab_ld}"
    assert "ldu_i32" not in ab_ld and "ld_i32" in ab_ld, f"ASTIR load_and_deref should fast-deref *s->p:\n{ab_ld}"
    assert "rd_u_u64" in pb_ld or "rd_u_i64" in pb_ld, f"PCCIR load_and_deref should slow-load s->p:\n{pb_ld}"
    assert "rd_u_i32" not in pb_ld and "M.i32[" in pb_ld, f"PCCIR load_and_deref should fast-deref *s->p:\n{pb_ld}"

    pcc_rt = run_pccir(tmp, "testF_rt", code)
    assert pcc_rt.returncode == 0, f"PCCIR testF runtime failed: rc={pcc_rt.returncode}\n{pcc_rt.stderr}"
    ast_rt = run_astir(tmp, "testF_rt", code, use_libc=True)
    assert ast_rt.returncode == 0, f"ASTIR testF runtime failed: rc={ast_rt.returncode}\n{ast_rt.stderr}"
    print("PASS test_F_packed_ptr_object (ASTIR & PCCIR)")


def test_G_errors_and_typeof_wv(tmp):
    """G. Errors: lowering aligned(1/2), raising poisoned, p.4 on struct V *pv = &w.v; __typeof__(&w.v) passes."""
    err_cases = [
        ("g_lower_a1", "int x __attribute__((aligned(1))); int main(void){return 0;}", "cannot be less than natural alignment"),
        ("g_lower_a2", "int x __attribute__((aligned(2))); int main(void){return 0;}", "cannot be less than natural alignment"),
        ("g_raise_var", "typedef int __attribute__((packed)) int_u; int_u __attribute__((aligned(4))) x; int main(void){return 0;}", "cannot raise alignment"),
        ("g_raise_kw", "int __unaligned __attribute__((aligned(4))) x; int main(void){return 0;}", "cannot raise alignment"),
        ("g_raise_field", "typedef int __attribute__((packed)) int_u; struct S { int_u __attribute__((aligned(4))) f; }; int main(void){return 0;}", "cannot raise alignment"),
        ("g_raise_td", "typedef int __attribute__((packed)) int_u; typedef int_u __attribute__((aligned(4))) int_a4; int main(void){return 0;}", "cannot raise alignment"),
        ("g_p4_wv", """
            struct V { int x; double d; } __attribute__((aligned(32)));
            #pragma pack(push, 16)
            struct W { char c; struct V v; };
            #pragma pack(pop)
            int main(void) { struct W w; struct V *pv = &w.v; return pv != 0; }
        """, "assignment discards alignment (16 < 32)"),
    ]
    for name, code, substr in err_cases:
        assert_compile_error(tmp, name, code, substr)

    ok_code = """
struct V { int x; double d; } __attribute__((aligned(32)));
#pragma pack(push, 16)
struct W { char c; struct V v; };
#pragma pack(pop)
int main(void) {
    static struct W w;
    w.c = 1;
    w.v.x = 42;
    w.v.d = 3.5;
    __typeof__(&w.v) pv = &w.v;
    if (pv->x != 42 || pv->d != 3.5) return 1;
    return 0;
}
"""
    pcc_rt = run_pccir(tmp, "g_typeof_wv", ok_code)
    assert pcc_rt.returncode == 0, f"PCCIR g_typeof_wv failed: rc={pcc_rt.returncode}\n{pcc_rt.stderr}"
    ast_rt = run_astir(tmp, "g_typeof_wv", ok_code)
    assert ast_rt.returncode == 0, f"ASTIR g_typeof_wv failed: rc={ast_rt.returncode}\n{ast_rt.stderr}"
    print(f"PASS test_G_errors_and_typeof_wv ({len(err_cases)} errors + __typeof__(&w.v) on ASTIR & PCCIR)")


def main():
    with tempfile.TemporaryDirectory(prefix="test_align_residue_") as tmp:
        test_A_matrix_vs_gcc(tmp)
        test_B_fast_slow_paths(tmp)
        test_C_casts(tmp)
        test_D_merging(tmp)
        test_E_builtins(tmp)
        test_F_packed_ptr_object(tmp)
        test_G_errors_and_typeof_wv(tmp)
    print("ALL align_poison_residue TESTS PASSED")


if __name__ == "__main__":
    main()
