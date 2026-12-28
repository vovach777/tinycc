/*
 *  pygen: Python code generator for TinyCC, target py313-cpython-libpy.
 *
 *  The backend is deliberately dumb: it writes a linear, typed three-address
 *  IR with virtual registers into the code section, one instruction per text
 *  line.  Expression trees, inlining of LibPy intrinsics and the Python `ast`
 *  are built after linking by tools/pymat.py.  See docs/PYGEN.md.
 *
 *  IR (one line each):
 *    .func <name> [always_inline]  function start; its address is the function's address
 *    .param L<off> <T>             parameter i lives in local slot <off>
 *                                  (a structure return adds a first u64 parameter:
 *                                  the hidden pointer; a structure parameter is
 *                                  passed as the address of the caller's copy)
 *    .vararg                       the function takes `...` (Python *_va)
 *    arg.<T> #<i>, rS              argument i of the next call (T = b<size>: the
 *                                  bytes of a structure at rS, through `...`)
 *    call.<T> rD, <target>         <target>: $<hex16> | rN; T = void: no value
 *    vastart rD                    rD = address of the packed variadic arguments
 *    claim rN, #A                  the pointer in rN is claimed A-aligned (a cast)
 *    .file <name> / .line <n>      source position of the following instructions
 *    .end <frame>                  function end, frame size in bytes
 *    mov.<T> rD, <src>             <src>: rN | #int | #f:<hex bits>
 *    addr rD, <ref>                <ref>: L<off> | $<hex16>
 *    ld.<T> rD, [<base>]           <base>: rN | L<off> | $<hex16> | #addr
 *        $<hex16> is a symbol address (+ addend) put by relocation R_PY_HEX64
 *    st.<T> [<base>], <src>
 *    <op>.<W> rD, a, b             W = 32|64 (int) or f32|f64; a, b: rN | #imm
 *    neg.<F> rD, rS                F = f32|f64: IEEE negate (a sign flip)
 *    cvt.<S>.<T> rD, rS            float to integer out of range traps (UB)
 *    cvtsat.<S>.<T> rD, rS         float to integer: the nearest limit, NaN is 0
 *                                  (-fsaturating-float-cast)
 *    ret[.<T> rS]
 *    jmp @<rel>                    rel: signed 32-bit hex distance from the field to the target
 *    bnz rC, @<rel> / bz rC, @<rel>
 *    .switch / .swdisp / .endswitch   switch: entry jump, dispatch start, break target
 *    .noreturn                     the call before does not return (_Noreturn): the
 *                                  next instruction is not reached from here
 *    .goto                         the function uses goto (heavy path in pymat)
 *    .local L<off> <size>          a local object of the frame
 *    .vla L<off>                   the slot of the address of a VLA
 *    st.u64 [L<off>], sp           save the stack pointer (also: the address of a VLA)
 *    ld.u64 sp, [L<off>]           give it back
 *    vla sp, rS, #<align>          a variable length array of rS bytes on the stack
 *    vlasize rD, rN, rE            its size: length * element size; length <= 0 traps
 *    copy rD, rS, #size, <tD>, <tS>   struct copy (memmove), the tags of both sides
 *    ld/st through a register end with the tag `, a<N>` (aligned by type) or `, u<N>`
 *    (poisoned, known alignment N)
 *    ld, st and copy of a volatile object end with `, volatile` (after the alignment):
 *    each is done exactly once, in this order with the other volatile ones, whatever a
 *    materializer thinks it knows about the memory (ISO C 5.1.2.3)
 *
 *  A call of LibPy's setjmp is setjmp itself (pymat: a resume point of the
 *  function's state machine); longjmp is a C function of LibPy.
 *
 *  <T> = i8 u8 i16 u16 i32 u32 i64 u64 f32 f64.  Register values are not
 *  normalized to their width: pymat normalizes where the width is observed
 *  (stores, division, shifts right, compares, conversions, calls, returns),
 *  with x86-64 semantics (a 32-bit result read as 64 bits is zero-extended).
 */
#ifdef TARGET_DEFS_ONLY

/* virtual registers; VT_CONST (0x30) bounds the count */
#define NB_REGS 40

#define RC_INT   (1 << 0)
#define RC_FLOAT (1 << 1)
#define RC_IRET  (1 << 2)   /* r0 */
#define RC_FRET  (1 << 3)   /* r1 */

