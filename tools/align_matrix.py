#!/usr/bin/env python3
"""Coverage matrix for the align-provenance model (exp-align-provenance).

Each case is a C file with `f` (the function under test) and `main`.
For every case and both backends (ASTIR, PCCIR) we record:
  - compile result (ok / error text),
  - load path used inside f (fast = aligned view / ld_*, slow = ldu_*),
  - run exit code, compared with gcc native for value-carrying cases.

Usage: align_matrix.py <tinycc_build_dir> [filter]
"""
import os, re, subprocess, sys, tempfile
from pathlib import Path

TCC = Path(sys.argv[1]).resolve()
FILT = sys.argv[2] if len(sys.argv) > 2 else ""
TOOLS = TCC / "tools"
ENV = dict(os.environ, PYTHONPATH=f"{os.environ.get('LIBPY_ROOT', str(TCC.parent / 'libpy_repo'))}:{TOOLS}")

PRE = r"""
typedef unsigned long size_t; typedef unsigned long uintptr_t; typedef long long i64;
void *malloc(size_t); void free(void *);
static unsigned char BUF[32] __attribute__((aligned(16))) =
 {0x11,0x22,0x33,0x44,0x55,0x66,0x77,0x88,0x99,0xaa,0xbb,0xcc,0xdd,0xee,0xff,0x01,
  0x02,0x03,0x04,0x05,0x06,0x07,0x08,0x09,0x0a,0x0b,0x0c,0x0d,0x0e,0x0f,0x10,0x12};
"""

# (name, body, expect) ; expect: "err" | "ok" (compile) ; path: "fast"|"slow"|None ; run: True compares rc with gcc
C = []
def case(name, body, expect="ok", path=None, run=True, main="return f() & 0xff;", fn="f", astir_run=True):
    C.append(dict(name=name, body=body, expect=expect, path=path, run=run, main=main, fn=fn, astir_run=astir_run))

# --- &x, arrays, arithmetic ---------------------------------------------------
case("arr_int_void_int_imm", "int f(void){ static int a[4]={1,2,3,4}; return *(int*)(void*)a; }", path="fast")
case("arr_int_void_var", "int f(void){ static int a[4]={1,2,3,4}; void *v=a; int *p=v; return *p; }", "err")
case("arr_int_typeof_var", "int f(void){ static int a[4]={1,2,3,4}; __typeof__((void*)a) v=a; int *p=v; return *p; }", path="fast")
case("char_plus4_to_int", "int f(void){ static int a[4]={1,2,3,4}; int *p=(int*)((char*)a+4); return *p; }", path="fast")
case("char_plus2_to_int_assign", "int f(void){ static int a[4]={1,2,3,4}; int *p=(int*)((char*)a+2); return *p; }", "err")
case("char_plus2_to_int_deref", "int f(void){ return *(int*)((char*)BUF+2); }", path="slow")
case("char_plus1_deref_value", "int f(void){ return *(int*)((char*)BUF+1) >> 8; }", path="slow")
case("i64_plus4", "i64 f(void){ return *(i64*)((char*)BUF+4); }", path="slow", main="return (int)(f()>>16) & 0xff;")
case("ptr_plus_const", "int f(void){ static int a[4]={1,2,3,4}; int *p=a+1; return *p; }", path="fast")
case("ptr_plus_var", "int g(int i){ static int a[4]={1,2,3,4}; int *p=a+i; return *p; } int f(void){ return g(2); }", path="fast", fn="g")
case("short_to_int", "int f(void){ static int a[4]={1,2,3,4}; short *s=(short*)a+1; int *p=(int*)s; return *p; }", "err")
case("int_to_short_back_to_int_imm", "int f(void){ static int a[4]={1,2,3,4}; return *(int*)(short*)a; }", path="fast")
case("p_inc_int", "int f(void){ static int a[4]={1,2,3,4}; int *p=a; p++; p+=1; return *p; }", path="fast")
case("p_minus", "int f(void){ static int a[4]={1,2,3,4}; int *p=a+3; p-=2; return *p; }", path="fast")
case("ptr_diff", "int f(void){ static int a[4]; return (int)(&a[3]-&a[0]); }")
case("double_arr", "int f(void){ static double d[2]={1.5,2.5}; return (int)*(double*)(void*)d; }", path="fast")
case("int_arr_to_i64_imm", "i64 f(void){ static int a[4]={1,2,3,4}; return *(i64*)(void*)a; }", path="slow", main="return (int)(f()>>32);")
case("aligned8_int_arr_to_i64", "i64 f(void){ static int a[4] __attribute__((aligned(8)))={1,2,3,4}; return *(i64*)(void*)a; }", path=None, main="return (int)(f()>>32);")

