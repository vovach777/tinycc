#!/usr/bin/env python3
"""Compile a Python module (.py) into a standard ELF64 relocatable object (.o, ET_REL)
compatible with TinyCC (astir-tcc -shared / -r / link) and readelf/nm.

Exports top-level public `def` functions (or `__all__`) as STT_FUNC/STB_GLOBAL in `.symtab`,
and places the Python source into `.pycode` (SHT_PROGBITS | SHF_ALLOC | SHF_EXECINSTR).
"""

import ast
import struct
import sys
from typing import List, Tuple

# ELF64 constants
ET_REL = 1
EM_X86_64 = 62
EV_CURRENT = 1
SHT_NULL = 0
SHT_PROGBITS = 1
SHT_SYMTAB = 2
SHT_STRTAB = 3
SHF_ALLOC = 0x2
SHF_EXECINSTR = 0x4
STB_LOCAL = 0
STB_GLOBAL = 1
STT_NOTYPE = 0
STT_FUNC = 2
SHN_UNDEF = 0


def _elf_info(bind: int, stype: int) -> int:
    return ((bind & 0xF) << 4) | (stype & 0xF)


def _is_cfunc(node: ast.FunctionDef) -> bool:
    """True if `node` is decorated with `@cfunc` in any spelling: `@cfunc`,
    `@_crt0.cfunc`, `@cfunc(...)`, `@_crt0.cfunc(pure=True)`."""
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        attr = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
        if attr == "cfunc":
            return True
    return False


def extract_exports(src: str) -> List[str]:
    """Exported symbols, in priority order: `@cfunc`-decorated functions, then
    `__all__`, then every public top-level `def`."""
    tree = ast.parse(src)
    explicit_all: List[str] = []
    defs: List[str] = []
    cfuncs: List[str] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            defs.append(node.name)
            if _is_cfunc(node):
                cfuncs.append(node.name)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id == "__all__":
                    if isinstance(node.value, (ast.List, ast.Tuple)):
                        for elt in node.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                explicit_all.append(elt.value)
    if cfuncs:
        return cfuncs
    if explicit_all:
        return explicit_all
    return [name for name in defs if not name.startswith("_")]