#define REG_IRET 0
#define REG_FRET 1

#define PTR_SIZE 8

#define LDOUBLE_SIZE  8     /* long double == double (Vladimir's decision) */
#define LDOUBLE_ALIGN 8

#define MAX_ALIGN 8         /* C11 max_align_t, LibPy heap granularity */

#define TCC_TARGET_NATIVE_STRUCT_COPY   /* `copy` op; LibPy moves the bytes */

#else /* !TARGET_DEFS_ONLY */

#define USING_GLOBALS
#include "tcc.h"
#include <stdarg.h>

ST_DATA const char * const target_machine_defs =
    "__PYGEN__\0"
    "__LP64__\0"
    ;

ST_DATA const int reg_classes[NB_REGS] = {
    RC_INT | RC_FLOAT | RC_IRET,
    RC_INT | RC_FLOAT | RC_FRET,
#define R2 RC_INT | RC_FLOAT
    R2, R2, R2, R2, R2, R2, R2, R2,  R2, R2, R2, R2, R2, R2, R2, R2,
    R2, R2, R2, R2, R2, R2, R2, R2,  R2, R2, R2, R2, R2, R2, R2, R2,
    R2, R2, R2, R2, R2, R2,
#undef R2
};

/* scratch register outside the allocator (address through a spilled pointer) */
#define PY_RT NB_REGS

/* ------------------------------------------------------------------ */
/* text emission */

static int py_line = -1;
static const char *py_file;

static void py_raw(const char *s, int n)
{
    if (ind + n > cur_text_section->data_allocated)
        section_realloc(cur_text_section, ind + n);
    memcpy(cur_text_section->data + ind, s, n);
    ind += n;
}

/* the source position of the next instruction: `.file "name"` / `.line N`
   (pymat reports alignment diagnostics with it) */
static void py_position(void)
{
    char buf[300];
    int n;
    if (!file)
        return;
    if (py_file != file->filename) {
        py_file = file->filename;
        n = snprintf(buf, sizeof buf, ".file %s\n", file->filename);
        if (n > 0 && n < (int)sizeof buf)
            py_raw(buf, n);
        py_line = -1;
    }
    if (py_line != file->line_num) {
        py_line = file->line_num;
        n = snprintf(buf, sizeof buf, ".line %d\n", py_line);
        py_raw(buf, n);
    }
}

static void py_emit(const char *fmt, ...)
{
    char buf[512];
    va_list ap;
    int n;

    if (nocode_wanted)
        return;
    if (fmt[0] != '.')
        py_position();
    va_start(ap, fmt);
    n = vsnprintf(buf, sizeof buf - 1, fmt, ap);
    va_end(ap);
    if (n < 0 || n >= (int)sizeof buf - 1)
        tcc_error("pygen: IR line too long");
    buf[n++] = '\n';
    if (ind + n > cur_text_section->data_allocated)
        section_realloc(cur_text_section, ind + n);
    memcpy(cur_text_section->data + ind, buf, n);
    ind += n;
}

ST_FUNC void gen_fill_nops(int bytes)
{
    /* alignment padding inside the IR text: blank lines */
    if (bytes <= 0)
        return;
    if (ind + bytes > cur_text_section->data_allocated)
        section_realloc(cur_text_section, ind + bytes);
    memset(cur_text_section->data + ind, '\n', bytes);
    ind += bytes;
}

/* ------------------------------------------------------------------ */
/* types and operands */

static const char *py_ty(int t)
{
    int bt = t & VT_BTYPE, u = (t & VT_UNSIGNED) != 0;
    switch (bt) {
    case VT_BOOL:   return "u8";
    case VT_BYTE:   return u ? "u8" : "i8";
    case VT_SHORT:  return u ? "u16" : "i16";
    case VT_INT:    return u ? "u32" : "i32";
    case VT_LLONG:  return u ? "u64" : "i64";
    case VT_PTR:
    case VT_FUNC:   return "u64";
    case VT_FLOAT:  return "f32";
    case VT_DOUBLE:
    case VT_LDOUBLE: return "f64";
    }
    tcc_error("pygen: no IR type for btype %d", bt);
    return "?";
}

static int py_is64(int t)
{
    int bt = t & VT_BTYPE;
    return bt == VT_LLONG || bt == VT_PTR || bt == VT_FUNC;
}