# --- variables of char*/void*, globals, params, fields ------------------------
case("char_var_to_int", "int f(void){ static int a[4]={1,2,3,4}; char *c=(char*)a; c+=4; int *p=(int*)c; return *p; }", "err")
case("void_param_assign", "int g(void *v){ int *p=v; return *p; } int f(void){ static int x=7; return g(&x); }", "err")
case("void_param_deref", "int g(void *v){ return *(int*)v; } int f(void){ static int x=7; return g(&x); }", path="slow", fn="g")
case("void_param_cast_assign", "int g(void *v){ int *p=(int*)v; return *p; } int f(void){ static int x=7; return g(&x); }", "err")
case("void_return_to_int", "void *h(void){ static int x=5; return &x; } int f(void){ int *p=h(); return *p; }", "err")
case("int_return_from_void", "int *h(void *v){ return v; } int f(void){ static int x=5; return *h(&x); }", "err")
case("call_arg_void_to_intptr", "int k(int *p){ return *p; } int g(void *v){ return k(v); } int f(void){ static int x=9; return g(&x); }", "err")
case("global_void_to_int", "void *gv; int f(void){ static int x=3; gv=&x; int *p=gv; return *p; }", "err")
case("struct_field_void_userdata", "struct cb{ void *ud; }; int f(void){ static int x=4; struct cb c={&x}; int *p=c.ud; return *p; }", "err")
case("qsort_cmp_style", "int cmp(const void *a, const void *b){ return *(const int*)a - *(const int*)b; } int f(void){ static int x=5,y=3; return cmp(&x,&y); }", path="slow", fn="cmp")
case("qsort_cmp_var_style", "int cmp(const void *a, const void *b){ const int *x=a, *y=b; return *x-*y; } int f(void){ int x=5,y=3; return cmp(&x,&y); }", "err")

# --- struct / union / packed ---------------------------------------------------
case("struct_field_addr", "struct S{char c; int i;}; int f(void){ static struct S s={1,42}; int *p=&s.i; return *p; }", path="fast")
case("packed_field_addr_assign", "struct __attribute__((packed)) P{char c; int i;}; int f(void){ static struct P s={1,42}; int *p=&s.i; return *p; }", "err")
case("packed_field_read", "struct __attribute__((packed)) P{char c; int i;}; int f(void){ static struct P s={1,42}; return s.i; }", path="slow")
case("union_char_arr_to_int", "union U{char c[8]; i64 l;}; int f(void){ static union U u={{1,0,0,0,2,0,0,0}}; int *p=(int*)u.c; return *p; }", "err")
case("union_char_arr_deref", "union U{char c[8]; i64 l;}; int f(void){ static union U u={{1,0,0,0,2,0,0,0}}; return *(int*)u.c; }", path="slow")
case("struct_buf_member", "struct S{int n; char buf[12];}; int f(void){ static struct S s={1,{7,0,0,0}}; int *p=(int*)s.buf; return *p; }", "err")
case("aligned_char_buf", "int f(void){ static char b[16] __attribute__((aligned(8)))={7,0,0,0}; int *p=(int*)b; return *p; }", "err")  # decay -> element A=1 (model v2)
case("alignas_char_buf", "int f(void){ static _Alignas(8) char b[16]={7,0,0,0}; int *p=(int*)b; return *p; }", "err")  # decay -> element A=1 (model v2)
case("string_literal_to_int", "int f(void){ int *p=(int*)\"abcd\"; return *p & 0xff; }", "err")

