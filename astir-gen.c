#ifdef TARGET_DEFS_ONLY

/* Compile-time abstract expression slots only — NEVER materialized as registers! */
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

#else /* !TARGET_DEFS_ONLY */

#define USING_GLOBALS
#include "tcc.h"
#include "ir_bin.h"
#include <stdarg.h>

ST_DATA const char * const target_machine_defs =
    "__ASTIR__\0"
    "__LP64__\0"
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

/* ---------- Dynamic string buffer ---------- */

typedef struct {
    char *data;
    int len;
    int cap;
} AStrBuf;

static void asb_grow(AStrBuf *sb, int add)
{
    if (sb->len + add + 1 > sb->cap) {
        int ncap = sb->cap ? sb->cap * 2 : 256;
        while (ncap < sb->len + add + 1)
            ncap *= 2;
        sb->data = tcc_realloc(sb->data, ncap);
        sb->cap = ncap;
    }
}

static void asb_append(AStrBuf *sb, const char *s, int n)
{
    asb_grow(sb, n);
    memcpy(sb->data + sb->len, s, n);
    sb->len += n;
    sb->data[sb->len] = '\0';
}

static void asb_printf(AStrBuf *sb, const char *fmt, ...)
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
        asb_append(sb, tmp, n);
    } else {
        char *big = tcc_malloc(n + 1);
        va_start(ap, fmt);
        vsnprintf(big, n + 1, fmt, ap);
        va_end(ap);
        asb_append(sb, big, n);
        tcc_free(big);
    }
}

static void asb_reset(AStrBuf *sb)
{
    sb->len = 0;
    if (sb->data)
        sb->data[0] = '\0';
}

static char *astr_fmt(const char *fmt, ...)
{
    char tmp[1024];
    va_list ap;
    int n;
    char *out;
    va_start(ap, fmt);
    n = vsnprintf(tmp, sizeof(tmp), fmt, ap);
    va_end(ap);
    if (n < 0)
        n = 0;
    out = tcc_malloc(n + 1);
    if (n < (int)sizeof(tmp)) {
        memcpy(out, tmp, n + 1);
    } else {
        va_start(ap, fmt);
        vsnprintf(out, n + 1, fmt, ap);
        va_end(ap);
    }
    return out;
}

/* ---------- Python-friendly C type tags ---------- */

static const char *astir_ty(const CType *ct)
{
    int t = ct->t;
    int bt = t & VT_BTYPE;
    int is_u = (t & VT_UNSIGNED) != 0;
    if (bt == VT_PTR || bt == VT_FUNC || (t & VT_ARRAY))
        return "ptr";
    switch (bt) {
    case VT_VOID:    return "void";
    case VT_BOOL:    return "bool";
    case VT_BYTE:    return is_u ? "u8" : "i8";
    case VT_SHORT:   return is_u ? "u16" : "i16";
    case VT_INT:     return is_u ? "u32" : "i32";
    case VT_LLONG:   return is_u ? "u64" : "i64";
    case VT_FLOAT:   return "f32";
    case VT_DOUBLE:
    case VT_LDOUBLE: return "f64";
    case VT_STRUCT:  return "struct";
    default:         return "i64";
    }
}

static int astir_is_float_ty(const char *ty)
{
    return ty[0] == 'f';
}

static int astir_is_unaligned(const SValue *sv, const char *ty)
{
    if (strcmp(ty, "i8") == 0 || strcmp(ty, "u8") == 0 || strcmp(ty, "bool") == 0)
        return 0;
    return ((sv->r & VT_UNALIGNED) || VT_RALIGN_CODE(sv->type.t)) ? 1 : 0;
}

static int astir_ty_nat_align(const char *ty)
{
    if (strcmp(ty, "i16") == 0 || strcmp(ty, "u16") == 0) return 2;
    if (strcmp(ty, "i32") == 0 || strcmp(ty, "u32") == 0 || strcmp(ty, "f32") == 0) return 4;
    if (strcmp(ty, "i64") == 0 || strcmp(ty, "u64") == 0 || strcmp(ty, "f64") == 0 || strcmp(ty, "ptr") == 0) return 8;
    return 1;
}

static int is_func_type(const CType *ct)
{
    return ct && (ct->t & VT_BTYPE) == VT_FUNC;
}

static int is_fnptr_type(const CType *ct)
{
    return ct && (ct->t & VT_BTYPE) == VT_PTR && ct->ref &&
           (ct->ref->type.t & VT_BTYPE) == VT_FUNC;
}

/* ---------- Real local/param table (the ONLY materialized variables) ---------- */

typedef struct {
    long long off;
    char name[96];
    char ty[16];
    int is_param;
    int size;
    int align;
    int is_agg;
    int is_const;
} LocalSlot;

static LocalSlot cur_locals[2048];
static int nb_cur_locals = 0;

static void clear_locals(void)
{
    nb_cur_locals = 0;
}

static int astir_is_py_keyword(const char *s)
{
    static const char * const kws[] = {
        "False", "None", "True", "and", "as", "assert", "async", "await",
        "break", "class", "continue", "def", "del", "elif", "else", "except",
        "finally", "for", "from", "global", "if", "import", "in", "is",
        "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try",
        "while", "with", "yield",
        /* ASTIR runtime cast/memory/stack helpers & Python builtins used by codegen */
        "i8", "u8", "i16", "u16", "i32", "u32", "i64", "u64", "ptr", "f32", "f64", "_fdiv",
        "M", "SP", "HP", "int", "float", "bytes", "len", "range", "str", "dict", "list",
        "ld_bool", "ld_i8", "ld_u8", "ld_i16", "ld_u16", "ld_i32", "ld_u32",
        "ld_i64", "ld_u64", "ld_ptr", "ld_f32", "ld_f64",
        "st_bool", "st_i8", "st_u8", "st_i16", "st_u16", "st_i32", "st_u32",
        "st_i64", "st_u64", "st_ptr", "st_f32", "st_f64",
        "ldu_bool", "ldu_i8", "ldu_u8", "ldu_i16", "ldu_u16", "ldu_i32", "ldu_u32",
        "ldu_i64", "ldu_u64", "ldu_ptr", "ldu_f32", "ldu_f64",
        "stu_bool", "stu_i8", "stu_u8", "stu_i16", "stu_u16", "stu_i32", "stu_u32",
        "stu_i64", "stu_u64", "stu_ptr", "stu_f32", "stu_f64",
        NULL
    };
    int i;
    for (i = 0; kws[i]; i++) {
        if (strcmp(s, kws[i]) == 0)
            return 1;
    }
    return 0;
}

static const char *astir_py_ident(const char *raw, char *buf, int bufsz)
{
    int i = 0, j = 0;
    if (!raw || !raw[0]) {
        snprintf(buf, bufsz, "_anon");
        return buf;
    }
    if (raw[0] == 'L' && raw[1] == '.') {
        buf[j++] = '_';
    } else if (astir_is_py_keyword(raw)) {
        snprintf(buf, bufsz, "_c_%s", raw);
        return buf;
    }
    for (i = 0; raw[i] && j < bufsz - 1; i++) {
        char c = raw[i];
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
            (c >= '0' && c <= '9') || c == '_')
            buf[j++] = c;
        else
            buf[j++] = '_';
    }
    buf[j] = 0;
    if (buf[0] >= '0' && buf[0] <= '9') {
        char tmp[256];
        snprintf(tmp, sizeof(tmp), "_%s", buf);
        snprintf(buf, bufsz, "%s", tmp);
    }
    return buf;
}

/* 1-based ordinal of STB_LOCAL symbol sym_idx within symtab_section.
 * Invariant across sort_syms() (which stably partitions STB_LOCAL to 1..sh_info-1). */
static int astir_local_sym_ord(Section *stsec, int sym_idx)
{
    int i, ord = 0, nsyms;
    ElfW(Sym) *syms;
    if (!stsec || !stsec->data || sym_idx <= 0)
        return sym_idx;
    nsyms = (int)(stsec->data_offset / sizeof(ElfW(Sym)));
    if (sym_idx >= nsyms)
        return sym_idx;
    syms = stsec->data_sym;
    for (i = 1; i <= sym_idx; i++) {
        if (ELFW(ST_BIND)(syms[i].st_info) == STB_LOCAL)
            ord++;
    }
    return ord;
}

static const char *astir_sym_ident(Sym *sym, char *buf, int bufsz)
{
    const char *raw;
    if (!sym)
        return astir_py_ident("_null", buf, bufsz);
    if (!sym->c)
        put_extern_sym(sym, NULL, 0, 0);
    if (sym->c > 0 && symtab_section && symtab_section->data &&
        symtab_section->link && symtab_section->link->data &&
        sym->c < (int)(symtab_section->data_offset / sizeof(ElfW(Sym)))) {
        ElfW(Sym) *esym = &symtab_section->data_sym[sym->c];
        raw = (const char *)symtab_section->link->data + esym->st_name;
        if (ELFW(ST_BIND)(esym->st_info) == STB_LOCAL) {
            char tmp[220];
            astir_py_ident(raw, tmp, sizeof(tmp));
            snprintf(buf, bufsz, "~s%d_%s", astir_local_sym_ord(symtab_section, sym->c), tmp);
            return buf;
        }
        return astir_py_ident(raw, buf, bufsz);
    }
    raw = get_tok_str(sym->v, NULL);
    return astir_py_ident(raw, buf, bufsz);
}

static const char *register_slot_ex(long long off, const char *raw_name, const char *ty,
                                    int is_param, int size, int align, int is_agg, int is_const)
{
    int i, dup = 0;
    for (i = 0; i < nb_cur_locals; i++) {
        if (cur_locals[i].off == off) {
            if (is_agg && !cur_locals[i].is_agg) {
                cur_locals[i].is_agg = 1;
                cur_locals[i].size = size;
                cur_locals[i].align = align;
            }
            if (!is_const)
                cur_locals[i].is_const = 0;
            return cur_locals[i].name;
        }
        if (raw_name && strcmp(cur_locals[i].name, raw_name) == 0)
            dup++;
    }
    if (nb_cur_locals >= 2048)
        return "_overflow";
    LocalSlot *ls = &cur_locals[nb_cur_locals++];
    ls->off = off;
    ls->is_param = is_param;
    ls->size = size > 0 ? size : 8;
    ls->align = align > 0 ? align : 1;
    ls->is_agg = is_agg;
    ls->is_const = is_const;
    snprintf(ls->ty, sizeof(ls->ty), "%s", ty);
    if (raw_name && raw_name[0] && !(raw_name[0] == 'L' && raw_name[1] == '.')) {
        char sbuf[80];
        astir_py_ident(raw_name, sbuf, sizeof(sbuf));
        if (dup)
            snprintf(ls->name, sizeof(ls->name), "%s_%d", sbuf, dup);
        else
            snprintf(ls->name, sizeof(ls->name), "%s", sbuf);
    } else if (off > 0) {
        snprintf(ls->name, sizeof(ls->name), "p%lld", off);
    } else {
        snprintf(ls->name, sizeof(ls->name), "_tmp%lld", -off);
    }
    return ls->name;
}

static const char *register_slot(long long off, const char *raw_name, const char *ty, int is_param)
{
    return register_slot_ex(off, raw_name, ty, is_param, 8, 8, 0, 0);
}

static LocalSlot *find_enclosing_agg(long long off, long long *delta_out)
{
    int i;
    for (i = 0; i < nb_cur_locals; i++) {
        LocalSlot *ls = &cur_locals[i];
        if (ls->is_agg && off >= ls->off && off < ls->off + ls->size) {
            if (delta_out)
                *delta_out = off - ls->off;
            return ls;
        }
    }
    return NULL;
}

static LocalSlot *find_enclosing_scalar(long long off, long long *delta_out)
{
    int i;
    for (i = 0; i < nb_cur_locals; i++) {
        LocalSlot *ls = &cur_locals[i];
        if (!ls->is_agg && strncmp(ls->name, "_tmp", 4) != 0 &&
            off >= ls->off && off < ls->off + ls->size) {
            if (delta_out)
                *delta_out = off - ls->off;
            return ls;
        }
    }
    return NULL;
}

static const char *lookup_slot(long long off, const char *fallback_ty)
{
    int i;
    for (i = 0; i < nb_cur_locals; i++) {
        if (cur_locals[i].off == off)
            return cur_locals[i].name;
    }
    return register_slot(off, NULL, fallback_ty ? fallback_ty : "i64", off > 0);
}

static const char *lookup_slot_ty(long long off, const char *fallback_ty)
{
    int i;
    for (i = 0; i < nb_cur_locals; i++) {
        if (cur_locals[i].off == off)
            return cur_locals[i].ty;
    }
    return fallback_ty ? fallback_ty : "i64";
}

static int lookup_slot_is_const(long long off)
{
    int i;
    for (i = 0; i < nb_cur_locals; i++) {
        if (cur_locals[i].off == off)
            return cur_locals[i].is_const;
    }
    return 0;
}

ST_FUNC void astir_record_local(long long off, const char *name, CType *type, int decl_align)
{
    int al = 1;
    int sz = type_size(type, &al);
    int is_agg = ((type->t & VT_BTYPE) == VT_STRUCT || (type->t & VT_ARRAY));
    int is_const = (type->t & VT_CONSTANT) != 0;
    if (decl_align > al) al = decl_align; /* _Alignas / __attribute__((aligned(N))) */
    if (al < 1) al = 1;
    if (sz < 1) sz = 1;
    register_slot_ex(off, name, astir_ty(type), 0, sz, al, is_agg, is_const);
}

ST_FUNC void astir_record_agg(long long off, int size, int align)
{
    if (align < 1) align = 1;
    if (size < 1) size = 1;
    register_slot_ex(off, NULL, "struct", 0, size, align, 1, 0);
}

/* ---------- Abstract compile-time expression slots (NEVER emitted as regs) ---------- */

static char *reg_expr[NB_REGS];
static char reg_ty[NB_REGS][16];
static int reg_has_call[NB_REGS];

static char *cmp_expr = NULL;
static int cmp_orig_op = 0;
static int cur_func_is_void = 0;
static char cur_func_ret_ty[16];
static char cur_func_name[256];
static char astir_last_dbg_file[1024];
static int astir_last_dbg_line = -1;
static int tmp_seq = 0;

static AStrBuf mod_out;
static AStrBuf func_body;

static void flush_pending_calls_except(int skip_r)
{
    int i;
    if (nocode_wanted)
        return;
    for (i = 0; i < NB_REGS; i++) {
        if (i == skip_r)
            continue;
        if (reg_has_call[i] && reg_expr[i]) {
            int live = 0;
            SValue *p;
            for (p = vstack; p <= vtop; p++) {
                if ((p->r & VT_VALMASK) == i || p->r2 == i) {
                    live = 1;
                    break;
                }
            }
            if (live) {
                char vname[32];
                snprintf(vname, sizeof(vname), "_s%d", tmp_seq++);
                asb_printf(&func_body, "  SET %s:%s = %s\n", vname, reg_ty[i], reg_expr[i]);
                reg_has_call[i] = 0;
                tcc_free(reg_expr[i]);
                reg_expr[i] = astr_fmt("%s", vname);
            } else {
                asb_printf(&func_body, "  CALL %s\n", reg_expr[i]);
                reg_has_call[i] = 0;
            }
        }
    }
}

static void set_reg(int r, char *expr, const char *ty, int has_call)
{
    if (r < 0 || r >= NB_REGS)
        return;
    if (nocode_wanted) {
        tcc_free(expr);
        return;
    }
    if (reg_has_call[r] && reg_expr[r]) {
        asb_printf(&func_body, "  CALL %s\n", reg_expr[r]);
        reg_has_call[r] = 0;
    }
    tcc_free(reg_expr[r]);
    reg_expr[r] = expr;
    snprintf(reg_ty[r], sizeof(reg_ty[r]), "%s", ty ? ty : "i64");
    reg_has_call[r] = has_call;
}

static const char *get_reg_expr(int r)
{
    if (r >= 0 && r < NB_REGS && reg_expr[r])
        return reg_expr[r];
    return "0";
}

static int get_reg_has_call(int r)
{
    return (r >= 0 && r < NB_REGS) ? reg_has_call[r] : 0;
}

static void clear_reg_has_call(int r)
{
    if (nocode_wanted)
        return;
    if (r >= 0 && r < NB_REGS)
        reg_has_call[r] = 0;
}

static void clear_regs(void)
{
    int i;
    for (i = 0; i < NB_REGS; i++) {
        tcc_free(reg_expr[i]);
        reg_expr[i] = NULL;
        reg_ty[i][0] = '\0';
        reg_has_call[i] = 0;
    }
    tcc_free(cmp_expr);
    cmp_expr = NULL;
    cmp_orig_op = 0;
}

/* Snapshot any live abstract slot whose expression mentions `var_name`
 * BEFORE `var_name` is overwritten (preserves C post-increment / side-effect order). */
static void snapshot_dependent_regs(const char *var_name, int skip_r)
{
    int i;
    SValue *p;
    if (!var_name || !var_name[0])
        return;
    for (i = 0; i < NB_REGS; i++) {
        int live = 0;
        if (i == skip_r || !reg_expr[i])
            continue;
        if (!strstr(reg_expr[i], var_name))
            continue;
        for (p = vstack; p <= vtop; p++) {
            if ((p->r & VT_VALMASK) == i || p->r2 == i) {
                live = 1;
                break;
            }
        }
        if (live) {
            char vname[32];
            snprintf(vname, sizeof(vname), "_s%d", tmp_seq++);
            asb_printf(&func_body, "  SET %s:%s = %s\n", vname, reg_ty[i], reg_expr[i]);
            set_reg(i, astr_fmt("%s", vname), reg_ty[i], 0);
        }
    }
}

/* Snapshot any live abstract slot whose expression reads from memory (ld_ / ldu_)
 * BEFORE a memory STORE or function call mutates memory (fixes global/ptr post-inc & aliasing). */
static void snapshot_memory_regs(int skip_r)
{
    int i;
    SValue *p;
    for (i = 0; i < NB_REGS; i++) {
        int live = 0;
        if (i == skip_r || !reg_expr[i])
            continue;
        if (!strstr(reg_expr[i], "ld_") && !strstr(reg_expr[i], "ldu_"))
            continue;
        for (p = vstack; p <= vtop; p++) {
            if ((p->r & VT_VALMASK) == i || p->r2 == i) {
                live = 1;
                break;
            }
        }
        if (live) {
            char vname[32];
            snprintf(vname, sizeof(vname), "_s%d", tmp_seq++);
            asb_printf(&func_body, "  SET %s:%s = %s\n", vname, reg_ty[i], reg_expr[i]);
            set_reg(i, astr_fmt("%s", vname), reg_ty[i], 0);
        }
    }
}

static char *astir_fmt_float(double d)
{
    uint64_t bits = 0;
    uint64_t exp, frac;
    int sign;
    char buf[64];
    memcpy(&bits, &d, 8);
    sign = (int)(bits >> 63);
    exp = (bits >> 52) & 0x7ffULL;
    frac = bits & 0xfffffffffffffULL;
    if (exp == 0x7ffULL) {
        if (frac != 0)
            return astr_fmt("float('nan')");
        return astr_fmt(sign ? "(-1e309)" : "1e309");
    }
    if (exp == 0 && frac == 0)
        return astr_fmt(sign ? "(-0.0)" : "0.0");
    snprintf(buf, sizeof(buf), "%.17g", d);
    if (!strchr(buf, '.') && !strchr(buf, 'e') && !strchr(buf, 'E'))
        snprintf(buf + strlen(buf), sizeof(buf) - strlen(buf), ".0");
    return astr_fmt("%s", buf);
}

/* Format a TCC SValue directly as a symbolic expression (no register needed!) */
static char *astir_wrap_expr(const char *ty, const char *e);

static char *sv_to_expr(SValue *sv, char *ty_out, int ty_sz)
{
    int fr = sv->r;
    int v = fr & VT_VALMASK;
    const char *ty = astir_ty(&sv->type);
    if (ty_out)
        snprintf(ty_out, ty_sz, "%s", ty);

    if ((sv->type.t & VT_BITFIELD) && (fr & VT_LVAL)) {
        int bit_pos = BIT_POS(sv->type.t);
        int bit_size = BIT_SIZE(sv->type.t);
        int is_uns = (sv->type.t & VT_UNSIGNED) || ((sv->type.t & VT_BTYPE) == VT_BOOL);
        int aux = sv->type.ref ? sv->type.ref->auxtype : -1;
        int res_64 = ((sv->type.t & VT_BTYPE) == VT_LLONG);
        int is_64 = res_64 || (bit_pos + bit_size > 32);
        SValue tmp = *sv;
        char *raw, *res;
        tmp.type.t &= ~VT_STRUCT_MASK;
        if (aux == VT_STRUCT) {
            /* Packed/unaligned bitfield crossing storage unit: byte-by-byte load
             * matching load_packed_bf() in tccgen.c. */
            int first_b = bit_pos >> 3;
            int last_b = (bit_pos + bit_size - 1) >> 3;
            int rel_pos = bit_pos & 7;
            SValue addr_sv = tmp;
            char *base;
            addr_sv.r = fr & ~VT_LVAL;
            base = sv_to_expr(&addr_sv, NULL, 0);
            if (first_b == last_b) {
                if (first_b == 0)
                    raw = astr_fmt("ld_u8(%s)", base);
                else
                    raw = astr_fmt("ld_u8((%s) + %d)", base, first_b);
            } else {
                AStrBuf b = {0};
                int bi;
                asb_printf(&b, "((__air_bf := (%s)), (", base);
                for (bi = first_b; bi <= last_b; bi++) {
                    int sh = (bi - first_b) * 8;
                    if (bi > first_b)
                        asb_append(&b, " | ", 3);
                    if (bi == 0)
                        asb_printf(&b, "ld_u8(__air_bf)");
                    else if (sh == 0)
                        asb_printf(&b, "ld_u8(__air_bf + %d)", bi);
                    else
                        asb_printf(&b, "(ld_u8(__air_bf + %d) << %d)", bi, sh);
                }
                asb_append(&b, "))[1]", 5);
                raw = b.data ? b.data : astr_fmt("0");
            }
            tcc_free(base);
            bit_pos = rel_pos;
            is_64 = res_64 || (bit_pos + bit_size > 32);
        } else {
            if (aux != -1)
                tmp.type.t = (tmp.type.t & ~(VT_BTYPE | VT_LONG)) | aux;
            raw = sv_to_expr(&tmp, ty_out, ty_sz);
        }
        if (is_64) {
            if (ty_out) snprintf(ty_out, ty_sz, "%s", res_64 ? (is_uns ? "u64" : "i64") : (is_uns ? "u32" : "i32"));
            if (is_uns) {
                if (bit_size >= 64)
                    res = astir_wrap_expr("u64", raw);
                else {
                    char *wraw = astir_wrap_expr("u64", raw);
                    if (bit_pos == 0)
                        res = astr_fmt("u64(%s & %llu)", wraw,
                                       (unsigned long long)((1ULL << bit_size) - 1));
                    else
                        res = astr_fmt("u64((%s >> %d) & %llu)", wraw, bit_pos,
                                       (unsigned long long)((1ULL << bit_size) - 1));
                    tcc_free(wraw);
                }
            } else {
                int shl = 64 - bit_pos - bit_size;
                int shr = 64 - bit_size;
                char *wraw = astir_wrap_expr("u64", raw);
                res = astr_fmt("i64(i64(%s << %d) >> %d)", wraw, shl, shr);
                tcc_free(wraw);
            }
        } else {
            if (ty_out) snprintf(ty_out, ty_sz, "%s", is_uns ? "u32" : "i32");
            if (is_uns) {
                if (bit_size >= 32)
                    res = astir_wrap_expr("u32", raw);
                else {
                    char *wraw = astir_wrap_expr("u32", raw);
                    if (bit_pos == 0)
                        res = astr_fmt("u32(%s & %u)", wraw,
                                       (unsigned int)((1U << bit_size) - 1));
                    else
                        res = astr_fmt("u32((%s >> %d) & %u)", wraw, bit_pos,
                                       (unsigned int)((1U << bit_size) - 1));
                    tcc_free(wraw);
                }
            } else {
                int shl = 32 - bit_pos - bit_size;
                int shr = 32 - bit_size;
                char *wraw = astir_wrap_expr("u32", raw);
                res = astr_fmt("i32(i32(%s << %d) >> %d)", wraw, shl, shr);
                tcc_free(wraw);
            }
        }
        tcc_free(raw);
        return res;
    }

    if (v < VT_CONST && !(fr & VT_LVAL)) {
        clear_reg_has_call(v);
        return astr_fmt("%s", get_reg_expr(v));
    }
    if (v == VT_CONST && !(fr & VT_LVAL)) {
        if (fr & VT_SYM) {
            char sbuf[256];
            const char *sname = astir_sym_ident(sv->sym, sbuf, sizeof(sbuf));
            if (sv->c.i)
                return astr_fmt("(%s + %lld)", sname, (long long)sv->c.i);
            return astr_fmt("%s", sname);
        }
        if ((sv->type.t & VT_BTYPE) == VT_FLOAT)
            return astir_fmt_float((double)sv->c.f);
        if ((sv->type.t & VT_BTYPE) == VT_LDOUBLE)
            return astir_fmt_float((double)sv->c.ld);
        if (astir_is_float_ty(ty))
            return astir_fmt_float((double)sv->c.d);
        if (sv->type.t & VT_UNSIGNED) {
            int bt = sv->type.t & VT_BTYPE;
            if (bt == VT_BYTE)
                return astr_fmt("%u", (unsigned int)(unsigned char)sv->c.i);
            if (bt == VT_SHORT)
                return astr_fmt("%u", (unsigned int)(unsigned short)sv->c.i);
            if (bt == VT_INT)
                return astr_fmt("%u", (unsigned int)sv->c.i);
            return astr_fmt("%llu", (unsigned long long)sv->c.i);
        }
        {
            int bt = sv->type.t & VT_BTYPE;
            if (bt == VT_BYTE)
                return astr_fmt("%d", (int)(signed char)sv->c.i);
            if (bt == VT_SHORT)
                return astr_fmt("%d", (int)(short)sv->c.i);
            if (bt == VT_INT)
                return astr_fmt("%d", (int)sv->c.i);
            return astr_fmt("%lld", (long long)sv->c.i);
        }
    }
    if (v == VT_LOCAL) {
        long long delta = 0;
        LocalSlot *agg = find_enclosing_agg(sv->c.i, &delta);
        if (agg) {
            char *base = delta
                ? astr_fmt("(addr(%s:agg%d_%d) + %lld)", agg->name, agg->size, agg->align, delta)
                : astr_fmt("addr(%s:agg%d_%d)", agg->name, agg->size, agg->align);
            if (!(fr & VT_LVAL) || strcmp(ty, "struct") == 0)
                return base;
            int nat = astir_ty_nat_align(ty);
            int unal = astir_is_unaligned(sv, ty) || (nat > 1 && (agg->align < nat || (delta & (nat - 1)) != 0));
            char *res;
            if (is_fnptr_type(&sv->type) || is_func_type(&sv->type))
                res = astr_fmt("_addr_to_fn(%s(%s))", unal ? "ldu_u64" : "ld_u64", base);
            else
                res = astr_fmt("%s_%s(%s)", unal ? "ldu" : "ld", ty, base);
            tcc_free(base);
            return res;
        }
        if (fr & VT_LVAL) {
            LocalSlot *sc = find_enclosing_scalar(sv->c.i, &delta);
            if (sc && (delta != 0 || strcmp(ty, sc->ty) != 0)) {
                char *base = delta
                    ? astr_fmt("(addr(%s:%s) + %lld)", sc->name, sc->ty, delta)
                    : astr_fmt("addr(%s:%s)", sc->name, sc->ty);
                if (strcmp(ty, "struct") == 0)
                    return base;
                int nat = astir_ty_nat_align(ty);
                int unal = astir_is_unaligned(sv, ty) || (nat > 1 && (sc->align < nat || (delta & (nat - 1)) != 0));
                char *res;
                if (is_fnptr_type(&sv->type) || is_func_type(&sv->type))
                    res = astr_fmt("_addr_to_fn(%s(%s))", unal ? "ldu_u64" : "ld_u64", base);
                else
                    res = astr_fmt("%s_%s(%s)", unal ? "ldu" : "ld", ty, base);
                tcc_free(base);
                return res;
            }
            return astr_fmt("%s", lookup_slot(sv->c.i, ty));
        } else {
            LocalSlot *sc = find_enclosing_scalar(sv->c.i, &delta);
            if (sc && delta != 0)
                return astr_fmt("(addr(%s:%s) + %lld)", sc->name, sc->ty, delta);
            const char *sname = lookup_slot(sv->c.i, ty);
            const char *sty = lookup_slot_ty(sv->c.i, ty);
            int is_const = lookup_slot_is_const(sv->c.i);
            return astr_fmt(is_const ? "addr(%s:c_%s)" : "addr(%s:%s)", sname, sty);
        }
    }
    if (v == VT_LLOCAL) {
        const char *sname = lookup_slot(sv->c.i, "ptr");
        if (!(fr & VT_LVAL) || strcmp(ty, "struct") == 0)
            return astr_fmt("%s", sname);
        int unal = astir_is_unaligned(sv, ty);
        if (is_fnptr_type(&sv->type) || is_func_type(&sv->type))
            return astr_fmt("_addr_to_fn(%s(%s))", unal ? "ldu_u64" : "ld_u64", sname);
        return astr_fmt("%s_%s(%s)", unal ? "ldu" : "ld", ty, sname);
    }
    if (v == VT_CONST && (fr & VT_LVAL) && (fr & VT_SYM)) {
        /* Check if this is an anonymous float/double literal in read-only .data.ro/.rodata! */
        if (astir_is_float_ty(ty) && sv->sym->v >= SYM_FIRST_ANOM &&
            sv->sym->c > 0 && sv->sym->c < (int)(symtab_section->data_offset / sizeof(ElfW(Sym)))) {
            if (sv->sym->type.t & VT_STATIC) {
                ElfW(Sym) *esym = &symtab_section->data_sym[sv->sym->c];
                if (esym->st_shndx > 0 && esym->st_shndx < tcc_state->nb_sections) {
                    Section *sec = tcc_state->sections[esym->st_shndx];
                    unsigned long off = (unsigned long)(esym->st_value + sv->c.i);
                    if (sec && sec->data && !(sec->sh_flags & SHF_WRITE)) {
                        if (strcmp(ty, "f64") == 0 && off + 8 <= sec->data_offset) {
                            double d;
                            memcpy(&d, sec->data + off, 8);
                            return astir_fmt_float(d);
                        }
                        if (strcmp(ty, "f32") == 0 && off + 4 <= sec->data_offset) {
                            float f;
                            memcpy(&f, sec->data + off, 4);
                            return astir_fmt_float((double)f);
                        }
                    }
                }
            }
        }
        {
            char sbuf[256];
            const char *sname = astir_sym_ident(sv->sym, sbuf, sizeof(sbuf));
            if (sv->sym && is_func_type(&sv->sym->type))
                return astr_fmt("%s", sname);
            char *addr = sv->c.i ? astr_fmt("(%s + %lld)", sname, (long long)sv->c.i)
                                 : astr_fmt("%s", sname);
            if (strcmp(ty, "struct") == 0)
                return addr;
            int unal = astir_is_unaligned(sv, ty);
            char *res;
            if (is_fnptr_type(&sv->type) || is_func_type(&sv->type))
                res = astr_fmt("_addr_to_fn(%s(%s))", unal ? "ldu_u64" : "ld_u64", addr);
            else
                res = astr_fmt("%s_%s(%s)", unal ? "ldu" : "ld", ty, addr);
            tcc_free(addr);
            return res;
        }
    }
    if (v < VT_CONST && (fr & VT_LVAL)) {
        int unal = astir_is_unaligned(sv, ty);
        clear_reg_has_call(v);
        if (strcmp(ty, "struct") == 0)
            return astr_fmt("%s", get_reg_expr(v));
        if (is_fnptr_type(&sv->type) || is_func_type(&sv->type))
            return astr_fmt("_addr_to_fn(%s(%s))", unal ? "ldu_u64" : "ld_u64", get_reg_expr(v));
        return astr_fmt("%s_%s(%s)", unal ? "ldu" : "ld", ty, get_reg_expr(v));
    }
    if (v == VT_CMP) {
        int op = sv->cmp_op ? sv->cmp_op : (int)sv->c.i;
        int negated = (cmp_orig_op > 1 && op == (cmp_orig_op ^ 1));
        if (!cmp_expr)
            return astr_fmt("%d", negated ? 1 : 0);
        return astr_fmt("(%d if %s else %d)", negated ? 0 : 1, cmp_expr, negated ? 1 : 0);
    }
    return astr_fmt("0");
}