/* Format a memory/address operand of an lvalue or address value into buf.
   Returns the byte offset of the 16 address digits inside buf, or -1. */
static int py_ref(char *buf, int n, int r, int c, Sym *sym)
{
    int v = r & VT_VALMASK;
    if (v == VT_LOCAL) {
        snprintf(buf, n, "L%d", c);
    } else if (v == VT_CONST && (r & VT_SYM)) {
        snprintf(buf, n, "$0000000000000000");
        return 1;
    } else if (v == VT_CONST) {
        snprintf(buf, n, "#%d", c);
    } else if (v < VT_CONST) {
        snprintf(buf, n, "r%d", v);
    } else {
        tcc_error("pygen: bad address operand 0x%x", r);
    }
    (void)sym;
    return -1;
}

/* emit "<head><ref><tail>" and put the symbol relocation if <ref> names one */
static void py_emit_ref(const char *head, int r, int c, Sym *sym, const char *tail)
{
    char ref[64];
    int pos = py_ref(ref, sizeof ref, r, c, sym);
    int line_start;
    if (nocode_wanted)
        return;
    py_position();
    line_start = ind;
    py_emit("%s%s%s", head, ref, tail);
    if (pos >= 0)
        greloca(cur_text_section, sym, line_start + (int)strlen(head) + pos, R_PY_HEX64, c);
}

/* ------------------------------------------------------------------ */
/* load / store */

/* Alignment of an access through a pointer (register base): `a<N>` proven
   by the type (C: a T* is aligned), `u<N>` poisoned with known alignment N
   (__unaligned, packed, lowered aligned()).  Locals and symbols carry no
   tag: pymat knows their addresses. */
static void py_align_tag(char *buf, int n, SValue *sv)
{
    int a, size = type_size(&sv->type, &a);
    if (sv->r & VT_UNALIGNED) {
        int p = VT_RALIGN_BYTES(sv->type.t);
        snprintf(buf, n, ", u%d", p && p < a ? p : 1);
    } else {
        snprintf(buf, n, ", a%d", size > 0 && a > size ? size : a);
    }
}

#define PY_VOLATILE(t) ((t) & VT_VOLATILE ? ", volatile" : "")

ST_FUNC void load(int r, SValue *sv)
{
    int fr = sv->r, v = fr & VT_VALMASK, ft = sv->type.t, fc = sv->c.i;
    char head[64];

    if (fr & VT_LVAL) {
        const char *t = py_ty(ft), *vol = PY_VOLATILE(ft);
        char tag[16] = "";
        if (v == VT_LLOCAL) {
            py_align_tag(tag, sizeof tag, sv);
            snprintf(head, sizeof head, "ld.u64 r%d, [", PY_RT);
            py_emit_ref(head, VT_LOCAL, fc, NULL, "]");
            py_emit("ld.%s r%d, [r%d]%s%s", t, r, PY_RT, tag, vol);
            return;
        }
        if (v < VT_CONST)
            py_align_tag(tag, sizeof tag, sv);
        snprintf(head, sizeof head, "ld.%s r%d, [", t, r);
        {
            char tail[32];
            snprintf(tail, sizeof tail, "]%s%s", tag, vol);
            py_emit_ref(head, fr, v < VT_CONST ? 0 : fc, sv->sym, tail);
        }
        return;
    }
    if (v == VT_CONST) {
        if (fr & VT_SYM) {
            snprintf(head, sizeof head, "addr r%d, ", r);
            py_emit_ref(head, fr, fc, sv->sym, "");
        } else if ((ft & VT_BTYPE) == VT_FLOAT) {
            py_emit("mov.f32 r%d, #f:%08x", r, (unsigned)sv->c.i);
        } else if ((ft & VT_BTYPE) == VT_LDOUBLE) {
            /* long double == double here, but tccgen keeps the constant in c.ld */
            union { double d; unsigned long long u; } x;
            x.d = (double)sv->c.ld;
            py_emit("mov.f64 r%d, #f:%016llx", r, x.u);
        } else if (is_float(ft)) {
            py_emit("mov.f64 r%d, #f:%016llx", r, (unsigned long long)sv->c.i);
        } else {
            py_emit("mov.%s r%d, #%lld", py_ty(ft), r, (long long)sv->c.i);
        }
    } else if (v == VT_LOCAL) {
        /* An address at the end of an object or outside of it is told by its object: another
           one may lie there, and pymat has to know whose address it is. */
        int al, n = 0, base = fc;
        Sym *y = sv->sym;
        if (y && (y->r & VT_VALMASK) == VT_LOCAL && (n = type_size(&y->type, &al)) > 0
            && (fc < y->c || fc >= y->c + n))
            base = y->c;
        py_emit("addr r%d, L%d", r, base);
        if (fc != base)
            py_emit("add.64 r%d, r%d, #%d", r, r, fc - base);
    } else if (v == VT_CMP) {
        int a = sv->cmp_r & 0xff;
        if (sv->cmp_op == TOK_NE)
            py_emit("ne.32 r%d, r%d, #0", r, a);
        else if (sv->cmp_op == TOK_EQ)
            py_emit("eq.32 r%d, r%d, #0", r, a);
        else
            tcc_error("pygen: unexpected compare op %d", sv->cmp_op);
    } else if (v == VT_JMP || v == VT_JMPI) {
        /* fallthrough gives t, the jump chain gives !t */
        int t = v & 1, j;
        py_emit("mov.i32 r%d, #%d", r, t);
        j = gjmp(0);
        gsym(fc);
        py_emit("mov.i32 r%d, #%d", r, t ^ 1);
        gsym(j);
    } else if (v < VT_CONST) {
        if (v != r)
            py_emit("mov.%s r%d, r%d", py_ty(ft), r, v);
    } else {
        tcc_error("pygen: load of 0x%x", fr);
    }
}