# --- integers, NULL, function pointers ----------------------------------------
case("uintptr_to_int_assign", "int f(void){ static int x=6; int *p=(int*)(uintptr_t)&x; return *p; }", "err")
case("uintptr_to_int_deref", "int f(void){ static int x=6; return *(int*)(uintptr_t)&x; }", path="slow")
case("null_forms", "int f(void){ int *a=0; int *b=(void*)0; int *c=(int*)0; return (a==0)+(b==0)+(c==0); }")
case("fnptr_from_void", "int one(void){return 1;} int f(void){ void *v=(void*)one; int (*fp)(void)=v; return fp(); }")
case("ternary_both_int", "int f(void){ static int a=1,b=2; int c=1; int *p = c ? (void*)&a : (void*)&b; return *p; }", path="fast")
case("ternary_char_first", "int f(void){ static int a=1; static char b[4]; int c=1; int *p = c ? (void*)b : (void*)&a; return *p; }", "err")
case("ternary_with_char", "int f(void){ static int a=1; static char b[4]; int c=1; int *p = c ? (void*)&a : (void*)b; return *p; }", "err")
case("ternary_with_null", "int f(void){ static int a=1; int c=1; int *p = c ? (void*)&a : 0; return *p; }", path="fast")

# --- malloc -----------------------------------------------------------------------
case("aligned_int_var_to_i64", "i64 f(void){ static int a[4] __attribute__((aligned(8)))={1,2,3,4}; i64 *q=(i64*)(void*)a; return *q; }", "err")  # decay -> element A=4 < 8 (model v2)
case("malloc_int", "int f(void){ int *p=malloc(16); *p=11; int r=*p; free(p); return r; }", path="fast", astir_run=False)
case("malloc_i64", "int f(void){ i64 *p=malloc(16); *p=12; int r=(int)*p; free(p); return r; }", path="fast", astir_run=False)
case("malloc_ptrptr", "int f(void){ int **pp=malloc(16); static int x=13; *pp=&x; int r=**pp; free(pp); return r; }", path="fast", astir_run=False)
case("malloc_plus4_i64", "int f(void){ char *m=malloc(16); i64 *q=(i64*)((char*)malloc(16)+4); return 0; }", "err")
case("malloc_via_var", "int f(void){ void *m=malloc(16); int *p=m; *p=1; return *p; }", "err")
case("malloc_cast_explicit", "int f(void){ int *p=(int*)malloc(16); *p=14; return *p; }", path="fast", astir_run=False)

# --- typeof'd aligned void* variables --------------------------------------------
case("typeof_void_inc", "int f(void){ __typeof__(malloc(8)) v=malloc(16); v++; return 0; }", "err")
case("typeof_void_add8", "int f(void){ __typeof__(malloc(8)) v=malloc(16); v+=8; int *p=v; *p=3; return *p; }", path="fast", astir_run=False)
case("aligned16_typedef_inc", "typedef int i16a __attribute__((aligned(16))); int f(void){ static i16a x; i16a *p=&x; p++; return 0; }", "err")

# --- const / volatile ------------------------------------------------------------
case("const_void_to_const_int", "int f(void){ static const int x=8; const void *v=&x; const int *p=(const int*)(const void*)&x; return *p; }", path="fast")
case("const_drop_warn", "int f(void){ static int x=8; const void *v=&x; return *(const int*)v; }", path="slow")