/* ---------- Semantic block markers (called from tccgen.c under TCC_TARGET_ASTIR) ---------- */

static int dead_block_depth = 0;

typedef struct {
    uint64_t v1;
    uint64_t v2;
    int is_unsigned;
    int idx;
} AstirSwCase;

typedef struct {
    int id;
    int body_open;
    int has_default;
    int dead;
    int nest;
    int has_cont;
    int has_label;
    int has_range;
    int use_linear;
    int next_idx;
    int def_idx;
    int dispatch_pos;
    int last_was_case_pos;
    char *expr_str;
    char expr_ty[16];
    AstirSwCase *cases;
    int ncases;
    int cases_cap;
    int *case_entry_pos;
    int n_entries;
    int entries_cap;
    AStrBuf all_cases;
} AstirSwCtx;

static AstirSwCtx sw_stk[32];
static int sw_sp = 0;
static int sw_seq = 0;
static int brk_stk[64];
static int brk_sp = 0;
static AStrBuf sw_pytop_out;

static void asb_insert(AStrBuf *sb, int pos, const char *s, int n)
{
    if (n <= 0 || pos < 0 || pos > sb->len)
        return;
    if (sb->len + n + 1 > sb->cap) {
        int nc = sb->cap ? sb->cap * 2 : 256;
        while (nc < sb->len + n + 1)
            nc *= 2;
        sb->data = tcc_realloc(sb->data, nc);
        sb->cap = nc;
    }
    memmove(sb->data + pos + n, sb->data + pos, sb->len - pos + 1);
    memcpy(sb->data + pos, s, n);
    sb->len += n;
}

ST_FUNC void astir_switch_begin(SValue *sv)
{
    if (nocode_wanted & ~0x20000000)
        return;
    if (sw_sp >= 32)
        tcc_error("astir: switch nesting too deep");
    AstirSwCtx *ctx = &sw_stk[sw_sp++];
    memset(ctx, 0, sizeof(*ctx));
    if (dead_block_depth > 0 || nocode_wanted) {
        ctx->dead = 1;
        dead_block_depth++;
        return;
    }
    ctx->id = ++sw_seq;
    ctx->def_idx = -1;
    ctx->last_was_case_pos = -1;
    ctx->use_linear = 0;
    if (brk_sp < 64)
        brk_stk[brk_sp++] = ctx->id;
    ctx->expr_str = sv_to_expr(sv, ctx->expr_ty, sizeof(ctx->expr_ty));
    flush_pending_calls_except(-1);
    ctx->dispatch_pos = func_body.len;
    asb_printf(&func_body, "  @WHILE_COND\n");
    asb_printf(&func_body, "  COND True\n");
    asb_printf(&func_body, "  @WHILE_BODY\n");
    ctx->all_cases.len = func_body.len; /* reuse to remember pre-case body start */
    ctx->body_open = 0;
}

static void astir_sw_record_entry(AstirSwCtx *ctx, int pos)
{
    if (ctx->n_entries >= ctx->entries_cap) {
        ctx->entries_cap = ctx->entries_cap ? ctx->entries_cap * 2 : 16;
        ctx->case_entry_pos = tcc_realloc(ctx->case_entry_pos, ctx->entries_cap * sizeof(int));
    }
    ctx->case_entry_pos[ctx->n_entries++] = pos;
}

ST_FUNC void astir_switch_case(uint64_t v1, uint64_t v2, int is_unsigned)
{
    if ((nocode_wanted & ~0x20000000) || sw_sp <= 0)
        return;
    AstirSwCtx *ctx = &sw_stk[sw_sp - 1];
    if (ctx->dead || dead_block_depth > 0)
        return;
    flush_pending_calls_except(-1);
    if (ctx->use_linear) {
        if (ctx->body_open) {
            asb_printf(&func_body, "  @IF_END\n");
            ctx->body_open = 0;
        }
        char mc[160];
        if (v1 == v2) {
            if (is_unsigned)
                snprintf(mc, sizeof(mc), "(_sw_%d == %llu)", ctx->id, (unsigned long long)v1);
            else
                snprintf(mc, sizeof(mc), "(_sw_%d == %lld)", ctx->id, (long long)v1);
        } else {
            if (is_unsigned)
                snprintf(mc, sizeof(mc), "((_sw_%d >= %llu) and (_sw_%d <= %llu))",
                         ctx->id, (unsigned long long)v1, ctx->id, (unsigned long long)v2);
            else
                snprintf(mc, sizeof(mc), "((_sw_%d >= %lld) and (_sw_%d <= %lld))",
                         ctx->id, (long long)v1, ctx->id, (long long)v2);
        }
        if (ctx->all_cases.len > 0)
            asb_append(&ctx->all_cases, " or ", 4);
        asb_append(&ctx->all_cases, mc, (int)strlen(mc));
        asb_printf(&func_body, "  @IF_BEGIN\n");
        asb_printf(&func_body, "  COND ((_sw_%d_m == 0) and %s)\n", ctx->id, mc);
        asb_printf(&func_body, "  @IF_THEN\n");
        asb_printf(&func_body, "  SET _sw_%d_m:i32 = 1\n", ctx->id);
        asb_printf(&func_body, "  @IF_END\n");
        asb_printf(&func_body, "  @IF_BEGIN\n");
        asb_printf(&func_body, "  COND (_sw_%d_m != 0)\n", ctx->id);
        asb_printf(&func_body, "  @IF_THEN\n");
        ctx->body_open = 1;
        return;
    }

    if (!ctx->body_open && ctx->next_idx == 0 && func_body.len > ctx->all_cases.len) {
        char pre[96];
        int plen = snprintf(pre, sizeof(pre), "  @IF_BEGIN\n  COND (_sw_%d_i < 0)\n  @IF_THEN\n", ctx->id);
        asb_insert(&func_body, ctx->all_cases.len, pre, plen);
        asb_printf(&func_body, "  @IF_END\n");
    }
    int idx;
    if (ctx->last_was_case_pos == func_body.len && ctx->next_idx > 0) {
        idx = ctx->next_idx - 1;
    } else {
        if (ctx->body_open) {
            asb_printf(&func_body, "  @IF_END\n");
            ctx->body_open = 0;
        }
        idx = ctx->next_idx++;
        asb_printf(&func_body, "  @IF_BEGIN\n");
        asb_printf(&func_body, "  COND (_sw_%d_i <= %d)\n", ctx->id, idx);
        asb_printf(&func_body, "  @IF_THEN\n");
        astir_sw_record_entry(ctx, func_body.len);
        ctx->body_open = 1;
        ctx->last_was_case_pos = func_body.len;
    }
    if (ctx->ncases >= ctx->cases_cap) {
        ctx->cases_cap = ctx->cases_cap ? ctx->cases_cap * 2 : 16;
        ctx->cases = tcc_realloc(ctx->cases, ctx->cases_cap * sizeof(AstirSwCase));
    }
    ctx->cases[ctx->ncases].v1 = v1;
    ctx->cases[ctx->ncases].v2 = v2;
    ctx->cases[ctx->ncases].is_unsigned = is_unsigned;
    ctx->cases[ctx->ncases].idx = idx;
    ctx->ncases++;
    if (v1 != v2)
        ctx->has_range = 1;
}

ST_FUNC void astir_switch_default(void)
{
    if ((nocode_wanted & ~0x20000000) || sw_sp <= 0)
        return;
    AstirSwCtx *ctx = &sw_stk[sw_sp - 1];
    if (ctx->dead || dead_block_depth > 0)
        return;
    flush_pending_calls_except(-1);
    ctx->has_default = 1;
    if (ctx->use_linear) {
        if (ctx->body_open) {
            asb_printf(&func_body, "  @IF_END\n");
            ctx->body_open = 0;
        }
        asb_printf(&func_body, "  @IF_BEGIN\n");
        asb_printf(&func_body, "  COND ((_sw_%d_m == 0) and (_sw_%d_def != 0))\n", ctx->id, ctx->id);
        asb_printf(&func_body, "  @IF_THEN\n");
        asb_printf(&func_body, "  SET _sw_%d_m:i32 = 1\n", ctx->id);
        asb_printf(&func_body, "  @IF_END\n");
        asb_printf(&func_body, "  @IF_BEGIN\n");
        asb_printf(&func_body, "  COND (_sw_%d_m != 0)\n", ctx->id);
        asb_printf(&func_body, "  @IF_THEN\n");
        ctx->body_open = 1;
        return;
    }

    if (!ctx->body_open && ctx->next_idx == 0 && func_body.len > ctx->all_cases.len) {
        char pre[96];
        int plen = snprintf(pre, sizeof(pre), "  @IF_BEGIN\n  COND (_sw_%d_i < 0)\n  @IF_THEN\n", ctx->id);
        asb_insert(&func_body, ctx->all_cases.len, pre, plen);
        asb_printf(&func_body, "  @IF_END\n");
    }
    if (ctx->last_was_case_pos == func_body.len && ctx->next_idx > 0) {
        ctx->def_idx = ctx->next_idx - 1;
    } else {
        if (ctx->body_open) {
            asb_printf(&func_body, "  @IF_END\n");
            ctx->body_open = 0;
        }
        int idx = ctx->next_idx++;
        ctx->def_idx = idx;
        asb_printf(&func_body, "  @IF_BEGIN\n");
        asb_printf(&func_body, "  COND (_sw_%d_i <= %d)\n", ctx->id, idx);
        asb_printf(&func_body, "  @IF_THEN\n");
        astir_sw_record_entry(ctx, func_body.len);
        ctx->body_open = 1;
        ctx->last_was_case_pos = func_body.len;
    }
}

ST_FUNC void astir_switch_end(void)
{
    if ((nocode_wanted & ~0x20000000) || sw_sp <= 0)
        return;
    AstirSwCtx ctx = sw_stk[--sw_sp];
    if (ctx.dead) {
        if (dead_block_depth > 0)
            dead_block_depth--;
        return;
    }
    if (brk_sp > 0)
        brk_sp--;
    flush_pending_calls_except(-1);
    if (!ctx.body_open && ctx.next_idx == 0 && func_body.len > ctx.all_cases.len) {
        char pre[96];
        int plen = snprintf(pre, sizeof(pre), "  @IF_BEGIN\n  COND (_sw_%d_i < 0)\n  @IF_THEN\n", ctx.id);
        asb_insert(&func_body, ctx.all_cases.len, pre, plen);
        asb_printf(&func_body, "  @IF_END\n");
    }
    if (ctx.body_open)
        asb_printf(&func_body, "  @IF_END\n");
    asb_printf(&func_body, "  @BREAK\n");
    asb_printf(&func_body, "  @WHILE_END\n");

    if (ctx.has_cont) {
        if (brk_sp > 0 && brk_stk[brk_sp - 1] > 0) {
            asb_printf(&func_body, "  @IF_BEGIN\n");
            asb_printf(&func_body, "  COND (_sw_%d_c != 0)\n", ctx.id);
            asb_printf(&func_body, "  @IF_THEN\n");
            asb_printf(&func_body, "  SET _sw_%d_c:i32 = 1\n", brk_stk[brk_sp - 1]);
            asb_printf(&func_body, "  @BREAK\n");
            asb_printf(&func_body, "  @IF_END\n");
        } else {
            asb_printf(&func_body, "  @IF_BEGIN\n");
            asb_printf(&func_body, "  COND (_sw_%d_c != 0)\n", ctx.id);
            asb_printf(&func_body, "  @IF_THEN\n");
            asb_printf(&func_body, "  @CONTINUE\n");
            asb_printf(&func_body, "  @IF_END\n");
        }
    }

    if (!ctx.use_linear && ctx.has_label) {
        char set0[64];
        int nlen = snprintf(set0, sizeof(set0), "  SET _sw_%d_i:i32 = 0\n", ctx.id);
        int k;
        for (k = ctx.n_entries - 1; k >= 0; k--)
            asb_insert(&func_body, ctx.case_entry_pos[k], set0, nlen);
    }

    AStrBuf hdr = {0};
    if (ctx.use_linear) {
        asb_printf(&hdr, "  SET _sw_%d:%s = %s\n", ctx.id, ctx.expr_ty, ctx.expr_str);
        asb_printf(&hdr, "  SET _sw_%d_m:i32 = 0\n", ctx.id);
        if (ctx.has_default) {
            if (ctx.all_cases.len > 0)
                asb_printf(&hdr, "  SET _sw_%d_def:i32 = (0 if (%s) else 1)\n", ctx.id, ctx.all_cases.data);
            else
                asb_printf(&hdr, "  SET _sw_%d_def:i32 = 1\n", ctx.id);
        }
    } else {
        int def_idx = (ctx.def_idx >= 0) ? ctx.def_idx : ctx.next_idx;
        int n_single = 0, k;
        for (k = 0; k < ctx.ncases; k++)
            if (ctx.cases[k].v1 == ctx.cases[k].v2)
                n_single++;
        if (n_single > 0) {
            int first = 1;
            asb_printf(&sw_pytop_out, "PYTOP ~_SWT_%d = {", ctx.id);
            for (k = 0; k < ctx.ncases; k++) {
                if (ctx.cases[k].v1 != ctx.cases[k].v2)
                    continue;
                if (!first)
                    asb_append(&sw_pytop_out, ", ", 2);
                if (ctx.cases[k].is_unsigned)
                    asb_printf(&sw_pytop_out, "%llu: %d", (unsigned long long)ctx.cases[k].v1, ctx.cases[k].idx);
                else
                    asb_printf(&sw_pytop_out, "%lld: %d", (long long)ctx.cases[k].v1, ctx.cases[k].idx);
                first = 0;
            }
            asb_append(&sw_pytop_out, "}\n", 2);
        }
        if (!ctx.has_range && n_single > 0) {
            asb_printf(&hdr, "  SET _sw_%d_i:i32 = ~_SWT_%d.get(%s, %d)\n",
                       ctx.id, ctx.id, ctx.expr_str, def_idx);
        } else if (!ctx.has_range) {
            asb_printf(&hdr, "  SET _sw_%d:%s = %s\n", ctx.id, ctx.expr_ty, ctx.expr_str);
            asb_printf(&hdr, "  SET _sw_%d_i:i32 = %d\n", ctx.id, def_idx);
        } else {
            asb_printf(&hdr, "  SET _sw_%d:%s = %s\n", ctx.id, ctx.expr_ty, ctx.expr_str);
            if (n_single > 0)
                asb_printf(&hdr, "  SET _sw_%d_i:i32 = ~_SWT_%d.get(_sw_%d, %d)\n",
                           ctx.id, ctx.id, ctx.id, def_idx);
            else
                asb_printf(&hdr, "  SET _sw_%d_i:i32 = %d\n", ctx.id, def_idx);
            for (k = 0; k < ctx.ncases; k++) {
                if (ctx.cases[k].v1 == ctx.cases[k].v2)
                    continue;
                asb_printf(&hdr, "  @IF_BEGIN\n");
                if (ctx.cases[k].is_unsigned)
                    asb_printf(&hdr, "  COND ((_sw_%d >= %llu) and (_sw_%d <= %llu))\n",
                               ctx.id, (unsigned long long)ctx.cases[k].v1,
                               ctx.id, (unsigned long long)ctx.cases[k].v2);
                else
                    asb_printf(&hdr, "  COND ((_sw_%d >= %lld) and (_sw_%d <= %lld))\n",
                               ctx.id, (long long)ctx.cases[k].v1,
                               ctx.id, (long long)ctx.cases[k].v2);
                asb_printf(&hdr, "  @IF_THEN\n");
                asb_printf(&hdr, "  SET _sw_%d_i:i32 = %d\n", ctx.id, ctx.cases[k].idx);
                asb_printf(&hdr, "  @IF_END\n");
            }
        }
    }
    if (ctx.has_cont)
        asb_printf(&hdr, "  SET _sw_%d_c:i32 = 0\n", ctx.id);
    asb_insert(&func_body, ctx.dispatch_pos, hdr.data, hdr.len);
    tcc_free(hdr.data);
    tcc_free(ctx.expr_str);
    tcc_free(ctx.cases);
    tcc_free(ctx.case_entry_pos);
    tcc_free(ctx.all_cases.data);
}

ST_FUNC void astir_mark(const char *tag)
{
    int is_loop_begin = (strcmp(tag, "WHILE_BEGIN") == 0 || strcmp(tag, "WHILE_COND") == 0 ||
                         strcmp(tag, "FOR_BEGIN") == 0 || strcmp(tag, "FOR_COND") == 0 ||
                         strcmp(tag, "DO_BEGIN") == 0);
    int is_loop_end = (strcmp(tag, "WHILE_END") == 0 || strcmp(tag, "FOR_END") == 0 ||
                       strcmp(tag, "DO_END") == 0);
    int is_begin = is_loop_begin || (strcmp(tag, "IF_BEGIN") == 0 || strcmp(tag, "IF_COND") == 0);
    int is_end = is_loop_end || (strcmp(tag, "IF_END") == 0);
    if (nocode_wanted & ~0x20000000)
        return;
    if (dead_block_depth > 0) {
        if (is_begin)
            dead_block_depth++;
        else if (is_end)
            dead_block_depth--;
        return;
    }
    if (nocode_wanted) {
        if (is_begin) {
            dead_block_depth++;
            return;
        }
        if (strcmp(tag, "BREAK") == 0 || strcmp(tag, "CONTINUE") == 0 ||
            strcmp(tag, "RETURN_VAL") == 0 || strcmp(tag, "RETURN_VOID") == 0)
            return;
    }
    if (is_begin && sw_sp > 0 && !sw_stk[sw_sp - 1].dead)
        sw_stk[sw_sp - 1].nest++;
    else if (is_end && sw_sp > 0 && !sw_stk[sw_sp - 1].dead && sw_stk[sw_sp - 1].nest > 0)
        sw_stk[sw_sp - 1].nest--;
    if (is_loop_begin && brk_sp < 64)
        brk_stk[brk_sp++] = 0;
    else if (is_loop_end && brk_sp > 0)
        brk_sp--;
    if (strcmp(tag, "CONTINUE") == 0 && brk_sp > 0 && brk_stk[brk_sp - 1] > 0) {
        int bi = brk_sp - 1;
        while (bi >= 0 && brk_stk[bi] > 0) {
            int sid = brk_stk[bi];
            int si;
            for (si = sw_sp - 1; si >= 0; si--) {
                if (sw_stk[si].id == sid) {
                    sw_stk[si].has_cont = 1;
                    break;
                }
            }
            bi--;
        }
        flush_pending_calls_except(-1);
        asb_printf(&func_body, "  SET _sw_%d_c:i32 = 1\n", brk_stk[brk_sp - 1]);
        asb_printf(&func_body, "  @BREAK\n");
        return;
    }
    if (strcmp(tag, "RETURN_VAL") == 0) {
        int r = astir_is_float_ty(cur_func_ret_ty) ? REG_FRET : REG_IRET;
        clear_reg_has_call(r);
        flush_pending_calls_except(r);
        asb_printf(&func_body, "  RETURN %s\n", get_reg_expr(r));
        return;
    }
    if (strcmp(tag, "RETURN_VOID") == 0) {
        flush_pending_calls_except(-1);
        asb_printf(&func_body, "  RETURN\n");
        return;
    }
    flush_pending_calls_except(-1);
    asb_printf(&func_body, "  @%s\n", tag);
}

ST_FUNC void astir_emit_goto(const char *name)
{
    if (nocode_wanted || dead_block_depth > 0)
        return;
    flush_pending_calls_except(-1);
    asb_printf(&func_body, "  @GOTO %s\n", name);
}

ST_FUNC void astir_emit_label(const char *name)
{
    if ((nocode_wanted & ~0x20000000) || dead_block_depth > 0)
        return;
    flush_pending_calls_except(-1);
    if (sw_sp > 0 && !sw_stk[sw_sp - 1].dead && sw_stk[sw_sp - 1].nest == 0 && sw_stk[sw_sp - 1].body_open) {
        AstirSwCtx *ctx = &sw_stk[sw_sp - 1];
        ctx->has_label = 1;
        ctx->last_was_case_pos = -1;
        asb_printf(&func_body, "  @IF_END\n");
        asb_printf(&func_body, "  @LABEL %s\n", name);
        asb_printf(&func_body, "  @IF_BEGIN\n");
        if (ctx->use_linear)
            asb_printf(&func_body, "  COND (_sw_%d_m != 0)\n", ctx->id);
        else
            asb_printf(&func_body, "  COND (_sw_%d_i <= %d)\n", ctx->id, ctx->next_idx > 0 ? ctx->next_idx - 1 : -1);
        asb_printf(&func_body, "  @IF_THEN\n");
        return;
    }
    asb_printf(&func_body, "  @LABEL %s\n", name);
}

/* ---------- TCC codegen hooks ---------- */

static int fake_jmp_id = 1;
ST_FUNC void gsym_addr(int t, int a) { (void)t; (void)a; ind++; }
ST_FUNC int gjmp(int t) { (void)t; return ++fake_jmp_id; }
ST_FUNC void gjmp_addr(int a) { (void)a; }
ST_FUNC int gjmp_append(int n, int t) { (void)t; return n ? n : ++fake_jmp_id; }

static const char *cmp_op_str(int op, int invert)
{
    switch (op) {
    case TOK_EQ:  return invert ? "!=" : "==";
    case TOK_NE:  return invert ? "==" : "!=";
    case TOK_LT:  return invert ? ">=" : "<";
    case TOK_LE:  return invert ? ">"  : "<=";
    case TOK_GT:  return invert ? "<=" : ">";
    case TOK_GE:  return invert ? "<"  : ">=";
    case TOK_ULT: return invert ? ">=" : "<";
    case TOK_ULE: return invert ? ">"  : "<=";
    case TOK_UGT: return invert ? "<=" : ">";
    case TOK_UGE: return invert ? "<"  : ">=";
    default:      return invert ? "==" : "!=";
    }
}

static char *astir_cmp_cond_expr(int cmp_op)
{
    int negated = (cmp_orig_op > 1 && cmp_op == (cmp_orig_op ^ 1));
    if (!cmp_expr)
        return astr_fmt("%d", negated ? 1 : 0);
    if (negated)
        return astr_fmt("(not %s)", cmp_expr);
    return astr_fmt("%s", cmp_expr);
}

static char *astir_sv_to_bool_cond(SValue *sv)
{
    int v = sv->r & VT_VALMASK;
    if (v == VT_CMP)
        return astir_cmp_cond_expr(sv->cmp_op);
    {
        char ty[16];
        char *e = sv_to_expr(sv, ty, sizeof(ty));
        char *res;
        if (is_fnptr_type(&sv->type) || is_func_type(&sv->type))
            res = astr_fmt("bool(%s)", e);
        else
            res = astr_fmt("(%s != 0)", e);
        tcc_free(e);
        return res;
    }
}

ST_FUNC void astir_emit_const_cond(int val)
{
    flush_pending_calls_except(-1);
    asb_printf(&func_body, "  COND %d\n", val ? 1 : 0);
}

ST_FUNC int astir_landor_begin(int is_and)
{
    int lid = tmp_seq++;
    asb_printf(&func_body, "  SET _l%d:i32 = %d\n", lid, is_and ? 0 : 1);
    return lid;
}

ST_FUNC void astir_landor_step(int lid, int is_and)
{
    char *cond = astir_sv_to_bool_cond(vtop);
    (void)lid;
    vtop--;
    flush_pending_calls_except(-1);
    asb_printf(&func_body, "  @IF_COND\n");
    if (is_and)
        asb_printf(&func_body, "  COND %s\n", cond);
    else
        asb_printf(&func_body, "  COND (not %s)\n", cond);
    asb_printf(&func_body, "  @IF_THEN\n");
    tcc_free(cond);
}

ST_FUNC void astir_landor_finish_op(int lid)
{
    char *cond = astir_sv_to_bool_cond(vtop);
    vtop--;
    flush_pending_calls_except(-1);
    asb_printf(&func_body, "  SET _l%d:i32 = (1 if %s else 0)\n", lid, cond);
    tcc_free(cond);
}

ST_FUNC void astir_landor_set_const(int lid, int val)
{
    flush_pending_calls_except(-1);
    asb_printf(&func_body, "  SET _l%d:i32 = %d\n", lid, val ? 1 : 0);
}

ST_FUNC void astir_landor_end(int lid, int nest)
{
    int i, r;
    flush_pending_calls_except(-1);
    for (i = 0; i < nest; i++)
        asb_printf(&func_body, "  @IF_END\n");
    r = get_reg(RC_INT);
    set_reg(r, astr_fmt("_l%d", lid), "i32", 0);
    vset(&int_type, r, 0);
}

