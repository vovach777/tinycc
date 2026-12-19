#ifdef TARGET_DEFS_ONLY

/* 16 int virtual regs (0..15) + 12 float virtual regs (16..27) = 28 regs */
#define NB_REGS 28

#define TREG_R(x) (x)          /* x = 0..15 */
#define TREG_F(x) ((x) + 16)   /* x = 0..11 */

#define RC_INT   (1 << 0)
#define RC_FLOAT (1 << 1)
#define RC_R(x)  (1 << (2 + (x)))   /* bits 2..17 */
#define RC_F(x)  (1 << (18 + (x)))  /* bits 18..29 */

#define RC_IRET  RC_R(0)
#define RC_IRE2  RC_R(1)
#define RC_FRET  RC_F(0)

#define REG_IRET TREG_R(0)
#define REG_IRE2 TREG_R(1)
#define REG_FRET TREG_F(0)

#define PTR_SIZE 8

#define LDOUBLE_SIZE  8
#define LDOUBLE_ALIGN 8

#define MAX_ALIGN 8

/* char is signed in pcc/arch/python/macdefs.h */

#else /* !TARGET_DEFS_ONLY */

#define USING_GLOBALS
#include "tcc.h"
#include "ir_bin.h"
#include <assert.h>
#include <ctype.h>
#include <stdarg.h>

ST_DATA const char * const target_machine_defs =
    "__PCCIR__\0"
    "__LP64__\0"
    ""
    ;

ST_DATA const int reg_classes[NB_REGS] = {
    RC_INT | RC_R(0),  RC_INT | RC_R(1),  RC_INT | RC_R(2),  RC_INT | RC_R(3),
    RC_INT | RC_R(4),  RC_INT | RC_R(5),  RC_INT | RC_R(6),  RC_INT | RC_R(7),
    RC_INT | RC_R(8),  RC_INT | RC_R(9),  RC_INT | RC_R(10), RC_INT | RC_R(11),
    RC_INT | RC_R(12), RC_INT | RC_R(13), RC_INT | RC_R(14), RC_INT | RC_R(15),
    RC_FLOAT | RC_F(0), RC_FLOAT | RC_F(1), RC_FLOAT | RC_F(2), RC_FLOAT | RC_F(3),
    RC_FLOAT | RC_F(4), RC_FLOAT | RC_F(5), RC_FLOAT | RC_F(6), RC_FLOAT | RC_F(7),
    RC_FLOAT | RC_F(8), RC_FLOAT | RC_F(9), RC_FLOAT | RC_F(10), RC_FLOAT | RC_F(11),
};

/* ---------- PCC IR constants (matching pcc/cc2/cc2.python.c) ---------- */

enum {
    PCC_VOID = 0, PCC_BOOL = 1, PCC_CHAR = 2, PCC_UCHAR = 3,
    PCC_SHORT = 4, PCC_USHORT = 5, PCC_INT = 6, PCC_UNSIGNED = 7,
    PCC_LONG = 8, PCC_ULONG = 9, PCC_LONGLONG = 10, PCC_ULONGLONG = 11,
    PCC_FLOAT = 12, PCC_DOUBLE = 13, PCC_LDOUBLE = 14
};

#define PCC_PTR(t)  ((t) | 0x20)
#define PCC_PTR_INT PCC_PTR(PCC_INT)

enum {
    OP_NAME = 2, OP_ICON = 4, OP_REG = 6, OP_TEMP = 8,
    OP_PLUS = 10, OP_MINUS = 11, OP_DIV = 12, OP_MOD = 13, OP_MUL = 14,
    OP_AND = 15, OP_OR = 16, OP_ER = 17, OP_LS = 18, OP_RS = 19,
    OP_COMPL = 20, OP_UMUL = 23, OP_UMINUS = 24,
    OP_EQ = 25, OP_NE = 26, OP_LE = 27, OP_LT = 28, OP_GE = 29, OP_GT = 30,
    OP_ULE = 31, OP_ULT = 32, OP_UGE = 33, OP_UGT = 34,
    OP_CBRANCH = 35, OP_SCONV = 37,
    OP_CALL = 41, OP_UCALL = 42, OP_STCALL = 45, OP_USTCALL = 46,
    OP_CM = 48, OP_ASSIGN = 49, OP_STASG = 50, OP_STARG = 51,
    OP_GOTO = 54, OP_FUNARG = 57, OP_ADDROF = 58
};

/* ---------- Dynamic text buffer ---------- */

typedef struct {
    char *data;
    int len;
    int cap;
} StrBuf;

static void sb_reset(StrBuf *sb)
{
    sb->len = 0;
    if (sb->data)
        sb->data[0] = 0;
}

static void sb_append(StrBuf *sb, const char *s, int n)
{
    if (sb->len + n + 1 > sb->cap) {
        int ncap = sb->cap ? sb->cap * 2 : 4096;
        while (ncap < sb->len + n + 1)
            ncap *= 2;
        sb->data = tcc_realloc(sb->data, ncap);
        sb->cap = ncap;
    }
    memcpy(sb->data + sb->len, s, n);
    sb->len += n;
    sb->data[sb->len] = 0;
}

static void sb_printf(StrBuf *sb, const char *fmt, ...)
{
    char tmp[1024];
    va_list ap;
    int n;
    va_start(ap, fmt);
    n = vsnprintf(tmp, sizeof(tmp), fmt, ap);
    va_end(ap);
    if (n < 0)
        return;
    if (n < (int)sizeof(tmp)) {
        sb_append(sb, tmp, n);
    } else {
        char *big = tcc_malloc(n + 1);
        va_start(ap, fmt);
        vsnprintf(big, n + 1, fmt, ap);
        va_end(ap);
        sb_append(sb, big, n);
        tcc_free(big);
    }
}

/* ---------- Per-function IR item buffer & global function output ---------- */

enum {
    IR_RAW = 0,
    IR_GOTO = 1,
    IR_CBRANCH = 2
};

typedef struct {
    int kind;
    int next_patch;    /* forward-branch patch chain (index in ir_items, 0 = end) */
    int target_label;  /* resolved PCC label id */
    char *text;        /* raw IR lines (for IR_RAW) or cond tree (for IR_CBRANCH) */
} IRItem;

static IRItem *ir_items = NULL;
static int *ir_labels = NULL;    /* label id at position i (0 = none) */
static int ir_cap = 0;
static int func_start_ind = 1;

static int next_pcc_label = 100;
static int next_extra_temp = 64; /* t1..t28 = virtual regs, t64+ = call/param temps */

static StrBuf func_ir_out;       /* accumulated finished functions for TU */
static char cur_func_name[256];
static int cur_func_ret_ty;
static int cur_func_is_void;
static StrBuf cur_func_stargs;
static int func_va_off;
static char pccir_last_dbg_file[1024];
static int pccir_last_dbg_line = -1;

/* Special cmp_r sentinel for comparing against constant 0 */
#define CMP_REG_ZERO 31

static void ir_ensure(int idx)
{
    if (idx + 2 > ir_cap) {
        int ncap = ir_cap ? ir_cap * 2 : 1024;
        while (ncap < idx + 2)
            ncap *= 2;
        ir_items = tcc_realloc(ir_items, ncap * sizeof(IRItem));
        ir_labels = tcc_realloc(ir_labels, ncap * sizeof(int));
        memset(ir_items + ir_cap, 0, (ncap - ir_cap) * sizeof(IRItem));
        memset(ir_labels + ir_cap, 0, (ncap - ir_cap) * sizeof(int));
        ir_cap = ncap;
    }
}

static int ir_emit_raw(const char *text)
{
    int pos;
    if (nocode_wanted)
        return ind;
    if (ind < 1)
        ind = 1;
    pos = ind++;
    ir_ensure(pos);
    ir_items[pos].kind = IR_RAW;
    ir_items[pos].next_patch = 0;
    ir_items[pos].target_label = 0;
    ir_items[pos].text = tcc_strdup(text);
    return pos;
}

static int ir_emit_goto_patch(int t)
{
    int pos;
    if (nocode_wanted)
        return t;
    if (ind < 1)
        ind = 1;
    pos = ind++;
    ir_ensure(pos);
    ir_items[pos].kind = IR_GOTO;
    ir_items[pos].next_patch = t;
    ir_items[pos].target_label = 0;
    ir_items[pos].text = NULL;
    return pos;
}