# --- sizeof / offsetof unaffected ----------------------------------------------
case("offsetof_basic", "struct S{char c; int i; i64 l;}; int f(void){ return (int)__builtin_offsetof(struct S,l)*10 + (int)__builtin_offsetof(struct S,i); }")

# --- model v2: packed scalar typedef / struct typedef / __unaligned struct ptr (addendum v2) ---
case("v2_packed_scalar_u32", "typedef unsigned U32u __attribute__((packed)); int f(void){ U32u *p=(U32u*)(BUF+1); return (int)(*p>>8); }", path="slow")
case("v2_packed_scalar_u16_w", "typedef unsigned short U16u __attribute__((packed)); int f(void){ static unsigned char b[8]; U16u *p=(U16u*)(b+3); *p=0x1234; return b[3]+b[4]; }", path="slow")
case("v2_packed_scalar_dbl", "typedef double Du __attribute__((packed)); int f(void){ static unsigned char b[16]; Du *p=(Du*)(b+5); *p=6.5; return (int)(*p*2); }", path="slow")
case("v2_packed_scalar_to_aligned", "typedef unsigned U32u __attribute__((packed)); int f(void){ U32u *p=(U32u*)(BUF+1); unsigned *q=p; return (int)*q; }", "err")
case("v2_packed_scalar_require", "typedef unsigned U32u __attribute__((packed)); int f(void){ U32u *p=(U32u*)(BUF+4); unsigned *q=__builtin_require_aligned(p,4); return (int)(*q & 0xff); }", path="fast", run=False)
case("v2_enum_packed_size", "enum __attribute__((packed)) E {EA, EB}; int f(void){ return sizeof(enum E); }")
case("v2_typedef_struct_tag_packed", "struct S{char c; int i;}; typedef struct S SP __attribute__((packed)); int f(void){ return sizeof(SP); }", "err")
case("v2_typedef_anon_struct_packed_after", "typedef struct {char c; int i;} AP __attribute__((packed)); int f(void){ return sizeof(AP); }", "err")
case("v2_typedef_struct_packed_inside", "typedef struct __attribute__((packed)) {char c; int i;} AQ; int f(void){ return sizeof(AQ); }")
case("v2_typedef_union_packed_after", "union U{char c; int i;}; typedef union U UP __attribute__((packed)); int f(void){ return sizeof(UP); }", "err")
case("v2_unaligned_struct_ptr_fields", "struct S{char c; int i; long long q; double d;}; int f(void){ static unsigned char b[64]; struct S __unaligned *p=(void*)(b+1); p->c=1; p->i=20; p->q=30; p->d=0.5; return p->c + p->i + (int)p->q + (int)(p->d*2); }", path="slow")
case("v2_unaligned_struct_ptr_layout", "struct S{char c; int i; long long q;}; int f(void){ return (int)(sizeof(struct S)*10 + __builtin_offsetof(struct S,q)); }")
case("v2_unaligned_struct_field_addr", "struct S{char c; int i;}; int f(void){ static unsigned char b[16]; struct S __unaligned *p=(void*)(b+1); int *ip=&p->i; return *ip; }", "err")
case("v2_char_cast_keeps_A", "int f(void){ static int a[4]={1,2,3,4}; return *(int*)((char*)a + 4); }", path="fast")
case("v2_short_cast_keeps_A", "int f(void){ static int a[4]={1,2,3,4}; return *(int*)(short*)a; }", path="fast")
case("v2_ternary_sym", "int f(void){ static int a=1; static char b[4]; int c=1; int *p = c ? (void*)&a : (void*)b; return *p; }", "err")
case("v2_addr_obj_aligned", "int f(void){ static char b[16] __attribute__((aligned(8)))={7}; int *p=(void*)&b; return *p; }", path="fast")
case("v2_typedef_lower_err", "typedef int I1 __attribute__((aligned(1))); int f(void){ return 0; }", "err")
case("v2_typedef_scalar_raise_err", "typedef int I8 __attribute__((aligned(8))); int f(void){ return 0; }", "err")
case("v2_hint_returns_T", "int f(void){ static int x=5; int __unaligned *u=&x; int *p=__builtin_require_aligned(u,4); return *p; }", path="fast")
case("v2_hint_bad_N", "int f(void){ static int x=5; int *p=&x; int *q=__builtin_assume_aligned(p,2); return *q; }", "err")
case("v2_ptr_field_in_pack1", "struct __attribute__((packed)) P{char c; int *p;}; int f(void){ static int x=41; static struct P s; s.p=&x; return *s.p; }")