ST_FUNC int astir_cond_begin(int gnu_omitted, SValue *out_sv)
{
    int qid = tmp_seq++;
    if (gnu_omitted) {
        char ty[16];
        char *e = sv_to_expr(vtop, ty, sizeof(ty));
        int is_fn = is_fnptr_type(&vtop->type) || is_func_type(&vtop->type);
        *out_sv = *vtop;
        if ((out_sv->type.t & VT_BTYPE) == VT_FUNC)
            mk_pointer(&out_sv->type);
        vtop--;
        flush_pending_calls_except(-1);
        asb_printf(&func_body, "  SET _q%d:%s = %s\n", qid, ty, e);
        tcc_free(e);
        asb_printf(&func_body, "  @IF_COND\n");
        if (is_fn)
            asb_printf(&func_body, "  COND (not bool(_q%d))\n", qid);
        else
            asb_printf(&func_body, "  COND (_q%d == 0)\n", qid);
        asb_printf(&func_body, "  @IF_THEN\n");
    } else {
        char *cond = astir_sv_to_bool_cond(vtop);
        vtop--;
        flush_pending_calls_except(-1);
        asb_printf(&func_body, "  @IF_COND\n");
        asb_printf(&func_body, "  COND %s\n", cond);
        asb_printf(&func_body, "  @IF_THEN\n");
        tcc_free(cond);
    }
    return qid;
}

ST_FUNC void astir_cond_then_done(int qid, SValue *out_sv)
{
    *out_sv = *vtop;
    if ((vtop->type.t & VT_BTYPE) == VT_STRUCT) {
        mk_pointer(&vtop->type);
        gaddrof();
    }
    if ((vtop->type.t & VT_BTYPE) != VT_VOID) {
        char ty[16];
        char *e = sv_to_expr(vtop, ty, sizeof(ty));
        flush_pending_calls_except(-1);
        asb_printf(&func_body, "  SET _q%d:%s = %s\n", qid, ty, e);
        tcc_free(e);
    } else {
        flush_pending_calls_except(-1);
    }
    vtop--;
    asb_printf(&func_body, "  @IF_ELSE\n");
}

ST_FUNC void astir_cond_else_done(int qid, CType *type, int islv)
{
    if (islv) {
        mk_pointer(&vtop->type);
        gaddrof();
    }
    if ((type->t & VT_BTYPE) != VT_VOID) {
        char ty[16];
        char *e = sv_to_expr(vtop, ty, sizeof(ty));
        flush_pending_calls_except(-1);
        asb_printf(&func_body, "  SET _q%d:%s = %s\n", qid, ty, e);
        tcc_free(e);
    } else {
        flush_pending_calls_except(-1);
    }
    vtop--;
    asb_printf(&func_body, "  @IF_END\n");
}

ST_FUNC void astir_cond_end(int qid, CType *type, int islv)
{
    if ((type->t & VT_BTYPE) == VT_VOID) {
        vset(type, VT_CONST, 0);
        return;
    }
    if (islv) {
        CType pt = *type;
        int r;
        mk_pointer(&pt);
        r = get_reg(RC_INT);
        set_reg(r, astr_fmt("_q%d", qid), "ptr", 0);
        vset(&pt, r, 0);
        indir();
        return;
    }
    {
        const char *ty = astir_ty(type);
        int is_fp = astir_is_float_ty(ty);
        int r = get_reg(is_fp ? RC_FLOAT : RC_INT);
        if (strcmp(ty, "bool") == 0)
            set_reg(r, astr_fmt("(1 if _q%d else 0)", qid), "bool", 0);
        else if (strcmp(ty, "ptr") == 0 || is_fnptr_type(type) || is_func_type(type))
            set_reg(r, astr_fmt("_q%d", qid), ty, 0);
        else
            set_reg(r, astr_fmt("%s(_q%d)", ty, qid), ty, 0);
        vset(type, r, 0);
    }
}

ST_FUNC int gjmp_cond(int op, int t)
{
    char *ce;
    (void)op; (void)t;
    ce = astir_cmp_cond_expr(vtop->cmp_op);
    flush_pending_calls_except(-1);
    asb_printf(&func_body, "  COND %s\n", ce);
    tcc_free(ce);
    return ++fake_jmp_id;
}

ST_FUNC int gtst(int inv, int t)
{
    int v = vtop->r & VT_VALMASK;
    (void)t;
    if (v == VT_CMP) {
        /* inv == 1 means jump if false (if/while/for); inv == 0 means jump if true (do-while).
         * cmp_expr was built for the original C comparison, which IS the true condition! */
        asb_printf(&func_body, "  COND %s\n", cmp_expr ? cmp_expr : "1");
    } else if (v == VT_JMP || v == VT_JMPI) {
        asb_printf(&func_body, "  COND %s\n", cmp_expr ? cmp_expr : "1");
    } else {
        char ty[16];
        char *e = sv_to_expr(vtop, ty, sizeof(ty));
        if (is_fnptr_type(&vtop->type) || is_func_type(&vtop->type))
            asb_printf(&func_body, "  COND bool(%s)\n", e);
        else
            asb_printf(&func_body, "  COND (%s != 0)\n", e);
        tcc_free(e);
    }
    (void)inv;
    vtop--;
    return ++fake_jmp_id;
}

ST_FUNC void load(int r, SValue *sv)
{
    int hc = ((sv->r & VT_VALMASK) < VT_CONST) ? get_reg_has_call(sv->r & VT_VALMASK) : 0;
    char ty[16];
    char *e = sv_to_expr(sv, ty, sizeof(ty));
    set_reg(r, e, ty, hc);
}

/* Check if expression e is a single balanced call `pfx(...)` covering the whole string. */
static int astir_is_whole_call(const char *e, const char *pfx)
{
    size_t plen = strlen(pfx);
    const char *p;
    int depth = 0;
    if (strncmp(e, pfx, plen) != 0 || e[plen] != '(')
        return 0;
    for (p = e + plen; *p; p++) {
        if (*p == '(') depth++;
        else if (*p == ')') {
            depth--;
            if (depth == 0)
                return p[1] == '\0';
        } else if (*p == '\'' || *p == '"') {
            char q = *p++;
            while (*p && *p != q) {
                if (*p == '\\' && p[1]) p++;
                p++;
            }
            if (!*p) return 0;
        }
    }
    return 0;
}