static int ir_emit_cbranch_patch(const char *cond_ir, int t)
{
    int pos;
    if (nocode_wanted)
        return t;
    if (ind < 1)
        ind = 1;
    pos = ind++;
    ir_ensure(pos);
    ir_items[pos].kind = IR_CBRANCH;
    ir_items[pos].next_patch = t;
    ir_items[pos].target_label = 0;
    ir_items[pos].text = tcc_strdup(cond_ir);
    return pos;
}

static int ir_get_label(int pos)
{
    ir_ensure(pos);
    if (ir_labels[pos] == 0)
        ir_labels[pos] = next_pcc_label++;
    return ir_labels[pos];
}

/* ---------- Type & symbol helpers ---------- */

static int tcc_type_to_pcc(const CType *type)
{
    int t = type->t;
    int bt = t & VT_BTYPE;
    int uns = (t & VT_UNSIGNED) != 0;

    if (bt == VT_PTR || bt == VT_FUNC) {
        return PCC_PTR(PCC_INT);
    }
    switch (bt) {
    case VT_VOID:    return PCC_VOID;
    case VT_BOOL:    return PCC_BOOL;
    case VT_BYTE:    return uns ? PCC_UCHAR : PCC_CHAR;
    case VT_SHORT:   return uns ? PCC_USHORT : PCC_SHORT;
    case VT_INT:     return uns ? PCC_UNSIGNED : PCC_INT;
    case VT_LLONG:   return uns ? PCC_ULONGLONG : PCC_LONGLONG;
    case VT_FLOAT:   return PCC_FLOAT;
    case VT_DOUBLE:  return PCC_DOUBLE;
    case VT_LDOUBLE: return PCC_DOUBLE;
    case VT_STRUCT:  return PCC_PTR(PCC_CHAR);
    default:         return PCC_INT;
    }
}

static int pcc_is_pointer(int ty) { return (ty & 0x60) == 0x20; }
static int pcc_tybase(int ty) { return ty & 0x1f; }

static int pcc_objbytes(int ty)
{
    if (pcc_is_pointer(ty))
        return 8;
    switch (pcc_tybase(ty)) {
    case PCC_BOOL: case PCC_CHAR: case PCC_UCHAR: return 1;
    case PCC_SHORT: case PCC_USHORT: return 2;
    case PCC_INT: case PCC_UNSIGNED: case PCC_FLOAT: return 4;
    case PCC_LONG: case PCC_ULONG: case PCC_LONGLONG: case PCC_ULONGLONG:
    case PCC_DOUBLE: case PCC_LDOUBLE: return 8;
    default: return 4;
    }
}

/* Must match cc2.python.c talign_b() and argadvance() */
static int pcc_talign_b(int ty)
{
    if (pcc_is_pointer(ty))
        return 8;
    switch (pcc_tybase(ty)) {
    case PCC_BOOL: case PCC_CHAR: case PCC_UCHAR: return 1;
    case PCC_SHORT: case PCC_USHORT: return 2;
    case PCC_INT: case PCC_UNSIGNED: return 4;
    case PCC_FLOAT: return 2; /* ALFLOAT/SZCHAR = 16/8 = 2 in macdefs.h */
    case PCC_LONG: case PCC_ULONG: case PCC_LONGLONG: case PCC_ULONGLONG:
    case PCC_DOUBLE: case PCC_LDOUBLE: return 8;
    default: return 8;
    }
}

static int pcc_argadvance(int ty)
{
    int s = pcc_objbytes(ty);
    if (s < 4) s = 4;
    return (s + 3) & ~3;
}

static void sanitize_sym_name(const char *raw, int sym_idx, char *buf, int bufsz)
{
    int i = 0, j = 0;
    if (!raw || !raw[0]) {
        snprintf(buf, bufsz, "_anon_%d", sym_idx);
        return;
    }
    /* Prefix with '_' for C identifiers so main -> _main, printf -> _printf */
    if (raw[0] == 'L' && raw[1] == '.') {
        buf[j++] = 'L';
        buf[j++] = '_';
        i = 2;
    } else {
        buf[j++] = '_';
    }
    for (; raw[i] && j < bufsz - 1; i++) {
        char c = raw[i];
        if (isalnum((unsigned char)c) || c == '_')
            buf[j++] = c;
        else
            buf[j++] = '_';
    }
    buf[j] = 0;
}

static int pccir_local_sym_ord(int sym_idx)
{
    int i, ord = 0, nsyms;
    ElfW(Sym) *syms;
    if (!symtab_section || !symtab_section->data || sym_idx <= 0)
        return sym_idx;
    nsyms = (int)(symtab_section->data_offset / sizeof(ElfW(Sym)));
    if (sym_idx >= nsyms)
        return sym_idx;
    syms = (ElfW(Sym) *)symtab_section->data;
    for (i = 1; i <= sym_idx; i++) {
        if (ELFW(ST_BIND)(syms[i].st_info) == STB_LOCAL)
            ord++;
    }
    return ord;
}

static void get_elf_sym_pcc_name(int sym_idx, char *buf, int bufsz)
{
    if (sym_idx <= 0 || !symtab_section) {
        snprintf(buf, bufsz, "~_sym_%d", sym_idx);
        return;
    }
    ElfW(Sym) *esym = &((ElfW(Sym) *)symtab_section->data)[sym_idx];
    const char *raw = (const char *)symtab_section->link->data + esym->st_name;
    if (ELFW(ST_BIND)(esym->st_info) == STB_LOCAL && bufsz > 2) {
        char tmp[220];
        sanitize_sym_name(raw, sym_idx, tmp, sizeof(tmp));
        snprintf(buf, bufsz, "~s%d_%s", pccir_local_sym_ord(sym_idx), tmp);
    } else {
        sanitize_sym_name(raw, sym_idx, buf, bufsz);
    }
}

static void get_tcc_sym_pcc_name(Sym *sym, char *buf, int bufsz)
{
    if (!sym) {
        snprintf(buf, bufsz, "_null");
        return;
    }
    if (!sym->c)
        put_extern_sym(sym, NULL, 0, 0);
    get_elf_sym_pcc_name(sym->c, buf, bufsz);
}

/* ---------- IR node builders ---------- */

static int reg_to_temp(int r)
{
    return r + 1; /* r in 0..27 -> t1..t28 */
}

static void sb_node_temp(StrBuf *sb, int ty, int tnum)
{
    sb_printf(sb, "\" %d %d 0 0 %d\n", OP_TEMP, ty, tnum);
}

static void sb_node_icon(StrBuf *sb, int ty, long long val)
{
    sb_printf(sb, "\" %d %d 0 %lld\n", OP_ICON, ty, val);
}

static void sb_node_icon_sym(StrBuf *sb, int ty, long long off, const char *name)
{
    sb_printf(sb, "\" %d %d 0 %lld %s\n", OP_ICON, ty, off, name);
}

static void sb_node_name(StrBuf *sb, int ty, long long off, const char *name)
{
    sb_printf(sb, "\" %d %d 0 %lld %s\n", OP_NAME, ty, off, name);
}

static void sb_node_fb(StrBuf *sb)
{
    sb_printf(sb, "\" %d %d 0 0 5\n", OP_REG, PCC_PTR_INT);
}

static void sb_node_local_addr(StrBuf *sb, int ptr_ty, long long off)
{
    if (off >= 0) {
        sb_printf(sb, "\" %d %d 0\n", OP_PLUS, ptr_ty);
        sb_node_fb(sb);
        sb_node_icon(sb, PCC_LONG, off);
    } else {
        sb_printf(sb, "\" %d %d 0\n", OP_MINUS, ptr_ty);
        sb_node_fb(sb);
        sb_node_icon(sb, PCC_LONG, -off);
    }
}

/* ---------- Required TinyCC codegen entry points ---------- */

ST_FUNC void gsym_addr(int t, int a)
{
    int lbl;
    if (!t)
        return;
    lbl = ir_get_label(a);
    while (t) {
        int next;
        ir_ensure(t);
        next = ir_items[t].next_patch;
        ir_items[t].target_label = lbl;
        ir_items[t].next_patch = 0;
        t = next;
    }
}

ST_FUNC int gjmp(int t)
{
    return ir_emit_goto_patch(t);
}

ST_FUNC void gjmp_addr(int a)
{
    int pos, lbl;
    if (nocode_wanted)
        return;
    lbl = ir_get_label(a);
    pos = ir_emit_goto_patch(0);
    ir_items[pos].target_label = lbl;
}

ST_FUNC int gjmp_append(int n, int t)
{
    if (n) {
        int cur = n;
        ir_ensure(cur);
        while (ir_items[cur].next_patch) {
            cur = ir_items[cur].next_patch;
            ir_ensure(cur);
        }
        ir_items[cur].next_patch = t;
        return n;
    }
    return t;
}