ST_FUNC void store(int r, SValue *sv)
{
    int fr = sv->r, v = fr & VT_VALMASK, ft = sv->type.t, fc = sv->c.i;
    const char *t = py_ty(ft), *vol = PY_VOLATILE(ft);
    char head[64], tail[40];

    if (!(fr & VT_LVAL) && v != VT_LOCAL && !(v == VT_CONST && (fr & VT_SYM)))
        tcc_error("pygen: store to a non-lvalue 0x%x", fr);
    {
        char tag[16] = "";
        if (v < VT_CONST || v == VT_LLOCAL)
            py_align_tag(tag, sizeof tag, sv);
        snprintf(tail, sizeof tail, "], r%d%s%s", r, tag, vol);
        if (v == VT_LLOCAL) {
            snprintf(head, sizeof head, "ld.u64 r%d, [", PY_RT);
            py_emit_ref(head, VT_LOCAL, fc, NULL, "]");
            py_emit("st.%s [r%d], r%d%s%s", t, PY_RT, r, tag, vol);
            return;
        }
    }
    snprintf(head, sizeof head, "st.%s [", t);
    py_emit_ref(head, fr, v < VT_CONST ? 0 : fc, sv->sym, tail);
}

/* ------------------------------------------------------------------ */
/* arithmetic */

static const char *py_iop(int op)
{
    switch (op) {
    case '+': return "add";
    case '-': return "sub";
    case '*': return "mul";
    case '/': case TOK_PDIV: return "div";
    case TOK_UDIV: return "udiv";
    case '%': return "mod";
    case TOK_UMOD: return "umod";
    case '&': return "and";
    case '|': return "or";
    case '^': return "xor";
    case TOK_SHL: return "shl";
    case TOK_SAR: return "sar";
    case TOK_SHR: return "shr";
    case TOK_EQ: return "eq";
    case TOK_NE: return "ne";
    case TOK_LT: return "lt";
    case TOK_GE: return "ge";
    case TOK_LE: return "le";
    case TOK_GT: return "gt";
    case TOK_ULT: return "ult";
    case TOK_UGE: return "uge";
    case TOK_ULE: return "ule";
    case TOK_UGT: return "ugt";
    }
    return NULL;
}

static int py_is_cmp(int op)
{
    return op == TOK_EQ || op == TOK_NE || (op >= TOK_ULT && op <= TOK_GT);
}

/* integer constant operand without a symbol */
static int py_is_imm(SValue *sv)
{
    return (sv->r & (VT_VALMASK | VT_LVAL | VT_SYM)) == VT_CONST;
}