/* Return canonical ASTIR type if e is already a whole-expression cast or typed load. */
static const char *astir_expr_known_ty(const char *e)
{
    static const char *const tys[] = {
        "i8", "u8", "i16", "u16", "i32", "u32", "i64", "u64", "ptr", "f32", "f64"
    };
    int i;
    char buf[16];
    if (!e || !e[0]) return NULL;
    for (i = 0; i < (int)(sizeof(tys) / sizeof(tys[0])); i++) {
        if (astir_is_whole_call(e, tys[i]))
            return tys[i];
        snprintf(buf, sizeof(buf), "ld_%s", tys[i]);
        if (astir_is_whole_call(e, buf))
            return tys[i];
        snprintf(buf, sizeof(buf), "ldu_%s", tys[i]);
        if (astir_is_whole_call(e, buf))
            return tys[i];
    }
    /* Bare identifier matching a known non-param, non-agg, non-_tmp local slot */
    if ((e[0] >= 'a' && e[0] <= 'z') || (e[0] >= 'A' && e[0] <= 'Z') || e[0] == '_') {
        const char *p = e + 1;
        while ((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') ||
               (*p >= '0' && *p <= '9') || *p == '_')
            p++;
        if (*p == '\0' && strncmp(e, "_tmp", 4) != 0) {
            for (i = 0; i < nb_cur_locals; i++) {
                if (!cur_locals[i].is_param && !cur_locals[i].is_agg &&
                    strcmp(cur_locals[i].name, e) == 0) {
                    if (strcmp(cur_locals[i].ty, "f32") == 0 && TCC_FAST_FLOAT(tcc_state))
                        return "f64";
                    return cur_locals[i].ty;
                }
            }
        }
    }
    return NULL;
}

/* True if every value of src_ty is already an exact valid value of dst_ty in Python. */
static int astir_ty_subset(const char *src_ty, const char *dst_ty)
{
    if (!src_ty || !dst_ty) return 0;
    if (strcmp(src_ty, dst_ty) == 0) return 1;
    if (strcmp(src_ty, "bool") == 0)
        return strcmp(dst_ty, "i8") == 0 || strcmp(dst_ty, "u8") == 0 ||
               strcmp(dst_ty, "i16") == 0 || strcmp(dst_ty, "u16") == 0 ||
               strcmp(dst_ty, "i32") == 0 || strcmp(dst_ty, "u32") == 0 ||
               strcmp(dst_ty, "i64") == 0 || strcmp(dst_ty, "u64") == 0 ||
               strcmp(dst_ty, "ptr") == 0;
    if ((strcmp(src_ty, "u64") == 0 && strcmp(dst_ty, "ptr") == 0) ||
        (strcmp(src_ty, "ptr") == 0 && strcmp(dst_ty, "u64") == 0))
        return 1;
    if (strcmp(dst_ty, "i16") == 0)
        return strcmp(src_ty, "i8") == 0 || strcmp(src_ty, "u8") == 0;
    if (strcmp(dst_ty, "u16") == 0)
        return strcmp(src_ty, "u8") == 0;
    if (strcmp(dst_ty, "i32") == 0)
        return strcmp(src_ty, "i8") == 0 || strcmp(src_ty, "u8") == 0 ||
               strcmp(src_ty, "i16") == 0 || strcmp(src_ty, "u16") == 0;
    if (strcmp(dst_ty, "u32") == 0)
        return strcmp(src_ty, "u8") == 0 || strcmp(src_ty, "u16") == 0;
    if (strcmp(dst_ty, "i64") == 0)
        return strcmp(src_ty, "i8") == 0 || strcmp(src_ty, "u8") == 0 ||
               strcmp(src_ty, "i16") == 0 || strcmp(src_ty, "u16") == 0 ||
               strcmp(src_ty, "i32") == 0 || strcmp(src_ty, "u32") == 0;
    if (strcmp(dst_ty, "u64") == 0 || strcmp(dst_ty, "ptr") == 0)
        return strcmp(src_ty, "u8") == 0 || strcmp(src_ty, "u16") == 0 ||
               strcmp(src_ty, "u32") == 0;
    return 0;
}

/* True if e is a plain decimal integer literal whose value fits in dst_ty. */
static int astir_lit_fits_ty(const char *e, const char *dst_ty)
{
    const char *p = e;
    int neg = 0;
    unsigned long long uv = 0;
    if (!e || !e[0] || !dst_ty) return 0;
    if (strcmp(dst_ty, "f32") == 0 || strcmp(dst_ty, "f64") == 0 || strcmp(dst_ty, "bool") == 0)
        return 0;
    if (*p == '-') { neg = 1; p++; }
    if (!(*p >= '0' && *p <= '9')) return 0;
    while (*p) {
        unsigned int d;
        if (!(*p >= '0' && *p <= '9')) return 0;
        d = (unsigned int)(*p - '0');
        if (uv > (18446744073709551615ULL - d) / 10ULL)
            return 0;
        uv = uv * 10ULL + d;
        p++;
    }
    if (strcmp(dst_ty, "i8") == 0)  return neg ? uv <= 128ULL : uv <= 127ULL;
    if (strcmp(dst_ty, "u8") == 0)  return !neg && uv <= 255ULL;
    if (strcmp(dst_ty, "i16") == 0) return neg ? uv <= 32768ULL : uv <= 32767ULL;
    if (strcmp(dst_ty, "u16") == 0) return !neg && uv <= 65535ULL;
    if (strcmp(dst_ty, "i32") == 0) return neg ? uv <= 2147483648ULL : uv <= 2147483647ULL;
    if (strcmp(dst_ty, "u32") == 0) return !neg && uv <= 4294967295ULL;
    if (strcmp(dst_ty, "i64") == 0) return neg ? uv <= 9223372036854775808ULL : uv <= 9223372036854775807ULL;
    if (strcmp(dst_ty, "u64") == 0 || strcmp(dst_ty, "ptr") == 0) return !neg;
    return 0;
}

static int astir_expr_needs_wrap(const char *ty, const char *e)
{
    const char *kty;
    if (!ty || !e) return 1;
    if (astir_lit_fits_ty(e, ty)) return 0;
    kty = astir_expr_known_ty(e);
    if (kty && astir_ty_subset(kty, ty)) return 0;
    return 1;
}

static char *astir_wrap_expr(const char *ty, const char *e)
{
    if (!astir_expr_needs_wrap(ty, e))
        return astr_fmt("%s", e);
    return astr_fmt("%s(%s)", ty, e);
}

ST_FUNC void store(int r, SValue *sv)
{
    int fr = sv->r;
    if (nocode_wanted)
        return;
    int v = fr & VT_VALMASK;
    const char *ty = astir_ty(&sv->type);
    int r_has_call = get_reg_has_call(r);
    clear_reg_has_call(r);
    flush_pending_calls_except(r);
    long long sc_delta = 0;
    LocalSlot *sc_pun = (v == VT_LOCAL && find_enclosing_agg(sv->c.i, NULL) == NULL)
        ? find_enclosing_scalar(sv->c.i, &sc_delta) : NULL;
    int is_scalar_pun = (sc_pun && (sc_delta != 0 || (strcmp(ty, sc_pun->ty) != 0 && strcmp(ty, "struct") != 0)));
    if (v != VT_LOCAL || find_enclosing_agg(sv->c.i, NULL) != NULL || is_scalar_pun) {
        if (r_has_call && r >= 0 && r < NB_REGS) {
            char tmp_name[32];
            const char *rty = reg_ty[r];
            snprintf(tmp_name, sizeof(tmp_name), "_s%d", tmp_seq++);
            asb_printf(&func_body, "  SET %s:%s = %s\n", tmp_name, rty, get_reg_expr(r));
            set_reg(r, astr_fmt("%s", tmp_name), rty, 0);
        }
        snapshot_memory_regs(-1);
    }
    const char *val = get_reg_expr(r);

    if (v == VT_LOCAL) {
        long long delta = 0;
        LocalSlot *agg = find_enclosing_agg(sv->c.i, &delta);
        if (agg) {
            int nat = astir_ty_nat_align(ty);
            int unal = astir_is_unaligned(sv, ty) || (nat > 1 && (agg->align < nat || (delta & (nat - 1)) != 0));
            const char *pfx = unal ? "u:" : "";
            char *base = delta
                ? astr_fmt("(addr(%s:agg%d_%d) + %lld)", agg->name, agg->size, agg->align, delta)
                : astr_fmt("addr(%s:agg%d_%d)", agg->name, agg->size, agg->align);
            if (is_fnptr_type(&sv->type))
                asb_printf(&func_body, "  STORE %su64 [%s] = _fn_to_addr(%s)\n", pfx, base, val);
            else
                asb_printf(&func_body, "  STORE %s%s [%s] = %s\n", pfx, ty, base, val);
            tcc_free(base);
        } else if (is_scalar_pun) {
            int nat = astir_ty_nat_align(ty);
            int unal = astir_is_unaligned(sv, ty) || (nat > 1 && (sc_pun->align < nat || (sc_delta & (nat - 1)) != 0));
            const char *pfx = unal ? "u:" : "";
            char *base = sc_delta
                ? astr_fmt("(addr(%s:%s) + %lld)", sc_pun->name, sc_pun->ty, sc_delta)
                : astr_fmt("addr(%s:%s)", sc_pun->name, sc_pun->ty);
            if (is_fnptr_type(&sv->type))
                asb_printf(&func_body, "  STORE %su64 [%s] = _fn_to_addr(%s)\n", pfx, base, val);
            else
                asb_printf(&func_body, "  STORE %s%s [%s] = %s\n", pfx, ty, base, val);
            tcc_free(base);
        } else {
            const char *name = lookup_slot(sv->c.i, ty);
            snapshot_dependent_regs(name, r);
            if (strcmp(ty, "bool") == 0)
                asb_printf(&func_body, "  SET %s:%s = (1 if ((%s) != 0) else 0)\n", name, ty, val);
            else if (strcmp(ty, "f32") == 0 && TCC_FAST_FLOAT(tcc_state))
                asb_printf(&func_body, "  SET %s:%s = %s\n", name, ty, val);
            else if ((strcmp(ty, "i8") == 0 || strcmp(ty, "u8") == 0 ||
                      strcmp(ty, "i16") == 0 || strcmp(ty, "u16") == 0 ||
                      strcmp(ty, "i32") == 0 || strcmp(ty, "u32") == 0 ||
                      strcmp(ty, "i64") == 0 || strcmp(ty, "u64") == 0 ||
                      strcmp(ty, "f32") == 0 || strcmp(ty, "f64") == 0) &&
                     astir_expr_needs_wrap(ty, val))
                asb_printf(&func_body, "  SET %s:%s = %s(%s)\n", name, ty, ty, val);
            else
                asb_printf(&func_body, "  SET %s:%s = %s\n", name, ty, val);
            set_reg(r, astr_fmt("%s", name), ty, 0);
        }
    } else if (v == VT_LLOCAL) {
        int unal = astir_is_unaligned(sv, ty);
        const char *pfx = unal ? "u:" : "";
        const char *sname = lookup_slot(sv->c.i, "ptr");
        if (is_fnptr_type(&sv->type))
            asb_printf(&func_body, "  STORE %su64 [%s] = _fn_to_addr(%s)\n", pfx, sname, val);
        else
            asb_printf(&func_body, "  STORE %s%s [%s] = %s\n", pfx, ty, sname, val);
    } else if (v == VT_CONST && (fr & VT_SYM)) {
        int unal = astir_is_unaligned(sv, ty);
        const char *pfx = unal ? "u:" : "";
        char sbuf[256];
        const char *name = astir_sym_ident(sv->sym, sbuf, sizeof(sbuf));
        char *addr = sv->c.i ? astr_fmt("(%s + %lld)", name, (long long)sv->c.i)
                             : astr_fmt("%s", name);
        if (is_fnptr_type(&sv->type))
            asb_printf(&func_body, "  STORE %su64 [%s] = _fn_to_addr(%s)\n", pfx, addr, val);
        else
            asb_printf(&func_body, "  STORE %s%s [%s] = %s\n", pfx, ty, addr, val);
        tcc_free(addr);
    } else if (v < VT_CONST) {
        int unal = astir_is_unaligned(sv, ty);
        const char *pfx = unal ? "u:" : "";
        if (is_fnptr_type(&sv->type))
            asb_printf(&func_body, "  STORE %su64 [%s] = _fn_to_addr(%s)\n", pfx, get_reg_expr(v), val);
        else
            asb_printf(&func_body, "  STORE %s%s [%s] = %s\n", pfx, ty, get_reg_expr(v), val);
    }
}

static void gen_binop_common(int op, int is_fp)
{
    char ty1[16], ty2[16];
    const char *res_ty = astir_ty(&vtop[-1].type);
    char *e1, *e2;
    int r1, has_call = 0;

    if ((vtop[-1].r & VT_VALMASK) >= VT_CONST || (vtop[-1].r & VT_LVAL)) {
        vswap();
        gv(is_fp ? RC_FLOAT : RC_INT);
        vswap();
    }
    r1 = vtop[-1].r & VT_VALMASK;
    e1 = astr_fmt("%s", get_reg_expr(r1));
    has_call |= get_reg_has_call(r1);
    clear_reg_has_call(r1);
    snprintf(ty1, sizeof(ty1), "%s", reg_ty[r1][0] ? reg_ty[r1] : res_ty);

    e2 = sv_to_expr(vtop, ty2, sizeof(ty2));
    if ((vtop->r & VT_VALMASK) < VT_CONST) {
        has_call |= get_reg_has_call(vtop->r & VT_VALMASK);
        clear_reg_has_call(vtop->r & VT_VALMASK);
    }

    vtop--;

    /* Comparisons -> store directly into cmp_expr and set VT_CMP */
    if (op >= TOK_ULT && op <= TOK_GT) {
        int fn_cmp = is_fnptr_type(&vtop[0].type) || is_func_type(&vtop[0].type) ||
                     is_fnptr_type(&vtop[1].type) || is_func_type(&vtop[1].type);
        tcc_free(cmp_expr);
        cmp_orig_op = op;
        if (fn_cmp && (op == TOK_EQ || op == TOK_NE)) {
            cmp_expr = astr_fmt("(_fn_eq(%s, %s) %s 0)", e1, e2, op == TOK_EQ ? "!=" : "==");
        } else {
            const char *cs = cmp_op_str(op, 0);
            cmp_expr = astr_fmt("(%s %s %s)", e1, cs, e2);
        }
        tcc_free(e1);
        tcc_free(e2);
        vset_VT_CMP(op);
        return;
    }

    const char *os = "+";
    switch (op) {
    case '+': os = "+"; break;
    case '-': os = "-"; break;
    case '*': os = "*"; break;
    case '/':
    case TOK_UDIV:
    case TOK_PDIV: os = "/"; break;
    case '%':
    case TOK_UMOD: os = "%"; break;
    case '&': os = "&"; break;
    case '|': os = "|"; break;
    case '^': os = "^"; break;
    case TOK_SHL: os = "<<"; break;
    case TOK_SAR:
    case TOK_SHR: os = ">>"; break;
    default: os = "+"; break;
    }

    char *res;
    if (is_fp) {
        int strict_fp = (tcc_state && tcc_state->strict_float);
        int fast_fp = TCC_FAST_FLOAT(tcc_state);
        int div_zero_lit = (op == '/') &&
            (strcmp(e2, "0.0") == 0 || strcmp(e2, "(-0.0)") == 0 || strcmp(e2, "0") == 0);
        if (op == '/' && (strict_fp || div_zero_lit)) {
            if (!fast_fp && strcmp(res_ty, "f32") == 0)
                res = astr_fmt("f32(_fdiv(%s, %s))", e1, e2);
            else
                res = astr_fmt("_fdiv(%s, %s)", e1, e2);
        } else if (!fast_fp && strcmp(res_ty, "f32") == 0) {
            res = astr_fmt("f32(%s %s %s)", e1, os, e2);
        } else {
            res = astr_fmt("(%s %s %s)", e1, os, e2);
        }
    } else if (op == '/' || op == TOK_PDIV) {
        res = astr_fmt("%s(_c_div(%s, %s))", res_ty, e1, e2);
    } else if (op == TOK_UDIV) {
        const char *uty = (strcmp(res_ty, "u64") == 0 || strcmp(res_ty, "i64") == 0 || strcmp(res_ty, "ptr") == 0) ? "u64" : "u32";
        char *w1 = astir_wrap_expr(uty, e1), *w2 = astir_wrap_expr(uty, e2);
        res = astr_fmt("%s(%s // %s)", res_ty, w1, w2);
        tcc_free(w1); tcc_free(w2);
    } else if (op == '%') {
        res = astr_fmt("%s(_c_mod(%s, %s))", res_ty, e1, e2);
    } else if (op == TOK_UMOD) {
        const char *uty = (strcmp(res_ty, "u64") == 0 || strcmp(res_ty, "i64") == 0 || strcmp(res_ty, "ptr") == 0) ? "u64" : "u32";
        char *w1 = astir_wrap_expr(uty, e1), *w2 = astir_wrap_expr(uty, e2);
        res = astr_fmt("%s(%s %% %s)", res_ty, w1, w2);
        tcc_free(w1); tcc_free(w2);
    } else if (op == TOK_SHR) {
        const char *uty = (strcmp(res_ty, "u64") == 0 || strcmp(res_ty, "i64") == 0 || strcmp(res_ty, "ptr") == 0) ? "u64" : "u32";
        char *w1 = astir_wrap_expr(uty, e1);
        res = astr_fmt("%s(%s >> (%s))", res_ty, w1, e2);
        tcc_free(w1);
    } else if (op == TOK_SAR) {
        const char *sty = (strcmp(res_ty, "u64") == 0 || strcmp(res_ty, "i64") == 0 || strcmp(res_ty, "ptr") == 0) ? "i64" : "i32";
        char *w1 = astir_wrap_expr(sty, e1);
        res = astr_fmt("%s(%s >> (%s))", res_ty, w1, e2);
        tcc_free(w1);
    } else if ((op == '+' || op == '-') && strcmp(e2, "0") == 0) {
        res = astir_wrap_expr(res_ty, e1);
    } else {
        res = astr_fmt("%s(%s %s %s)", res_ty, e1, os, e2);
    }
    tcc_free(e1);
    tcc_free(e2);
    set_reg(r1, res, res_ty, has_call);
}

ST_FUNC void gen_opi(int op) { gen_binop_common(op, 0); }
ST_FUNC void gen_opl(int op) { gen_binop_common(op, 0); }
ST_FUNC void gen_opf(int op) { gen_binop_common(op, 1); }

ST_FUNC void gen_cvt_csti(int t)
{
    int r = gv(RC_INT);
    CType ct = { t, NULL };
    const char *ty = astir_ty(&ct);
    int hc = get_reg_has_call(r);
    char *e = (strcmp(ty, "bool") == 0)
        ? astr_fmt("(1 if (%s != 0) else 0)", get_reg_expr(r))
        : astir_wrap_expr(ty, get_reg_expr(r));
    clear_reg_has_call(r);
    set_reg(r, e, ty, hc);
}

ST_FUNC void gen_cvt_sxtw(void)
{
    int r = gv(RC_INT);
    int hc = get_reg_has_call(r);
    char *e = astir_wrap_expr("i64", get_reg_expr(r));
    clear_reg_has_call(r);
    set_reg(r, e, "i64", hc);
}

ST_FUNC void gen_cvt_itof(int t)
{
    int r_src = gv(RC_INT);
    char *src = astr_fmt("%s", get_reg_expr(r_src));
    int hc = get_reg_has_call(r_src);
    clear_reg_has_call(r_src);
    int r_dst = get_reg(RC_FLOAT);
    CType ct = { t, NULL };
    const char *ty = astir_ty(&ct);
    const char *cast_fn = (strcmp(ty, "f32") == 0 && TCC_FAST_FLOAT(tcc_state)) ? "f64" : ty;
    set_reg(r_dst, astr_fmt("%s(%s)", cast_fn, src), ty, hc);
    tcc_free(src);
    vtop->r = r_dst;
}

ST_FUNC void gen_cvt_ftoi(int t)
{
    int r_src = gv(RC_FLOAT);
    char *src = astr_fmt("%s", get_reg_expr(r_src));
    int hc = get_reg_has_call(r_src);
    clear_reg_has_call(r_src);
    int r_dst = get_reg(RC_INT);
    CType ct = { t, NULL };
    const char *ty = astir_ty(&ct);
    set_reg(r_dst, astr_fmt("%s(%s)", ty, src), ty, hc);
    tcc_free(src);
    vtop->r = r_dst;
}

ST_FUNC void gen_cvt_ftof(int t)
{
    int r = gv(RC_FLOAT);
    CType ct = { t, NULL };
    const char *ty = astir_ty(&ct);
    { int hc = get_reg_has_call(r); char *ce = astir_wrap_expr(ty, get_reg_expr(r)); clear_reg_has_call(r); set_reg(r, ce, ty, hc); }
}

ST_FUNC void astir_on_cast(const CType *src_ty, const CType *dst_ty)
{
    int src_fn = is_fnptr_type(src_ty) || is_func_type(src_ty);
    int dst_fn = is_fnptr_type(dst_ty) || is_func_type(dst_ty);
    if (src_fn == dst_fn)
        return;
    if ((dst_ty->t & VT_BTYPE) == VT_VOID)
        return;
    /* Constant 0 -> fnptr is None (NULL) */
    if (!src_fn && dst_fn && (vtop->r & (VT_VALMASK | VT_LVAL | VT_SYM)) == VT_CONST && vtop->c.i == 0) {
        gv(RC_INT);
        int r = vtop->r & VT_VALMASK;
        set_reg(r, astr_fmt("None"), "ptr", 0);
        return;
    }
    char ty[16];
    char *e = sv_to_expr(vtop, ty, sizeof(ty));
    int has_call = ((vtop->r & VT_VALMASK) < VT_CONST) ? get_reg_has_call(vtop->r & VT_VALMASK) : 0;
    gv(RC_INT);
    int r = vtop->r & VT_VALMASK;
    if (src_fn && !dst_fn) {
        set_reg(r, astr_fmt("_fn_to_addr(%s)", e), astir_ty(dst_ty), has_call);
    } else {
        set_reg(r, astr_fmt("_addr_to_fn(%s)", e), "ptr", has_call);
    }
    tcc_free(e);
}

ST_FUNC void ggoto(void) { }
ST_FUNC int gfunc_sret(CType *vt, int variadic, CType *ret, int *align, int *regsize)
{
    (void)vt; (void)variadic; (void)ret; (void)regsize;
    *align = 1;
    return 0;
}

ST_FUNC void gfunc_call(int nb_args)
{
    AStrBuf call_sb = {0};
    if (nocode_wanted) {
        vtop -= nb_args + 1;
        return;
    }
    int i;
    SValue *fn_sv = vtop - nb_args;
    const char *ret_ty = astir_ty(&fn_sv->type.ref->type);
    if ((fn_sv->r & VT_SYM) && fn_sv->sym && !fn_sv->sym->c)
        put_extern_sym(fn_sv->sym, NULL, 0, 0);
    int is_void = (strcmp(ret_ty, "void") == 0 || strcmp(ret_ty, "struct") == 0);
    char fn_ty[16];
    int direct_fn = ((fn_sv->r & VT_VALMASK) == VT_CONST && (fn_sv->r & VT_SYM) &&
                     !(fn_sv->r & VT_LVAL) && is_func_type(&fn_sv->type));
    int is_variadic = (fn_sv->type.ref && fn_sv->type.ref->f.func_type == FUNC_ELLIPSIS);
    int fixed_params = 0;
    if (is_variadic && fn_sv->type.ref) {
        Sym *ps;
        for (ps = fn_sv->type.ref->next; ps; ps = ps->next)
            fixed_params++;
    }
    char *fn_expr = sv_to_expr(fn_sv, fn_ty, sizeof(fn_ty));

    if (direct_fn) {
        asb_printf(&call_sb, "%s(", fn_expr);
    } else {
        asb_printf(&call_sb, "_fn_call(%s", fn_expr);
        if (nb_args > 0)
            asb_append(&call_sb, ", ", 2);
    }
    tcc_free(fn_expr);
    for (i = nb_args - 1; i >= 0; i--) {
        char aty[16];
        int arg_idx = (nb_args - 1) - i;
        SValue *asv = vtop - i;
        char *ae = sv_to_expr(asv, aty, sizeof(aty));
        if (i < nb_args - 1)
            asb_append(&call_sb, ", ", 2);
        if (is_variadic && arg_idx >= fixed_params &&
            (is_fnptr_type(&asv->type) || is_func_type(&asv->type))) {
            asb_printf(&call_sb, "_fn_to_addr(%s)", ae);
        } else if (is_variadic && arg_idx >= fixed_params &&
                   (asv->type.t & VT_BTYPE) == VT_STRUCT) {
            int align, sz = type_size(&asv->type, &align);
            asb_printf(&call_sb, "_crt0.va_bytes(%s, %d)", ae, sz);
        } else {
            asb_append(&call_sb, ae, (int)strlen(ae));
        }
        tcc_free(ae);
    }
    asb_append(&call_sb, ")", 1);

    save_regs(nb_args + 1);
    vtop -= nb_args + 1;

    if (is_void) {
        flush_pending_calls_except(-1);
        asb_printf(&func_body, "  CALL %s\n", call_sb.data);
        tcc_free(call_sb.data);
    } else {
        int r = astir_is_float_ty(ret_ty) ? REG_FRET : REG_IRET;
        set_reg(r, call_sb.data, ret_ty, 1);
    }
}

ST_FUNC void gfunc_prolog(Sym *func_sym)
{
    CType *func_type = &func_sym->type;
    Sym *sym = func_type->ref;
    int off = 4;

    clear_locals();
    clear_regs();
    asb_reset(&func_body);
    tmp_seq = 0;
    dead_block_depth = 0;
    sw_sp = 0;
    brk_sp = 0;

    astir_sym_ident(func_sym, cur_func_name, sizeof(cur_func_name));
    snprintf(cur_func_ret_ty, sizeof(cur_func_ret_ty), "%s", astir_ty(&func_vt));
    cur_func_is_void = ((func_vt.t & VT_BTYPE) == VT_VOID);
    loc = 0;
    if (ind < 1)
        ind = 1;

    astir_last_dbg_file[0] = '\0';
    astir_last_dbg_line = -1;
    if (tcc_state && tcc_state->do_debug && file && file->filename[0] && file->line_num > 0) {
        asb_printf(&mod_out, "LINE %s:%d\n", file->filename, file->line_num);
        snprintf(astir_last_dbg_file, sizeof(astir_last_dbg_file), "%s", file->filename);
        astir_last_dbg_line = file->line_num;
    }

    int is_variadic = (sym && sym->f.func_type == FUNC_ELLIPSIS);
    asb_printf(&mod_out, "FUNC %s (", cur_func_name);
    int first = 1;
    if ((func_vt.t & VT_BTYPE) == VT_STRUCT) {
        const char *sret_name = register_slot_ex(off, "_sret", "ptr", 1, 8, 8, 0, 0);
        func_vc = off;
        asb_printf(&mod_out, "%s:ptr", sret_name);
        first = 0;
        off += 8;
        cur_func_is_void = 1;
    }
    while ((sym = sym->next) != NULL) {
        CType *type = &sym->type;
        const char *ty = astir_ty(type);
        const char *raw = get_tok_str(sym->v & ~SYM_FIELD, NULL);
        int pal = 1;
        int psz = type_size(type, &pal);
        int pis_agg = ((type->t & VT_BTYPE) == VT_STRUCT);
        if (pal < 1) pal = 1;
        if (psz < 1) psz = 1;
        const char *pname = register_slot_ex(off, raw, ty, 1,
                                             psz, pal, pis_agg,
                                             (type->t & VT_CONSTANT) != 0);
        sym_push(sym->v & ~SYM_FIELD, type, VT_LOCAL | VT_LVAL, off);
        if (!first)
            asb_append(&mod_out, ", ", 2);
        asb_printf(&mod_out, "%s:%s", pname, ty);
        first = 0;
        off += pis_agg ? ((psz + 7) & ~7) : 8;
    }
    if (is_variadic) {
        if (!first)
            asb_append(&mod_out, ", ", 2);
        asb_printf(&mod_out, "*_va:va");
    }
    asb_printf(&mod_out, ") -> %s {\n", cur_func_ret_ty);
}

typedef struct {
    int parent;
    int is_loop;
    int hdr_line;
    int stmt_end;
    int paired_then;
    int crossed_by_gf;
} GotoBlock;

typedef struct {
    char name[128];
    int line_idx;
    int blk_id;
    int has_fwd;
    int fwd_start;
    int fwd_crosses_loop;
    int fwd_span_idx;
    int has_bwd;
    int bwd_end;
    int bwd_crosses_loop;
    int bwd_span_idx;
} GotoLabelInfo;

typedef struct {
    int line_idx;
    int blk_id;
    int lbl_idx;
    int is_fwd;
    int crosses_loop;
} GotoStmtInfo;

typedef struct {
    int lbl_idx;
    int blk_id;
    int is_fwd;
    int start_line;
    int end_line;
    int p; /* 2 * start_line */
    int q; /* is_fwd ? 2 * end_line : 2 * end_line + 1 */
    int use_try;
    int use_gf;
    int crossed_by_gf;
    int has_outer_bc;
    int eb_id;
} GotoSpan;

static void astir_emit_gf_check(AStrBuf *out, const GotoBlock *blocks, const GotoSpan *spans,
                                const int *open_spans, int osp, int cur_blk)
{
    int top_si = -1;
    if (osp > 0) {
        int cand = open_spans[osp - 1];
        int tb = cur_blk, hit_loop = 0;
        while (tb >= 0 && tb != spans[cand].blk_id) {
            if (blocks[tb].is_loop) {
                hit_loop = 1;
                break;
            }
            tb = blocks[tb].parent;
        }
        if (!hit_loop && tb == spans[cand].blk_id)
            top_si = cand;
    }
    if (top_si >= 0) {
        if (spans[top_si].use_gf) {
            asb_printf(out, "  @IF_COND\n");
            asb_printf(out, "  COND (_gf == %d)\n", top_si + 1);
            asb_printf(out, "  @IF_THEN\n");
            asb_printf(out, "  SET _gf:i32 = 0\n");
            asb_printf(out, "  %s\n", spans[top_si].is_fwd ? "@BREAK" : "@CONTINUE");
            asb_printf(out, "  @IF_END\n");
        }
        if (spans[top_si].crossed_by_gf) {
            asb_printf(out, "  @IF_COND\n");
            asb_printf(out, "  COND (_gf != 0)\n");
            asb_printf(out, "  @IF_THEN\n");
            asb_printf(out, "  @BREAK\n");
            asb_printf(out, "  @IF_END\n");
        }
    } else {
        asb_printf(out, "  @IF_COND\n");
        asb_printf(out, "  COND (_gf != 0)\n");
        asb_printf(out, "  @IF_THEN\n");
        asb_printf(out, "  @BREAK\n");
        asb_printf(out, "  @IF_END\n");
    }
}

static void astir_emit_eb_check(AStrBuf *out, const GotoSpan *spans, const int *open_spans, int osp, int si)
{
    int parent_eb = -1, j;
    if (spans[si].eb_id < 0)
        return;
    for (j = osp - 1; j >= 0; j--) {
        int psi = open_spans[j];
        if (spans[psi].blk_id == spans[si].blk_id && spans[psi].eb_id >= 0) {
            parent_eb = spans[psi].eb_id;
            break;
        }
    }
    if (parent_eb >= 0) {
        asb_printf(out, "  @IF_COND\n");
        asb_printf(out, "  COND (_eb_%d != 0)\n", spans[si].eb_id);
        asb_printf(out, "  @IF_THEN\n");
        asb_printf(out, "  SET _eb_%d:i32 = _eb_%d\n", parent_eb, spans[si].eb_id);
        asb_printf(out, "  @BREAK\n");
        asb_printf(out, "  @IF_END\n");
    } else {
        asb_printf(out, "  @IF_COND\n");
        asb_printf(out, "  COND (_eb_%d == 1)\n", spans[si].eb_id);
        asb_printf(out, "  @IF_THEN\n");
        asb_printf(out, "  @BREAK\n");
        asb_printf(out, "  @IF_END\n");
        asb_printf(out, "  @IF_COND\n");
        asb_printf(out, "  COND (_eb_%d == 2)\n", spans[si].eb_id);
        asb_printf(out, "  @IF_THEN\n");
        asb_printf(out, "  @CONTINUE\n");
        asb_printf(out, "  @IF_END\n");
    }
}

static int astir_blk_is_ancestor(const GotoBlock *blocks, int anc, int desc)
{
    int b = desc;
    while (b >= 0) {
        if (b == anc)
            return 1;
        b = blocks[b].parent;
    }
    return 0;
}

static void astir_stmt_range_in_blk(const GotoBlock *blocks, int target_blk,
                                    int line_idx, int line_blk_id,
                                    int *out_start, int *out_end)
{
    int b;
    if (line_blk_id == target_blk) {
        *out_start = line_idx;
        *out_end = line_idx;
        return;
    }
    b = line_blk_id;
    while (b >= 0 && blocks[b].parent != target_blk)
        b = blocks[b].parent;
    if (b >= 0) {
        *out_start = blocks[b].hdr_line;
        *out_end = blocks[b].stmt_end;
    } else {
        *out_start = line_idx;
        *out_end = line_idx;
    }
}

static int astir_line_trim(const char *line, int len, const char **out_s)
{
    while (len > 0 && (*line == ' ' || *line == '\t')) {
        line++;
        len--;
    }
    *out_s = line;
    return len;
}

static void astir_lower_gotos(const char *body, int body_len, AStrBuf *out)
{
    const char **lines = NULL;
    int *lens = NULL;
    int *line_blk = NULL;
    int nlines = 0, cap = 0;
    const char *p = body, *nl;

    GotoBlock *blocks = NULL;
    int nblocks = 0, blocks_cap = 0;
    int *bstack = NULL, bsp = 0, bstack_cap = 0;
    int *hstack = NULL, hsp = 0, hstack_cap = 0;

    GotoLabelInfo *lbls = NULL;
    int nlbls = 0, lbls_cap = 0;
    GotoStmtInfo *gotos = NULL;
    int ngotos = 0, gotos_cap = 0;
    int *goto_at_line = NULL;

    GotoSpan *spans = NULL;
    int nspans = 0, spans_cap = 0;
    int *order = NULL;
    int *open_spans = NULL, osp = 0, open_cap = 0;
    int *to_open = NULL, n_to_open = 0, to_open_cap = 0;

    int i, j, k, next_eb_id = 0;

    if (!body || body_len <= 0)
        return;

    if (!strstr(body, "@GOTO ") && !strstr(body, "@LABEL ")) {
        asb_append(out, body, body_len);
        return;
    }

    while (*p) {
        int l;
        nl = strchr(p, '\n');
        l = nl ? (int)(nl - p) : (int)strlen(p);
        if (nlines >= cap) {
            cap = cap ? cap * 2 : 128;
            lines = tcc_realloc(lines, cap * sizeof(char *));
            lens = tcc_realloc(lens, cap * sizeof(int));
        }
        lines[nlines] = p;
        lens[nlines] = l;
        nlines++;
        if (!nl) break;
        p = nl + 1;
    }

    line_blk = tcc_malloc(nlines * sizeof(int));
    goto_at_line = tcc_malloc(nlines * sizeof(int));
    for (i = 0; i < nlines; i++)
        goto_at_line[i] = -1;

    /* Root block 0: function body */
    blocks_cap = 32;
    blocks = tcc_malloc(blocks_cap * sizeof(GotoBlock));
    blocks[0].parent = -1;
    blocks[0].is_loop = 0;
    blocks[0].hdr_line = 0;
    blocks[0].stmt_end = nlines - 1;
    blocks[0].paired_then = -1;
    blocks[0].crossed_by_gf = 0;
    nblocks = 1;

    bstack_cap = 32;
    bstack = tcc_malloc(bstack_cap * sizeof(int));
    bstack[bsp++] = 0;

    hstack_cap = 32;
    hstack = tcc_malloc(hstack_cap * sizeof(int));

    /* Pass 1: build block tree and collect all @LABELs (dynamic, no 64 limit) */
    for (i = 0; i < nlines; i++) {
        const char *ls;
        int l = astir_line_trim(lines[i], lens[i], &ls);
        int cur_blk = bstack[bsp - 1];
        line_blk[i] = cur_blk;

        if ((l == 8 && memcmp(ls, "@IF_COND", 8) == 0) ||
            (l == 9 && memcmp(ls, "@IF_BEGIN", 9) == 0) ||
            (l == 11 && memcmp(ls, "@WHILE_COND", 11) == 0) ||
            (l == 12 && memcmp(ls, "@WHILE_BEGIN", 12) == 0) ||
            (l == 9 && memcmp(ls, "@FOR_COND", 9) == 0) ||
            (l == 10 && memcmp(ls, "@FOR_BEGIN", 10) == 0)) {
            if (hsp >= hstack_cap) {
                hstack_cap *= 2;
                hstack = tcc_realloc(hstack, hstack_cap * sizeof(int));
            }
            hstack[hsp++] = i;
        } else if (l == 8 && memcmp(ls, "@IF_THEN", 8) == 0) {
            int hdr = (hsp > 0) ? hstack[--hsp] : i;
            if (nblocks >= blocks_cap) {
                blocks_cap *= 2;
                blocks = tcc_realloc(blocks, blocks_cap * sizeof(GotoBlock));
            }
            blocks[nblocks].parent = cur_blk;
            blocks[nblocks].is_loop = 0;
            blocks[nblocks].hdr_line = hdr;
            blocks[nblocks].stmt_end = i;
            blocks[nblocks].paired_then = -1;
            blocks[nblocks].crossed_by_gf = 0;
            if (bsp >= bstack_cap) {
                bstack_cap *= 2;
                bstack = tcc_realloc(bstack, bstack_cap * sizeof(int));
            }
            bstack[bsp++] = nblocks;
            nblocks++;
        } else if (l == 8 && memcmp(ls, "@IF_ELSE", 8) == 0) {
            if (bsp > 1) {
                int then_blk = bstack[--bsp];
                int par_blk = bstack[bsp - 1];
                blocks[then_blk].stmt_end = i;
                if (nblocks >= blocks_cap) {
                    blocks_cap *= 2;
                    blocks = tcc_realloc(blocks, blocks_cap * sizeof(GotoBlock));
                }
                blocks[nblocks].parent = par_blk;
                blocks[nblocks].is_loop = 0;
                blocks[nblocks].hdr_line = blocks[then_blk].hdr_line;
                blocks[nblocks].stmt_end = i;
                blocks[nblocks].paired_then = then_blk;
                blocks[nblocks].crossed_by_gf = 0;
                bstack[bsp++] = nblocks;
                nblocks++;
            }
        } else if (l == 7 && memcmp(ls, "@IF_END", 7) == 0) {
            if (bsp > 1) {
                int top_blk = bstack[--bsp];
                blocks[top_blk].stmt_end = i;
                if (blocks[top_blk].paired_then >= 0)
                    blocks[blocks[top_blk].paired_then].stmt_end = i;
            }
        } else if ((l == 11 && memcmp(ls, "@WHILE_BODY", 11) == 0) ||
                   (l == 9 && memcmp(ls, "@FOR_BODY", 9) == 0)) {
            int hdr = (hsp > 0) ? hstack[--hsp] : i;
            if (nblocks >= blocks_cap) {
                blocks_cap *= 2;
                blocks = tcc_realloc(blocks, blocks_cap * sizeof(GotoBlock));
            }
            blocks[nblocks].parent = cur_blk;
            blocks[nblocks].is_loop = 1;
            blocks[nblocks].hdr_line = hdr;
            blocks[nblocks].stmt_end = i;
            blocks[nblocks].paired_then = -1;
            blocks[nblocks].crossed_by_gf = 0;
            if (bsp >= bstack_cap) {
                bstack_cap *= 2;
                bstack = tcc_realloc(bstack, bstack_cap * sizeof(int));
            }
            bstack[bsp++] = nblocks;
            nblocks++;
        } else if ((l == 10 && memcmp(ls, "@WHILE_END", 10) == 0) ||
                   (l == 8 && memcmp(ls, "@FOR_END", 8) == 0)) {
            if (bsp > 1) {
                int top_blk = bstack[--bsp];
                blocks[top_blk].stmt_end = i;
            }
        } else if (l == 9 && memcmp(ls, "@DO_BEGIN", 9) == 0) {
            if (nblocks >= blocks_cap) {
                blocks_cap *= 2;
                blocks = tcc_realloc(blocks, blocks_cap * sizeof(GotoBlock));
            }
            blocks[nblocks].parent = cur_blk;
            blocks[nblocks].is_loop = 1;
            blocks[nblocks].hdr_line = i;
            blocks[nblocks].stmt_end = i;
            blocks[nblocks].paired_then = -1;
            blocks[nblocks].crossed_by_gf = 0;
            if (bsp >= bstack_cap) {
                bstack_cap *= 2;
                bstack = tcc_realloc(bstack, bstack_cap * sizeof(int));
            }
            bstack[bsp++] = nblocks;
            nblocks++;
        } else if (l == 7 && memcmp(ls, "@DO_END", 7) == 0) {
            if (bsp > 1) {
                int top_blk = bstack[--bsp];
                blocks[top_blk].stmt_end = i;
            }
        } else if (l > 7 && memcmp(ls, "@LABEL ", 7) == 0) {
            int nl_len = l - 7;
            if (nl_len >= 127) nl_len = 127;
            if (nlbls >= lbls_cap) {
                lbls_cap = lbls_cap ? lbls_cap * 2 : 32;
                lbls = tcc_realloc(lbls, lbls_cap * sizeof(GotoLabelInfo));
            }
            memset(&lbls[nlbls], 0, sizeof(GotoLabelInfo));
            memcpy(lbls[nlbls].name, ls + 7, nl_len);
            lbls[nlbls].name[nl_len] = 0;
            lbls[nlbls].line_idx = i;
            lbls[nlbls].blk_id = cur_blk;
            lbls[nlbls].fwd_start = nlines;
            lbls[nlbls].bwd_end = -1;
            lbls[nlbls].fwd_span_idx = -1;
            lbls[nlbls].bwd_span_idx = -1;
            nlbls++;
        }
    }

    /* Pass 2: collect and validate all @GOTOs */
    for (i = 0; i < nlines; i++) {
        const char *ls;
        int l = astir_line_trim(lines[i], lens[i], &ls);
        if (l > 6 && memcmp(ls, "@GOTO ", 6) == 0) {
            char gname[128];
            int gl = l - 6;
            int found = -1;
            if (gl >= 127) gl = 127;
            memcpy(gname, ls + 6, gl);
            gname[gl] = 0;
            for (j = 0; j < nlbls; j++) {
                if (strcmp(lbls[j].name, gname) == 0) {
                    found = j;
                    break;
                }
            }
            if (found < 0)
                tcc_error("astir: undefined label '%s'", gname);
            if (!astir_blk_is_ancestor(blocks, lbls[found].blk_id, line_blk[i]))
                tcc_error("astir: jump into block for goto '%s' is not supported", gname);

            {
                int b = line_blk[i], crosses_loop = 0;
                int s_start, s_end;
                int is_fwd = (i < lbls[found].line_idx) ? 1 : 0;
                while (b >= 0 && b != lbls[found].blk_id) {
                    if (blocks[b].is_loop)
                        crosses_loop = 1;
                    b = blocks[b].parent;
                }
                astir_stmt_range_in_blk(blocks, lbls[found].blk_id, i, line_blk[i], &s_start, &s_end);
                if (ngotos >= gotos_cap) {
                    gotos_cap = gotos_cap ? gotos_cap * 2 : 32;
                    gotos = tcc_realloc(gotos, gotos_cap * sizeof(GotoStmtInfo));
                }
                gotos[ngotos].line_idx = i;
                gotos[ngotos].blk_id = line_blk[i];
                gotos[ngotos].lbl_idx = found;
                gotos[ngotos].is_fwd = is_fwd;
                gotos[ngotos].crosses_loop = crosses_loop;
                goto_at_line[i] = ngotos;
                ngotos++;

                if (is_fwd) {
                    lbls[found].has_fwd = 1;
                    if (s_start < lbls[found].fwd_start)
                        lbls[found].fwd_start = s_start;
                    lbls[found].fwd_crosses_loop |= crosses_loop;
                } else {
                    lbls[found].has_bwd = 1;
                    if (s_end > lbls[found].bwd_end)
                        lbls[found].bwd_end = s_end;
                    lbls[found].bwd_crosses_loop |= crosses_loop;
                }
            }
        }
    }

    /* Pass 3: create spans for active labels */
    for (j = 0; j < nlbls; j++) {
        if (lbls[j].has_fwd) {
            if (nspans >= spans_cap) {
                spans_cap = spans_cap ? spans_cap * 2 : 32;
                spans = tcc_realloc(spans, spans_cap * sizeof(GotoSpan));
            }
            spans[nspans].lbl_idx = j;
            spans[nspans].blk_id = lbls[j].blk_id;
            spans[nspans].is_fwd = 1;
            spans[nspans].start_line = lbls[j].fwd_start;
            spans[nspans].end_line = lbls[j].line_idx;
            spans[nspans].p = 2 * lbls[j].fwd_start;
            spans[nspans].q = 2 * lbls[j].line_idx;
            spans[nspans].use_try = 0;
            spans[nspans].use_gf = 0;
            spans[nspans].crossed_by_gf = 0;
            spans[nspans].has_outer_bc = 0;
            spans[nspans].eb_id = -1;
            lbls[j].fwd_span_idx = nspans;
            nspans++;
        }
        if (lbls[j].has_bwd) {
            if (nspans >= spans_cap) {
                spans_cap = spans_cap ? spans_cap * 2 : 32;
                spans = tcc_realloc(spans, spans_cap * sizeof(GotoSpan));
            }
            spans[nspans].lbl_idx = j;
            spans[nspans].blk_id = lbls[j].blk_id;
            spans[nspans].is_fwd = 0;
            spans[nspans].start_line = lbls[j].line_idx;
            spans[nspans].end_line = lbls[j].bwd_end;
            spans[nspans].p = 2 * lbls[j].line_idx;
            spans[nspans].q = 2 * lbls[j].bwd_end + 1;
            spans[nspans].use_try = 0;
            spans[nspans].use_gf = 0;
            spans[nspans].crossed_by_gf = 0;
            spans[nspans].has_outer_bc = 0;
            spans[nspans].eb_id = -1;
            lbls[j].bwd_span_idx = nspans;
            nspans++;
        }
    }

    /* Pass 4: resolve partial overlaps in the same block so all spans are strictly nested */
    {
        int changed = 1;
        while (changed) {
            changed = 0;
            for (i = 0; i < nspans; i++) {
                for (j = 0; j < nspans; j++) {
                    if (i == j || spans[i].blk_id != spans[j].blk_id)
                        continue;
                    if (spans[i].p < spans[j].p && spans[j].p < spans[i].q && spans[i].q < spans[j].q) {
                        if (spans[j].is_fwd) {
                            spans[j].p = spans[i].p;
                            spans[j].start_line = spans[i].start_line;
                            changed = 1;
                        } else if (!spans[i].is_fwd) {
                            spans[i].q = spans[j].q;
                            spans[i].end_line = spans[j].end_line;
                            changed = 1;
                        } else {
                            tcc_error("astir: jump into backward-goto loop for goto '%s' is not supported",
                                      lbls[spans[i].lbl_idx].name);
                        }
                    }
                }
            }
        }
    }

    /* Pass 5: check for outer-targeting @BREAK/@CONTINUE inside each span */
    for (i = 0; i < nspans; i++) {
        int last_l = spans[i].is_fwd ? (spans[i].end_line - 1) : spans[i].end_line;
        for (k = spans[i].start_line; k <= last_l; k++) {
            const char *ls;
            int l = astir_line_trim(lines[k], lens[k], &ls);
            if ((l == 6 && memcmp(ls, "@BREAK", 6) == 0) ||
                (l == 9 && memcmp(ls, "@CONTINUE", 9) == 0)) {
                int b = line_blk[k], inner_loop = 0;
                while (b >= 0 && b != spans[i].blk_id) {
                    if (blocks[b].is_loop) {
                        inner_loop = 1;
                        break;
                    }
                    b = blocks[b].parent;
                }
                if (!inner_loop) {
                    spans[i].has_outer_bc = 1;
                    break;
                }
            }
        }
    }

    /* Pass 6: mark flag-based loop-crossing gotos (_gf) and outer break/continue (_eb), zero try/except */
    int any_gf = 0;
    for (i = 0; i < ngotos; i++) {
        int li = gotos[i].lbl_idx;
        int si = gotos[i].is_fwd ? lbls[li].fwd_span_idx : lbls[li].bwd_span_idx;
        int gpos = 2 * gotos[i].line_idx;
        int needs_gf = gotos[i].crosses_loop;
        for (j = 0; j < nspans; j++) {
            if (j == si)
                continue;
            if (spans[j].p >= spans[si].p && spans[j].q <= spans[si].q &&
                astir_blk_is_ancestor(blocks, spans[si].blk_id, spans[j].blk_id) &&
                gpos >= spans[j].p && gpos < spans[j].q) {
                needs_gf = 1;
                spans[j].crossed_by_gf = 1;
            }
        }
        if (needs_gf) {
            int b = gotos[i].blk_id;
            spans[si].use_gf = 1;
            any_gf = 1;
            while (b >= 0 && b != spans[si].blk_id) {
                if (blocks[b].is_loop)
                    blocks[b].crossed_by_gf = 1;
                b = blocks[b].parent;
            }
        }
    }
    for (i = 0; i < nspans; i++) {
        if (spans[i].has_outer_bc)
            spans[i].eb_id = next_eb_id++;
    }

    /* Pass 7: emit lowered body */
    if (any_gf)
        asb_printf(out, "  SET _gf:i32 = 0\n");
    for (i = 0; i < nlines; i++) {
        const char *ls;
        int l = astir_line_trim(lines[i], lens[i], &ls);

        /* Step A: close forward spans ending before line i (q == 2 * i) */
        while (osp > 0 && spans[open_spans[osp - 1]].q == 2 * i) {
            int si = open_spans[--osp];
            asb_printf(out, "  @BREAK\n");
            asb_printf(out, "  @WHILE_END\n");
            if (spans[si].crossed_by_gf)
                astir_emit_gf_check(out, blocks, spans, open_spans, osp, spans[si].blk_id);
            astir_emit_eb_check(out, spans, open_spans, osp, si);
        }

        /* Step B: open spans starting before line i (p == 2 * i), widest (largest q) first */
        n_to_open = 0;
        for (j = 0; j < nspans; j++) {
            if (spans[j].p == 2 * i) {
                if (n_to_open >= to_open_cap) {
                    to_open_cap = to_open_cap ? to_open_cap * 2 : 16;
                    to_open = tcc_realloc(to_open, to_open_cap * sizeof(int));
                }
                to_open[n_to_open++] = j;
            }
        }
        for (j = 0; j < n_to_open; j++) {
            for (k = j + 1; k < n_to_open; k++) {
                if (spans[to_open[k]].q > spans[to_open[j]].q) {
                    int tmp = to_open[j];
                    to_open[j] = to_open[k];
                    to_open[k] = tmp;
                }
            }
        }
        for (j = 0; j < n_to_open; j++) {
            int si = to_open[j];
            if (osp >= open_cap) {
                open_cap = open_cap ? open_cap * 2 : 32;
                open_spans = tcc_realloc(open_spans, open_cap * sizeof(int));
            }
            open_spans[osp++] = si;
            if (spans[si].eb_id >= 0)
                asb_printf(out, "  SET _eb_%d:i32 = 0\n", spans[si].eb_id);
            asb_printf(out, "  @WHILE_COND\n");
            asb_printf(out, "  COND True\n");
            asb_printf(out, "  @WHILE_BODY\n");
        }

        /* Step C: emit line i */
        if (l > 7 && memcmp(ls, "@LABEL ", 7) == 0) {
            /* stripped */
        } else if (goto_at_line[i] >= 0) {
            int gi = goto_at_line[i];
            int li = gotos[gi].lbl_idx;
            int si = gotos[gi].is_fwd ? lbls[li].fwd_span_idx : lbls[li].bwd_span_idx;
            if (!gotos[gi].crosses_loop && osp > 0 && open_spans[osp - 1] == si) {
                asb_printf(out, "  %s\n", gotos[gi].is_fwd ? "@BREAK" : "@CONTINUE");
            } else {
                asb_printf(out, "  SET _gf:i32 = %d\n", si + 1);
                asb_printf(out, "  @BREAK\n");
            }
        } else if ((l == 6 && memcmp(ls, "@BREAK", 6) == 0) ||
                   (l == 9 && memcmp(ls, "@CONTINUE", 9) == 0)) {
            int is_brk = (l == 6);
            int target_eb = -1;
            for (j = osp - 1; j >= 0; j--) {
                int si = open_spans[j];
                if (spans[si].eb_id >= 0) {
                    int b = line_blk[i], inner_loop = 0;
                    while (b >= 0 && b != spans[si].blk_id) {
                        if (blocks[b].is_loop) {
                            inner_loop = 1;
                            break;
                        }
                        b = blocks[b].parent;
                    }
                    if (!inner_loop && b == spans[si].blk_id) {
                        target_eb = spans[si].eb_id;
                        break;
                    }
                }
            }
            if (target_eb >= 0) {
                asb_printf(out, "  SET _eb_%d:i32 = %d\n", target_eb, is_brk ? 1 : 2);
                asb_printf(out, "  @BREAK\n");
            } else {
                asb_append(out, lines[i], lens[i]);
                asb_append(out, "\n", 1);
            }
        } else {
            asb_append(out, lines[i], lens[i]);
            asb_append(out, "\n", 1);
            if ((l == 10 && memcmp(ls, "@WHILE_END", 10) == 0) ||
                (l == 8 && memcmp(ls, "@FOR_END", 8) == 0) ||
                (l == 7 && memcmp(ls, "@DO_END", 7) == 0)) {
                int b = line_blk[i];
                if (b > 0 && blocks[b].is_loop && blocks[b].crossed_by_gf)
                    astir_emit_gf_check(out, blocks, spans, open_spans, osp, blocks[b].parent);
            }
        }

        /* Step D: close backward spans ending after line i (q == 2 * i + 1) */
        while (osp > 0 && spans[open_spans[osp - 1]].q == 2 * i + 1) {
            int si = open_spans[--osp];
            asb_printf(out, "  @BREAK\n");
            asb_printf(out, "  @WHILE_END\n");
            if (spans[si].crossed_by_gf)
                astir_emit_gf_check(out, blocks, spans, open_spans, osp, spans[si].blk_id);
            astir_emit_eb_check(out, spans, open_spans, osp, si);
        }
    }

    tcc_free(lines);
    tcc_free(lens);
    tcc_free(line_blk);
    tcc_free(goto_at_line);
    tcc_free(blocks);
    tcc_free(bstack);
    tcc_free(hstack);
    tcc_free(lbls);
    tcc_free(gotos);
    tcc_free(spans);
    tcc_free(order);
    tcc_free(open_spans);
    tcc_free(to_open);
}

ST_FUNC void tcc_debug_line(TCCState *s1)
{
    if (!s1 || !s1->do_debug || nocode_wanted || !cur_func_name[0])
        return;
    if (!file || !file->filename[0] || file->line_num <= 0)
        return;
    if (file->line_num == astir_last_dbg_line &&
        strcmp(file->filename, astir_last_dbg_file) == 0)
        return;
    astir_last_dbg_line = file->line_num;
    snprintf(astir_last_dbg_file, sizeof(astir_last_dbg_file), "%s", file->filename);
    asb_printf(&func_body, "  LINE %s:%d\n", file->filename, file->line_num);
}

ST_FUNC void gfunc_epilog(void)
{
    flush_pending_calls_except(-1);
    if (func_body.data && func_body.len > 0)
        astir_lower_gotos(func_body.data, func_body.len, &mod_out);
    asb_printf(&mod_out, "}\n\n");
    if (sw_pytop_out.len > 0) {
        asb_append(&mod_out, sw_pytop_out.data, sw_pytop_out.len);
        asb_reset(&sw_pytop_out);
    }
    cur_func_name[0] = '\0';
    astir_last_dbg_file[0] = '\0';
    astir_last_dbg_line = -1;
    clear_regs();
}


/* ---------- __asm__(python) support (top-level, basic, and GCC extended) ---------- */

static void astir_emit_py_lines(AStrBuf *dst, const char *prefix, const char *code)
{
    int min_ind = -1;
    const char *p = code;
    /* Compute minimum leading spaces across non-empty lines (dedent) */
    while (*p) {
        const char *nl = strchr(p, '\n');
        int len = nl ? (int)(nl - p) : (int)strlen(p);
        int ind = 0;
        while (ind < len && p[ind] == ' ')
            ind++;
        if (ind < len && p[ind] != '\r') {
            if (min_ind < 0 || ind < min_ind)
                min_ind = ind;
        }
        if (!nl) break;
        p = nl + 1;
    }
    if (min_ind < 0)
        min_ind = 0;

    p = code;
    while (*p) {
        const char *nl = strchr(p, '\n');
        int len = nl ? (int)(nl - p) : (int)strlen(p);
        if (len > 0 && p[len - 1] == '\r')
            len--;
        if (len > 0) {
            int skip = 0;
            while (skip < min_ind && skip < len && p[skip] == ' ')
                skip++;
            asb_append(dst, prefix, (int)strlen(prefix));
            asb_append(dst, p + skip, len - skip);
            asb_append(dst, "\n", 1);
        }
        if (!nl) break;
        p = nl + 1;
    }
}

typedef struct {
    char name[64];
    char *expr;
} AstirAsmOp;

static void astir_parse_asm_operands(AstirAsmOp *ops, int *nops, int max_ops, int is_input)
{
    while (tok != ':' && tok != ')' && tok != TOK_EOF) {
        char sym_name[64];
        CString *cstr;
        int is_imm_constraint = 0;
        sym_name[0] = '\0';
        if (tok == '[') {
            next();
            astir_py_ident(get_tok_str(tok, NULL), sym_name, sizeof(sym_name));
            next();
            skip(']');
        }
        /* Constraint string (e.g. "=r", "+r", "r", "i", "m") */
        cstr = parse_mult_str("asm constraint");
        if (cstr && cstr->data && (strchr((const char *)cstr->data, 'i') || strchr((const char *)cstr->data, 'n')))
            is_imm_constraint = 1;
        skip('(');
        gexpr();
        if (*nops < max_ops) {
            char ty[16];
            int fr = vtop->r;
            int v = fr & VT_VALMASK;
            snprintf(ops[*nops].name, sizeof(ops[*nops].name), "%s", sym_name);
            char *raw_e = sv_to_expr(vtop, ty, sizeof(ty));
            /* Materialize non-constant input operands once into a temporary (like native TCC) */
            if (is_input && !is_imm_constraint && !nocode_wanted &&
                !(v == VT_CONST && !(fr & VT_LVAL))) {
                int tid = ++tmp_seq;
                asb_printf(&func_body, "  SET _asm_in_%d:%s = %s\n", tid, ty, raw_e);
                tcc_free(raw_e);
                ops[*nops].expr = astr_fmt("_asm_in_%d", tid);
            } else {
                ops[*nops].expr = raw_e;
            }
            (*nops)++;
        }
        vpop();
        skip(')');
        if (tok == ',')
            next();
        else
            break;
    }
}

static char *astir_expand_asm_template(const char *tmpl, AstirAsmOp *ops, int nops)
{
    AStrBuf out = {0};
    const char *p = tmpl;
    while (*p) {
        if (*p == '%') {
            if (p[1] == '%') {
                asb_append(&out, "%", 1);
                p += 2;
                continue;
            }
            if (p[1] >= '0' && p[1] <= '9') {
                int idx = 0;
                p++;
                while (*p >= '0' && *p <= '9') {
                    idx = idx * 10 + (*p - '0');
                    p++;
                }
                if (idx >= 0 && idx < nops && ops[idx].expr)
                    asb_append(&out, ops[idx].expr, (int)strlen(ops[idx].expr));
                else
                    tcc_error("astir __asm__: operand index %%%d out of range", idx);
                continue;
            }
            if (p[1] == '[') {
                const char *rb = strchr(p + 2, ']');
                if (rb) {
                    int nlen = (int)(rb - (p + 2));
                    int i, found = 0;
                    for (i = 0; i < nops; i++) {
                        if ((int)strlen(ops[i].name) == nlen &&
                            memcmp(ops[i].name, p + 2, nlen) == 0) {
                            asb_append(&out, ops[i].expr, (int)strlen(ops[i].expr));
                            found = 1;
                            break;
                        }
                    }
                    if (!found)
                        tcc_error("astir __asm__: unknown named operand");
                    p = rb + 1;
                    continue;
                }
            }
        }
        asb_append(&out, p, 1);
        p++;
    }
    if (!out.data)
        asb_append(&out, "", 0);
    return out.data;
}

ST_FUNC void asm_global_instr(void)
{
    CString *astr;
    char *code;
    next(); /* consume asm / __asm / __asm__ */
    skip('(');
    astr = parse_mult_str("string constant");
    code = tcc_malloc(astr->size + 1);
    memcpy(code, astr->data, astr->size);
    code[astr->size] = '\0';
    skip(')');
    if (tok == ';')
        next();
    astir_emit_py_lines(&mod_out, "PYTOP ", code);
    tcc_free(code);
}

ST_FUNC void asm_instr(void)
{
    CString *astr;
    char *tmpl;
    AstirAsmOp ops[32];
    int nops = 0, i, is_extended = 0;

    while (tok == TOK_VOLATILE1 || tok == TOK_VOLATILE2 || tok == TOK_VOLATILE3 ||
           tok == TOK_INLINE1   || tok == TOK_INLINE2   || tok == TOK_INLINE3)
        next();

    skip('(');
    astr = parse_mult_str("string constant");
    tmpl = tcc_malloc(astr->size + 1);
    memcpy(tmpl, astr->data, astr->size);
    tmpl[astr->size] = '\0';

    if (tok == ':') {
        is_extended = 1;
        next(); /* outputs */
        astir_parse_asm_operands(ops, &nops, 32, 0);
        if (tok == ':') {
            next(); /* inputs */
            astir_parse_asm_operands(ops, &nops, 32, 1);
        }
        if (tok == ':') {
            next(); /* clobbers (ignored in ASTIR) */
            while (tok != ')' && tok != TOK_EOF) {
                parse_mult_str("asm clobber");
                if (tok == ',')
                    next();
                else
                    break;
            }
        }
    }
    skip(')');
    if (tok == ';')
        next();

    if (!nocode_wanted) {
        flush_pending_calls_except(-1);
        if (is_extended) {
            char *expanded = astir_expand_asm_template(tmpl, ops, nops);
            astir_emit_py_lines(&func_body, "  PYSTMT ", expanded);
            tcc_free(expanded);
        } else {
            astir_emit_py_lines(&func_body, "  PYSTMT ", tmpl);
        }
    }

    for (i = 0; i < nops; i++)
        tcc_free(ops[i].expr);
    tcc_free(tmpl);
}

ST_FUNC void gen_va_start(void)
{
    int r;
    vtop--;
    r = get_reg(RC_INT);
    set_reg(r, tcc_strdup("_va_buf"), "ptr", 0);
    vset(&char_pointer_type, r, 0);
}
ST_FUNC void gen_fill_nops(int bytes) { (void)bytes; }
ST_FUNC void gen_vla_sp_save(int addr) { (void)addr; }
ST_FUNC void gen_vla_sp_restore(int addr) { (void)addr; }
ST_FUNC void gen_vla_alloc(CType *type, int align) { (void)type; (void)align; }
ST_FUNC void gen_clear_cache(void) { }
ST_FUNC void gen_increment_tcov(SValue *sv) { (void)sv; }

/* AIR\x01 record tags */
enum {
    AIR_FUNC_BEGIN = 0x10, /* name(uleb), ret_ty(uleb), nparams(uleb), [pname, pty]... */
    AIR_FUNC_END   = 0x11, /* (empty) */
    AIR_MARK       = 0x12, /* mark_id(u8) [if 0: str(uleb)] */
    AIR_COND       = 0x13, /* expr(uleb) */
    AIR_SET        = 0x14, /* name(uleb), ty(uleb), expr(uleb) */
    AIR_CALL       = 0x15, /* expr(uleb) */
    AIR_RETURN     = 0x16, /* expr(uleb; 0 = void) */
    AIR_STORE      = 0x17, /* ty(uleb), addr(uleb), val(uleb) */
    AIR_TRY_BEGIN  = 0x18, /* (empty) -> try: */
    AIR_EXCEPT     = 0x19, /* exc_name(uleb) -> except <name>: */
    AIR_TRY_END    = 0x1a, /* (empty) */
    AIR_RAISE      = 0x1b, /* exc_name(uleb) -> raise <name>() */
    AIR_PY_TOP     = 0x1c, /* raw_py_line(uleb) -> top-level Python */
    AIR_PY_STMT    = 0x1d, /* raw_py_line(uleb) -> indented Python stmt */
    AIR_LINE       = 0x1e  /* file(uleb), line(uleb) -> #@line file:line */
};

static const char *air_mark_names[] = {
    NULL,
    "IF_BEGIN", "IF_THEN", "IF_ELSE", "IF_END",
    "WHILE_BEGIN", "WHILE_BODY", "WHILE_END",
    "FOR_BEGIN", "FOR_COND", "FOR_STEP", "FOR_BODY", "FOR_END",
    "DO_BEGIN", "DO_COND", "DO_END",
    "BREAK", "CONTINUE"
};

static int air_find_mark_id(const char *tag, int len)
{
    int i, n = (int)(sizeof(air_mark_names) / sizeof(air_mark_names[0]));
    for (i = 1; i < n; i++) {
        if ((int)strlen(air_mark_names[i]) == len && memcmp(air_mark_names[i], tag, len) == 0)
            return i;
    }
    return 0;
}

static void astir_encode_line(BinBuf *recs, BinStrTab *st, const char *line, int len)
{
    const char *p = line;
    const char *end = line + len;
    while (p < end && (*p == ' ' || *p == '\t'))
        p++;
    if (p >= end)
        return;
    len = (int)(end - p);

    if (len > 5 && memcmp(p, "FUNC ", 5) == 0) {
        /* FUNC <name> (<p1>:<t1>, ...) -> <ret_ty> { */
        const char *ns = p + 5;
        const char *lp = strchr(ns, '(');
        const char *rp = lp ? strchr(lp, ')') : NULL;
        const char *ar = rp ? strstr(rp, "-> ") : NULL;
        if (lp && rp && ar) {
            const char *ne = lp;
            const char *rts = ar + 3;
            const char *rte = end;
            int nparams = 0;
            const char *q;
            while (ne > ns && ne[-1] == ' ') ne--;
            while (rte > rts && (rte[-1] == ' ' || rte[-1] == '{')) rte--;
            /* Count params */
            q = lp + 1;
            while (q < rp && *q == ' ') q++;
            if (q < rp) {
                nparams = 1;
                while (q < rp) {
                    if (*q == ',') nparams++;
                    q++;
                }
            }
            bb_u8(recs, AIR_FUNC_BEGIN);
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, ns, (int)(ne - ns)));
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, rts, (int)(rte - rts)));
            bb_uleb(recs, (unsigned long long)nparams);
            if (nparams > 0) {
                q = lp + 1;
                while (q < rp) {
                    const char *cm, *cl;
                    while (q < rp && (*q == ' ' || *q == ',')) q++;
                    if (q >= rp) break;
                    cm = q;
                    while (cm < rp && *cm != ',') cm++;
                    cl = q;
                    while (cl < cm && *cl != ':') cl++;
                    if (cl < cm) {
                        bb_uleb(recs, (unsigned long long)bst_intern_n(st, q, (int)(cl - q)));
                        bb_uleb(recs, (unsigned long long)bst_intern_n(st, cl + 1, (int)(cm - (cl + 1))));
                    } else {
                        bb_uleb(recs, (unsigned long long)bst_intern_n(st, q, (int)(cm - q)));
                        bb_uleb(recs, 0);
                    }
                    q = cm;
                }
            }
            return;
        }
    } else if (len == 1 && p[0] == '}') {
        bb_u8(recs, AIR_FUNC_END);
        return;
    } else if (len == 10 && memcmp(p, "@TRY_BEGIN", 10) == 0) {
        bb_u8(recs, AIR_TRY_BEGIN);
        return;
    } else if (len == 8 && memcmp(p, "@TRY_END", 8) == 0) {
        bb_u8(recs, AIR_TRY_END);
        return;
    } else if (len > 7 && memcmp(p, "EXCEPT ", 7) == 0) {
        bb_u8(recs, AIR_EXCEPT);
        bb_uleb(recs, (unsigned long long)bst_intern_n(st, p + 7, len - 7));
        return;
    } else if (len > 6 && memcmp(p, "RAISE ", 6) == 0) {
        bb_u8(recs, AIR_RAISE);
        bb_uleb(recs, (unsigned long long)bst_intern_n(st, p + 6, len - 6));
        return;
    } else if (len >= 6 && memcmp(p, "PYTOP ", 6) == 0) {
        bb_u8(recs, AIR_PY_TOP);
        bb_uleb(recs, (unsigned long long)bst_intern_n(st, p + 6, len - 6));
        return;
    } else if (len >= 7 && memcmp(p, "PYSTMT ", 7) == 0) {
        bb_u8(recs, AIR_PY_STMT);
        bb_uleb(recs, (unsigned long long)bst_intern_n(st, p + 7, len - 7));
        return;
    } else if (len > 5 && memcmp(p, "LINE ", 5) == 0) {
        const char *fs = p + 5;
        const char *cl = end - 1;
        while (cl > fs && *cl != ':')
            cl--;
        if (cl > fs && *cl == ':') {
            unsigned long long lnum = (unsigned long long)strtoull(cl + 1, NULL, 10);
            bb_u8(recs, AIR_LINE);
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, fs, (int)(cl - fs)));
            bb_uleb(recs, lnum);
            return;
        }
    } else if (p[0] == '@') {
        int mid = air_find_mark_id(p + 1, len - 1);
        bb_u8(recs, AIR_MARK);
        bb_u8(recs, (unsigned int)mid);
        if (mid == 0)
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, p + 1, len - 1));
        return;
    } else if (len > 5 && memcmp(p, "COND ", 5) == 0) {
        bb_u8(recs, AIR_COND);
        bb_uleb(recs, (unsigned long long)bst_intern_n(st, p + 5, len - 5));
        return;
    } else if (len > 4 && memcmp(p, "SET ", 4) == 0) {
        /* SET <name>:<ty> = <expr> */
        const char *ns = p + 4;
        const char *cl = NULL; { const char *q; for (q = ns; q < end; q++) if (*q == ':') { cl = q; break; } }
        const char *eq = cl ? strstr(cl, " = ") : NULL;
        if (cl && eq && eq < end) {
            bb_u8(recs, AIR_SET);
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, ns, (int)(cl - ns)));
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, cl + 1, (int)(eq - (cl + 1))));
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, eq + 3, (int)(end - (eq + 3))));
            return;
        }
    } else if (len > 5 && memcmp(p, "CALL ", 5) == 0) {
        bb_u8(recs, AIR_CALL);
        bb_uleb(recs, (unsigned long long)bst_intern_n(st, p + 5, len - 5));
        return;
    } else if (len >= 6 && memcmp(p, "RETURN", 6) == 0) {
        bb_u8(recs, AIR_RETURN);
        if (len > 7 && p[6] == ' ')
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, p + 7, len - 7));
        else
            bb_uleb(recs, 0);
        return;
    } else if (len > 6 && memcmp(p, "STORE ", 6) == 0) {
        /* STORE <ty> [<addr>] = <val> */
        const char *ts = p + 6;
        const char *lb = NULL; { const char *q; for (q = ts; q < end; q++) if (*q == '[') { lb = q; break; } }
        const char *rb = lb ? strstr(lb, "] = ") : NULL;
        if (lb && rb && rb < end) {
            const char *te = lb;
            while (te > ts && te[-1] == ' ') te--;
            bb_u8(recs, AIR_STORE);
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, ts, (int)(te - ts)));
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, lb + 1, (int)(rb - (lb + 1))));
            bb_uleb(recs, (unsigned long long)bst_intern_n(st, rb + 4, (int)(end - (rb + 4))));
            return;
        }
    }
}