static int tok_to_pcc_cmp(int op)
{
    switch (op) {
    case TOK_EQ:  return OP_EQ;
    case TOK_NE:  return OP_NE;
    case TOK_LT:  return OP_LT;
    case TOK_LE:  return OP_LE;
    case TOK_GT:  return OP_GT;
    case TOK_GE:  return OP_GE;
    case TOK_ULT: return OP_ULT;
    case TOK_ULE: return OP_ULE;
    case TOK_UGT: return OP_UGT;
    case TOK_UGE: return OP_UGE;
    default:      return OP_NE;
    }
}

/* Immediate comparison value (safe: VT_CMP is always consumed immediately) */
static long long cmp_imm_val;
#define CMP_REG_IMM 30

/* Pack comparison operands into 16-bit vtop->cmp_r:
 * bits 0..4:  ra (0..27)
 * bits 5..9:  rb (0..27, CMP_REG_IMM=30 for cmp_imm_val, CMP_REG_ZERO=31 for 0)
 * bit 10:     is_ll (64-bit)
 * bit 11:     is_uns (unsigned)
 */
static unsigned short pack_cmp_r(int ra, int rb, int is_ll, int is_uns)
{
    return (unsigned short)((ra & 31) | ((rb & 31) << 5) |
                            ((is_ll ? 1 : 0) << 10) | ((is_uns ? 1 : 0) << 11));
}

ST_FUNC int gjmp_cond(int op, int t)
{
    unsigned short cr = vtop->cmp_r;
    int ra = cr & 31;
    int rb = (cr >> 5) & 31;
    int is_ll = (cr >> 10) & 1;
    int is_uns = (cr >> 11) & 1;
    int cmp_op = tok_to_pcc_cmp(op);
    int ty;
    StrBuf sb = {0};

    if (cmp_op >= OP_ULE && cmp_op <= OP_UGT)
        is_uns = 1;
    if (is_ll)
        ty = is_uns ? PCC_ULONGLONG : PCC_LONGLONG;
    else
        ty = is_uns ? PCC_UNSIGNED : PCC_INT;

    sb_printf(&sb, "\" %d %d 0\n", cmp_op, PCC_INT);
    sb_node_temp(&sb, ty, reg_to_temp(ra));
    if (rb == CMP_REG_ZERO)
        sb_node_icon(&sb, ty, 0);
    else if (rb == CMP_REG_IMM)
        sb_node_icon(&sb, ty, cmp_imm_val);
    else
        sb_node_temp(&sb, ty, reg_to_temp(rb));

    t = ir_emit_cbranch_patch(sb.data, t);
    tcc_free(sb.data);
    return t;
}

static int pccir_alloc_slot(int sz)
{
    int al = sz;
    if (al < 1) al = 1;
    if (al > 8) al = 8;
    loc = (loc - sz) & -al;
    return loc;
}

static void sb_node_stasg_hdr(StrBuf *sb, int ty, int sz, int al)
{
    sb_printf(sb, "\" %d %d 0 0 + 7 2 %d %d\n", OP_STASG, ty, sz, al);
}

ST_FUNC void load(int r, SValue *sv)
{
    int fr = sv->r;
    int v = fr & VT_VALMASK;
    int ty = tcc_type_to_pcc(&sv->type);
    int sz = pcc_objbytes(ty);
    int unal = ((fr & VT_UNALIGNED) || VT_RALIGN_CODE(sv->type.t)) && sz > 1;
    int dst_t = reg_to_temp(r);
    StrBuf sb = {0};

    if (nocode_wanted)
        return;

    if (fr & VT_LVAL) {
        if (unal) {
            int slot = pccir_alloc_slot(sz);
            int ptr_t = -1;
            if (v == VT_LLOCAL) {
                ptr_t = next_extra_temp++;
                sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, PCC_PTR_INT);
                sb_node_temp(&sb, PCC_PTR_INT, ptr_t);
                sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, PCC_PTR_INT);
                sb_node_local_addr(&sb, PCC_PTR_INT, sv->c.i);
                ir_emit_raw(sb.data);
                sb_reset(&sb);
            }
            sb_node_stasg_hdr(&sb, ty, sz, 1);
            sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
            sb_node_local_addr(&sb, PCC_PTR(ty), slot);
            if (v == VT_LLOCAL) {
                sb_node_temp(&sb, PCC_PTR(ty), ptr_t);
            } else if (v == VT_LOCAL) {
                sb_node_local_addr(&sb, PCC_PTR(ty), sv->c.i);
            } else if (v == VT_CONST && (fr & VT_SYM)) {
                char name[256];
                get_tcc_sym_pcc_name(sv->sym, name, sizeof(name));
                sb_node_icon_sym(&sb, PCC_PTR(ty), sv->c.i, name);
            } else if (v == VT_CONST) {
                sb_node_icon(&sb, PCC_PTR(ty), sv->c.i);
            } else if (v < VT_CONST) {
                sb_node_temp(&sb, PCC_PTR(ty), reg_to_temp(v));
            } else {
                tcc_error("pccir: unsupported unaligned lval load (v=%d)", v);
            }
            ir_emit_raw(sb.data);
            sb_reset(&sb);

            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
            sb_node_temp(&sb, ty, dst_t);
            sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
            sb_node_local_addr(&sb, PCC_PTR(ty), slot);
            ir_emit_raw(sb.data);
            tcc_free(sb.data);
            return;
        }
        if (v == VT_LLOCAL) {
            /* Value's address is stored in local slot sv->c.i */
            int ptr_t = next_extra_temp++;
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, PCC_PTR_INT);
            sb_node_temp(&sb, PCC_PTR_INT, ptr_t);
            sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, PCC_PTR_INT);
            sb_node_local_addr(&sb, PCC_PTR_INT, sv->c.i);
            ir_emit_raw(sb.data);
            sb_reset(&sb);

            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
            sb_node_temp(&sb, ty, dst_t);
            sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
            sb_node_temp(&sb, PCC_PTR_INT, ptr_t);
            ir_emit_raw(sb.data);
            tcc_free(sb.data);
            return;
        }
        if (v == VT_LOCAL) {
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
            sb_node_temp(&sb, ty, dst_t);
            sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
            sb_node_local_addr(&sb, PCC_PTR(ty), sv->c.i);
            ir_emit_raw(sb.data);
            tcc_free(sb.data);
            return;
        }
        if (v == VT_CONST && (fr & VT_SYM)) {
            char name[256];
            get_tcc_sym_pcc_name(sv->sym, name, sizeof(name));
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
            sb_node_temp(&sb, ty, dst_t);
            sb_node_name(&sb, ty, sv->c.i, name);
            ir_emit_raw(sb.data);
            tcc_free(sb.data);
            return;
        }
        if (v == VT_CONST) {
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
            sb_node_temp(&sb, ty, dst_t);
            sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
            sb_node_icon(&sb, PCC_PTR(ty), sv->c.i);
            ir_emit_raw(sb.data);
            tcc_free(sb.data);
            return;
        }
        if (v < VT_CONST) {
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
            sb_node_temp(&sb, ty, dst_t);
            sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
            sb_node_temp(&sb, PCC_PTR(ty), reg_to_temp(v));
            ir_emit_raw(sb.data);
            tcc_free(sb.data);
            return;
        }
        tcc_error("pccir: unsupported lval load (v=%d)", v);
    } else {
        if (v == VT_CONST) {
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
            sb_node_temp(&sb, ty, dst_t);
            if (fr & VT_SYM) {
                char name[256];
                get_tcc_sym_pcc_name(sv->sym, name, sizeof(name));
                sb_node_icon_sym(&sb, pcc_is_pointer(ty) ? ty : PCC_PTR_INT, sv->c.i, name);
            } else {
                sb_node_icon(&sb, ty, sv->c.i);
            }
            ir_emit_raw(sb.data);
            tcc_free(sb.data);
            return;
        }
        if (v == VT_LOCAL) {
            int pty = pcc_is_pointer(ty) ? ty : PCC_PTR_INT;
            if (sv->c.i < 0) {
                int al = 1, sz = 0;
                CType deref = sv->type;
                if ((deref.t & VT_BTYPE) == VT_PTR && deref.ref) {
                    deref = deref.ref->type;
                    sz = type_size(&deref, &al);
                } else {
                    sz = type_size(&sv->type, &al);
                }
                if (sv->sym) {
                    int sal = 1, ssz = type_size(&sv->sym->type, &sal);
                    if (ssz > sz) sz = ssz;
                }
                if (sz > 0)
                    sb_printf(&cur_func_stargs, "$ @laddr %s %lld %d\n",
                              cur_func_name, -(long long)sv->c.i, sz);
            }
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, pty);
            sb_node_temp(&sb, pty, dst_t);
            sb_node_local_addr(&sb, pty, sv->c.i);
            ir_emit_raw(sb.data);
            tcc_free(sb.data);
            return;
        }
        if (v == VT_CMP) {
            /* Materialize VT_CMP via branch */
            int t1, t2;
            t1 = gjmp_cond(sv->cmp_op ^ 1, 0);
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, PCC_INT);
            sb_node_temp(&sb, PCC_INT, dst_t);
            sb_node_icon(&sb, PCC_INT, 1);
            ir_emit_raw(sb.data);
            sb_reset(&sb);
            t2 = gjmp(0);
            gsym(t1);
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, PCC_INT);
            sb_node_temp(&sb, PCC_INT, dst_t);
            sb_node_icon(&sb, PCC_INT, 0);
            ir_emit_raw(sb.data);
            gsym(t2);
            tcc_free(sb.data);
            return;
        }
        if (v == VT_JMP || v == VT_JMPI) {
            int val = v & 1; /* VT_JMP -> 0, VT_JMPI -> 1 */
            int skip;
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, PCC_INT);
            sb_node_temp(&sb, PCC_INT, dst_t);
            sb_node_icon(&sb, PCC_INT, val);
            ir_emit_raw(sb.data);
            sb_reset(&sb);
            skip = gjmp(0);
            gsym(sv->c.i);
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, PCC_INT);
            sb_node_temp(&sb, PCC_INT, dst_t);
            sb_node_icon(&sb, PCC_INT, val ^ 1);
            ir_emit_raw(sb.data);
            gsym(skip);
            tcc_free(sb.data);
            return;
        }
        if (v < VT_CONST) {
            if (v != r) {
                sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
                sb_node_temp(&sb, ty, dst_t);
                sb_node_temp(&sb, ty, reg_to_temp(v));
                ir_emit_raw(sb.data);
                tcc_free(sb.data);
            }
            return;
        }
        tcc_error("pccir: unsupported load (v=%d)", v);
    }
}