# --- residue model (v7, 2-bit residue under poison, native compare) ---
RS = r"""struct V { int x; double d; } __attribute__((aligned(32)));
#pragma pack(push, 16)
struct W { char c; struct V v; };
#pragma pack(pop)
#pragma pack(push, 4)
struct W4 { char c; struct V v; }; struct P4 { int a; long long b; };
#pragma pack(pop)
#pragma pack(push, 2)
struct P2 { char a; unsigned short u16; int b; long long c; };
#pragma pack(pop)
static struct W w; static struct W4 w4; static struct P2 p2; static struct P4 p4;
"""
case("r_alignof_wv",  RS + "int f(void){ return __alignof__(w.v); }")
case("r_alignof_w4v", RS + "int f(void){ return __alignof__(w4.v); }")
case("r_alignof_p2b", RS + "int f(void){ return __alignof__(p2.b); }")
case("r_alignof_p2c", RS + "int f(void){ return __alignof__(p2.c); }")
case("r_alignof_p4b", RS + "int f(void){ return __alignof__(p4.b); }")
case("r_overaligned_pack16_fast", RS + "int f(void){ w.v.x = 5; return w.v.x; }", path="fast")
case("r_overaligned_pack4_slow",  RS + "int f(void){ w4.v.d = 2.5; return (int)(w4.v.d*2); }", path="slow")
case("r_u16_cast_clean", RS + "int f(void){ unsigned short *h=(unsigned short*)&p2.b; h[0]=7; h[1]=1; return h[0]+h[1]; }", path="fast")
case("r_u32_cast_clean", RS + "int f(void){ unsigned *h=(unsigned*)&p4.b; h[0]=9; h[1]=0; return h[0]; }", path="fast")
case("r_int_field_slow", RS + "int f(void){ p2.b = 77; return p2.b; }", path="slow")
case("r_int_cast_p4_err", RS + "int f(void){ int *q=(int*)&p2.b; return *q; }", expect="err")
case("r_typeof_wv_ok", RS + "int f(void){ __typeof__(&w.v) pv = &w.v; pv->x = 3; return pv->x; }", path="fast")
case("r_wv_decl_p4_err", RS + "int f(void){ struct V *pv = &w.v; return pv->x; }", expect="err")
case("r_is_aligned_fold2", RS + "int f(void){ return __builtin_is_aligned(&p2.b, 2); }", run=False)