def build_elf64_obj(py_src: str, exports: List[str], extra_sections: List[Tuple[str, bytes]] = ()) -> bytes:
    # Ensure trailing newline so tccelf.c section concatenation never fuses lines
    pycode_bytes = (py_src.rstrip("\n") + "\n\n").encode("utf-8")
    # 1 dummy byte per exported symbol in .text so each STT_FUNC has a distinct non-zero offset/size
    text_bytes = b"\x00" * max(1, len(exports))

    # Build .strtab
    strtab = bytearray(b"\x00")
    sym_name_offs: List[int] = []
    for name in exports:
        sym_name_offs.append(len(strtab))
        strtab.extend(name.encode("utf-8") + b"\x00")

    # Build .symtab: [0]=NULL, [1..N]=exported globals in section 1 (.text)
    symtab = bytearray()
    symtab.extend(struct.pack("<IBBHQQ", 0, 0, 0, SHN_UNDEF, 0, 0))
    for i, name_off in enumerate(sym_name_offs):
        symtab.extend(
            struct.pack(
                "<IBBHQQ",
                name_off,
                _elf_info(STB_GLOBAL, STT_FUNC),
                0,
                1,  # shndx = 1 (.text)
                i,  # st_value
                1,  # st_size
            )
        )

    # Build .shstrtab
    sec_names = ["", ".text", ".pycode", ".symtab", ".strtab", ".shstrtab"] + [n for n, _ in extra_sections]
    shstrtab = bytearray()
    sh_name_offs: List[int] = []
    for sn in sec_names:
        sh_name_offs.append(len(shstrtab))
        shstrtab.extend(sn.encode("utf-8") + b"\x00")

    # Layout: [Ehdr (64)] [data sections aligned to 8] [Shdr table (6 * 64)]
    sections_data: List[Tuple[int, int, int, bytes, int, int, int, int]] = [
        # (name_off, sh_type, sh_flags, data, sh_link, sh_info, sh_addralign, sh_entsize)
        (sh_name_offs[0], SHT_NULL, 0, b"", 0, 0, 0, 0),
        (sh_name_offs[1], SHT_PROGBITS, SHF_ALLOC | SHF_EXECINSTR, text_bytes, 0, 0, 1, 0),
        (sh_name_offs[2], SHT_PROGBITS, SHF_ALLOC | SHF_EXECINSTR, pycode_bytes, 0, 0, 1, 0),
        (sh_name_offs[3], SHT_SYMTAB, 0, bytes(symtab), 4, 1, 8, 24),  # link=.strtab(4), info=1 (first global)
        (sh_name_offs[4], SHT_STRTAB, 0, bytes(strtab), 0, 0, 1, 0),
        (sh_name_offs[5], SHT_STRTAB, 0, bytes(shstrtab), 0, 0, 1, 0),
    ]
    # Extra read-only resources (e.g. .pyabi: the LibPy inline-intrinsic table); SHF_ALLOC so
    # that the linker keeps them in .so / exe outputs
    for k, (_, data) in enumerate(extra_sections):
        sections_data.append((sh_name_offs[6 + k], SHT_PROGBITS, SHF_ALLOC, data, 0, 0, 1, 0))

    body = bytearray()
    offsets: List[int] = []
    cur = 64  # right after Ehdr
    for _, sh_type, _, data, _, _, align, _ in sections_data:
        if sh_type == SHT_NULL:
            offsets.append(0)
            continue
        if align > 1 and (cur % align) != 0:
            pad = align - (cur % align)
            body.extend(b"\x00" * pad)
            cur += pad
        offsets.append(cur)
        body.extend(data)
        cur += len(data)

    if (cur % 8) != 0:
        pad = 8 - (cur % 8)
        body.extend(b"\x00" * pad)
        cur += pad
    shoff = cur

    shdrs = bytearray()
    for idx, (name_off, sh_type, sh_flags, data, sh_link, sh_info, align, entsize) in enumerate(sections_data):
        shdrs.extend(
            struct.pack(
                "<IIQQQQIIQQ",
                name_off,
                sh_type,
                sh_flags,
                0,  # sh_addr
                offsets[idx],
                len(data),
                sh_link,
                sh_info,
                align,
                entsize,
            )
        )

    e_ident = b"\x7fELF\x02\x01\x01" + b"\x00" * 9
    ehdr = struct.pack(
        "<16sHHIQQQIHHHHHH",
        e_ident,
        ET_REL,
        EM_X86_64,
        EV_CURRENT,
        0,  # e_entry
        0,  # e_phoff
        shoff,
        0,  # e_flags
        64,  # e_ehsize
        0,  # e_phentsize
        0,  # e_phnum
        64,  # e_shentsize
        len(sections_data),
        5,  # e_shstrndx (.shstrtab)
    )

    return ehdr + bytes(body) + bytes(shdrs)


def main() -> None:
    args = sys.argv[1:]
    extra_sections: List[Tuple[str, bytes]] = []
    while len(args) >= 2 and args[0] == "--section":
        name, _, path = args[1].partition("=")
        extra_sections.append((name, open(path, "rb").read()))
        args = args[2:]
    if len(args) < 2:
        sys.stderr.write("Usage: py2o.py [--section NAME=FILE ...] <input.py> <output.o> [extra_export_sym ...]\n")
        sys.exit(2)
    in_path, out_path = args[0], args[1]
    src = open(in_path, "r", encoding="utf-8").read()
    exports = extract_exports(src)
    for extra in args[2:]:
        if extra not in exports:
            exports.append(extra)
    obj = build_elf64_obj(src, exports, extra_sections)
    open(out_path, "wb").write(obj)


if __name__ == "__main__":
    main()