ST_FUNC void store(int r, SValue *sv)
{
    int fr = sv->r;
    int v = fr & VT_VALMASK;
    int ty = tcc_type_to_pcc(&sv->type);
    int sz = pcc_objbytes(ty);
    int unal = ((fr & VT_UNALIGNED) || VT_RALIGN_CODE(sv->type.t)) && sz > 1;
    int src_ty = (!pcc_is_pointer(ty) && sz < 4) ? PCC_INT : ty;
    int src_t = reg_to_temp(r);
    StrBuf sb = {0};

    if (nocode_wanted)
        return;

    if (unal) {
        int slot = pccir_alloc_slot(sz);
        sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
        sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
        sb_node_local_addr(&sb, PCC_PTR(ty), slot);
        sb_node_temp(&sb, src_ty, src_t);
        ir_emit_raw(sb.data);
        sb_reset(&sb);

        sb_node_stasg_hdr(&sb, ty, sz, 1);
        sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
        if (v == VT_LOCAL) {
            sb_node_local_addr(&sb, PCC_PTR(ty), sv->c.i);
        } else if (v == VT_CONST && (fr & VT_SYM)) {
            char name[256];
            get_tcc_sym_pcc_name(sv->sym, name, sizeof(name));
            sb_node_icon_sym(&sb, PCC_PTR(ty), sv->c.i, name);
        } else if (v == VT_CONST) {
            sb_node_icon(&sb, PCC_PTR(ty), sv->c.i);
        } else if (v < VT_CONST) {
            sb_node_temp(&sb, PCC_PTR(ty), reg_to_temp(v));
        } else {
            tcc_error("pccir: unsupported unaligned store (v=%d)", v);
        }
        sb_node_local_addr(&sb, PCC_PTR(ty), slot);
        ir_emit_raw(sb.data);
        tcc_free(sb.data);
        return;
    }

    if (v == VT_LOCAL) {
        sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
        sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
        sb_node_local_addr(&sb, PCC_PTR(ty), sv->c.i);
        sb_node_temp(&sb, src_ty, src_t);
        ir_emit_raw(sb.data);
        tcc_free(sb.data);
        return;
    }
    if (v == VT_CONST && (fr & VT_SYM)) {
        char name[256];
        get_tcc_sym_pcc_name(sv->sym, name, sizeof(name));
        sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
        sb_node_name(&sb, ty, sv->c.i, name);
        sb_node_temp(&sb, src_ty, src_t);
        ir_emit_raw(sb.data);
        tcc_free(sb.data);
        return;
    }
    if (v == VT_CONST) {
        sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
        sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
        sb_node_icon(&sb, PCC_PTR(ty), sv->c.i);
        sb_node_temp(&sb, src_ty, src_t);
        ir_emit_raw(sb.data);
        tcc_free(sb.data);
        return;
    }
    if (v < VT_CONST) {
        sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
        sb_printf(&sb, "\" %d %d 0 0\n", OP_UMUL, ty);
        sb_node_temp(&sb, PCC_PTR(ty), reg_to_temp(v));
        sb_node_temp(&sb, src_ty, src_t);
        ir_emit_raw(sb.data);
        tcc_free(sb.data);
        return;
    }
    tcc_error("pccir: unsupported store (v=%d)", v);
}

static void gen_opil(int op, int ll)
{
    int ra, rb, rd;
    int is_uns = (vtop[-1].type.t & VT_UNSIGNED) || (vtop[0].type.t & VT_UNSIGNED);
    int pcc_ty;
    int pcc_op = 0;
    int rhs_imm = 0;
    long long imm_val = 0;
    StrBuf sb = {0};

    int is_ptr_arith = ll && (op == '+' || op == '-') &&
        (((vtop[-1].type.t & VT_BTYPE) == VT_PTR) ||
         ((vtop[0].type.t & VT_BTYPE) == VT_PTR));

    if ((vtop->r & (VT_VALMASK | VT_LVAL | VT_SYM)) != VT_CONST &&
        (vtop[-1].r & (VT_VALMASK | VT_LVAL | VT_SYM)) == VT_CONST &&
        (op == '+' || op == '*' || op == '&' || op == '|' || op == '^')) {
        vswap();
    }

    if ((vtop->r & (VT_VALMASK | VT_LVAL | VT_SYM)) == VT_CONST) {
        rhs_imm = 1;
        imm_val = vtop->c.i;
        vswap();
        ra = gv(RC_INT);
        vswap();
        rb = CMP_REG_IMM;
    } else {
        gv2(RC_INT, RC_INT);
        ra = vtop[-1].r;
        rb = vtop[0].r;
    }

    if (op >= TOK_ULT && op <= TOK_GT) {
        int cmp_uns = is_uns || (op == TOK_ULT || op == TOK_ULE ||
                                 op == TOK_UGT || op == TOK_UGE);
        vtop -= 1;
        vset_VT_CMP(op);
        if (rhs_imm) {
            if (imm_val == 0) {
                vtop->cmp_r = pack_cmp_r(ra, CMP_REG_ZERO, ll, cmp_uns);
            } else {
                cmp_imm_val = imm_val;
                vtop->cmp_r = pack_cmp_r(ra, CMP_REG_IMM, ll, cmp_uns);
            }
        } else {
            vtop->cmp_r = pack_cmp_r(ra, rb, ll, cmp_uns);
        }
        return;
    }

    if (op == TOK_UDIV || op == TOK_UMOD || op == TOK_SHR)
        is_uns = 1;
    else if (op == '/' || op == '%' || op == TOK_SAR || op == TOK_PDIV)
        is_uns = 0;

    if (is_ptr_arith)
        pcc_ty = PCC_PTR_INT;
    else if (ll)
        pcc_ty = is_uns ? PCC_ULONGLONG : PCC_LONGLONG;
    else
        pcc_ty = is_uns ? PCC_UNSIGNED : PCC_INT;

    switch (op) {
    case '+':      pcc_op = OP_PLUS;  break;
    case '-':      pcc_op = OP_MINUS; break;
    case '*':      pcc_op = OP_MUL;   break;
    case '/':
    case TOK_PDIV:
    case TOK_UDIV: pcc_op = OP_DIV;   break;
    case '%':
    case TOK_UMOD: pcc_op = OP_MOD;   break;
    case '&':      pcc_op = OP_AND;   break;
    case '|':      pcc_op = OP_OR;    break;
    case '^':      pcc_op = OP_ER;    break;
    case TOK_SHL:  pcc_op = OP_LS;    break;
    case TOK_SHR:
    case TOK_SAR:  pcc_op = OP_RS;    break;
    default:
        tcc_error("pccir: unsupported int op %d (%s)", op, get_tok_str(op, NULL));
    }

    vtop -= 2;
    rd = get_reg(RC_INT);
    vtop++;
    vtop[0].r = rd;

    sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, pcc_ty);
    sb_node_temp(&sb, pcc_ty, reg_to_temp(rd));
    sb_printf(&sb, "\" %d %d 0\n", pcc_op, pcc_ty);
    sb_node_temp(&sb, pcc_ty, reg_to_temp(ra));
    if (rhs_imm)
        sb_node_icon(&sb, pcc_ty, imm_val);
    else
        sb_node_temp(&sb, pcc_ty, reg_to_temp(rb));
    ir_emit_raw(sb.data);
    tcc_free(sb.data);
}