ST_FUNC void gen_opi(int op)
{
    const char *name = py_iop(op);
    int w = py_is64(vtop[-1].type.t) || py_is64(vtop[0].type.t) ? 64 : 32;
    int a, d;
    char b[32];

    if (!name)
        tcc_error("pygen: integer op %s", get_tok_str(op, NULL));
    if (py_is_imm(vtop)) {
        long long c = vtop->c.i;
        vswap();
        gv(RC_INT);
        vswap();
        snprintf(b, sizeof b, "#%lld", c);
    } else {
        gv2(RC_INT, RC_INT);
        snprintf(b, sizeof b, "r%d", vtop->r & VT_VALMASK);
    }
    a = vtop[-1].r & VT_VALMASK;
    vtop -= 2;
    d = get_reg(RC_INT);
    vtop++;
    py_emit("%s.%d r%d, r%d, %s", name, w, d, a, b);
    if (py_is_cmp(op)) {
        vset_VT_CMP(TOK_NE);
        vtop->cmp_r = d;
    } else {
        vtop->r = d;
    }
}

ST_FUNC void gen_opl(int op)
{
    gen_opi(op); /* the width comes from the operand types */
}

ST_FUNC void gen_opf(int op)
{
    int ft = vtop[-1].type.t, a, b, d;
    const char *w = (ft & VT_BTYPE) == VT_FLOAT ? "f32" : "f64";
    const char *name;

    if (op == TOK_NEG) {        /* IEEE negate: a sign flip, not 0 - x */
        ft = vtop->type.t;
        w = (ft & VT_BTYPE) == VT_FLOAT ? "f32" : "f64";
        a = gv(RC_FLOAT);
        vtop--;
        d = get_reg(RC_FLOAT);
        vtop++;
        py_emit("neg.%s r%d, r%d", w, d, a);
        vtop->r = d;
        return;
    }
    switch (op) {
    case '+': name = "add"; break;
    case '-': name = "sub"; break;
    case '*': name = "mul"; break;
    case '/': name = "div"; break;
    case TOK_EQ: name = "eq"; break;
    case TOK_NE: name = "ne"; break;
    case TOK_LT: case TOK_ULT: name = "lt"; break;
    case TOK_GE: case TOK_UGE: name = "ge"; break;
    case TOK_LE: case TOK_ULE: name = "le"; break;
    case TOK_GT: case TOK_UGT: name = "gt"; break;
    default:
        tcc_error("pygen: float op %s", get_tok_str(op, NULL));
        return;
    }
    gv2(RC_FLOAT, RC_FLOAT);
    a = vtop[-1].r & VT_VALMASK;
    b = vtop[0].r & VT_VALMASK;
    vtop -= 2;
    d = get_reg(py_is_cmp(op) || (op >= TOK_ULT && op <= TOK_GT) ? RC_INT : RC_FLOAT);
    vtop++;
    py_emit("%s.%s r%d, r%d, r%d", name, w, d, a, b);
    if (py_is_cmp(op)) {
        vset_VT_CMP(TOK_NE);
        vtop->cmp_r = d;
    } else {
        vtop->r = d;
    }
}

/* ------------------------------------------------------------------ */
/* conversions: always one explicit op, the materializer emits the cast */

static void py_cvt(int st, int dt, int rc)
{
    int s, d;
    s = gv(is_float(st) ? RC_FLOAT : RC_INT);
    d = get_reg(rc);
    py_emit("cvt.%s.%s r%d, r%d", py_ty(st), py_ty(dt), d, s);
    vtop->r = d;
}

ST_FUNC void gen_cvt_int(int st, int dt)
{
    py_cvt(st, dt, RC_INT);
}

ST_FUNC void gen_cvt_sxtw(void)
{
    py_cvt(VT_INT, VT_LLONG, RC_INT);
}

ST_FUNC void gen_cvt_itof(int t)
{
    py_cvt(vtop->type.t, t, RC_FLOAT);
}

ST_FUNC void gen_cvt_ftoi(int t)
{
    int s = gv(RC_FLOAT), d = get_reg(RC_INT);
    py_emit("cvt%s.%s.%s r%d, r%d", tcc_state->saturating_float_cast ? "sat" : "",
            py_ty(vtop->type.t), py_ty(t), d, s);
    vtop->r = d;
}

ST_FUNC void gen_cvt_ftof(int t)
{
    py_cvt(vtop->type.t, t, RC_FLOAT);
}