/* ---------- In-linker AIR\x01 -> Python (.pycode) materializer for .so and exe ---------- */

static unsigned long long air_rd_uleb(const unsigned char *buf, int *pos, int end)
{
    unsigned long long val = 0;
    int shift = 0;
    while (*pos < end) {
        unsigned char b = buf[(*pos)++];
        val |= ((unsigned long long)(b & 0x7f)) << shift;
        if (!(b & 0x80))
            break;
        shift += 7;
    }
    return val;
}

static void py_indent(AStrBuf *out, int depth)
{
    int i;
    for (i = 0; i < depth; i++)
        asb_append(out, "    ", 4);
}

typedef struct {
    char name[96];
    char ty[24];
    int off;
    int size;
    int align;
    int is_const;
    int escaped;
} AddrVar;

static int astir_is_scalar_ty(const char *ty)
{
    if (!ty || !ty[0]) return 0;
    return strcmp(ty, "i8") == 0 || strcmp(ty, "u8") == 0 ||
           strcmp(ty, "i16") == 0 || strcmp(ty, "u16") == 0 ||
           strcmp(ty, "i32") == 0 || strcmp(ty, "u32") == 0 ||
           strcmp(ty, "i64") == 0 || strcmp(ty, "u64") == 0 ||
           strcmp(ty, "f32") == 0 || strcmp(ty, "f64") == 0 ||
           strcmp(ty, "ptr") == 0 || strcmp(ty, "bool") == 0;
}

static int is_ident_ch(char c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9') || c == '_';
}

static int find_addr_var(const AddrVar *av, int nav, const char *name, int nlen)
{
    int i;
    for (i = 0; i < nav; i++) {
        if ((int)strlen(av[i].name) == nlen && memcmp(av[i].name, name, nlen) == 0)
            return i;
    }
    return -1;
}

static void parse_agg_ty(const char *tb, int *sz_out, int *al_out)
{
    int sz = 8, al = 8;
    if (memcmp(tb, "agg", 3) == 0) {
        int psz = 0, pal = 0;
        if (sscanf(tb + 3, "%d_%d", &psz, &pal) >= 1) {
            sz = psz > 0 ? psz : 1;
            al = pal > 0 ? pal : 1;
        }
    }
    *sz_out = sz;
    *al_out = al;
}

static int is_wrapper_callee(const char *cs, int clen)
{
    if (clen <= 0) return 1;
    if ((clen == 3 && memcmp(cs, "ptr", 3) == 0) ||
        (clen == 4 && memcmp(cs, "bool", 4) == 0) ||
        (clen == 2 && (cs[0] == 'i' || cs[0] == 'u') && cs[1] == '8') ||
        (clen == 3 && (cs[0] == 'i' || cs[0] == 'u' || cs[0] == 'f') &&
         ((cs[1] == '1' && cs[2] == '6') || (cs[1] == '3' && cs[2] == '2') || (cs[1] == '6' && cs[2] == '4'))))
        return 1;
    if ((clen > 3 && (memcmp(cs, "ld_", 3) == 0 || memcmp(cs, "st_", 3) == 0)) ||
        (clen > 4 && (memcmp(cs, "ldu_", 4) == 0 || memcmp(cs, "stu_", 4) == 0)) ||
        (clen >= 15 && memcmp(cs, "__tcc_align_", 12) == 0))
        return 1;
    return 0;
}

typedef struct {
    char *name;
    unsigned long long noescape_mask;
} FuncNoEscape;

static FuncNoEscape *cur_fne = NULL;
static int cur_nfne = 0;
static int cur_fne_cap = 0;

static int callee_param_noescape(const char *cs, int clen, int arg_idx)
{
    int i;
    if (arg_idx < 0 || arg_idx >= 64)
        return 0;
    for (i = 0; i < cur_nfne; i++) {
        if ((int)strlen(cur_fne[i].name) == clen && memcmp(cur_fne[i].name, cs, clen) == 0)
            return (cur_fne[i].noescape_mask & (1ULL << arg_idx)) != 0;
    }
    /* Unknown / external / indirect callee: conservatively may escape. */
    return 0;
}

static int is_load_callee(const char *cs, int clen)
{
    return (clen > 3 && memcmp(cs, "ld_", 3) == 0) ||
           (clen > 4 && memcmp(cs, "ldu_", 4) == 0);
}

static int expr_mentions_ident(const char *e, const char *id, int idlen)
{
    int in_str = 0;
    char qch = 0;
    const char *p = e;
    if (!e || idlen <= 0) return 0;
    while (*p) {
        if (in_str) {
            if (*p == '\\' && p[1]) p += 2;
            else { if (*p == qch) in_str = 0; p++; }
            continue;
        }
        if (*p == '"' || *p == '\'') { in_str = 1; qch = *p++; continue; }
        if (is_ident_ch(*p) && !(*p >= '0' && *p <= '9')) {
            const char *s = p;
            while (*p && is_ident_ch(*p)) p++;
            if ((int)(p - s) == idlen && memcmp(s, id, idlen) == 0 &&
                (s == e || s[-1] != '.'))
                return 1;
            continue;
        }
        p++;
    }
    return 0;
}

/* Soundness check: returns 1 if any occurrence of parameter `id` in expression `e`
 * might allow the pointer value to escape (returned, stored to memory, assigned to
 * another variable, passed to a function call, or address-taken).
 * allow_top_addr=1: `e` is the destination address of AIR_STORE (dereferenced, not stored).
 * allow_cond=1: `e` is AIR_COND (only tested/compared, never stored or returned). */
static int expr_param_escapes(const char *e, const char *id, int idlen, int allow_top_addr, int allow_cond)
{
    int in_str = 0;
    char qch = 0;
    const char *p = e;
    if (!e || idlen <= 0) return 0;
    while (*p) {
        if (in_str) {
            if (*p == '\\' && p[1]) p += 2;
            else { if (*p == qch) in_str = 0; p++; }
            continue;
        }
        if (*p == '"' || *p == '\'') { in_str = 1; qch = *p++; continue; }
        if (is_ident_ch(*p) && !(*p >= '0' && *p <= '9')) {
            const char *s = p;
            while (*p && is_ident_ch(*p)) p++;
            if ((int)(p - s) == idlen && memcmp(s, id, idlen) == 0 &&
                (s == e || s[-1] != '.')) {
                /* Walk enclosing call parens backward from s. */
                const char *q = s;
                int depth = 0;
                int inside_load = 0;
                int inside_nonwrapper_call = 0;
                int inside_addr = 0;
                while (q > e) {
                    q--;
                    if (*q == ')') depth++;
                    else if (*q == '(') {
                        if (depth == 0) {
                            const char *ce = q;
                            const char *cs;
                            while (ce > e && (ce[-1] == ' ' || ce[-1] == '\t')) ce--;
                            cs = ce;
                            while (cs > e && is_ident_ch(cs[-1])) cs--;
                            if (cs < ce) {
                                int clen = (int)(ce - cs);
                                if (clen == 4 && memcmp(cs, "addr", 4) == 0) {
                                    inside_addr = 1;
                                    break;
                                } else if (is_load_callee(cs, clen)) {
                                    inside_load = 1;
                                    break;
                                } else if (!is_wrapper_callee(cs, clen)) {
                                    inside_nonwrapper_call = 1;
                                    break;
                                }
                            }
                        } else {
                            depth--;
                        }
                    }
                }
                if (inside_addr || inside_nonwrapper_call)
                    return 1;
                if (inside_load)
                    continue;
                if (allow_top_addr || allow_cond)
                    continue;
                return 1;
            }
            continue;
        }
        p++;
    }
    return 0;
}

static void record_func_noescape(const char *name, unsigned long long mask)
{
    int i;
    for (i = 0; i < cur_nfne; i++) {
        if (strcmp(cur_fne[i].name, name) == 0) {
            cur_fne[i].noescape_mask = 0;
            return;
        }
    }
    if (cur_nfne >= cur_fne_cap) {
        cur_fne_cap = cur_fne_cap ? cur_fne_cap * 2 : 64;
        cur_fne = tcc_realloc(cur_fne, cur_fne_cap * sizeof(FuncNoEscape));
    }
    cur_fne[cur_nfne].name = tcc_strdup(name);
    cur_fne[cur_nfne].noescape_mask = mask;
    cur_nfne++;
}