ST_FUNC void gen_opi(int op)
{
    gen_opil(op, 0);
}

ST_FUNC void gen_opl(int op)
{
    gen_opil(op, 1);
}

ST_FUNC void gen_opf(int op)
{
    int ra, rb, rd;
    int pcc_ty;
    int pcc_op = 0;
    StrBuf sb = {0};

    gv2(RC_FLOAT, RC_FLOAT);
    pcc_ty = ((vtop->type.t & VT_BTYPE) == VT_FLOAT) ? PCC_FLOAT : PCC_DOUBLE;
    ra = vtop[-1].r;
    rb = vtop[0].r;
    vtop--;

    if (op >= TOK_ULT && op <= TOK_GT) {
        /* Compute IEEE-754 comparison into int reg so NaN negation is exact */
        int cmp_op = tok_to_pcc_cmp(op);
        rd = get_reg(RC_INT);
        vtop->r = rd;
        sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, PCC_INT);
        sb_node_temp(&sb, PCC_INT, reg_to_temp(rd));
        sb_printf(&sb, "\" %d %d 0\n", cmp_op, PCC_INT);
        sb_node_temp(&sb, pcc_ty, reg_to_temp(ra));
        sb_node_temp(&sb, pcc_ty, reg_to_temp(rb));
        ir_emit_raw(sb.data);
        tcc_free(sb.data);
        vset_VT_CMP(TOK_NE);
        vtop->cmp_r = pack_cmp_r(rd, CMP_REG_ZERO, 0, 0);
        return;
    }

    switch (op) {
    case '+': pcc_op = OP_PLUS;  break;
    case '-': pcc_op = OP_MINUS; break;
    case '*': pcc_op = OP_MUL;   break;
    case '/': pcc_op = OP_DIV;   break;
    default:
        tcc_error("pccir: unsupported float op %d", op);
    }

    rd = get_reg(RC_FLOAT);
    vtop->r = rd;
    sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, pcc_ty);
    sb_node_temp(&sb, pcc_ty, reg_to_temp(rd));
    sb_printf(&sb, "\" %d %d 0\n", pcc_op, pcc_ty);
    sb_node_temp(&sb, pcc_ty, reg_to_temp(ra));
    sb_node_temp(&sb, pcc_ty, reg_to_temp(rb));
    ir_emit_raw(sb.data);
    tcc_free(sb.data);
}

static void emit_sconv(int dst_r, int dst_ty, int src_r, int src_ty)
{
    StrBuf sb = {0};
    sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, dst_ty);
    sb_node_temp(&sb, dst_ty, reg_to_temp(dst_r));
    sb_printf(&sb, "\" %d %d 0 0\n", OP_SCONV, dst_ty);
    sb_node_temp(&sb, src_ty, reg_to_temp(src_r));
    ir_emit_raw(sb.data);
    tcc_free(sb.data);
}

ST_FUNC void gen_cvt_csti(int t)
{
    CType dst_ct = { t, NULL };
    int src_ty = tcc_type_to_pcc(&vtop->type);
    int dst_ty = tcc_type_to_pcc(&dst_ct);
    int r = gv(RC_INT);
    emit_sconv(r, dst_ty, r, src_ty);
}

ST_FUNC void gen_cvt_sxtw(void)
{
    int r = gv(RC_INT);
    emit_sconv(r, PCC_LONGLONG, r, PCC_INT);
}

ST_FUNC void gen_cvt_itof(int t)
{
    CType dst_ct = { t, NULL };
    int src_ty = tcc_type_to_pcc(&vtop->type);
    int dst_ty = tcc_type_to_pcc(&dst_ct);
    int rs = gv(RC_INT);
    int rd = get_reg(RC_FLOAT);
    emit_sconv(rd, dst_ty, rs, src_ty);
    vtop->r = rd;
}

ST_FUNC void gen_cvt_ftoi(int t)
{
    CType dst_ct = { t, NULL };
    int src_ty = tcc_type_to_pcc(&vtop->type);
    int dst_ty = tcc_type_to_pcc(&dst_ct);
    int rs = gv(RC_FLOAT);
    int rd = get_reg(RC_INT);
    emit_sconv(rd, dst_ty, rs, src_ty);
    vtop->r = rd;
}

ST_FUNC void gen_cvt_ftof(int t)
{
    CType dst_ct = { t, NULL };
    int src_ty = tcc_type_to_pcc(&vtop->type);
    int dst_ty = tcc_type_to_pcc(&dst_ct);
    int r = gv(RC_FLOAT);
    if (src_ty != dst_ty)
        emit_sconv(r, dst_ty, r, src_ty);
}

ST_FUNC void ggoto(void)
{
    tcc_error("pccir: computed goto not supported yet");
}

ST_FUNC int gfunc_sret(CType *vt, int variadic, CType *ret, int *align, int *regsize)
{
    (void)vt; (void)variadic; (void)ret; (void)align; (void)regsize;
    /* Return structs via hidden first pointer parameter (classic ABI) */
    *align = 1;
    return 0;
}

