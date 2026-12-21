/*
 *  Linker support for the Python code generator (py-gen.c), target py313-cpython-libpy.
 *
 *  The "machine code" in .text is pygen IR (see docs/PYGEN.md): text lines, one IR
 *  instruction per line. Data sections, symbols and relocations are ordinary ELF.
 *  tools/pymat.py turns a linked ELF (exe or .so) into Python.
 */
#ifdef TARGET_DEFS_ONLY

/* private machine number ("Py"); readelf shows it as unknown but parses everything */
#define EM_TCC_TARGET 0x5059

#define R_PY_NONE       0
#define R_PY_64         1   /* data: 64-bit absolute address */
#define R_PY_32         2   /* data: 32-bit absolute address */
#define R_PY_HEX64      3   /* IR: 16 hex digits <- address of symbol + addend */
#define R_PY_RELATIVE   4   /* dynamic: base + addend */
#define R_PY_GLOB_DAT   5   /* dynamic: symbol address */
#define R_PY_JUMP_SLOT  6   /* unused: calls are by name, no PLT */
#define R_PY_COPY       7   /* unused: no copy relocations */
#define R_PY_NUM        8

#define R_DATA_32   R_PY_32
#define R_DATA_PTR  R_PY_64
#define R_JMP_SLOT  R_PY_JUMP_SLOT
#define R_GLOB_DAT  R_PY_GLOB_DAT
#define R_COPY      R_PY_COPY
#define R_RELATIVE  R_PY_RELATIVE
#define R_NUM       R_PY_NUM

#define ELF_START_ADDR 0x00010000   /* small image: memory is a flat Python buffer */
#define ELF_PAGE_SIZE  0x1000

#define PCRELATIVE_DLLPLT 0
#define RELOCATE_DLLPLT 0

#else /* !TARGET_DEFS_ONLY */

#include "tcc.h"

/* No code relocations: IR references symbols through R_PY_HEX64 (data-like). */
ST_FUNC int code_reloc(int reloc_type)
{
    switch (reloc_type) {
    case R_PY_64:
    case R_PY_32:
    case R_PY_HEX64:
    case R_PY_RELATIVE:
    case R_PY_GLOB_DAT:
    case R_PY_COPY:
        return 0;
    case R_PY_JUMP_SLOT:
        return 1;
    }
    return -1;
}

/* Calls and symbol references are resolved by name at load time: no GOT, no PLT. */
ST_FUNC int gotplt_entry_type(int reloc_type)
{
    (void)reloc_type;
    return NO_GOTPLT_ENTRY;
}

ST_FUNC unsigned create_plt_entry(TCCState *s1, unsigned got_offset, struct sym_attr *attr)
{
    (void)s1; (void)got_offset; (void)attr;
    tcc_error_noabort("py: PLT entries are not used");
    return 0;
}

ST_FUNC void relocate_plt(TCCState *s1)
{
    (void)s1;
}

static void py_put_hex16(unsigned char *p, uint64_t v)
{
    static const char hx[] = "0123456789abcdef";
    int i;
    for (i = 15; i >= 0; i--, v >>= 4)
        p[i] = hx[v & 15];
}

ST_FUNC void relocate(TCCState *s1, ElfW_Rel *rel, int type, unsigned char *ptr,
                      addr_t addr, addr_t val)
{
    int sym_index = ELFW(R_SYM)(rel->r_info), esym_index;
    (void)addr;

    switch (type) {
    case R_PY_HEX64:
        /* an address immediate in the IR text */
        if (s1->output_type & TCC_OUTPUT_DYN)
            tcc_error_noabort("py: address references in a shared object: docs/PYGEN.md stage 5");
        py_put_hex16(ptr, val);
        return;
    case R_PY_64:
        if (s1->output_type & TCC_OUTPUT_DYN) {
            esym_index = get_sym_attr(s1, sym_index, 0)->dyn_index;
            qrel->r_offset = rel->r_offset;
            if (esym_index) {
                qrel->r_info = ELFW(R_INFO)(esym_index, R_PY_64);
                qrel->r_addend = rel->r_addend;
                qrel++;
                return;
            }
            qrel->r_info = ELFW(R_INFO)(0, R_PY_RELATIVE);
            qrel->r_addend = read64le(ptr) + val;
            qrel++;
        }
        add64le(ptr, val);
        return;
    case R_PY_32:
        if (s1->output_type & TCC_OUTPUT_DYN)
            tcc_error_noabort("py: 32-bit absolute address in a shared object");
        add32le(ptr, val);
        return;
    case R_PY_RELATIVE:
    case R_PY_GLOB_DAT:
    case R_PY_JUMP_SLOT:
    case R_PY_COPY:
        /* produced for the dynamic loader only */
        return;
    }
    tcc_error_noabort("py: unknown relocation type %d", type);
}

#endif /* !TARGET_DEFS_ONLY */
