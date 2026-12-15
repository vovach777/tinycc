#ifdef TARGET_DEFS_ONLY

#define EM_TCC_TARGET EM_X86_64

#define R_DATA_32   R_X86_64_32
#define R_DATA_PTR  R_X86_64_64
#define R_JMP_SLOT  R_X86_64_JUMP_SLOT
#define R_GLOB_DAT  R_X86_64_GLOB_DAT
#define R_COPY      R_X86_64_COPY
#define R_RELATIVE  R_X86_64_RELATIVE

#define R_NUM       R_X86_64_NUM

#define ELF_START_ADDR 0x00400000
#define ELF_PAGE_SIZE  0x1000

#define PCRELATIVE_DLLPLT 1
#define RELOCATE_DLLPLT 0

#else /* !TARGET_DEFS_ONLY */

#include "tcc.h"

ST_FUNC int code_reloc(int reloc_type)
{
    (void)reloc_type;
    return 0;
}

ST_FUNC int gotplt_entry_type(int reloc_type)
{
    (void)reloc_type;
    return NO_GOTPLT_ENTRY;
}

ST_FUNC unsigned create_plt_entry(TCCState *s1, unsigned got_offset, struct sym_attr *attr)
{
    (void)s1; (void)got_offset; (void)attr;
    return 0;
}

ST_FUNC void relocate_plt(TCCState *s1)
{
    (void)s1;
}

ST_FUNC void relocate(TCCState *s1, ElfW_Rel *rel, int type, unsigned char *ptr, addr_t addr, addr_t val)
{
    (void)s1; (void)rel; (void)type; (void)ptr; (void)addr; (void)val;
}


/* No-op stubs for removed subsystems (tccasm, tccdbg, tcctools) */
ST_FUNC void asm_instr(void) { /* inline asm unsupported */ }
ST_FUNC void asm_global_instr(void) { /* global asm unsupported */ }
ST_FUNC int tcc_assemble(TCCState *s1, int do_preprocess) { (void)s1; (void)do_preprocess; tcc_error_noabort("asm not supported in pccir"); return -1; }
ST_FUNC int asm_parse_regvar(int t) { (void)t; return -1; }

ST_FUNC void tcc_debug_new(TCCState *s) { (void)s; }
ST_FUNC void tcc_debug_start(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_debug_end(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_debug_bincl(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_debug_eincl(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_debug_newfile(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_debug_line(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_add_debug_info(TCCState *s1, Sym *s, Sym *e) { (void)s1; (void)s; (void)e; }
ST_FUNC void tcc_debug_funcstart(TCCState *s1, Sym *sym) { (void)s1; (void)sym; }
ST_FUNC void tcc_debug_prolog_epilog(TCCState *s1, int value) { (void)s1; (void)value; }
ST_FUNC void tcc_debug_funcend(TCCState *s1, int size) { (void)s1; (void)size; }
ST_FUNC void tcc_debug_extern_sym(TCCState *s1, Sym *sym, int sh_num, int sym_bind, int sym_type) { (void)s1; (void)sym; (void)sh_num; (void)sym_bind; (void)sym_type; }
ST_FUNC void tcc_debug_typedef(TCCState *s1, Sym *sym) { (void)s1; (void)sym; }
ST_FUNC void tcc_debug_stabn(TCCState *s1, int type, int value) { (void)s1; (void)type; (void)value; }
ST_FUNC void tcc_debug_fix_forw(TCCState *s1, CType *t) { (void)s1; (void)t; }
ST_FUNC void tcc_eh_frame_start(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_eh_frame_end(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_eh_frame_hdr(TCCState *s1, int final) { (void)s1; (void)final; }
ST_FUNC void tcc_tcov_start(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_tcov_end(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_tcov_check_line(TCCState *s1, int start) { (void)s1; (void)start; }
ST_FUNC void tcc_tcov_block_end(TCCState *s1, int line) { (void)s1; (void)line; }
ST_FUNC void tcc_tcov_block_begin(TCCState *s1) { (void)s1; }
ST_FUNC void tcc_tcov_reset_ind(TCCState *s1) { (void)s1; }

static int tcc_tool_ar(int argc, char **argv) { (void)argc; (void)argv; return 1; }
static int tcc_tool_cross(char **argv, int option) { (void)argv; (void)option; return 1; }
static int gen_makedeps(TCCState *s, const char *target, const char *filename) { (void)s; (void)target; (void)filename; return 0; }

#endif /* !TARGET_DEFS_ONLY */