ST_FUNC void gfunc_call(int nb_args)
{
    int i;
    int arg_temps[64];
    int arg_tys[64];
    int arg_ssz[64];
    char *arg_expr[64];
    int direct = 0;
    char direct_name[256];
    int callee_temp = -1;
    CType ret_type;
    int ret_pcc_ty;
    int is_void;
    StrBuf sb = {0};

    if (nb_args > 64)
        tcc_error("pccir: too many function arguments (%d)", nb_args);

    /* Evaluate arguments left-to-right into fresh private TEMPs */
    for (i = 0; i < nb_args; i++) {
        int idx_from_top = nb_args - 1 - i;
        int tmp = next_extra_temp++;
        SValue saved = vtop[0];
        vtop[0] = vtop[-idx_from_top];
        vtop[-idx_from_top] = saved;
        if ((vtop->type.t & VT_BTYPE) == VT_STRUCT) {
            int al, sz = type_size(&vtop->type, &al);
            int r;
            gaddrof();
            vtop->type.t = VT_PTR;
            r = gv(RC_INT);
            sb_reset(&sb);
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, PCC_PTR(PCC_CHAR));
            sb_node_temp(&sb, PCC_PTR(PCC_CHAR), tmp);
            sb_node_temp(&sb, PCC_PTR(PCC_CHAR), reg_to_temp(r));
            ir_emit_raw(sb.data);
            arg_expr[i] = NULL;
            arg_temps[i] = tmp;
            arg_tys[i] = PCC_PTR(PCC_CHAR);
            arg_ssz[i] = sz;
        } else if ((vtop->r & (VT_VALMASK | VT_LVAL)) == VT_CONST && !is_float(vtop->type.t)) {
            int ty = tcc_type_to_pcc(&vtop->type);
            sb_reset(&sb);
            if (vtop->r & VT_SYM) {
                char name[256];
                get_tcc_sym_pcc_name(vtop->sym, name, sizeof(name));
                sb_node_icon_sym(&sb, pcc_is_pointer(ty) ? ty : PCC_PTR_INT, vtop->c.i, name);
            } else {
                sb_node_icon(&sb, ty, vtop->c.i);
            }
            arg_expr[i] = tcc_strdup(sb.data);
            arg_temps[i] = -1;
            arg_tys[i] = ty;
            arg_ssz[i] = 0;
        } else {
            int ty = tcc_type_to_pcc(&vtop->type);
            int rc = is_float(vtop->type.t) ? RC_FLOAT : RC_INT;
            int r = gv(rc);
            sb_reset(&sb);
            sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ty);
            sb_node_temp(&sb, ty, tmp);
            sb_node_temp(&sb, ty, reg_to_temp(r));
            ir_emit_raw(sb.data);
            arg_expr[i] = NULL;
            arg_temps[i] = tmp;
            arg_tys[i] = ty;
            arg_ssz[i] = 0;
        }
        /* Restore swap */
        saved = vtop[0];
        vtop[0] = vtop[-idx_from_top];
        vtop[-idx_from_top] = saved;
    }

    /* Inspect callee at vtop[-nb_args] */
    {
        SValue *fn = &vtop[-nb_args];
        ret_type = fn->type.ref->type;
        ret_pcc_ty = tcc_type_to_pcc(&ret_type);
        is_void = ((ret_type.t & VT_BTYPE) == VT_VOID);

        if ((fn->r & (VT_VALMASK | VT_LVAL | VT_SYM)) == (VT_CONST | VT_SYM)) {
            direct = 1;
            get_tcc_sym_pcc_name(fn->sym, direct_name, sizeof(direct_name));
        } else {
            /* Indirect call through function pointer */
            SValue saved = vtop[0];
            vtop[0] = *fn;
            *fn = saved;
            {
                int r = gv(RC_INT);
                callee_temp = next_extra_temp++;
                sb_reset(&sb);
                sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, PCC_PTR_INT);
                sb_node_temp(&sb, PCC_PTR_INT, callee_temp);
                sb_node_temp(&sb, PCC_PTR_INT, reg_to_temp(r));
                ir_emit_raw(sb.data);
            }
            saved = vtop[0];
            vtop[0] = *fn;
            *fn = saved;
        }
    }

    /* Save any live registers above the call frame */
    save_regs(nb_args + 1);

    /* cc2.python's built-in _memcpy/_memset return None instead of dst;
     * emit them as void calls and set ret_reg = arg0 (dst) per C standard. */
    {
    if (direct && strcmp(direct_name, "_memmove") == 0)
        strcpy(direct_name, "_memcpy");
    int is_mem_ret_dst = direct && nb_args >= 1 &&
        (strcmp(direct_name, "_memcpy") == 0 || strcmp(direct_name, "_memset") == 0);

    /* Emit CALL / UCALL */
    sb_reset(&sb);
    if (!is_void && !is_mem_ret_dst) {
        int ret_reg = is_float(ret_type.t) ? REG_FRET : REG_IRET;
        sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, ret_pcc_ty);
        sb_node_temp(&sb, ret_pcc_ty, reg_to_temp(ret_reg));
    }

    if (nb_args == 0) {
        sb_printf(&sb, "\" %d %d 0 0\n", OP_UCALL, ret_pcc_ty);
    } else {
        sb_printf(&sb, "\" %d %d 0\n", OP_CALL, ret_pcc_ty);
    }

    if (direct) {
        sb_node_icon_sym(&sb, PCC_PTR_INT, 0, direct_name);
    } else {
        sb_node_temp(&sb, PCC_PTR_INT, callee_temp);
    }

    if (nb_args > 0) {
        /* Emit left-leaning CM tree for args[0..nb_args-1] */
        for (i = 0; i < nb_args - 1; i++)
            sb_printf(&sb, "\" %d %d 0\n", OP_CM, PCC_INT);
        for (i = 0; i < nb_args; i++) {
            if (arg_ssz[i] > 0) {
                sb_printf(&sb, "\" %d %d 0 0 + 7 2 %d 1\n", OP_STARG, arg_tys[i], arg_ssz[i]);
                sb_node_temp(&sb, arg_tys[i], arg_temps[i]);
            } else if (arg_expr[i]) {
                sb_printf(&sb, "\" %d %d 0 0\n%s", OP_FUNARG, arg_tys[i], arg_expr[i]);
            } else {
                sb_printf(&sb, "\" %d %d 0 0\n", OP_FUNARG, arg_tys[i]);
                sb_node_temp(&sb, arg_tys[i], arg_temps[i]);
            }
        }
    }

    ir_emit_raw(sb.data);
    if (!is_void && is_mem_ret_dst) {
        sb_reset(&sb);
        sb_printf(&sb, "\" %d %d 0\n", OP_ASSIGN, PCC_PTR_INT);
        sb_node_temp(&sb, PCC_PTR_INT, reg_to_temp(REG_IRET));
        if (arg_expr[0])
            sb_printf(&sb, "%s", arg_expr[0]);
        else
            sb_node_temp(&sb, PCC_PTR_INT, arg_temps[0]);
        ir_emit_raw(sb.data);
    }
    for (i = 0; i < nb_args; i++) {
        if (arg_expr[i])
            tcc_free(arg_expr[i]);
    }
    }
    tcc_free(sb.data);

    vtop -= nb_args + 1;
}

ST_FUNC void pccir_record_local(long long off, int sz)
{
    if (off > 0 && sz > 0 && cur_func_name[0])
        sb_printf(&cur_func_stargs, "$ @laddr %s %lld %d\n", cur_func_name, off, sz);
}

ST_FUNC void gfunc_prolog(Sym *func_sym)
{
    CType *func_type = &func_sym->type;
    Sym *sym;
    int off = 4; /* ARGINIT / SZCHAR = 32 / 8 = 4 in pcc/arch/python/macdefs.h */
    StrBuf sb = {0};

    get_tcc_sym_pcc_name(func_sym, cur_func_name, sizeof(cur_func_name));
    cur_func_ret_ty = tcc_type_to_pcc(&func_vt);
    cur_func_is_void = ((func_vt.t & VT_BTYPE) == VT_VOID);

    loc = 0;
    if (ind < 1)
        ind = 1;
    func_start_ind = ind;
    next_extra_temp = 64;
    sb_reset(&cur_func_stargs);
    pccir_last_dbg_file[0] = '\0';
    pccir_last_dbg_line = -1;
    if (tcc_state && tcc_state->do_debug && file && file->filename[0] && file->line_num > 0) {
        sb_printf(&cur_func_stargs, "$ @fline %d %s\n", file->line_num, file->filename);
        snprintf(pccir_last_dbg_file, sizeof(pccir_last_dbg_file), "%s", file->filename);
        pccir_last_dbg_line = file->line_num;
    }

    /* Assign parameter offsets matching cc2.python.c layout and emit touch loads
     * so cc2.python.c sees all parameters (including unused ones). */
    sym = func_type->ref;
    if ((func_vt.t & VT_BTYPE) == VT_STRUCT) {
        /* Hidden sret pointer is first argument */
        int al = pcc_talign_b(PCC_PTR_INT);
        off = (off + al - 1) & ~(al - 1);
        func_vc = off;
        sb_printf(&cur_func_stargs, "$ @param %s %d %d\n", cur_func_name, off, PCC_PTR_INT);
        off += pcc_argadvance(PCC_PTR_INT);
    }

    while ((sym = sym->next) != NULL) {
        CType *type = &sym->type;
        if ((type->t & VT_BTYPE) == VT_STRUCT) {
            int al, sz = type_size(type, &al);
            if (al < 1) al = 1;
            off = (off + al - 1) & ~(al - 1);
            sym_push(sym->v & ~SYM_FIELD, type, VT_LOCAL | VT_LVAL, off);
            sb_printf(&cur_func_stargs, "$ @starg %s %d %d\n", cur_func_name, off, sz);
            off += (sz + 3) & ~3;
        } else {
            int ty = tcc_type_to_pcc(type);
            int al = pcc_talign_b(ty);
            off = (off + al - 1) & ~(al - 1);
            sym_push(sym->v & ~SYM_FIELD, type, VT_LOCAL | VT_LVAL, off);

            sb_printf(&cur_func_stargs, "$ @param %s %d %d\n", cur_func_name, off, ty);

            off += pcc_argadvance(ty);
        }
    }
    if (func_type->ref->f.func_type == FUNC_ELLIPSIS) {
        off = (off + 7) & ~7;
        func_va_off = off;
        sb_printf(&cur_func_stargs, "$ @vararg %s %d\n", cur_func_name, off);
    } else {
        func_va_off = 0;
    }
    tcc_free(sb.data);
}