/* ------------------------------------------------------------------ */
/* control flow: real jumps.  A jump carries an 8-hex-digit field: while the
   jump is pending it holds the next link of tcc's jump chain (an `ind`),
   once resolved the signed distance from the field to the target. */

#define PY_JFIELD 8

static int py_jfield_read(int pos)
{
    char buf[PY_JFIELD + 1];
    memcpy(buf, cur_text_section->data + pos, PY_JFIELD);
    buf[PY_JFIELD] = 0;
    return (int)strtoul(buf, NULL, 16);
}

static void py_jfield_write(int pos, int v)
{
    char buf[PY_JFIELD + 1];
    snprintf(buf, sizeof buf, "%08x", (unsigned)v);
    memcpy(cur_text_section->data + pos, buf, PY_JFIELD);
}

/* emit "<head>@xxxxxxxx" and return the position of the field */
static int py_emit_jump(const char *head, int v)
{
    int pos;
    if (!nocode_wanted)
        py_position();
    pos = ind + (int)strlen(head) + 1;
    py_emit("%s@%08x", head, (unsigned)v);
    return pos;
}

ST_FUNC void gsym_addr(int t, int a)
{
    while (t) {
        int n = py_jfield_read(t);
        py_jfield_write(t, a - t);
        t = n;
    }
}

ST_FUNC int gjmp(int t)
{
    if (nocode_wanted)
        return t;
    return py_emit_jump("jmp ", t);
}

ST_FUNC void gjmp_addr(int a)
{
    int pos;
    if (nocode_wanted)
        return;
    py_position();
    pos = ind + (int)strlen("jmp ") + 1;
    py_emit_jump("jmp ", a - pos);
}

ST_FUNC int gjmp_cond(int op, int t)
{
    char head[32];
    if (nocode_wanted)
        return t;
    if (op != TOK_NE && op != TOK_EQ)
        tcc_error("pygen: unexpected branch op %d", op);
    snprintf(head, sizeof head, "%s r%d, ", op == TOK_NE ? "bnz" : "bz", vtop->cmp_r & 0xff);
    return py_emit_jump(head, t);
}

ST_FUNC int gjmp_append(int n, int t)
{
    int p, lp;
    if (n) {
        for (p = n; (lp = py_jfield_read(p)) != 0; p = lp)
            ;
        py_jfield_write(p, t);
        t = n;
    }
    return t;
}

/* structural marker: written even in code that is unreachable (CODE_OFF),
   but not when no code is generated at all */
ST_FUNC void py_mark(const char *m)
{
    int n = (int)strlen(m);
    if (nocode_wanted & ~0x20000000)
        return;
    if (ind + n + 1 > cur_text_section->data_allocated)
        section_realloc(cur_text_section, ind + n + 1);
    memcpy(cur_text_section->data + ind, m, n);
    cur_text_section->data[ind + n] = '\n';
    ind += n + 1;
}

ST_FUNC void ggoto(void)
{
    tcc_error("pygen: computed goto is not supported");
}

/* ------------------------------------------------------------------ */
/* functions */

ST_FUNC int gfunc_sret(CType *vt, int variadic, CType *ret, int *align, int *regsize)
{
    (void)vt; (void)variadic; (void)ret; (void)align; (void)regsize;
    return 0; /* structures are returned through the hidden pointer */
}

/* The call writes register r: values on the stack that live in it move to
   another register (a Python variable; no spill to memory). */
static void py_move_out(int r)
{
    SValue *p;
    int n = -1;
    if (nocode_wanted)
        return; /* no mov is written: the values stay where they are (save_reg_upstack) */
    for (p = vstack; p <= vtop; p++) {
        if ((p->r & VT_VALMASK) != r && p->r2 != r)
            continue;
        if (n < 0) {
            int i;
            for (i = 2; i < NB_REGS; i++) {
                SValue *q;
                for (q = vstack; q <= vtop; q++)
                    if ((q->r & VT_VALMASK) == i || q->r2 == i)
                        break;
                if (q > vtop)
                    break;
            }
            if (i == NB_REGS) {
                save_reg(r);
                return;
            }
            n = i;
            py_emit("mov.u64 r%d, r%d", n, r);
        }
        if ((p->r & VT_VALMASK) == r)
            p->r = (p->r & ~VT_VALMASK) | n;
        if (p->r2 == r)
            p->r2 = n;
    }
}