# --- integer trailing-zero (tz) arithmetic alignment provenance ---
case("tz_shl2_int",       "int f(void){ static int a[4]={11,22,33,44}; volatile int n=2; int *p=(int*)((char*)a + (n << 2)); return *p; }", path="fast")
case("tz_shl3_i64",       "int f(void){ static i64 a[4]={10,20,30,40}; volatile int n=2; i64 *p=(i64*)((char*)a + (n << 3)); return (int)*p; }", path="fast")
case("tz_mul4_int",       "int f(void){ static int a[4]={11,22,33,44}; volatile int n=3; int *p=(int*)((char*)a + n * 4); return *p; }", path="fast")
case("tz_mul8_i64",       "int f(void){ static i64 a[4]={10,20,30,40}; volatile int n=3; i64 *p=(i64*)((char*)a + n * 8); return (int)*p; }", path="fast")
case("tz_and_mask4",      "int f(void){ static int a[4]={11,22,33,44}; volatile int n=9; int *p=(int*)((char*)a + (n & ~3)); return *p; }", path="fast")
case("tz_and_mask8",      "int f(void){ static i64 a[4]={10,20,30,40}; volatile int n=17; i64 *p=(i64*)((char*)a + (n & ~7)); return (int)*p; }", path="fast")
case("tz_align_up8",      "int f(void){ static i64 a[4]={10,20,30,40}; volatile int n=9; i64 *p=(i64*)((char*)a + ((n + 7) & ~7)); return (int)*p; }", path="fast")
case("tz_add_combo",      "int f(void){ static int a[8]={0,1,2,3,4,5,6,7}; volatile int n=1; int *p=(int*)((char*)a + ((n << 2) + 8)); return *p; }", path="fast")
case("tz_sub_neg",        "int f(void){ static i64 a[4]={10,20,30,40}; volatile int n=1; i64 *p=(i64*)((char*)(a + 2) + (-(n << 3))); return (int)*p; }", path="fast")
case("tz_mul_chain",      "int f(void){ static i64 a[4]={10,20,30,40}; volatile int n=1, m=1; i64 *p=(i64*)((char*)a + ((n << 1) * (m << 2))); return (int)*p; }", path="fast")
case("tz_or_aligned",     "int f(void){ static int a[4]={11,22,33,44}; volatile int n=1; int *p=(int*)((char*)a + ((n << 3) | 4)); return *p; }", path="fast")
case("tz_short_shl1",     "int f(void){ static int a[4]={11,22,33,44}; volatile int n=2; int *p=(int*)((short*)a + (n << 1)); return *p; }", path="fast")
case("tz_cast_widen",     "int f(void){ static i64 a[4]={10,20,30,40}; volatile int n=2; i64 *p=(i64*)((char*)a + (unsigned long)(n << 3)); return (int)*p; }", path="fast")
case("tz_ternary_min",    "int f(void){ static int a[4]={11,22,33,44}; volatile int c=0, n=1, m=3; int *p=(int*)((char*)a + (c ? (n << 3) : (m << 2))); return *p; }", path="fast")
case("tz_ternary_err",    "int f(void){ static i64 a[4]={10,20,30,40}; volatile int c=1, n=1, m=1; i64 *p=(i64*)((char*)a + (c ? (n << 3) : (m << 2))); return (int)*p; }", "err")
case("tz_mask4_i64_err",  "int f(void){ static i64 a[4]={10,20,30,40}; volatile int n=8; i64 *p=(i64*)((char*)a + (n & ~3)); return (int)*p; }", "err")
case("tz_add_odd_err",    "int f(void){ static int a[4]={11,22,33,44}; volatile int n=1; int *p=(int*)((char*)a + ((n << 2) + 2)); return *p; }", "err")
case("tz_or_odd_err",     "int f(void){ static int a[4]={11,22,33,44}; volatile int n=1; int *p=(int*)((char*)a + ((n << 3) | 1)); return *p; }", "err")
case("tz_shr_reset_err",  "int f(void){ static int a[4]={11,22,33,44}; volatile int n=1; int *p=(int*)((char*)a + ((n << 3) >> 1)); return *p; }", "err")
case("tz_bool_reset_err", "int f(void){ static int a[4]={11,22,33,44}; volatile int n=1; int *p=(int*)((char*)a + (int)(_Bool)(n << 3)); return *p; }", "err")


def sh(cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, env=ENV, capture_output=True, text=True, timeout=120)

def fbody(py, name="f"):
    m = re.search(rf"^def _?{name}\(.*?(?=^def |\Z)", py, re.M | re.S)
    return m.group(0) if m else ""