ST_FUNC void tcc_debug_line(TCCState *s1)
{
    StrBuf sb = {0};
    if (!s1 || !s1->do_debug || nocode_wanted || !cur_func_name[0])
        return;
    if (!file || !file->filename[0] || file->line_num <= 0)
        return;
    if (file->line_num == pccir_last_dbg_line &&
        strcmp(file->filename, pccir_last_dbg_file) == 0)
        return;
    pccir_last_dbg_line = file->line_num;
    snprintf(pccir_last_dbg_file, sizeof(pccir_last_dbg_file), "%s", file->filename);
    sb_printf(&sb, "$ @line %d %s\n", file->line_num, file->filename);
    ir_emit_raw(sb.data);
    tcc_free(sb.data);
}

ST_FUNC void gfunc_epilog(void)
{
    int i;
    int entry_lbl;
    int ret_lbl;
    int autos;

    ir_ensure(ind);
    entry_lbl = ir_get_label(func_start_ind);
    ret_lbl = ir_get_label(ind);
    autos = (-loc + 15) & ~15;
    if (autos < 8)
        autos = 8;

    sb_printf(&func_ir_out, "! 70 1 %d 100 %d %s\n", entry_lbl, entry_lbl, cur_func_name);
    if (cur_func_stargs.len > 0)
        sb_append(&func_ir_out, cur_func_stargs.data, cur_func_stargs.len);

    for (i = func_start_ind; i < ind; i++) {
        if (ir_labels[i] != 0)
            sb_printf(&func_ir_out, "^ %d\n", ir_labels[i]);
        switch (ir_items[i].kind) {
        case IR_RAW:
            if (ir_items[i].text)
                sb_printf(&func_ir_out, "%s", ir_items[i].text);
            break;
        case IR_GOTO:
            sb_printf(&func_ir_out, "\" %d %d 0 0\n\" %d %d 0 %d\n",
                      OP_GOTO, PCC_INT, OP_ICON, PCC_INT, ir_items[i].target_label);
            break;
        case IR_CBRANCH:
            sb_printf(&func_ir_out, "\" %d %d 0\n%s\" %d %d 0 %d\n",
                      OP_CBRANCH, PCC_INT,
                      ir_items[i].text ? ir_items[i].text : "",
                      OP_ICON, PCC_INT, ir_items[i].target_label);
            break;
        }
        if (ir_items[i].text) {
            tcc_free(ir_items[i].text);
            ir_items[i].text = NULL;
        }
        ir_labels[i] = 0;
    }

    /* Fallthrough to return label */
    sb_printf(&func_ir_out, "^ %d\n", ret_lbl);
    ir_labels[ind] = 0;

    if (!cur_func_is_void) {
        int ret_reg = is_float(func_vt.t) ? REG_FRET : REG_IRET;
        sb_printf(&func_ir_out, "\" %d %d 0\n", OP_ASSIGN, cur_func_ret_ty);
        sb_printf(&func_ir_out, "\" %d %d 0 0 0\n", OP_REG, cur_func_ret_ty);
        sb_printf(&func_ir_out, "\" %d %d 0 0 %d\n", OP_TEMP, cur_func_ret_ty, reg_to_temp(ret_reg));
    }

    sb_printf(&func_ir_out, "%% %d %d %d %d %s\n",
              autos, ret_lbl, next_extra_temp, next_pcc_label, cur_func_name);

    cur_func_name[0] = '\0';
    pccir_last_dbg_file[0] = '\0';
    pccir_last_dbg_line = -1;
    /* Advance ind by 1 so next function starts on a fresh slot */
    ind++;
}

ST_FUNC void gen_va_start(void)
{
    vtop--;
    vset(&char_pointer_type, VT_LOCAL, func_va_off);
}

ST_FUNC void gen_fill_nops(int bytes)
{
    (void)bytes;
}

ST_FUNC void gen_vla_sp_save(int addr)
{
    (void)addr;
}

ST_FUNC void gen_vla_sp_restore(int addr)
{
    (void)addr;
}

ST_FUNC void gen_vla_alloc(CType *type, int align)
{
    (void)type; (void)align;
    tcc_error("pccir: VLA not implemented yet");
}

ST_FUNC void gen_clear_cache(void)
{
}

ST_FUNC void gen_increment_tcov(SValue *sv)
{
    (void)sv;
}

/* ---------- Static data & relocation emission (called from tcc_output_file) ---------- */

typedef struct {
    int sym_idx;
    addr_t off;
    addr_t size;
    char name[256];
} DataSym;

static int cmp_data_sym(const void *a, const void *b)
{
    const DataSym *da = (const DataSym *)a;
    const DataSym *db = (const DataSym *)b;
    if (da->off < db->off) return -1;
    if (da->off > db->off) return 1;
    return da->sym_idx - db->sym_idx;
}

static ElfW_Rel *find_reloc_at(Section *relsec, addr_t off)
{
    ElfW_Rel *rel, *rel_end;
    if (!relsec)
        return NULL;
    rel_end = (ElfW_Rel *)(relsec->data + relsec->data_offset);
    for (rel = (ElfW_Rel *)relsec->data; rel < rel_end; rel++) {
        if (rel->r_offset == off)
            return rel;
    }
    return NULL;
}

static void emit_section_statics(StrBuf *sb, Section *sec, int is_bss)
{
    int nb_syms, i, n = 0;
    DataSym *ds = NULL;
    ElfW(Sym) *esym;

    if (!sec || !symtab_section || sec->data_offset == 0)
        return;

    nb_syms = symtab_section->data_offset / sizeof(ElfW(Sym));
    ds = tcc_malloc(nb_syms * sizeof(DataSym));

    for (i = 1; i < nb_syms; i++) {
        esym = &((ElfW(Sym) *)symtab_section->data)[i];
        if (esym->st_shndx == sec->sh_num) {
            int stype = ELFW(ST_TYPE)(esym->st_info);
            if (stype == STT_SECTION || stype == STT_FILE || stype == STT_FUNC)
                continue;
            ds[n].sym_idx = i;
            ds[n].off = esym->st_value;
            ds[n].size = esym->st_size;
            get_elf_sym_pcc_name(i, ds[n].name, sizeof(ds[n].name));
            n++;
        }
    }

    if (n == 0) {
        tcc_free(ds);
        return;
    }

    qsort(ds, n, sizeof(DataSym), cmp_data_sym);

    for (i = 0; i < n; i++) {
        addr_t start = ds[i].off;
        addr_t end;
        if (ds[i].size > 0) {
            end = start + ds[i].size;
        } else if (i + 1 < n && ds[i + 1].off > start) {
            end = ds[i + 1].off;
        } else {
            end = sec->data_offset;
        }
        if (end > sec->data_offset)
            end = sec->data_offset;
        if (end <= start)
            end = start + 1;

        if (is_bss) {
            sb_printf(sb, "%s:\t.=.+%lld\n", ds[i].name, (long long)(end - start));
            continue;
        }

        {
            unsigned long sec_al = sec->sh_addralign;
            if (sec_al > 8) {
                unsigned long obj_al = (start == 0) ? sec_al : (unsigned long)(start & -start);
                if (obj_al > sec_al)
                    obj_al = sec_al;
                if (obj_al > 8)
                    sb_printf(sb, ".align %lu\n", obj_al);
            }
        }
        sb_printf(sb, "%s:\n", ds[i].name);
        {
            addr_t p = start;
            while (p < end) {
                ElfW_Rel *rel = find_reloc_at(sec->reloc, p);
                if (rel && p + 8 <= end) {
                    int rsym = ELFW(R_SYM)(rel->r_info);
                    char tname[256];
                    get_elf_sym_pcc_name(rsym, tname, sizeof(tname));
                    if (rel->r_addend > 0)
                        sb_printf(sb, "*\t.quad %s+%lld\n", tname, (long long)rel->r_addend);
                    else if (rel->r_addend < 0)
                        sb_printf(sb, "*\t.quad %s%lld\n", tname, (long long)rel->r_addend);
                    else
                        sb_printf(sb, "*\t.quad %s\n", tname);
                    p += 8;
                } else {
                    int cnt = 0;
                    sb_printf(sb, ".byte ");
                    while (p < end && cnt < 24) {
                        if (cnt > 0 && find_reloc_at(sec->reloc, p))
                            break;
                        sb_printf(sb, "%s%o", cnt ? "," : "", (unsigned)sec->data[p]);
                        p++;
                        cnt++;
                    }
                    sb_printf(sb, "\n");
                }
            }
        }
    }

    tcc_free(ds);
}