static int addr_is_direct_call_arg(const char *e, const char *p, const char *endp)
{
    const char *q = endp + 1;
    int depth = 0;
    int arg_idx = 0;
    while (*q == ' ' || *q == '\t') q++;
    if (*q != ',' && *q != ')')
        return 0;
    q = p;
    while (q > e && (q[-1] == ' ' || q[-1] == '\t')) q--;
    if (q == e || (q[-1] != '(' && q[-1] != ','))
        return 0;
    while (q > e) {
        q--;
        if (*q == ')') depth++;
        else if (*q == ',' && depth == 0) {
            arg_idx++;
        } else if (*q == '(') {
            if (depth == 0) {
                const char *ce = q;
                const char *cs;
                while (ce > e && (ce[-1] == ' ' || ce[-1] == '\t')) ce--;
                cs = ce;
                while (cs > e && is_ident_ch(cs[-1])) cs--;
                if (cs == ce) return 0;
                if (is_wrapper_callee(cs, (int)(ce - cs))) return 0;
                return callee_param_noescape(cs, (int)(ce - cs), arg_idx);
            }
            depth--;
        }
    }
    return 0;
}

static void add_addr_var(AddrVar *av, int *nav, int max_av, const char *name, int nlen, const char *ty, int tlen, int escaped)
{
    char tb[24];
    const char *tstr = NULL;
    int ic = 0;
    int idx = find_addr_var(av, *nav, name, nlen);
    if (tlen > 0 && tlen < 23) {
        memcpy(tb, ty, tlen);
        tb[tlen] = 0;
        if (memcmp(tb, "c_", 2) == 0) {
            ic = 1;
            tstr = tb + 2;
        } else {
            tstr = tb;
        }
    }
    if (idx >= 0) {
        if (!ic) av[idx].is_const = 0;
        if (escaped) av[idx].escaped = 1;
        if (tstr) {
            if (memcmp(tstr, "agg", 3) == 0 && memcmp(av[idx].ty, "agg", 3) != 0) {
                snprintf(av[idx].ty, sizeof(av[idx].ty), "%s", tstr);
                parse_agg_ty(tstr, &av[idx].size, &av[idx].align);
            } else if (astir_is_scalar_ty(tstr) && !astir_is_scalar_ty(av[idx].ty) && memcmp(av[idx].ty, "agg", 3) != 0) {
                snprintf(av[idx].ty, sizeof(av[idx].ty), "%s", tstr);
            }
        }
        return;
    }
    if (*nav >= max_av || nlen <= 0 || nlen >= 95)
        return;
    idx = (*nav)++;
    memcpy(av[idx].name, name, nlen);
    av[idx].name[nlen] = 0;
    av[idx].is_const = ic;
    av[idx].escaped = escaped ? 1 : 0;
    if (tstr && tstr[0]) {
        snprintf(av[idx].ty, sizeof(av[idx].ty), "%s", tstr);
    } else {
        snprintf(av[idx].ty, sizeof(av[idx].ty), "i64");
    }
    parse_agg_ty(av[idx].ty, &av[idx].size, &av[idx].align);
    av[idx].off = idx * 8;
}

static int expr_mentions_ident_outside_addr(const char *e, const char *id, int idlen)
{
    int in_str = 0;
    char qch = 0;
    const char *p = e;
    if (!e || idlen <= 0) return 0;
    while (*p) {
        if (in_str) {
            if (*p == '\\' && p[1]) p += 2;
            else { if (*p == qch) in_str = 0; p++; }
            continue;
        }
        if (*p == '"' || *p == '\'') { in_str = 1; qch = *p++; continue; }
        if (memcmp(p, "addr(", 5) == 0 && (p == e || !is_ident_ch(p[-1]))) {
            const char *q = p + 5;
            while (*q && *q != ')') q++;
            if (*q == ')') { p = q + 1; continue; }
        }
        if (is_ident_ch(*p) && !(*p >= '0' && *p <= '9')) {
            const char *s = p;
            while (*p && is_ident_ch(*p)) p++;
            if ((int)(p - s) == idlen && memcmp(s, id, idlen) == 0 &&
                (s == e || s[-1] != '.'))
                return 1;
            continue;
        }
        p++;
    }
    return 0;
}

static void scan_expr_for_addr(const char *e, AddrVar *av, int *nav, int max_av)
{
    int in_str = 0;
    char qch = 0;
    const char *p = e;
    if (!e) return;
    while (*p) {
        if (in_str) {
            if (*p == '\\' && p[1]) p += 2;
            else { if (*p == qch) in_str = 0; p++; }
            continue;
        }
        if (*p == '"' || *p == '\'') {
            in_str = 1; qch = *p++; continue;
        }
        if (memcmp(p, "addr(", 5) == 0 && (p == e || !is_ident_ch(p[-1]))) {
            const char *ns = p + 5;
            const char *ne = ns;
            while (*ne && is_ident_ch(*ne)) ne++;
            const char *ts = NULL, *te = NULL;
            const char *endp = ne;
            if (*endp == ':') {
                ts = endp + 1;
                te = ts;
                while (*te && is_ident_ch(*te)) te++;
                endp = te;
            }
            if (*endp == ')' && ne > ns) {
                int esc = !addr_is_direct_call_arg(e, p, endp);
                if (!esc) {
                    /* Find the closing ')' of the enclosing call that receives addr(x);
                     * if x is read later in the same expression after that call returns,
                     * the post-statement mirror reload would be too late. */
                    const char *cp = endp + 1;
                    int cdepth = 0, cin_str = 0;
                    char cq = 0;
                    while (*cp) {
                        if (cin_str) {
                            if (*cp == '\\' && cp[1]) cp += 2;
                            else { if (*cp == cq) cin_str = 0; cp++; }
                            continue;
                        }
                        if (*cp == '"' || *cp == '\'') { cin_str = 1; cq = *cp++; continue; }
                        if (*cp == '(') cdepth++;
                        else if (*cp == ')') {
                            if (cdepth == 0) { cp++; break; }
                            cdepth--;
                        }
                        cp++;
                    }
                    if (*cp && expr_mentions_ident_outside_addr(cp, ns, (int)(ne - ns)))
                        esc = 1;
                }
                add_addr_var(av, nav, max_av, ns, (int)(ne - ns), ts, ts ? (int)(te - ts) : 0, esc);
                p = endp + 1;
                continue;
            }
        }
        p++;
    }
}

static AddrVar *cur_av = NULL;
static int cur_nav = 0;
static int cur_mirror = 0;

static int av_is_mirrored(const AddrVar *av, int nav, int idx)
{
    return cur_mirror && idx >= 0 && idx < nav && idx < 64 && !av[idx].escaped && astir_is_scalar_ty(av[idx].ty);
}

static unsigned long long expr_addr_mask(const char *e)
{
    int in_str = 0;
    char qch = 0;
    const char *p = e;
    unsigned long long mask = 0;
    if (!e || cur_nav <= 0) return 0;
    while (*p) {
        if (in_str) {
            if (*p == '\\' && p[1]) p += 2;
            else { if (*p == qch) in_str = 0; p++; }
            continue;
        }
        if (*p == '"' || *p == '\'') { in_str = 1; qch = *p++; continue; }
        if (memcmp(p, "addr(", 5) == 0 && (p == e || !is_ident_ch(p[-1]))) {
            const char *ns = p + 5;
            const char *ne = ns;
            const char *endp;
            while (*ne && is_ident_ch(*ne)) ne++;
            endp = ne;
            if (*endp == ':') {
                endp++;
                while (*endp && is_ident_ch(*endp)) endp++;
            }
            if (*endp == ')' && ne > ns) {
                int idx = find_addr_var(cur_av, cur_nav, ns, (int)(ne - ns));
                if (idx >= 0 && idx < 64 && av_is_mirrored(cur_av, cur_nav, idx))
                    mask |= (1ULL << idx);
                p = endp + 1;
                continue;
            }
        }
        p++;
    }
    return mask;
}

static void py_emit_mirror_sync(AStrBuf *out, int depth, int in_for_step,
                                unsigned long long mask, int is_reload, int skip_idx)
{
    int i;
    if (!mask) return;
    for (i = 0; i < cur_nav && i < 64; i++) {
        if (!(mask & (1ULL << i)) || i == skip_idx)
            continue;
        if (is_reload && cur_av[i].is_const)
            continue;
        if (!in_for_step)
            py_indent(out, depth);
        if (!is_reload)
            asb_printf(out, "st_%s(_af + %d, %s)\n", cur_av[i].ty, cur_av[i].off, cur_av[i].name);
        else
            asb_printf(out, "%s = ld_%s(_af + %d)\n", cur_av[i].name, cur_av[i].ty, cur_av[i].off);
    }
}

/* Translate C logical ops (&&, ||) in an expression to Python (and, or) */
static void py_append_expr(AStrBuf *out, const char *e)
{
    int in_str = 0;
    char qch = 0;
    const char *p = e;
    if (!e)
        return;
    while (*p) {
        if (in_str) {
            asb_append(out, p, 1);
            if (*p == '\\' && p[1]) {
                p++;
                asb_append(out, p, 1);
            } else if (*p == qch) {
                in_str = 0;
            }
            p++;
            continue;
        }
        if (*p == '"' || *p == '\'') {
            in_str = 1;
            qch = *p;
            asb_append(out, p, 1);
            p++;
            continue;
        }
        if (p[0] == '&' && p[1] == '&') {
            asb_append(out, " and ", 5);
            p += 2;
        } else if (p[0] == '|' && p[1] == '|') {
            asb_append(out, " or ", 4);
            p += 2;
        } else if (cur_nav > 0 && memcmp(p, "addr(", 5) == 0 && (p == e || !is_ident_ch(p[-1]))) {
            const char *ns = p + 5;
            const char *ne = ns;
            while (*ne && is_ident_ch(*ne)) ne++;
            const char *endp = ne;
            if (*endp == ':') {
                endp++;
                while (*endp && is_ident_ch(*endp)) endp++;
            }
            if (*endp == ')' && ne > ns) {
                int idx = find_addr_var(cur_av, cur_nav, ns, (int)(ne - ns));
                if (idx >= 0) {
                    asb_printf(out, "(_af + %d)", cur_av[idx].off);
                    p = endp + 1;
                    continue;
                }
            }
            asb_append(out, p, 1);
            p++;
        } else if (cur_nav > 0 && is_ident_ch(*p) && !(*p >= '0' && *p <= '9') &&
                   (p == e || (!is_ident_ch(p[-1]) && p[-1] != '.'))) {
            const char *ne = p;
            while (*ne && is_ident_ch(*ne)) ne++;
            int idx = (*ne != '(') ? find_addr_var(cur_av, cur_nav, p, (int)(ne - p)) : -1;
            if (idx >= 0 && astir_is_scalar_ty(cur_av[idx].ty) && !av_is_mirrored(cur_av, cur_nav, idx)) {
                asb_printf(out, "ld_%s(_af + %d)", cur_av[idx].ty, cur_av[idx].off);
            } else {
                asb_append(out, p, (int)(ne - p));
            }
            p = ne;
        } else {
            asb_append(out, p, 1);
            p++;
        }
    }
}

typedef struct {
    int kind; /* 1=if, 2=while, 3=for, 4=do, 5=try */
    int has_body_stmt;
    int in_cond;
    int in_step;
    int saved_depth;
    char cond[512];
    AStrBuf cond_stmts;
    AStrBuf step;
} PyBlockFrame;

static int py_active_buf_owner(const PyBlockFrame *stk, int sp)
{
    int k;
    for (k = sp - 1; k >= 0; k--) {
        if (stk[k].in_cond || stk[k].in_step)
            return k;
    }
    return -1;
}

static void py_emit_buffered_lines(AStrBuf *dst, int base_depth, const AStrBuf *src)
{
    const char *sp_p;
    if (!src->data || src->len <= 0)
        return;
    sp_p = src->data;
    while (*sp_p) {
        const char *nl = strchr(sp_p, '\n');
        int sl = nl ? (int)(nl - sp_p) : (int)strlen(sp_p);
        if (sl > 0) {
            py_indent(dst, base_depth);
            asb_append(dst, sp_p, sl);
            asb_append(dst, "\n", 1);
        }
        if (!nl)
            break;
        sp_p = nl + 1;
    }
}

/* Expand ~name -> _u{u_idx}_name in an AIR strtab entry (PCCIR LTO internal linkage pattern) */
static char *astir_expand_tilde_str(const char *s, int slen, int u_idx)
{
    AStrBuf dst;
    int i = 0;
    memset(&dst, 0, sizeof(dst));
    while (i < slen) {
        char c = s[i];
        if (c == '\'' || c == '"') {
            char q = c;
            asb_append(&dst, s + i, 1);
            i++;
            while (i < slen) {
                char sc = s[i];
                asb_append(&dst, s + i, 1);
                i++;
                if (sc == '\\' && i < slen) {
                    asb_append(&dst, s + i, 1);
                    i++;
                } else if (sc == q) {
                    break;
                }
            }
            continue;
        }
        if (c == '~' && i + 1 < slen &&
            ((s[i + 1] >= 'a' && s[i + 1] <= 'z') ||
             (s[i + 1] >= 'A' && s[i + 1] <= 'Z') || s[i + 1] == '_')) {
            int start = ++i;
            while (i < slen &&
                   ((s[i] >= 'a' && s[i] <= 'z') || (s[i] >= 'A' && s[i] <= 'Z') ||
                    (s[i] >= '0' && s[i] <= '9') || s[i] == '_'))
                i++;
            asb_printf(&dst, "_u%d_", u_idx);
            asb_append(&dst, s + start, i - start);
            continue;
        }
        asb_append(&dst, s + i, 1);
        i++;
    }
    if (!dst.data)
        return tcc_strdup("");
    return dst.data;
}

static int astir_format_final_sym(TCCState *s1, int sym_idx, const ElfW(Sym) *es,
                                  const char *sname, int c_chunk_idx, char *buf, int bufsz)
{
    if (ELFW(ST_BIND)(es->st_info) == STB_LOCAL) {
        int u_idx = c_chunk_idx;
        int orig_idx;
        char tmp[220];
        if (sym_idx > 0 && sym_idx < s1->air_sym_origin_cap && s1->air_sym_orig_idx[sym_idx] > 0) {
            u_idx = s1->air_sym_u_idx[sym_idx];
            orig_idx = s1->air_sym_orig_idx[sym_idx];
        } else {
            orig_idx = astir_local_sym_ord(s1->symtab, sym_idx);
        }
        if (u_idx < 0)
            return 0;
        astir_py_ident(sname, tmp, sizeof(tmp));
        snprintf(buf, bufsz, "_u%d_s%d_%s", u_idx, orig_idx, tmp);
        return 1;
    }
    astir_py_ident(sname, buf, bufsz);
    return 1;
}


typedef struct {
    int sj_id;
    int owner_sp;
} PySjFrame;

static int is_setjmp_name(const char *s, int len)
{
    return (len == 6 && memcmp(s, "setjmp", 6) == 0) ||
           (len == 7 && memcmp(s, "_setjmp", 7) == 0) ||
           (len == 8 && memcmp(s, "__setjmp", 8) == 0) ||
           (len == 9 && memcmp(s, "sigsetjmp", 9) == 0) ||
           (len == 10 && memcmp(s, "_sigsetjmp", 10) == 0) ||
           (len == 11 && memcmp(s, "__sigsetjmp", 11) == 0);
}

/* Find a setjmp/_setjmp/sigsetjmp(buf[, mask]) call in expr.
 * Extracts first argument into buf_out, and rewrites the call to _sj_v<sj_id> in rew_out.
 * Returns 1 if found, 0 otherwise. */
static int extract_setjmp_call(const char *expr, char *buf_out, size_t buf_sz,
                               char *rew_out, size_t rew_sz, int sj_id)
{
    const char *p = expr;
    int in_sq = 0, in_dq = 0;
    if (!expr) return 0;
    while (*p) {
        if (*p == '\\' && (in_sq || in_dq) && p[1]) { p += 2; continue; }
        if (*p == '\'' && !in_dq) { in_sq = !in_sq; p++; continue; }
        if (*p == '"' && !in_sq) { in_dq = !in_dq; p++; continue; }
        if (!in_sq && !in_dq && isid((unsigned char)*p)) {
            const char *id_start = p;
            while (isid((unsigned char)*p) || isnum((unsigned char)*p)) p++;
            int id_len = (int)(p - id_start);
            if (*p == '(' && is_setjmp_name(id_start, id_len)) {
                const char *arg_start = p + 1;
                const char *q = arg_start;
                const char *arg1_end = NULL;
                int par = 1, sq2 = 0, dq2 = 0;
                while (*q && par > 0) {
                    if (*q == '\\' && (sq2 || dq2) && q[1]) { q += 2; continue; }
                    if (*q == '\'' && !dq2) { sq2 = !sq2; q++; continue; }
                    if (*q == '"' && !sq2) { dq2 = !dq2; q++; continue; }
                    if (!sq2 && !dq2) {
                        if (*q == '(') par++;
                        else if (*q == ')') {
                            par--;
                            if (par == 0) {
                                if (!arg1_end) arg1_end = q;
                                break;
                            }
                        } else if (*q == ',' && par == 1 && !arg1_end) {
                            arg1_end = q;
                        }
                    }
                    q++;
                }
                if (par == 0 && arg1_end) {
                    const char *call_end = q + 1;
                    size_t blen = (size_t)(arg1_end - arg_start);
                    if (buf_out && buf_sz > 0) {
                        if (blen >= buf_sz) blen = buf_sz - 1;
                        memcpy(buf_out, arg_start, blen);
                        buf_out[blen] = 0;
                    }
                    if (rew_out && rew_sz > 0) {
                        size_t pre = (size_t)(id_start - expr);
                        int n = snprintf(rew_out, rew_sz, "%.*s_sj_v%d%s",
                                         (int)pre, expr, sj_id, call_end);
                        if (n < 0) rew_out[0] = 0;
                    }
                    return 1;
                }
            }
            continue;
        }
        p++;
    }
    return 0;
}

static void py_close_sj_frames(AStrBuf *out, int *depth, PySjFrame *sj_stk, int *sj_sp, int target_sp)
{
    while (*sj_sp > 0 && sj_stk[*sj_sp - 1].owner_sp >= target_sp) {
        int id = sj_stk[--(*sj_sp)].sj_id;
        py_indent(out, *depth);
        asb_printf(out, "break\n");
        (*depth)--;
        py_indent(out, *depth);
        asb_printf(out, "except _LongJmp as _lj:\n");
        py_indent(out, *depth + 1);
        asb_printf(out, "if _lj.buf != _sj_b%d:\n", id);
        py_indent(out, *depth + 2);
        asb_printf(out, "raise\n");
        py_indent(out, *depth + 1);
        asb_printf(out, "SP = _sj_sp%d\n", id);
        py_indent(out, *depth + 1);
        asb_printf(out, "_sj_v%d = _lj.val\n", id);
        (*depth)--;
    }
}

/* ---------- LibPy inline intrinsics (.pyabi) ----------
 * The memory owner (LibPy) publishes, in the .pyabi resource of the library linked
 * against, one line per inlinable intrinsic:
 *     <name> TAB <e|s> TAB <nparams> TAB <template with $0..$N-1>
 * preceded by "#pyabi <hash>". The materializer replaces calls `name(a0, ...)` in the
 * generated Python with the template, each `$i` becoming "(<ai>)". It knows nothing about
 * the memory layout: whatever LibPy changes in its intrinsics is picked up at the next link.
 * 'e' templates are expressions (emitted parenthesized, anywhere); 's' templates are
 * statements (only when the call is a whole line). Calls that do not fit stay calls. */

typedef struct {
    char *name;
    int name_len;
    char kind;
    int nparams;
    char *tmpl;
} PyAbiEnt;

static PyAbiEnt *pyabi_tab;
static int pyabi_n;
static char pyabi_hash[64];

static void pyabi_free(void)
{
    int i;
    for (i = 0; i < pyabi_n; i++) {
        tcc_free(pyabi_tab[i].name);
        tcc_free(pyabi_tab[i].tmpl);
    }
    tcc_free(pyabi_tab);
    pyabi_tab = NULL;
    pyabi_n = 0;
    pyabi_hash[0] = 0;
}

static char *pyabi_strndup(const char *s, int n)
{
    char *r = tcc_malloc(n + 1);
    memcpy(r, s, n);
    r[n] = 0;
    return r;
}

/* Parse "#pyabi <hash>\n<name>\t<k>\t<n>\t<tmpl>\n..." */
static void pyabi_parse(const char *txt, int len)
{
    int pos = 0;
    pyabi_free();
    while (pos < len) {
        int eol = pos, t1, t2, t3;
        while (eol < len && txt[eol] != '\n')
            eol++;
        if (eol - pos > 7 && !memcmp(txt + pos, "#pyabi ", 7)) {
            int hl = eol - pos - 7;
            if (hl > (int)sizeof(pyabi_hash) - 1)
                hl = (int)sizeof(pyabi_hash) - 1;
            memcpy(pyabi_hash, txt + pos + 7, hl);
            pyabi_hash[hl] = 0;
        } else if (eol > pos && txt[pos] != '#') {
            t1 = pos;
            while (t1 < eol && txt[t1] != '\t') t1++;
            t2 = t1 + 1;
            while (t2 < eol && txt[t2] != '\t') t2++;
            t3 = t2 + 1;
            while (t3 < eol && txt[t3] != '\t') t3++;
            if (t3 < eol && t1 > pos && t2 == t1 + 2) {
                PyAbiEnt *e;
                pyabi_tab = tcc_realloc(pyabi_tab, (pyabi_n + 1) * sizeof(PyAbiEnt));
                e = &pyabi_tab[pyabi_n++];
                e->name = pyabi_strndup(txt + pos, t1 - pos);
                e->name_len = t1 - pos;
                e->kind = txt[t1 + 1];
                e->nparams = atoi(txt + t2 + 1);
                e->tmpl = pyabi_strndup(txt + t3 + 1, eol - t3 - 1);
            }
        }
        pos = eol + 1;
    }
}

static PyAbiEnt *pyabi_lookup(const char *s, int n)
{
    int i;
    for (i = 0; i < pyabi_n; i++)
        if (pyabi_tab[i].name_len == n && !memcmp(pyabi_tab[i].name, s, n))
            return &pyabi_tab[i];
    return NULL;
}

static int py_is_idch(int c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_';
}

/* End (exclusive) of the Python string literal starting with a quote at s[i]. */
static int py_skip_string(const char *s, int i, int n)
{
    char q = s[i];
    if (i + 2 < n && s[i + 1] == q && s[i + 2] == q) {
        i += 3;
        while (i < n) {
            if (s[i] == '\\') {
                i += 2;
            } else if (i + 2 < n && s[i] == q && s[i + 1] == q && s[i + 2] == q) {
                return i + 3;
            } else {
                i++;
            }
        }
        return n;
    }
    i++;
    while (i < n && s[i] != q && s[i] != '\n') {
        if (s[i] == '\\')
            i++;
        i++;
    }
    return i < n ? i + 1 : n;
}

/* Index of the ')' matching the '(' at s[i] (or -1); argument split points (top-level
 * commas) are written to commas[] (at most maxc). */
static int py_match_paren(const char *s, int i, int n, int *commas, int maxc, int *ncommas)
{
    int depth = 0;
    *ncommas = 0;
    while (i < n) {
        char c = s[i];
        if (c == '\'' || c == '"') {
            i = py_skip_string(s, i, n);
            continue;
        }
        if (c == '#') {
            while (i < n && s[i] != '\n') i++;
            continue;
        }
        if (c == '(' || c == '[' || c == '{') {
            depth++;
        } else if (c == ')' || c == ']' || c == '}') {
            depth--;
            if (depth == 0)
                return c == ')' ? i : -1;
        } else if (c == ',' && depth == 1) {
            if (*ncommas < maxc)
                commas[*ncommas] = i;
            (*ncommas)++;
        }
        i++;
    }
    return -1;
}

static void pyabi_rewrite(AStrBuf *out, const char *s, int n, int *count);

static void pyabi_emit(AStrBuf *out, PyAbiEnt *e, const char *s, int *ab, int *ae, int *count)
{
    const char *t = e->tmpl;
    while (*t) {
        if (*t == '$' && t[1] >= '0' && t[1] <= '9') {
            int k = 0;
            t++;
            while (*t >= '0' && *t <= '9')
                k = k * 10 + (*t++ - '0');
            asb_append(out, "(", 1);
            if (k < e->nparams)
                pyabi_rewrite(out, s + ab[k], ae[k] - ab[k], count);
            asb_append(out, ")", 1);
        } else {
            asb_append(out, t, 1);
            t++;
        }
    }
}

#define PYABI_MAXARGS 8

static void pyabi_rewrite(AStrBuf *out, const char *s, int n, int *count)
{
    int i = 0;
    while (i < n) {
        char c = s[i];
        if (c == '\'' || c == '"') {
            int j = py_skip_string(s, i, n);
            asb_append(out, s + i, j - i);
            i = j;
        } else if (c == '#') {
            int j = i;
            while (j < n && s[j] != '\n') j++;
            asb_append(out, s + i, j - i);
            i = j;
        } else if (py_is_idch(c) && !(c >= '0' && c <= '9')
                   && (i == 0 || (!py_is_idch(s[i - 1]) && s[i - 1] != '.'))) {
            int j = i;
            PyAbiEnt *e;
            while (j < n && py_is_idch(s[j])) j++;
            e = (j < n && s[j] == '(') ? pyabi_lookup(s + i, j - i) : NULL;
            if (e) {
                int commas[PYABI_MAXARGS], nc, k = py_match_paren(s, j, n, commas, PYABI_MAXARGS, &nc);
                int nargs = (k > j + 1) ? nc + 1 : 0;
                int stmt_ok = 0;
                if (k > 0 && e->kind == 's') {
                    int b = i, a = k + 1;
                    while (b > 0 && (s[b - 1] == ' ' || s[b - 1] == '\t')) b--;
                    while (a < n && (s[a] == ' ' || s[a] == '\t')) a++;
                    stmt_ok = (b == 0 || s[b - 1] == '\n') && (a == n || s[a] == '\n');
                }
                if (k > 0 && nargs == e->nparams && nargs <= PYABI_MAXARGS
                    && (e->kind == 'e' || stmt_ok)) {
                    int ab[PYABI_MAXARGS], ae[PYABI_MAXARGS], q;
                    for (q = 0; q < nargs; q++) {
                        ab[q] = q == 0 ? j + 1 : commas[q - 1] + 1;
                        ae[q] = q == nargs - 1 ? k : commas[q];
                    }
                    if (e->kind == 'e')
                        asb_append(out, "(", 1);
                    pyabi_emit(out, e, s, ab, ae, count);
                    if (e->kind == 'e')
                        asb_append(out, ")", 1);
                    (*count)++;
                    i = k + 1;
                } else {
                    asb_append(out, s + i, j - i);
                    i = j;
                }
            } else {
                asb_append(out, s + i, j - i);
                i = j;
            }
        } else {
            asb_append(out, s + i, 1);
            i++;
        }
    }
}

/* Find the .pyabi resource: from a linked libpy.so (captured by tcc_load_dll) or from
 * objects merged into this link (static libpy.a member). Returns 1 if a table is loaded. */
static int pyabi_load(TCCState *s1)
{
    int i;
    if (s1->astir_pyabi) {
        pyabi_parse(s1->astir_pyabi, s1->astir_pyabi_len);
        return pyabi_n > 0;
    }
    for (i = 1; i < s1->nb_sections; i++) {
        Section *sc = s1->sections[i];
        if (!strcmp(sc->name, ".pyabi") && sc->data && sc->data_offset > 0) {
            pyabi_parse((const char *)sc->data, (int)sc->data_offset);
            return pyabi_n > 0;
        }
    }
    return 0;
}

/* Substitute LibPy inline intrinsics in the materialized program text. */
static void pyabi_inline(TCCState *s1, AStrBuf *py)
{
    AStrBuf out;
    int count = 0, nl;
    if (s1->astir_inline == 0 || !pyabi_load(s1))
        return;
    memset(&out, 0, sizeof(out));
    /* keep the first line ("# materialized by ...") first, then the ABI stamp */
    nl = 0;
    while (nl < py->len && py->data[nl] != '\n') nl++;
    if (nl < py->len) nl++;
    asb_append(&out, py->data, nl);
    asb_printf(&out, "__pyabi__ = '%s'\n", pyabi_hash);
    pyabi_rewrite(&out, py->data + nl, py->len - nl, &count);
    tcc_free(py->data);
    *py = out;
    pyabi_free();
}

/* Allocate a data section in the flat memory honoring its alignment: the heap returns
 * MAX_ALIGN-aligned blocks; sections with larger sh_addralign go through memalign. */