def classify(body):
    if not body: return None
    lines = [l for l in body.splitlines() if "fb" not in l and "SP" not in l]
    b = "\n".join(lines)
    slow = bool(re.search(r"\bldu_|ldu\.|_crt0\.mem_copy|rd_u_|wr_u_|\bstu_", b))
    fast = bool(re.search(r"\bld_i(16|32|64)|\bld_u(16|32|64)|ld_f64|M\.(i|u)(16|32|64)\[|M\.f64\[", b))
    return "slow" if slow else ("fast" if fast else "none")

def run_case(c, tmp):
    src = tmp / f"{c['name']}.c"
    src.write_text(PRE + c["body"] + f"\nint main(void){{ {c['main']} }}\n")
    res = {}
    g = sh(["gcc", "-w", "-O0", "-D__unaligned=", str(src), "-o", str(tmp / "g.out")])
    res["gcc"] = sh([str(tmp / "g.out")]).returncode if g.returncode == 0 else f"gccerr"
    # ASTIR
    elf = tmp / f"{c['name']}.elf"
    a = sh([str(TCC / "astir-tcc"), "-w", str(src), "-o", str(elf)])
    if a.returncode:
        res["astir"] = ("err", a.stderr.strip().splitlines()[-1][:120] if a.stderr.strip() else "")
    else:
        raw = elf.read_bytes().decode("latin1")
        path = classify(fbody(raw, c["fn"]))
        r = sh([sys.executable, str(TOOLS / "elf_run.py"), str(elf)])
        res["astir"] = ("ok", path, r.returncode, r.stderr.strip().splitlines()[-1][:120] if r.returncode not in range(0,256) or r.stderr.strip() else "")
    # PCCIR
    obj = tmp / f"{c['name']}.o"
    p = sh([str(TCC / "pccir-tcc"), "-w", "-c", str(src), "-o", str(obj)])
    if p.returncode:
        res["pccir"] = ("err", p.stderr.strip().splitlines()[-1][:120] if p.stderr.strip() else "")
    else:
        pyf = tmp / f"{c['name']}.py"
        m = sh([sys.executable, "-c", f"import pccir_to_py;open({str(pyf)!r},'w').write(pccir_to_py.materialize_file({str(obj)!r}))"])
        if m.returncode:
            res["pccir"] = ("materr", m.stderr.strip().splitlines()[-1][:120])
        else:
            path = classify(fbody(pyf.read_text(), c["fn"]))
            r = sh([sys.executable, str(pyf)])
            res["pccir"] = ("ok", path, r.returncode, r.stderr.strip().splitlines()[-1][:120] if r.stderr.strip() else "")
    return res

def verdict(c, res):
    bad = []
    for be in ("astir", "pccir"):
        r = res[be]
        if c["expect"] == "err":
            if r[0] != "err": bad.append(f"{be}: expected compile error, got {r[0]} path={r[1] if len(r)>1 else ''}")
            continue
        if r[0] != "ok":
            bad.append(f"{be}: {r[0]} {r[1]}"); continue
        _, path, rc, err = r
        if c["path"] and path != c["path"]: bad.append(f"{be}: path {path} != {c['path']}")
        if be == "astir" and not c["astir_run"]: continue
        if c["run"] and isinstance(res["gcc"], int) and rc != res["gcc"]: bad.append(f"{be}: rc {rc} != gcc {res['gcc']} {err}")
    return bad

def main():
    out = []
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        npass = 0
        for c in C:
            if FILT and FILT not in c["name"]: continue
            res = run_case(c, tmp)
            bad = verdict(c, res)
            st = "PASS" if not bad else "FAIL"
            npass += not bad
            line = f"{st} {c['name']:32s} gcc={res['gcc']!s:7s} astir={res['astir'][:3]!s:40.40s} pccir={res['pccir'][:3]!s:40.40s}"
            print(line)
            for b in bad: print("      ", b)
        print(f"\n{npass}/{len([c for c in C if FILT in c['name']])} PASS")

main()