/* A call:
     arg.<T> #<i>, <src>         argument i (struct arguments: address of a copy)
     call.<T> rD, <target>       <target>: $<hex16> (direct) | rN (pointer); T = void
                                 for no value
   Registers are Python variables: nothing is spilled around a call, only the
   return registers are freed.  Structures by value are copied into the
   caller's frame and passed by address (the callee owns the copy). */
ST_FUNC void gfunc_call(int nb_args)
{
    SValue *fn = vtop - nb_args;
    Sym *fs = fn->type.ref, *p;
    int i, sret = (fs->type.t & VT_BTYPE) == VT_STRUCT, size, align, d, nfixed, *vsz;
    const char *rt;

    py_move_out(REG_IRET);
    py_move_out(REG_FRET);
    /* structures by value: a copy in the frame, its address is the argument;
       through `...` the bytes of the copy go into the variadic slots */
    nfixed = sret;
    for (p = fs->next; p; p = p->next)
        nfixed++;
    vsz = tcc_mallocz(sizeof(int) * (nb_args + 1));
    for (i = 0; i < nb_args; i++) {
        SValue *a = fn + 1 + i;
        if ((a->type.t & VT_BTYPE) != VT_STRUCT)
            continue;
        size = type_size(&a->type, &align);
        if ((fs->f.func_type == FUNC_ELLIPSIS || fs->f.func_type == FUNC_OLD) && i >= nfixed)
            vsz[i] = size;
        if (align < 8)
            align = 8;
        loc = (loc - size) & -align;
        py_local(loc, size);
        vset(&a->type, VT_LOCAL | VT_LVAL, loc);
        vpushv(a);
        vstore();
        vpop();
        a->type = char_pointer_type;
        a->r = VT_LOCAL;
        a->r2 = VT_CONST;
        a->c.i = loc;
        a->sym = NULL;
    }
    for (i = nb_args - 1; i >= 0; i--) {
        int t = vtop->type.t, r;
        const char *ty;
        char bty[16];
        if (sret && i == 0) {
            ty = "u64";             /* hidden structure-return pointer */
            r = gv(RC_INT);
        } else if (vsz[i]) {
            snprintf(bty, sizeof bty, "b%d", vsz[i]);
            ty = bty;               /* the bytes of a structure, through `...` */
            r = gv(RC_INT);
        } else if (is_float(t)) {
            ty = py_ty(t);
            r = gv(RC_FLOAT);
        } else {
            ty = py_ty(t);
            r = gv(RC_INT);
        }
        py_emit("arg.%s #%d, r%d", ty, i, r & VT_VALMASK);
        vtop--;
    }
    tcc_free(vsz);
    if (sret || (fs->type.t & VT_BTYPE) == VT_VOID) {
        rt = "void";
        d = REG_IRET;
    } else {
        rt = py_ty(fs->type.t);
        d = is_float(fs->type.t) ? REG_FRET : REG_IRET;
    }
    if ((vtop->r & (VT_VALMASK | VT_LVAL | VT_SYM)) == (VT_CONST | VT_SYM)) {
        char head[48];
        snprintf(head, sizeof head, "call.%s r%d, ", rt, d);
        py_emit_ref(head, vtop->r, vtop->c.i, vtop->sym, "");
    } else {
        int r = gv(RC_INT);
        py_emit("call.%s r%d, r%d", rt, d, r & VT_VALMASK);
    }
    if (fs->f.func_noreturn)
        py_emit(".noreturn");
    vtop--;
}

/* A pointer conversion claims an alignment the front end could not prove
   (void* or char* from outside, an integer): `claim rN, #A` — pymat proves
   it, refutes it (an error) or makes it a fork (docs/PYGEN.md). */
ST_FUNC void py_claim(int align)
{
    int r = gv(RC_INT);
    py_emit("claim r%d, #%d", r & VT_VALMASK, align);
}

/* va_start: the variadic arguments packed in 8-byte slots of the frame */
ST_FUNC void gen_va_start(void)
{
    int r;
    vtop--;
    r = get_reg(RC_INT);
    py_emit("vastart r%d", r);
    vset(&char_pointer_type, r, 0);
}