static void emit_common_statics(StrBuf *sb)
{
    int nb_syms, i;
    if (!symtab_section)
        return;
    nb_syms = symtab_section->data_offset / sizeof(ElfW(Sym));
    for (i = 1; i < nb_syms; i++) {
        ElfW(Sym) *esym = &((ElfW(Sym) *)symtab_section->data)[i];
        if (esym->st_shndx == SHN_COMMON) {
            char name[256];
            long long sz = esym->st_size > 0 ? (long long)esym->st_size : 1;
            get_elf_sym_pcc_name(i, name, sizeof(name));
            sb_printf(sb, "%s:\t.=.+%lld\n", name, sz);
        }
    }
}

/* PIR\x01 record tags */
enum {
    PIR_NODE_BIN   = 0x01, /* op(u8), ty(u8) -> "\" op ty 0" */
    PIR_NODE_UN    = 0x02, /* op(u8), ty(u8) -> "\" op ty 0 0" */
    PIR_NODE_VAL   = 0x03, /* op(u8), ty(u8), val(sleb) -> "\" op ty 0 val" */
    PIR_NODE_VAL2  = 0x04, /* op(u8), ty(u8), rval(sleb) -> "\" op ty 0 0 rval" */
    PIR_NODE_TAIL  = 0x05, /* op(u8), ty(u8), val(sleb), str(uleb) -> "\" op ty 0 val str" */
    PIR_LABEL      = 0x06, /* lbl(uleb) -> "^ lbl" */
    PIR_PROLOG     = 0x07, /* str(uleb) -> "! str" */
    PIR_EPILOG     = 0x08, /* str(uleb) -> "% str" */
    PIR_PRAGMA     = 0x09, /* str(uleb) -> "$ str" */
    PIR_DATA_BYTES = 0x0a, /* count(uleb), raw bytes -> ".byte ..." */
    PIR_RAW_LINE   = 0x0b  /* str(uleb) -> verbatim line */
};

static void pccir_encode_line(BinBuf *recs, BinStrTab *st, const char *line, int len)
{
    const char *p = line;
    const char *end = line + len;
    if (len <= 0)
        return;

    if (line[0] == '"' && len > 2 && line[1] == ' ') {
        long long op, ty, flg, v1, v2;
        char buf[1024];
        const char *q;
        if (len < (int)sizeof(buf)) {
            memcpy(buf, line, len);
            buf[len] = 0;
            q = buf + 2;
            if (ir_parse_ll(&q, &op) && ir_parse_ll(&q, &ty) && ir_parse_ll(&q, &flg) && flg == 0) {
                while (*q == ' ') q++;
                if (*q == 0) {
                    bb_u8(recs, PIR_NODE_BIN);
                    bb_u8(recs, (unsigned int)op);
                    bb_u8(recs, (unsigned int)ty);
                    return;
                }
                if (ir_parse_ll(&q, &v1)) {
                    while (*q == ' ') q++;
                    if (*q == 0) {
                        if (v1 == 0) {
                            bb_u8(recs, PIR_NODE_UN);
                            bb_u8(recs, (unsigned int)op);
                            bb_u8(recs, (unsigned int)ty);
                        } else {
                            bb_u8(recs, PIR_NODE_VAL);
                            bb_u8(recs, (unsigned int)op);
                            bb_u8(recs, (unsigned int)ty);
                            bb_sleb(recs, v1);
                        }
                        return;
                    }
                    if (v1 == 0) {
                        const char *q2 = q;
                        if (ir_parse_ll(&q2, &v2)) {
                            while (*q2 == ' ') q2++;
                            if (*q2 == 0) {
                                bb_u8(recs, PIR_NODE_VAL2);
                                bb_u8(recs, (unsigned int)op);
                                bb_u8(recs, (unsigned int)ty);
                                bb_sleb(recs, v2);
                                return;
                            }
                        }
                    }
                    bb_u8(recs, PIR_NODE_TAIL);
                    bb_u8(recs, (unsigned int)op);
                    bb_u8(recs, (unsigned int)ty);
                    bb_sleb(recs, v1);
                    bb_uleb(recs, (unsigned long long)bst_intern(st, q));
                    return;
                }
            }
        }
    } else if (line[0] == '^' && len > 2 && line[1] == ' ') {
        char buf[64];
        long long lbl;
        const char *q;
        if (len < (int)sizeof(buf)) {
            memcpy(buf, line, len);
            buf[len] = 0;
            q = buf + 2;
            if (ir_parse_ll(&q, &lbl) && *q == 0 && lbl >= 0) {
                bb_u8(recs, PIR_LABEL);
                bb_uleb(recs, (unsigned long long)lbl);
                return;
            }
        }
    } else if (line[0] == '!' && len > 2 && line[1] == ' ') {
        bb_u8(recs, PIR_PROLOG);
        bb_uleb(recs, (unsigned long long)bst_intern_n(st, line + 2, len - 2));
        return;
    } else if (line[0] == '%' && len > 2 && line[1] == ' ') {
        bb_u8(recs, PIR_EPILOG);
        bb_uleb(recs, (unsigned long long)bst_intern_n(st, line + 2, len - 2));
        return;
    } else if (line[0] == '$' && len > 2 && line[1] == ' ') {
        bb_u8(recs, PIR_PRAGMA);
        bb_uleb(recs, (unsigned long long)bst_intern_n(st, line + 2, len - 2));
        return;
    } else if (len > 6 && memcmp(line, ".byte ", 6) == 0) {
        unsigned char raw[64];
        int n = 0;
        p = line + 6;
        while (p < end && n < (int)sizeof(raw)) {
            unsigned int val = 0;
            int has_d = 0;
            while (p < end && *p >= '0' && *p <= '7') {
                val = (val << 3) | (unsigned int)(*p - '0');
                p++;
                has_d = 1;
            }
            if (!has_d)
                break;
            raw[n++] = (unsigned char)(val & 0xff);
            if (p < end && *p == ',')
                p++;
        }
        if (p == end && n > 0) {
            bb_u8(recs, PIR_DATA_BYTES);
            bb_uleb(recs, (unsigned long long)n);
            bb_bytes(recs, raw, n);
            return;
        }
    }

    bb_u8(recs, PIR_RAW_LINE);
    bb_uleb(recs, (unsigned long long)bst_intern_n(st, line, len));
}

ST_FUNC void pccir_emit_elf_section(TCCState *s1)
{
    StrBuf full;
    BinStrTab st;
    BinBuf recs;
    Section *existing;
    TCCState *saved_state = tcc_state;
    const char *p, *nl;

    tcc_state = s1;

    /* If linking pre-compiled .o files without compiling new C code, keep merged .pccir intact */
    existing = find_section(s1, ".pccir");
    if (func_ir_out.len == 0 && existing && existing->data_offset > 0) {
        tcc_state = saved_state;
        return;
    }

    memset(&full, 0, sizeof(full));
    memset(&st, 0, sizeof(st));
    memset(&recs, 0, sizeof(recs));

    /* Emit standard stdio stream pointers if referenced as extern */
    if (symtab_section) {
        int nb_syms = symtab_section->data_offset / sizeof(ElfW(Sym));
        int i;
        for (i = 1; i < nb_syms; i++) {
            ElfW(Sym) *esym = &((ElfW(Sym) *)symtab_section->data)[i];
            if (esym->st_shndx == SHN_UNDEF) {
                const char *raw = (const char *)symtab_section->link->data + esym->st_name;
                if (strcmp(raw, "stdin") == 0)
                    sb_printf(&full, "_stdin:\n*\t.quad 1\n");
                else if (strcmp(raw, "stdout") == 0)
                    sb_printf(&full, "_stdout:\n*\t.quad 2\n");
                else if (strcmp(raw, "stderr") == 0)
                    sb_printf(&full, "_stderr:\n*\t.quad 3\n");
            }
        }
    }

    emit_section_statics(&full, data_section, 0);
    emit_section_statics(&full, rodata_section, 0);
    emit_section_statics(&full, bss_section, 1);
    emit_common_statics(&full);

    if (func_ir_out.data && func_ir_out.len > 0)
        sb_append(&full, func_ir_out.data, func_ir_out.len);

    if (full.len > 0) {
        p = full.data;
        while (*p) {
            nl = strchr(p, '\n');
            if (nl) {
                pccir_encode_line(&recs, &st, p, (int)(nl - p));
                p = nl + 1;
            } else {
                pccir_encode_line(&recs, &st, p, (int)strlen(p));
                break;
            }
        }
        ir_write_elf_chunk(s1, ".pccir", "PIR\x01", &st, &recs);
    }

    tcc_free(full.data);
    tcc_free(recs.data);
    bst_free(&st);
    tcc_state = saved_state;
}

#endif /* !TARGET_DEFS_ONLY */
