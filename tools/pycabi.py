#!/usr/bin/env python3
"""pycabi: the link stub of LibPy's C ABI for pygen (target py313-cpython-libpy).

Reads LibPy's `cabi.py`, `posix.py`, `tasks.py` and `atomics.py` statically (AST) and
writes `libpy.a`: one pygen ELF object
whose section `.pycabi` holds the name of each `@cfunc` (NUL-terminated) and a global
STT_FUNC symbol at it: the address of a C function is its name in the linked image; the
variables (VARS) lie in `.pyvars`, pymat tells LibPy where that came to be.  py-tcc links a program against it like against any C library; pymat sees
a call to an address in `.pycabi` and calls the LibPy function of that name.

    pycabi.py [--libpy ROOT] -o libpy.a
"""

import argparse
import ast
import os
import struct
import sys

EM_PYGEN = 0x5059
SECTION = ".pycabi"


def cfunc_names(src):
    """Names of the C functions of a cabi module: `@cfunc def f`, `g = cfunc(...)`,
    and aliases `h = f` of those."""
    tree = ast.parse(src)
    names = []

    def is_cfunc(node):
        n = node.func if isinstance(node, ast.Call) else node
        return isinstance(n, ast.Name) and n.id in ("cfunc", "cgen")

    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and any(is_cfunc(d) for d in node.decorator_list):
            names.append(node.name)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            v = node.value
            if (isinstance(v, ast.Call) and is_cfunc(v)) or \
                    (isinstance(v, ast.Name) and v.id in names):
                names.append(node.targets[0].id)
    return names


def variables(src):
    """VARS of a module: the variables of the library a C program sees, name -> first value,
    8 bytes each.  They are ordinary data of the program: section .pyvars."""
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "VARS":
            return ast.literal_eval(node.value)
    return {}


def elf_object(names, vars):
    shstr = b"\0" + SECTION.encode() + b"\0.symtab\0.strtab\0.shstrtab\0.pyvars\0"
    off_sec, off_sym = 1, 1 + len(SECTION) + 1
    off_str, off_shs = off_sym + len(".symtab") + 1, off_sym + len(".symtab.strtab") + 2
    strtab = bytearray(b"\0")
    syms = [struct.pack("<IBBHQQ", 0, 0, 0, 0, 0, 0),
            struct.pack("<IBBHQQ", 0, 3, 0, 1, 0, 0)]          # STT_SECTION, local
    text = bytearray()
    for n in names:
        # the section is self-describing: a function's address is its name
        # weak: a program may have a getline or an optarg of its own
        syms.append(struct.pack("<IBBHQQ", len(strtab), (2 << 4) | 2, 0, 1, len(text),
                                len(n) + 1))
        strtab += n.encode() + b"\0"
        text += n.encode() + b"\0"
    for i, n in enumerate(vars):
        syms.append(struct.pack("<IBBHQQ", len(strtab), (2 << 4) | 1, 0, 5, 8 * i, 8))
        strtab += n.encode() + b"\0"
    symtab = b"".join(syms)
    values = b"".join(v.to_bytes(8, "little") for v in vars.values())
    text = bytes(text) or b"\0"
    body = bytearray(b"\0" * 64)
    layout = []
    for data in (text, symtab, bytes(strtab), shstr, values):
        while len(body) % 8:
            body.append(0)
        layout.append((len(body), len(data)))
        body += data
    while len(body) % 8:
        body.append(0)
    shoff = len(body)
    sh = [b"\0" * 64]
    # name, type, flags, addr, offset, size, link, info, align, entsize
    sh.append(struct.pack("<IIQQQQIIQQ", off_sec, 1, 0x2, 0, *layout[0], 0, 0, 1, 0))
    sh.append(struct.pack("<IIQQQQIIQQ", off_sym, 2, 0, 0, *layout[1], 3, 2, 8, 24))
    sh.append(struct.pack("<IIQQQQIIQQ", off_str, 3, 0, 0, *layout[2], 0, 0, 1, 0))
    sh.append(struct.pack("<IIQQQQIIQQ", off_shs, 3, 0, 0, *layout[3], 0, 0, 1, 0))
    sh.append(struct.pack("<IIQQQQIIQQ", shstr.index(b".pyvars"), 1, 0x3, 0, *layout[4], 0, 0, 8, 0))
    body += b"".join(sh)
    ident = b"\x7fELF\x02\x01\x01" + b"\0" * 9
    hdr = ident + struct.pack("<HHIQQQIHHHHHH", 1, EM_PYGEN, 1, 0, 0, shoff, 0,
                              64, 0, 0, 64, len(sh), 4)
    body[:64] = hdr
    return bytes(body)


def ar_archive(member_name, obj, names):
    """GNU ar with the symbol index tcc reads (`/` member, big-endian offsets)."""
    def header(name, size):
        return (name.ljust(16) + "0".ljust(12) + "0".ljust(6) + "0".ljust(6)
                + "644".ljust(8) + str(size).ljust(10) + "`\n").encode()
    strs = b"".join(n.encode() + b"\0" for n in names)
    index_size = 4 + 4 * len(names) + len(strs)
    pad = index_size & 1
    member_off = 8 + 60 + index_size + pad
    index = struct.pack(">I", len(names)) + struct.pack(">I", member_off) * len(names) + strs
    out = b"!<arch>\n" + header("/", index_size) + index + b"\n" * pad
    out += header(member_name + "/", len(obj)) + obj + b"\n" * (len(obj) & 1)
    return out


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--libpy", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "lib", "py"),
                    help="LibPy root (default: lib/py of this tree)")
    ap.add_argument("-o", dest="out", required=True)
    o = ap.parse_args(argv)
    names, vars = [], {}
    for m in "cabi.py", "posix.py", "tasks.py", "atomics.py":
        with open(os.path.join(o.libpy, "libpy", m)) as fp:
            src = fp.read()
            names += cfunc_names(src)
            vars |= variables(src)
    twice = {n for n in names if names.count(n) > 1}
    if twice:
        sys.exit(f"pycabi: defined twice: {', '.join(sorted(twice))}")
    obj = elf_object(names, vars)
    data = ar_archive("cabi.o", obj, names + list(vars)) if o.out.endswith(".a") else obj
    with open(o.out, "wb") as fp:
        fp.write(data)


if __name__ == "__main__":
    main(sys.argv[1:])