ST_FUNC void gfunc_prolog(Sym *func_sym)
{
    Sym *sym;
    int size, align;

    loc = 0;
    py_emit(".func %s%s", funcname,
            func_sym->type.ref->f.func_alwinl ? " always_inline" : "");
    py_file = NULL;
    if ((func_vt.t & VT_BTYPE) == VT_STRUCT) {
        /* the hidden structure-return pointer is the first parameter */
        loc -= PTR_SIZE;
        func_vc = loc;
        py_emit(".param L%d u64", func_vc);
    }
    for (sym = func_sym->type.ref->next; sym; sym = sym->next) {
        if ((sym->type.t & VT_BTYPE) == VT_STRUCT) {
            /* by value: the caller's copy, passed by address */
            loc -= PTR_SIZE;
            py_emit(".param L%d u64", loc);
            gfunc_set_param(sym, loc, 1);
            continue;
        }
        size = type_size(&sym->type, &align);
        if (size < 8)
            size = 8;
        loc = (loc - size) & -8;
        py_emit(".param L%d %s", loc, py_ty(sym->type.t));
        gfunc_set_param(sym, loc, 0);
    }
    if (func_var)
        py_emit(".vararg");
}

ST_FUNC void gfunc_epilog(void)
{
    int bt = func_vt.t & VT_BTYPE;
    if (bt == VT_VOID || bt == VT_STRUCT)
        py_emit("ret");
    else
        py_emit("ret.%s r%d", py_ty(func_vt.t), is_float(func_vt.t) ? REG_FRET : REG_IRET);
    py_emit(".end %d", (-loc + 7) & -8);
}

/* the alignment tags of the two structures, taken while they still have types */
static char py_copy_tag[2][16];

ST_FUNC void py_copy_align(SValue *dst, SValue *src)
{
    py_align_tag(py_copy_tag[0], sizeof py_copy_tag[0], dst);
    py_align_tag(py_copy_tag[1], sizeof py_copy_tag[1], src);
}

static void py_copy(int size, const char *vol)
{
    gv2(RC_INT, RC_INT);
    py_emit("copy r%d, r%d, #%d%s%s%s", vtop[-1].r & VT_VALMASK, vtop->r & VT_VALMASK, size,
            py_copy_tag[0], py_copy_tag[1], vol);
    vpop();
    vpop();
}

ST_FUNC void gen_struct_copy(int size)
{
    py_copy(size, "");
}

/* one of the two structures is volatile */
ST_FUNC void gen_struct_copy_volatile(int size)
{
    py_copy(size, ", volatile");
}

/* a local object of the frame: L<off> .. L<off+size> */
ST_FUNC void py_local(int addr, int size)
{
    char buf[48];
    snprintf(buf, sizeof buf, ".local L%d %d", addr, size);
    py_mark(buf);
}

/* ------------------------------------------------------------------ */
/* not used by this target */

/* L<off> holds the address of a variable length array; said even where the declaration is
   not reached, so that pymat sees a jump into its scope */
ST_FUNC void py_vla(int addr)
{
    char buf[32];
    snprintf(buf, sizeof buf, ".vla L%d", addr);
    py_mark(buf);
}

/* Variable length arrays: the front end keeps the stack pointer in frame slots (one
   before the first array of a scope, one per array: its address) and gives it back when
   the scope is left */
ST_FUNC void gen_vla_sp_save(int addr)
{
    py_emit("st.u64 [L%d], sp", addr);
}

ST_FUNC void gen_vla_sp_restore(int addr)
{
    py_emit("ld.u64 sp, [L%d]", addr);
}

ST_FUNC void gen_vla_alloc(CType *type, int align)
{
    int r = gv(RC_INT);
    (void)type;
    py_emit("vla sp, r%d, #%d", r, align);
    vtop--;
}

/* length * element size -> size in bytes, 64 bits.  The length is > 0 (C11 6.7.6.2p5) and
   the size fits, or it traps */
ST_FUNC void gen_vla_size(void)
{
    int a, b, d;
    gv2(RC_INT, RC_INT);
    a = vtop[-1].r, b = vtop[0].r;
    vtop -= 2;
    d = get_reg(RC_INT);
    py_emit("vlasize r%d, r%d, r%d", d, a & VT_VALMASK, b & VT_VALMASK);
    vpushi(0);
    vtop->type.t = VT_LONG | VT_LLONG;
    vtop->r = d;
}

#endif /* !TARGET_DEFS_ONLY */