static void astir_emit_sec_alloc(AStrBuf *py, const char *var, Section *sec, unsigned long len)
{
    if (sec->sh_addralign > MAX_ALIGN)
        asb_printf(py, "%s = builtin_memalign(%lu, %lu)\n", var, (unsigned long)sec->sh_addralign, len);
    else
        asb_printf(py, "%s = builtin_malloc(%lu)\n", var, len);
}

static void astir_materialize_to_pycode(TCCState *s1)
{
    Section *air_sec = find_section(s1, ".astir");
    Section *py_sec;
    AStrBuf py;
    unsigned char *dst;
    int pos, total;

    if (!air_sec || !air_sec->data || air_sec->data_offset < 8)
        return;

    memset(&py, 0, sizeof(py));
    cur_mirror = TCC_ASTIR_STACK_MIRROR(s1);
    asb_printf(&py, "# materialized by astir-tcc (.pycode)\n");
    asb_printf(&py, "_STACK_SZ = globals().get('_STACK_SIZE', 16384) or 16384\n");
    asb_printf(&py, "_STACK_BASE = builtin_malloc(_STACK_SZ)\n");
    asb_printf(&py, "SP = _STACK_BASE\n");
    asb_printf(&py, "HP = SP + _STACK_SZ\n");

    /* Pass 0 (when -fastir-stack-mirror is active): analyze every defined function
     * across all linked .astir units to prove which pointer parameters never escape. */
    cur_fne = NULL;
    cur_nfne = 0;
    cur_fne_cap = 0;
    total = (int)air_sec->data_offset;
    if (cur_mirror) {
        int pre_pos = 0, pre_u = 0;
        while (pre_pos + 8 <= total) {
            unsigned int plen;
            int pp, pend, scount, i;
            char **stab;
            if (memcmp(air_sec->data + pre_pos, "AIR\x01", 4) != 0)
                break;
            plen = (unsigned int)air_sec->data[pre_pos + 4]
                 | ((unsigned int)air_sec->data[pre_pos + 5] << 8)
                 | ((unsigned int)air_sec->data[pre_pos + 6] << 16)
                 | ((unsigned int)air_sec->data[pre_pos + 7] << 24);
            pre_pos += 8;
            if (pre_pos + (int)plen > total)
                break;
            pp = pre_pos;
            pend = pre_pos + (int)plen;
            pre_pos = pend;
            scount = (int)air_rd_uleb(air_sec->data, &pp, pend);
            stab = tcc_malloc((scount + 1) * sizeof(char *));
            stab[0] = tcc_strdup("");
            for (i = 1; i <= scount; i++) {
                int slen = (int)air_rd_uleb(air_sec->data, &pp, pend);
                const char *raw_s = (const char *)(air_sec->data + pp);
                if (pp + slen > pend) slen = pend - pp;
                int has_tilde = 0; { int k; for (k = 0; k < slen; k++) if (raw_s[k] == '~') { has_tilde = 1; break; } }
                if (has_tilde) {
                    stab[i] = astir_expand_tilde_str(raw_s, slen, pre_u);
                } else {
                    stab[i] = tcc_malloc(slen + 1);
                    if (slen > 0) memcpy(stab[i], raw_s, slen);
                    stab[i][slen] = 0;
                }
                pp += slen;
            }
            pre_u++;
            while (pp < pend) {
                unsigned char tag = air_sec->data[pp++];
                if (tag == AIR_FUNC_BEGIN) {
                    int nidx = (int)air_rd_uleb(air_sec->data, &pp, pend);
                    int ridx = (int)air_rd_uleb(air_sec->data, &pp, pend);
                    int nparams = (int)air_rd_uleb(air_sec->data, &pp, pend);
                    const char *pnames[64];
                    int plens[64], np = 0, k;
                    unsigned long long mask = 0;
                    (void)ridx;
                    for (i = 0; i < nparams; i++) {
                        int pn = (int)air_rd_uleb(air_sec->data, &pp, pend);
                        int pt = (int)air_rd_uleb(air_sec->data, &pp, pend);
                        (void)pt;
                        if (np < 64) {
                            pnames[np] = stab[pn];
                            plens[np] = (int)strlen(stab[pn]);
                            if (strcmp(stab[pn], "*_va") != 0)
                                mask |= (1ULL << np);
                            np++;
                        }
                    }
                    int body_start = pp, body_end = pp;
                    while (body_end < pend) {
                        unsigned char ft = air_sec->data[body_end++];
                        if (ft == AIR_FUNC_END) break;
                        else if (ft == AIR_MARK) {
                            int mid = air_sec->data[body_end++];
                            if (mid == 0) (void)air_rd_uleb(air_sec->data, &body_end, pend);
                        } else if (ft == AIR_COND || ft == AIR_CALL || ft == AIR_RETURN ||
                                   ft == AIR_PY_STMT || ft == AIR_EXCEPT || ft == AIR_RAISE || ft == AIR_PY_TOP) {
                            (void)air_rd_uleb(air_sec->data, &body_end, pend);
                        } else if (ft == AIR_SET || ft == AIR_STORE) {
                            (void)air_rd_uleb(air_sec->data, &body_end, pend);
                            (void)air_rd_uleb(air_sec->data, &body_end, pend);
                            (void)air_rd_uleb(air_sec->data, &body_end, pend);
                        } else if (ft == AIR_LINE) {
                            (void)air_rd_uleb(air_sec->data, &body_end, pend);
                            (void)air_rd_uleb(air_sec->data, &body_end, pend);
                        }
                    }
                    pp = body_end;
                    for (k = 0; k < np; k++) {
                        const char *aliases[32];
                        int alens[32], naliases = 1, iter, changed = 1;
                        if (!(mask & (1ULL << k))) continue;
                        aliases[0] = pnames[k];
                        alens[0] = plens[k];
                        for (iter = 0; iter < 6 && changed && (mask & (1ULL << k)); iter++) {
                            int fp = body_start;
                            changed = 0;
                            while (fp < body_end && (mask & (1ULL << k))) {
                                unsigned char ft = air_sec->data[fp++];
                                int ai;
                                if (ft == AIR_FUNC_END) break;
                                else if (ft == AIR_MARK) {
                                    int mid = air_sec->data[fp++];
                                    if (mid == 0) (void)air_rd_uleb(air_sec->data, &fp, body_end);
                                } else if (ft == AIR_COND) {
                                    int eidx = (int)air_rd_uleb(air_sec->data, &fp, body_end);
                                    if (eidx) {
                                        for (ai = 0; ai < naliases; ai++)
                                            if (expr_param_escapes(stab[eidx], aliases[ai], alens[ai], 0, 1))
                                                { mask &= ~(1ULL << k); break; }
                                    }
                                } else if (ft == AIR_CALL || ft == AIR_RETURN) {
                                    int eidx = (int)air_rd_uleb(air_sec->data, &fp, body_end);
                                    if (eidx) {
                                        for (ai = 0; ai < naliases; ai++)
                                            if (expr_param_escapes(stab[eidx], aliases[ai], alens[ai], 0, 0))
                                                { mask &= ~(1ULL << k); break; }
                                    }
                                } else if (ft == AIR_PY_STMT) {
                                    int eidx = (int)air_rd_uleb(air_sec->data, &fp, body_end);
                                    if (eidx) {
                                        for (ai = 0; ai < naliases; ai++)
                                            if (expr_mentions_ident(stab[eidx], aliases[ai], alens[ai]))
                                                { mask &= ~(1ULL << k); break; }
                                    }
                                } else if (ft == AIR_SET) {
                                    int sn = (int)air_rd_uleb(air_sec->data, &fp, body_end);
                                    int st = (int)air_rd_uleb(air_sec->data, &fp, body_end);
                                    int se = (int)air_rd_uleb(air_sec->data, &fp, body_end);
                                    (void)st;
                                    if (se) {
                                        int tainted = 0;
                                        for (ai = 0; ai < naliases; ai++) {
                                            if (expr_param_escapes(stab[se], aliases[ai], alens[ai], 1, 0)) {
                                                mask &= ~(1ULL << k);
                                                tainted = 0;
                                                break;
                                            }
                                            if (expr_param_escapes(stab[se], aliases[ai], alens[ai], 0, 0))
                                                tainted = 1;
                                        }
                                        if (tainted && (mask & (1ULL << k))) {
                                            int found = 0;
                                            for (ai = 0; ai < naliases; ai++) {
                                                if (strcmp(aliases[ai], stab[sn]) == 0) { found = 1; break; }
                                            }
                                            if (!found) {
                                                if (naliases < 32) {
                                                    aliases[naliases] = stab[sn];
                                                    alens[naliases] = (int)strlen(stab[sn]);
                                                    naliases++;
                                                    changed = 1;
                                                } else {
                                                    mask &= ~(1ULL << k);
                                                }
                                            }
                                        }
                                    }
                                } else if (ft == AIR_STORE) {
                                    int st = (int)air_rd_uleb(air_sec->data, &fp, body_end);
                                    int sa = (int)air_rd_uleb(air_sec->data, &fp, body_end);
                                    int sv = (int)air_rd_uleb(air_sec->data, &fp, body_end);
                                    (void)st;
                                    for (ai = 0; ai < naliases; ai++) {
                                        if ((sa && expr_param_escapes(stab[sa], aliases[ai], alens[ai], 1, 0)) ||
                                            (sv && expr_param_escapes(stab[sv], aliases[ai], alens[ai], 0, 0))) {
                                            mask &= ~(1ULL << k);
                                            break;
                                        }
                                    }
                                } else if (ft == AIR_EXCEPT || ft == AIR_RAISE || ft == AIR_PY_TOP) {
                                    (void)air_rd_uleb(air_sec->data, &fp, body_end);
                                } else if (ft == AIR_LINE) {
                                    (void)air_rd_uleb(air_sec->data, &fp, body_end);
                                    (void)air_rd_uleb(air_sec->data, &fp, body_end);
                                }
                            }
                        }
                        if (changed)
                            mask &= ~(1ULL << k);
                    }
                    record_func_noescape(stab[nidx], mask);
                } else if (tag == AIR_MARK) {
                    int mid = air_sec->data[pp++];
                    if (mid == 0) (void)air_rd_uleb(air_sec->data, &pp, pend);
                } else if (tag == AIR_COND || tag == AIR_CALL || tag == AIR_RETURN ||
                           tag == AIR_PY_STMT || tag == AIR_EXCEPT || tag == AIR_RAISE || tag == AIR_PY_TOP) {
                    (void)air_rd_uleb(air_sec->data, &pp, pend);
                } else if (tag == AIR_SET || tag == AIR_STORE) {
                    (void)air_rd_uleb(air_sec->data, &pp, pend);
                    (void)air_rd_uleb(air_sec->data, &pp, pend);
                    (void)air_rd_uleb(air_sec->data, &pp, pend);
                } else if (tag == AIR_LINE) {
                    (void)air_rd_uleb(air_sec->data, &pp, pend);
                    (void)air_rd_uleb(air_sec->data, &pp, pend);
                }
            }
            for (i = 0; i <= scount; i++) tcc_free(stab[i]);
            tcc_free(stab);
        }
    }

    int u_idx = 0;
    int c_chunk_idx = s1->air_chunk_count;
    pos = 0;
    while (pos + 8 <= total) {
        unsigned int plen;
        int p, end, scount, i;
        char **strtab;
        int depth = 0;
        PyBlockFrame stk[256];
        int sp = 0;
        int in_for_step = 0;
        int in_func = 0, func_uses_va_buf = 0, func_has_sj = 0;
        int func_saved_mirror = 0, func_next_sj = 0;
        PySjFrame sj_stk[32];
        int sj_sp = 0;
        int func_has_stmt = 0;
        AddrVar func_av[256];
        int func_nav = 0;

        if (memcmp(air_sec->data + pos, "AIR\x01", 4) != 0)
            break;
        plen = (unsigned int)air_sec->data[pos + 4]
             | ((unsigned int)air_sec->data[pos + 5] << 8)
             | ((unsigned int)air_sec->data[pos + 6] << 16)
             | ((unsigned int)air_sec->data[pos + 7] << 24);
        pos += 8;
        if (pos + (int)plen > total)
            break;

        p = pos;
        end = pos + (int)plen;
        pos = end;

        scount = (int)air_rd_uleb(air_sec->data, &p, end);
        strtab = tcc_malloc((scount + 1) * sizeof(char *));
        strtab[0] = tcc_strdup("");
        for (i = 1; i <= scount; i++) {
            int slen = (int)air_rd_uleb(air_sec->data, &p, end);
            const char *raw_s = (const char *)(air_sec->data + p);
            if (p + slen > end) slen = end - p;
            if (slen > 0 && memchr(raw_s, '~', slen)) {
                strtab[i] = astir_expand_tilde_str(raw_s, slen, u_idx);
            } else {
                strtab[i] = tcc_malloc(slen + 1);
                if (slen > 0)
                    memcpy(strtab[i], raw_s, slen);
                strtab[i][slen] = 0;
            }
            p += slen;
        }
        u_idx++;
        for (i = 1; i <= scount; i++) {
            if (strncmp(strtab[i], "_G_", 3) == 0)
                asb_printf(&py, "class %s(BaseException): pass\n", strtab[i]);
        }

        memset(stk, 0, sizeof(stk));
        while (p < end) {
            unsigned char tag = air_sec->data[p++];
            int buf_k = py_active_buf_owner(stk, sp);
            AStrBuf *cur_out = (buf_k >= 0) ? (stk[buf_k].in_cond ? &stk[buf_k].cond_stmts : &stk[buf_k].step) : &py;
            int cur_depth = (buf_k >= 0) ? (depth - stk[buf_k].saved_depth) : depth;
            (void)in_for_step;

            if (tag == AIR_FUNC_BEGIN) {
                int nidx = (int)air_rd_uleb(air_sec->data, &p, end);
                int ridx = (int)air_rd_uleb(air_sec->data, &p, end);
                int nparams = (int)air_rd_uleb(air_sec->data, &p, end);
                int p_names[64], np_rec = 0;
                (void)ridx;
                asb_printf(&py, "def %s(", strtab[nidx]);
                for (i = 0; i < nparams; i++) {
                    int pn = (int)air_rd_uleb(air_sec->data, &p, end);
                    int pt = (int)air_rd_uleb(air_sec->data, &p, end);
                    (void)pt; if (np_rec < 64) { p_names[np_rec++] = pn; }
                    if (i > 0) asb_append(&py, ", ", 2);
                    asb_append(&py, strtab[pn], (int)strlen(strtab[pn]));
                }
                asb_printf(&py, "):\n");
                /* Pass 1: whole-function scan for addr(local) (D13) */
                func_nav = 0;
                func_uses_va_buf = 0;
                func_has_sj = 0;
                func_next_sj = 0;
                sj_sp = 0;
                int func_has_va_param = (np_rec > 0 && strcmp(strtab[p_names[np_rec - 1]], "*_va") == 0);
                {
                    int sp_scan = p;
                    while (sp_scan < end) {
                        unsigned char stag = air_sec->data[sp_scan++];
                        if (stag == AIR_FUNC_END) break;
                        else if (stag == AIR_FUNC_BEGIN) break;
                        else if (stag == AIR_MARK) {
                            int mid = air_sec->data[sp_scan++];
                            if (mid == 0) (void)air_rd_uleb(air_sec->data, &sp_scan, end);
                        } else if (stag == AIR_COND || stag == AIR_CALL || stag == AIR_RETURN || stag == AIR_PY_STMT) {
                            int eidx = (int)air_rd_uleb(air_sec->data, &sp_scan, end);
                            if (eidx) {
                                scan_expr_for_addr(strtab[eidx], func_av, &func_nav, 256);
                                if (strstr(strtab[eidx], "_va_buf")) func_uses_va_buf = 1;
                                if (stag == AIR_COND && extract_setjmp_call(strtab[eidx], NULL, 0, NULL, 0, 0))
                                    func_has_sj = 1;
                            }
                        } else if (stag == AIR_SET) {
                            int sn = (int)air_rd_uleb(air_sec->data, &sp_scan, end);
                            int st = (int)air_rd_uleb(air_sec->data, &sp_scan, end);
                            int se = (int)air_rd_uleb(air_sec->data, &sp_scan, end);
                            (void)sn; (void)st;
                            if (se) {
                                scan_expr_for_addr(strtab[se], func_av, &func_nav, 256);
                                if (strstr(strtab[se], "_va_buf")) func_uses_va_buf = 1;
                                if (extract_setjmp_call(strtab[se], NULL, 0, NULL, 0, 0))
                                    func_has_sj = 1;
                            }
                        } else if (stag == AIR_STORE) {
                            int st = (int)air_rd_uleb(air_sec->data, &sp_scan, end);
                            int sa = (int)air_rd_uleb(air_sec->data, &sp_scan, end);
                            int sv = (int)air_rd_uleb(air_sec->data, &sp_scan, end);
                            (void)st;
                            if (sa) {
                                scan_expr_for_addr(strtab[sa], func_av, &func_nav, 256);
                                if (strstr(strtab[sa], "_va_buf")) func_uses_va_buf = 1;
                            }
                            if (sv) {
                                scan_expr_for_addr(strtab[sv], func_av, &func_nav, 256);
                                if (strstr(strtab[sv], "_va_buf")) func_uses_va_buf = 1;
                            }
                        } else if (stag == AIR_EXCEPT || stag == AIR_RAISE || stag == AIR_PY_TOP) {
                            (void)air_rd_uleb(air_sec->data, &sp_scan, end);
                        } else if (stag == AIR_LINE) {
                            (void)air_rd_uleb(air_sec->data, &sp_scan, end);
                            (void)air_rd_uleb(air_sec->data, &sp_scan, end);
                        }
                    }
                    if (!func_has_va_param) func_uses_va_buf = 0;
                }
                func_saved_mirror = cur_mirror;
                if (func_has_sj) cur_mirror = 0;
                cur_av = func_av;
                cur_nav = func_nav;
                if (func_nav > 0) {
                    int fsz = 0, falign = MAX_ALIGN;
                    for (i = 0; i < func_nav; i++) {
                        int al = func_av[i].align > 0 ? func_av[i].align : 8;
                        int sz = func_av[i].size > 0 ? func_av[i].size : 8;
                        if (al < 1) al = 1;
                        if (al > falign) falign = al;
                        fsz = (fsz + al - 1) & ~(al - 1);
                        func_av[i].off = fsz;
                        fsz += sz;
                    }
                    fsz = (fsz + 7) & ~7;
                    if (fsz < 8) fsz = 8;
                    py_indent(&py, 1); asb_printf(&py, "global SP\n");
                    py_indent(&py, 1); asb_printf(&py, "_sp0 = SP\n");
                    /* SP is always MAX_ALIGN-aligned; a frame with over-aligned locals
                       (_Alignas / aligned(N) > MAX_ALIGN) starts at the next multiple of N */
                    if (falign > MAX_ALIGN)
                        { py_indent(&py, 1); asb_printf(&py, "_spn = ((_sp0 + %d) & %d) + %d\n", falign - 1, -falign, fsz); }
                    else
                        { py_indent(&py, 1); asb_printf(&py, "_spn = _sp0 + %d\n", fsz); }
                    py_indent(&py, 1); asb_printf(&py, "if _spn <= HP:\n");
                    if (falign > MAX_ALIGN)
                        { py_indent(&py, 2); asb_printf(&py, "_af = _spn - %d\n", fsz); }
                    else
                        { py_indent(&py, 2); asb_printf(&py, "_af = _sp0\n"); }
                    py_indent(&py, 2); asb_printf(&py, "SP = _spn\n");
                    py_indent(&py, 2); asb_printf(&py, "_hf = 0\n");
                    py_indent(&py, 1); asb_printf(&py, "else:\n");
                    if (falign > MAX_ALIGN)
                        { py_indent(&py, 2); asb_printf(&py, "_hf = builtin_memalign(%d, %d)\n", falign, fsz); }
                    else
                        { py_indent(&py, 2); asb_printf(&py, "_hf = builtin_malloc(%d)\n", fsz); }
                    py_indent(&py, 2); asb_printf(&py, "if not _hf: raise MemoryError('out of memory')\n");
                    py_indent(&py, 2); asb_printf(&py, "_af = _hf\n");
                    if (func_uses_va_buf) {
                        py_indent(&py, 1); asb_printf(&py, "_va_buf = _crt0.va_pack(_va)\n");
                    }
                    py_indent(&py, 1); asb_printf(&py, "try:\n");
                    depth = 2;
                    func_has_stmt = 0;
                    for (i = 0; i < np_rec; i++) {
                        int ai = find_addr_var(func_av, func_nav, strtab[p_names[i]], (int)strlen(strtab[p_names[i]]));
                        if (ai >= 0 && memcmp(func_av[ai].ty, "agg", 3) == 0) {
                            py_indent(&py, 2);
                            asb_printf(&py, "builtin_mem[_af + %d : _af + %d + %d] = builtin_mem[%s : %s + %d]\n",
                                       func_av[ai].off, func_av[ai].off, func_av[ai].size,
                                       strtab[p_names[i]], strtab[p_names[i]], func_av[ai].size);
                            func_has_stmt = 1;
                        }
                    }
                    for (i = 0; i < np_rec; i++) {
                        int ai = find_addr_var(func_av, func_nav, strtab[p_names[i]], (int)strlen(strtab[p_names[i]]));
                        if (ai >= 0 && astir_is_scalar_ty(func_av[ai].ty) && !av_is_mirrored(func_av, func_nav, ai)) {
                            py_indent(&py, 2);
                            asb_printf(&py, "st_%s(_af + %d, %s)\n", func_av[ai].ty, func_av[ai].off, strtab[p_names[i]]);
                            func_has_stmt = 1;
                        }
                    }
                    if (cur_mirror) {
                        for (i = 0; i < func_nav; i++) {
                            int is_p = 0, j;
                            if (!av_is_mirrored(func_av, func_nav, i)) continue;
                            for (j = 0; j < np_rec; j++) {
                                if (strcmp(func_av[i].name, strtab[p_names[j]]) == 0) { is_p = 1; break; }
                            }
                            if (!is_p) {
                                py_indent(&py, 2);
                                asb_printf(&py, "%s = 0\n", func_av[i].name);
                                func_has_stmt = 1;
                            }
                        }
                    }
                } else if (func_uses_va_buf) {
                    if (func_has_sj) { py_indent(&py, 1); asb_printf(&py, "global SP\n"); }
                    py_indent(&py, 1); asb_printf(&py, "_va_buf = _crt0.va_pack(_va)\n");
                    py_indent(&py, 1); asb_printf(&py, "try:\n");
                    depth = 2;
                    func_has_stmt = 0;
                } else {
                    if (func_has_sj) { py_indent(&py, 1); asb_printf(&py, "global SP\n"); }
                    depth = 1;
                    func_has_stmt = 0;
                }
                in_func = 1;
                sp = 0;
                in_for_step = 0;
            } else if (tag == AIR_FUNC_END) {
                if (in_func) {
                    if (sj_sp > 0)
                        py_close_sj_frames(&py, &depth, sj_stk, &sj_sp, 0);
                    if (!func_has_stmt) {
                        py_indent(&py, depth);
                        asb_printf(&py, "pass\n");
                    }
                    if (func_nav > 0 || func_uses_va_buf) {
                        py_indent(&py, 1); asb_printf(&py, "finally:\n");
                        if (func_uses_va_buf) {
                            py_indent(&py, 2); asb_printf(&py, "if _va_buf:\n");
                            py_indent(&py, 3); asb_printf(&py, "builtin_free(_va_buf)\n");
                        }
                        if (func_nav > 0) {
                            py_indent(&py, 2); asb_printf(&py, "if _hf:\n");
                            py_indent(&py, 3); asb_printf(&py, "builtin_free(_hf)\n");
                            py_indent(&py, 2); asb_printf(&py, "else:\n");
                            py_indent(&py, 3); asb_printf(&py, "SP = _sp0\n");
                        }
                    }
                    asb_printf(&py, "\n");
                    cur_mirror = func_saved_mirror;
                    in_func = 0;
                    depth = 0;
                    func_nav = 0;
                    cur_nav = 0;
                    func_has_sj = 0;
                    sj_sp = 0;
                }
            } else if (tag == AIR_MARK) {
                int mid = air_sec->data[p++];
                const char *mname = NULL;
                if (mid == 0) {
                    int sidx = (int)air_rd_uleb(air_sec->data, &p, end);
                    mname = strtab[sidx];
                } else if (mid < (int)(sizeof(air_mark_names) / sizeof(air_mark_names[0]))) {
                    mname = air_mark_names[mid];
                }
                if (!mname)
                    continue;

                if (strcmp(mname, "IF_COND") == 0 || strcmp(mname, "IF_BEGIN") == 0) {
                    if (sp < 256) {
                        memset(&stk[sp], 0, sizeof(PyBlockFrame));
                        stk[sp].kind = 1;
                        snprintf(stk[sp].cond, sizeof(stk[sp].cond), "True");
                        sp++;
                    }
                } else if (strcmp(mname, "IF_THEN") == 0) {
                    if (sp > 0) {
                        char sj_buf[512], sj_rew[1024];
                        if (buf_k < 0 && sj_sp < 32 &&
                            extract_setjmp_call(stk[sp - 1].cond, sj_buf, sizeof(sj_buf),
                                                sj_rew, sizeof(sj_rew), func_next_sj)) {
                            int sid = func_next_sj++;
                            py_indent(cur_out, cur_depth);
                            asb_printf(cur_out, "_sj_b%d = int(", sid);
                            py_append_expr(cur_out, sj_buf);
                            asb_append(cur_out, ")\n", 2);
                            py_indent(cur_out, cur_depth);
                            asb_printf(cur_out, "_sj_v%d = 0\n", sid);
                            py_indent(cur_out, cur_depth);
                            asb_printf(cur_out, "_sj_sp%d = SP\n", sid);
                            py_indent(cur_out, cur_depth);
                            asb_printf(cur_out, "while True:\n");
                            py_indent(cur_out, cur_depth + 1);
                            asb_printf(cur_out, "try:\n");
                            depth += 2;
                            cur_depth += 2;
                            sj_stk[sj_sp].sj_id = sid;
                            sj_stk[sj_sp].owner_sp = sp - 1;
                            sj_sp++;
                            py_indent(cur_out, cur_depth);
                            asb_append(cur_out, "if ", 3);
                            py_append_expr(cur_out, sj_rew);
                            asb_append(cur_out, ":\n", 2);
                        } else {
                            unsigned long long mm = cur_mirror ? expr_addr_mask(stk[sp - 1].cond) : 0;
                            if (mm) {
                                py_emit_mirror_sync(cur_out, cur_depth, 0, mm, 0, -1);
                                py_indent(cur_out, cur_depth);
                                asb_append(cur_out, "__air_mc = bool(", 16);
                                py_append_expr(cur_out, stk[sp - 1].cond);
                                asb_append(cur_out, ")\n", 2);
                                py_emit_mirror_sync(cur_out, cur_depth, 0, mm, 1, -1);
                                py_indent(cur_out, cur_depth);
                                asb_append(cur_out, "if __air_mc:\n", 13);
                            } else {
                                py_indent(cur_out, cur_depth);
                                asb_append(cur_out, "if ", 3);
                                py_append_expr(cur_out, stk[sp - 1].cond);
                                asb_append(cur_out, ":\n", 2);
                            }
                        }
                        depth++;
                        stk[sp - 1].has_body_stmt = 0;
                        if (sp > 1) stk[sp - 2].has_body_stmt = 1;
                        if (buf_k < 0) func_has_stmt = 1;
                    }
                } else if (strcmp(mname, "IF_ELSE") == 0) {
                    if (sp > 0) {
                        if (buf_k < 0 && sj_sp > 0) {
                            py_close_sj_frames(&py, &depth, sj_stk, &sj_sp, sp);
                            cur_depth = depth;
                        }
                        if (!stk[sp - 1].has_body_stmt) {
                            py_indent(cur_out, cur_depth);
                            asb_printf(cur_out, "pass\n");
                        }
                        depth--;
                        cur_depth--;
                        py_indent(cur_out, cur_depth);
                        asb_printf(cur_out, "else:\n");
                        depth++;
                        stk[sp - 1].has_body_stmt = 0;
                    }
                } else if (strcmp(mname, "IF_END") == 0) {
                    if (sp > 0) {
                        if (buf_k < 0 && sj_sp > 0) {
                            py_close_sj_frames(&py, &depth, sj_stk, &sj_sp, sp);
                            cur_depth = depth;
                        }
                        if (!stk[sp - 1].has_body_stmt) {
                            py_indent(cur_out, cur_depth);
                            asb_printf(cur_out, "pass\n");
                        }
                        depth--;
                        sp--;
                    }
                } else if (strcmp(mname, "WHILE_COND") == 0 || strcmp(mname, "WHILE_BEGIN") == 0) {
                    if (sp < 256) {
                        memset(&stk[sp], 0, sizeof(PyBlockFrame));
                        stk[sp].kind = 2;
                        stk[sp].in_cond = 1;
                        stk[sp].saved_depth = depth;
                        snprintf(stk[sp].cond, sizeof(stk[sp].cond), "True");
                        sp++;
                    }
                } else if (strcmp(mname, "WHILE_BODY") == 0) {
                    if (sp > 0) {
                        int obk;
                        AStrBuf *oout;
                        int odepth;
                        stk[sp - 1].in_cond = 0;
                        obk = py_active_buf_owner(stk, sp);
                        oout = (obk >= 0) ? (stk[obk].in_cond ? &stk[obk].cond_stmts : &stk[obk].step) : &py;
                        odepth = (obk >= 0) ? (depth - stk[obk].saved_depth) : depth;
                        unsigned long long mm = cur_mirror ? expr_addr_mask(stk[sp - 1].cond) : 0;
                        if (stk[sp - 1].cond_stmts.len > 0 || mm) {
                            py_indent(oout, odepth);
                            asb_printf(oout, "while True:\n");
                            depth++;
                            if (stk[sp - 1].cond_stmts.len > 0) {
                                py_emit_buffered_lines(oout, odepth + 1, &stk[sp - 1].cond_stmts);
                                tcc_free(stk[sp - 1].cond_stmts.data);
                                stk[sp - 1].cond_stmts.data = NULL;
                                stk[sp - 1].cond_stmts.len = stk[sp - 1].cond_stmts.cap = 0;
                            }
                            if (mm) {
                                py_emit_mirror_sync(oout, odepth + 1, 0, mm, 0, -1);
                                py_indent(oout, odepth + 1);
                                asb_append(oout, "__air_mc = bool(", 16);
                                py_append_expr(oout, stk[sp - 1].cond);
                                asb_append(oout, ")\n", 2);
                                py_emit_mirror_sync(oout, odepth + 1, 0, mm, 1, -1);
                                py_indent(oout, odepth + 1);
                                asb_append(oout, "if not __air_mc:\n", 17);
                            } else {
                                py_indent(oout, odepth + 1);
                                asb_append(oout, "if not (", 8);
                                py_append_expr(oout, stk[sp - 1].cond);
                                asb_append(oout, "):\n", 3);
                            }
                            py_indent(oout, odepth + 2);
                            asb_printf(oout, "break\n");
                            stk[sp - 1].has_body_stmt = 1;
                        } else {
                            py_indent(oout, odepth);
                            asb_append(oout, "while ", 6);
                            py_append_expr(oout, stk[sp - 1].cond);
                            asb_append(oout, ":\n", 2);
                            depth++;
                            stk[sp - 1].has_body_stmt = 0;
                        }
                        if (sp > 1) stk[sp - 2].has_body_stmt = 1;
                        if (obk < 0) func_has_stmt = 1;
                    }
                } else if (strcmp(mname, "WHILE_END") == 0) {
                    if (sp > 0) {
                        if (buf_k < 0 && sj_sp > 0) {
                            py_close_sj_frames(&py, &depth, sj_stk, &sj_sp, sp);
                            cur_depth = depth;
                        }
                        if (!stk[sp - 1].has_body_stmt) {
                            py_indent(cur_out, cur_depth);
                            asb_printf(cur_out, "pass\n");
                        }
                        tcc_free(stk[sp - 1].cond_stmts.data);
                        depth--;
                        sp--;
                    }
                } else if (strcmp(mname, "FOR_COND") == 0 || strcmp(mname, "FOR_BEGIN") == 0) {
                    if (sp < 256) {
                        memset(&stk[sp], 0, sizeof(PyBlockFrame));
                        stk[sp].kind = 3;
                        stk[sp].in_cond = 1;
                        stk[sp].saved_depth = depth;
                        snprintf(stk[sp].cond, sizeof(stk[sp].cond), "True");
                        sp++;
                    }
                } else if (strcmp(mname, "FOR_STEP") == 0) {
                    if (sp > 0) {
                        stk[sp - 1].in_cond = 0;
                        stk[sp - 1].in_step = 1;
                        stk[sp - 1].saved_depth = depth;
                    }
                } else if (strcmp(mname, "FOR_BODY") == 0) {
                    if (sp > 0) {
                        int obk;
                        AStrBuf *oout;
                        int odepth;
                        stk[sp - 1].in_cond = 0;
                        stk[sp - 1].in_step = 0;
                        obk = py_active_buf_owner(stk, sp);
                        oout = (obk >= 0) ? (stk[obk].in_cond ? &stk[obk].cond_stmts : &stk[obk].step) : &py;
                        odepth = (obk >= 0) ? (depth - stk[obk].saved_depth) : depth;
                        unsigned long long mm = cur_mirror ? expr_addr_mask(stk[sp - 1].cond) : 0;
                        if (stk[sp - 1].cond_stmts.len > 0 || mm) {
                            py_indent(oout, odepth);
                            asb_printf(oout, "while True:\n");
                            depth++;
                            if (stk[sp - 1].cond_stmts.len > 0) {
                                py_emit_buffered_lines(oout, odepth + 1, &stk[sp - 1].cond_stmts);
                                tcc_free(stk[sp - 1].cond_stmts.data);
                                stk[sp - 1].cond_stmts.data = NULL;
                                stk[sp - 1].cond_stmts.len = stk[sp - 1].cond_stmts.cap = 0;
                            }
                            if (mm) {
                                py_emit_mirror_sync(oout, odepth + 1, 0, mm, 0, -1);
                                py_indent(oout, odepth + 1);
                                asb_append(oout, "__air_mc = bool(", 16);
                                py_append_expr(oout, stk[sp - 1].cond);
                                asb_append(oout, ")\n", 2);
                                py_emit_mirror_sync(oout, odepth + 1, 0, mm, 1, -1);
                                py_indent(oout, odepth + 1);
                                asb_append(oout, "if not __air_mc:\n", 17);
                            } else {
                                py_indent(oout, odepth + 1);
                                asb_append(oout, "if not (", 8);
                                py_append_expr(oout, stk[sp - 1].cond);
                                asb_append(oout, "):\n", 3);
                            }
                            py_indent(oout, odepth + 2);
                            asb_printf(oout, "break\n");
                            stk[sp - 1].has_body_stmt = 1;
                        } else {
                            py_indent(oout, odepth);
                            asb_append(oout, "while ", 6);
                            py_append_expr(oout, stk[sp - 1].cond);
                            asb_append(oout, ":\n", 2);
                            depth++;
                            stk[sp - 1].has_body_stmt = 0;
                        }
                        if (sp > 1) stk[sp - 2].has_body_stmt = 1;
                        if (obk < 0) func_has_stmt = 1;
                    }
                } else if (strcmp(mname, "DO_BEGIN") == 0) {
                    if (sp < 256) {
                        memset(&stk[sp], 0, sizeof(PyBlockFrame));
                        stk[sp].kind = 4;
                        snprintf(stk[sp].cond, sizeof(stk[sp].cond), "True");
                        py_indent(cur_out, cur_depth);
                        asb_printf(cur_out, "while True:\n");
                        depth++;
                        stk[sp].has_body_stmt = 0;
                        if (sp > 0) stk[sp - 1].has_body_stmt = 1;
                        if (buf_k < 0) func_has_stmt = 1;
                        sp++;
                    }
                } else if (strcmp(mname, "DO_COND") == 0) {
                    /* Condition statements emit directly at end of do-while body */
                } else if (strcmp(mname, "DO_END") == 0) {
                    if (sp > 0) {
                        if (buf_k < 0 && sj_sp > 0) {
                            py_close_sj_frames(&py, &depth, sj_stk, &sj_sp, sp);
                            cur_depth = depth;
                        }
                        unsigned long long mm = cur_mirror ? expr_addr_mask(stk[sp - 1].cond) : 0;
                        if (mm) {
                            py_emit_mirror_sync(cur_out, cur_depth, 0, mm, 0, -1);
                            py_indent(cur_out, cur_depth);
                            asb_append(cur_out, "__air_mc = bool(", 16);
                            py_append_expr(cur_out, stk[sp - 1].cond);
                            asb_append(cur_out, ")\n", 2);
                            py_emit_mirror_sync(cur_out, cur_depth, 0, mm, 1, -1);
                            py_indent(cur_out, cur_depth);
                            asb_append(cur_out, "if not __air_mc:\n", 17);
                        } else {
                            py_indent(cur_out, cur_depth);
                            asb_append(cur_out, "if not (", 8);
                            py_append_expr(cur_out, stk[sp - 1].cond);
                            asb_append(cur_out, "):\n", 3);
                        }
                        py_indent(cur_out, cur_depth + 1);
                        asb_printf(cur_out, "break\n");
                        depth--;
                        sp--;
                    }
                } else if (strcmp(mname, "FOR_END") == 0) {
                    in_for_step = 0;
                    if (sp > 0) {
                        if (buf_k < 0 && sj_sp > 0) {
                            py_close_sj_frames(&py, &depth, sj_stk, &sj_sp, sp);
                            cur_depth = depth;
                        }
                        if (stk[sp - 1].step.data && stk[sp - 1].step.len > 0) {
                            /* Emit step lines at current loop body indent */
                            const char *sp_p = stk[sp - 1].step.data;
                            while (*sp_p) {
                                const char *nl = strchr(sp_p, '\n');
                                int sl = nl ? (int)(nl - sp_p) : (int)strlen(sp_p);
                                if (sl > 0) {
                                    py_indent(&py, depth);
                                    asb_append(&py, sp_p, sl);
                                    asb_append(&py, "\n", 1);
                                    stk[sp - 1].has_body_stmt = 1;
                                }
                                if (!nl) break;
                                sp_p = nl + 1;
                            }
                        }
                        if (!stk[sp - 1].has_body_stmt) {
                            py_indent(&py, depth);
                            asb_printf(&py, "pass\n");
                        }
                        tcc_free(stk[sp - 1].step.data);
                        depth--;
                        sp--;
                    }
                } else if (strcmp(mname, "BREAK") == 0) {
                    py_indent(&py, depth);
                    asb_printf(&py, "break\n");
                    { if (sp > 0) stk[sp - 1].has_body_stmt = 1; func_has_stmt = 1; }
                } else if (strcmp(mname, "CONTINUE") == 0) {
                    /* If inside a FOR loop, emit step before continue */
                    int fi;
                    for (fi = sp - 1; fi >= 0; fi--) {
                        if (stk[fi].kind == 2 || stk[fi].kind == 3 || stk[fi].kind == 4) {
                            if (stk[fi].kind == 3 && stk[fi].step.data && stk[fi].step.len > 0) {
                                const char *sp_p = stk[fi].step.data;
                                while (*sp_p) {
                                    const char *nl = strchr(sp_p, '\n');
                                    int sl = nl ? (int)(nl - sp_p) : (int)strlen(sp_p);
                                    if (sl > 0) {
                                        py_indent(&py, depth);
                                        asb_append(&py, sp_p, sl);
                                        asb_append(&py, "\n", 1);
                                    }
                                    if (!nl) break;
                                    sp_p = nl + 1;
                                }
                            }
                            break;
                        }
                    }
                    py_indent(&py, depth);
                    asb_printf(&py, "continue\n");
                    { if (sp > 0) stk[sp - 1].has_body_stmt = 1; func_has_stmt = 1; }
                }
            } else if (tag == AIR_COND) {
                int eidx = (int)air_rd_uleb(air_sec->data, &p, end);
                if (sp > 0)
                    snprintf(stk[sp - 1].cond, sizeof(stk[sp - 1].cond), "%s", strtab[eidx]);
            } else if (tag == AIR_SET) {
                int nidx = (int)air_rd_uleb(air_sec->data, &p, end);
                int tidx = (int)air_rd_uleb(air_sec->data, &p, end);
                int eidx = (int)air_rd_uleb(air_sec->data, &p, end);
                int avi = (cur_nav > 0) ? find_addr_var(cur_av, cur_nav, strtab[nidx], (int)strlen(strtab[nidx])) : -1;
                unsigned long long mm = cur_mirror ? expr_addr_mask(strtab[eidx]) : 0;
                (void)tidx;
                char sj_buf[512], sj_rew[1024];
                const char *rhs_expr = strtab[eidx];
                if (buf_k < 0 && sj_sp < 32 &&
                    extract_setjmp_call(strtab[eidx], sj_buf, sizeof(sj_buf),
                                        sj_rew, sizeof(sj_rew), func_next_sj)) {
                    int sid = func_next_sj++;
                    py_indent(cur_out, cur_depth);
                    asb_printf(cur_out, "_sj_b%d = int(", sid);
                    py_append_expr(cur_out, sj_buf);
                    asb_append(cur_out, ")\n", 2);
                    py_indent(cur_out, cur_depth);
                    asb_printf(cur_out, "_sj_v%d = 0\n", sid);
                    py_indent(cur_out, cur_depth);
                    asb_printf(cur_out, "_sj_sp%d = SP\n", sid);
                    py_indent(cur_out, cur_depth);
                    asb_printf(cur_out, "while True:\n");
                    py_indent(cur_out, cur_depth + 1);
                    asb_printf(cur_out, "try:\n");
                    depth += 2;
                    cur_depth += 2;
                    sj_stk[sj_sp].sj_id = sid;
                    sj_stk[sj_sp].owner_sp = sp;
                    sj_sp++;
                    rhs_expr = sj_rew;
                }
                if (mm) py_emit_mirror_sync(cur_out, cur_depth, 0, mm, 0, -1);
                py_indent(cur_out, cur_depth);
                if (avi >= 0 && astir_is_scalar_ty(cur_av[avi].ty) && !av_is_mirrored(cur_av, cur_nav, avi)) {
                    asb_printf(cur_out, "st_%s(_af + %d, ", cur_av[avi].ty, cur_av[avi].off);
                    py_append_expr(cur_out, rhs_expr);
                    asb_append(cur_out, ")\n", 2);
                } else {
                    asb_printf(cur_out, "%s = ", strtab[nidx]);
                    py_append_expr(cur_out, rhs_expr);
                    asb_append(cur_out, "\n", 1);
                }
                if (mm) py_emit_mirror_sync(cur_out, cur_depth, 0, mm, 1, avi);
                if (sp > 0) stk[sp - 1].has_body_stmt = 1;
                if (buf_k < 0) func_has_stmt = 1;
            } else if (tag == AIR_CALL) {
                int eidx = (int)air_rd_uleb(air_sec->data, &p, end);
                unsigned long long mm = cur_mirror ? expr_addr_mask(strtab[eidx]) : 0;
                if (mm) py_emit_mirror_sync(cur_out, cur_depth, 0, mm, 0, -1);
                py_indent(cur_out, cur_depth);
                py_append_expr(cur_out, strtab[eidx]);
                asb_append(cur_out, "\n", 1);
                if (mm) py_emit_mirror_sync(cur_out, cur_depth, 0, mm, 1, -1);
                if (sp > 0) stk[sp - 1].has_body_stmt = 1;
                if (buf_k < 0) func_has_stmt = 1;
            } else if (tag == AIR_RETURN) {
                int eidx = (int)air_rd_uleb(air_sec->data, &p, end);
                unsigned long long mm = (cur_mirror && eidx) ? expr_addr_mask(strtab[eidx]) : 0;
                if (mm) py_emit_mirror_sync(&py, depth, 0, mm, 0, -1);
                py_indent(&py, depth);
                if (eidx) {
                    asb_append(&py, "return ", 7);
                    py_append_expr(&py, strtab[eidx]);
                    asb_append(&py, "\n", 1);
                } else {
                    asb_printf(&py, "return\n");
                }
                { if (sp > 0) stk[sp - 1].has_body_stmt = 1; func_has_stmt = 1; }
            } else if (tag == AIR_STORE) {
                int tidx = (int)air_rd_uleb(air_sec->data, &p, end);
                int aidx = (int)air_rd_uleb(air_sec->data, &p, end);
                int vidx = (int)air_rd_uleb(air_sec->data, &p, end);
                unsigned long long mm = cur_mirror ? (expr_addr_mask(strtab[aidx]) | expr_addr_mask(strtab[vidx])) : 0;
                if (mm) py_emit_mirror_sync(cur_out, cur_depth, 0, mm, 0, -1);
                py_indent(cur_out, cur_depth);
                if (strtab[tidx][0] == 'u' && strtab[tidx][1] == ':')
                    asb_printf(cur_out, "stu_%s(", strtab[tidx] + 2);
                else
                    asb_printf(cur_out, "st_%s(", strtab[tidx]);
                py_append_expr(cur_out, strtab[aidx]);
                asb_append(cur_out, ", ", 2);
                py_append_expr(cur_out, strtab[vidx]);
                asb_append(cur_out, ")\n", 2);
                if (mm) py_emit_mirror_sync(cur_out, cur_depth, 0, mm, 1, -1);
                if (sp > 0) stk[sp - 1].has_body_stmt = 1;
                if (buf_k < 0) func_has_stmt = 1;
            } else if (tag == AIR_TRY_BEGIN) {
                if (sp < 256) {
                    memset(&stk[sp], 0, sizeof(PyBlockFrame));
                    stk[sp].kind = 5;
                    sp++;
                }
                py_indent(&py, depth);
                asb_printf(&py, "try:\n");
                depth++;
                if (sp > 0) stk[sp - 1].has_body_stmt = 0;
                if (sp > 1) stk[sp - 2].has_body_stmt = 1;
                func_has_stmt = 1;
            } else if (tag == AIR_EXCEPT) {
                int eidx = (int)air_rd_uleb(air_sec->data, &p, end);
                if (buf_k < 0 && sj_sp > 0)
                    py_close_sj_frames(&py, &depth, sj_stk, &sj_sp, sp);
                if (sp > 0 && !stk[sp - 1].has_body_stmt) {
                    py_indent(&py, depth);
                    asb_printf(&py, "pass\n");
                }
                depth--;
                py_indent(&py, depth);
                asb_printf(&py, "except %s:\n", strtab[eidx]);
                depth++;
                if (sp > 0) stk[sp - 1].has_body_stmt = 0;
            } else if (tag == AIR_TRY_END) {
                if (sp > 0) {
                    if (buf_k < 0 && sj_sp > 0)
                        py_close_sj_frames(&py, &depth, sj_stk, &sj_sp, sp);
                    if (!stk[sp - 1].has_body_stmt) {
                        py_indent(&py, depth);
                        asb_printf(&py, "pass\n");
                    }
                    depth--;
                    sp--;
                }
            } else if (tag == AIR_RAISE) {
                int eidx = (int)air_rd_uleb(air_sec->data, &p, end);
                py_indent(&py, depth);
                asb_printf(&py, "raise %s()\n", strtab[eidx]);
                { if (sp > 0) stk[sp - 1].has_body_stmt = 1; func_has_stmt = 1; }
            } else if (tag == AIR_PY_TOP) {
                int sidx = (int)air_rd_uleb(air_sec->data, &p, end);
                asb_append(&py, strtab[sidx], (int)strlen(strtab[sidx]));
                asb_append(&py, "\n", 1);
            } else if (tag == AIR_PY_STMT) {
                int sidx = (int)air_rd_uleb(air_sec->data, &p, end);
                if (!in_for_step)
                    py_indent(cur_out, depth);
                asb_append(cur_out, strtab[sidx], (int)strlen(strtab[sidx]));
                asb_append(cur_out, "\n", 1);
                if (!in_for_step) { if (sp > 0) stk[sp - 1].has_body_stmt = 1; func_has_stmt = 1; }
            } else if (tag == AIR_LINE) {
                int fidx = (int)air_rd_uleb(air_sec->data, &p, end);
                unsigned long long lnum = air_rd_uleb(air_sec->data, &p, end);
                if (!in_for_step) {
                    if (in_func)
                        py_indent(cur_out, depth);
                    asb_printf(cur_out, "#@line %s:%llu\n", strtab[fidx], lnum);
                }
            }
        }

        for (i = 0; i <= scount; i++)
            tcc_free(strtab[i]);
        tcc_free(strtab);
    }

    /* Materialize .data.ro / .rodata / .data / .bss globals and relocations (including fnptr tables & L.<N> literals) */
    {
        Section *dsec = NULL, *rosec = NULL, *bsec = NULL, *tsec = NULL, *stsec = s1->symtab;
        int sec_i;
        for (sec_i = 1; sec_i < s1->nb_sections; sec_i++) {
            Section *sc = s1->sections[sec_i];
            if (!sc) continue;
            if (strcmp(sc->name, ".data") == 0) dsec = sc;
            else if (strcmp(sc->name, ".data.ro") == 0 || strcmp(sc->name, ".rodata") == 0) rosec = sc;
            else if (strcmp(sc->name, ".bss") == 0) bsec = sc;
            else if (strcmp(sc->name, ".text") == 0) tsec = sc;
        }
        int has_data = (dsec && dsec->data && dsec->data_offset > 0);
        int has_rodata = (rosec && rosec->data && rosec->data_offset > 0);
        int has_bss = (bsec && bsec->data_offset > 0);
        if (has_data || has_rodata || has_bss) {
            asb_printf(&py, "# --- global data & relocations ---\n");
            if (has_data) {
                unsigned long dlen = dsec->data_offset;
                int any_nz = 0;
                unsigned long bi;
                for (bi = 0; bi < dlen; bi++) {
                    if (dsec->data[bi] != 0) { any_nz = 1; break; }
                }
                astir_emit_sec_alloc(&py, "_astir_data", dsec, dlen);
                if (!any_nz) {
                    asb_printf(&py, "builtin_mem[_astir_data:_astir_data+%lu] = bytes(%lu)\n", dlen, dlen);
                } else {
                    asb_printf(&py, "builtin_mem[_astir_data:_astir_data+%lu] = bytes([", dlen);
                    for (bi = 0; bi < dlen; bi++) {
                        if (bi) asb_append(&py, ",", 1);
                        asb_printf(&py, "%u", (unsigned)dsec->data[bi]);
                    }
                    asb_append(&py, "])\n", 3);
                }
            }
            if (has_rodata) {
                unsigned long rlen = rosec->data_offset;
                int any_nz = 0;
                unsigned long bi;
                for (bi = 0; bi < rlen; bi++) {
                    if (rosec->data[bi] != 0) { any_nz = 1; break; }
                }
                astir_emit_sec_alloc(&py, "_astir_rodata", rosec, rlen);
                if (!any_nz) {
                    asb_printf(&py, "builtin_mem[_astir_rodata:_astir_rodata+%lu] = bytes(%lu)\n", rlen, rlen);
                } else {
                    asb_printf(&py, "builtin_mem[_astir_rodata:_astir_rodata+%lu] = bytes([", rlen);
                    for (bi = 0; bi < rlen; bi++) {
                        if (bi) asb_append(&py, ",", 1);
                        asb_printf(&py, "%u", (unsigned)rosec->data[bi]);
                    }
                    asb_append(&py, "])\n", 3);
                }
            }
            if (has_bss) {
                unsigned long blen = (unsigned long)bsec->data_offset;
                astir_emit_sec_alloc(&py, "_astir_bss", bsec, blen);
                /* heap memory may be reused: .bss must read as zero */
                asb_printf(&py, "builtin_mem[_astir_bss:_astir_bss+%lu] = bytes(%lu)\n", blen, blen);
            }
            if (stsec && stsec->data && stsec->link && stsec->link->data) {
                ElfW(Sym) *syms = stsec->data_sym;
                int nsyms = (int)(stsec->data_offset / sizeof(ElfW(Sym)));
                const char *strs = (const char *)stsec->link->data;
                int si;
                for (si = 1; si < nsyms; si++) {
                    ElfW(Sym) *es = &syms[si];
                    int st_type = ELFW(ST_TYPE)(es->st_info);
                    const char *sname = strs + es->st_name;
                    char sbuf[256];
                    if (!sname || !sname[0] || st_type == STT_SECTION || st_type == STT_FILE || st_type == STT_FUNC)
                        continue;
                    if (!astir_format_final_sym(s1, si, es, sname, c_chunk_idx, sbuf, sizeof(sbuf)))
                        continue;
                    if (has_data && es->st_shndx == dsec->sh_num) {
                        asb_printf(&py, "%s = _astir_data + %lu\n", sbuf, (unsigned long)es->st_value);
                    } else if (has_rodata && es->st_shndx == rosec->sh_num) {
                        asb_printf(&py, "%s = _astir_rodata + %lu\n", sbuf, (unsigned long)es->st_value);
                    } else if (has_bss && es->st_shndx == bsec->sh_num) {
                        asb_printf(&py, "%s = _astir_bss + %lu\n", sbuf, (unsigned long)es->st_value);
                    }
                }
                {
                    Section *rel_srcs[2] = { has_data ? dsec : NULL, has_rodata ? rosec : NULL };
                    const char *rel_bases[2] = { "_astir_data", "_astir_rodata" };
                    int ri;
                    for (ri = 0; ri < 2; ri++) {
                        Section *src_sec = rel_srcs[ri];
                        if (!src_sec || !src_sec->reloc || !src_sec->reloc->data)
                            continue;
                        Section *rsec = src_sec->reloc;
                        ElfW_Rel *rel, *rel_end;
                        rel_end = rsec->data_rel + sec_nrec(rsec, ElfW_Rel);
                        for (rel = rsec->data_rel; rel < rel_end; rel++) {
                            int sym_idx = ELFW(R_SYM)(rel->r_info);
                            if (sym_idx <= 0 || sym_idx >= nsyms)
                                continue;
                            ElfW(Sym) *tsym = &syms[sym_idx];
                            const char *tname = strs + tsym->st_name;
                            int ttype = ELFW(ST_TYPE)(tsym->st_info);
                            char tbuf[256];
                            if (ttype == STT_FUNC || (tsec && tsym->st_shndx == tsec->sh_num)) {
                                if (!tname || !tname[0]) continue;
                                if (!astir_format_final_sym(s1, sym_idx, tsym, tname, c_chunk_idx, tbuf, sizeof(tbuf)))
                                    continue;
                                asb_printf(&py, "st_u64(%s + %lu, _fn_to_addr(%s))\n",
                                           rel_bases[ri], (unsigned long)rel->r_offset, tbuf);
                            } else if (has_data && tsym->st_shndx == dsec->sh_num) {
                                asb_printf(&py, "st_u64(%s + %lu, _astir_data + %lu + %lld)\n",
                                           rel_bases[ri], (unsigned long)rel->r_offset,
                                           (unsigned long)tsym->st_value, (long long)rel->r_addend);
                            } else if (has_rodata && tsym->st_shndx == rosec->sh_num) {
                                asb_printf(&py, "st_u64(%s + %lu, _astir_rodata + %lu + %lld)\n",
                                           rel_bases[ri], (unsigned long)rel->r_offset,
                                           (unsigned long)tsym->st_value, (long long)rel->r_addend);
                            } else if (has_bss && tsym->st_shndx == bsec->sh_num) {
                                asb_printf(&py, "st_u64(%s + %lu, _astir_bss + %lu + %lld)\n",
                                           rel_bases[ri], (unsigned long)rel->r_offset,
                                           (unsigned long)tsym->st_value, (long long)rel->r_addend);
                            }
                        }
                    }
                }
            }
        }
    }

        for (pos = 0; pos < cur_nfne; pos++)
        tcc_free(cur_fne[pos].name);
    tcc_free(cur_fne);
    cur_fne = NULL;
    cur_nfne = 0;
    cur_fne_cap = 0;
    if (py.len > 0)
        pyabi_inline(s1, &py);
    if (py.len > 0) {
        py_sec = find_section(s1, ".pycode");
        py_sec->sh_type = SHT_PROGBITS;
        py_sec->sh_flags = SHF_ALLOC | SHF_EXECINSTR;
        py_sec->sh_addralign = 1;
        dst = section_ptr_add(py_sec, py.len);
        memcpy(dst, py.data, py.len);
    }
    tcc_free(py.data);
}

ST_FUNC void astir_emit_elf_section(TCCState *s1)
{
    BinStrTab st;
    BinBuf recs;
    const char *p, *nl;

    if (mod_out.data && mod_out.len > 0) {
        memset(&st, 0, sizeof(st));
        memset(&recs, 0, sizeof(recs));

        p = mod_out.data;
        while (*p) {
            nl = strchr(p, '\n');
            if (nl) {
                astir_encode_line(&recs, &st, p, (int)(nl - p));
                p = nl + 1;
            } else {
                astir_encode_line(&recs, &st, p, (int)strlen(p));
                break;
            }
        }

        ir_write_elf_chunk(s1, ".astir", "AIR\x01", &st, &recs);
        tcc_free(recs.data);
        bst_free(&st);
    }

    /* Materialize merged .astir -> .pycode ONLY inside final .so (ET_DYN) and exe (ET_EXEC) */
    if (s1->output_type != TCC_OUTPUT_OBJ) {
        astir_materialize_to_pycode(s1);
    }
}

#endif /* !TARGET_DEFS_ONLY */
