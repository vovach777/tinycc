#!/usr/bin/env python3
"""Pure-Python static archiver (`ar`) matching upstream TinyCC `tcc -ar [crstvx] lib [files]`.

Creates and inspects standard uncompressed POSIX/GNU `ar` (`!<arch>\\n`) archives with:
  - `/` 32-bit big-endian symbol index (compatible with `tccelf.c:tcc_load_alacarte` and GNU `ld`/`ar`)
  - `//` GNU extended filename table for member names > 15 bytes
  - 2-byte member alignment (`\\n` padding)
  - In-memory `ArArchive` API (`from_bytes`, `build`, `to_bytes`, `lookup`, `get_member`)
    for direct sandbox / virtual-folder reads without temporary files on disk.
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

ARMAG = b"!<arch>\n"
ARFMAG = b"`\n"
ARHDR_SIZE = 60

ELF_MAGIC = b"\x7fELF"
SHT_SYMTAB = 2
SHN_UNDEF = 0
STB_LOCAL = 0
STB_GLOBAL = 1
STB_WEAK = 2
STT_FILE = 4
STT_SECTION = 3


def extract_elf_defined_symbols(data: bytes) -> List[str]:
    """Extract defined global/weak symbol names from an ELF64 or ELF32 object in memory."""
    if len(data) < 64 or data[:4] != ELF_MAGIC:
        return []
    ei_class = data[4]
    ei_data = data[5]
    endian = "<" if ei_data == 1 else ">"

    if ei_class == 2:  # ELF64
        e_shoff = struct.unpack_from(f"{endian}Q", data, 40)[0]
        e_shentsize, e_shnum = struct.unpack_from(f"{endian}HH", data, 58)
        sh_fmt = f"{endian}IIQQQQIIQQ"
        sym_fmt = f"{endian}IBBHQQ"
        sym_sz = 24
    elif ei_class == 1:  # ELF32
        e_shoff = struct.unpack_from(f"{endian}I", data, 32)[0]
        e_shentsize, e_shnum = struct.unpack_from(f"{endian}HH", data, 46)
        sh_fmt = f"{endian}IIIIIIIIII"
        sym_fmt = f"{endian}IIIBBH"
        sym_sz = 16
    else:
        return []

    if e_shoff == 0 or e_shnum == 0:
        return []

    shdrs = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        if off + struct.calcsize(sh_fmt) > len(data):
            break
        shdrs.append(struct.unpack_from(sh_fmt, data, off))

    syms: List[str] = []
    for sh in shdrs:
        sh_type = sh[1]
        if sh_type != SHT_SYMTAB:
            continue
        sh_offset, sh_size, sh_link = sh[4], sh[5], sh[6]
        if sh_link >= len(shdrs):
            continue
        str_sh = shdrs[sh_link]
        str_off, str_size = str_sh[4], str_sh[5]
        strtab = data[str_off : str_off + str_size]

        pos = sh_offset
        end = sh_offset + sh_size
        while pos + sym_sz <= end and pos + sym_sz <= len(data):
            if ei_class == 2:
                st_name, st_info, _st_other, st_shndx, _st_val, _st_size = struct.unpack_from(
                    sym_fmt, data, pos
                )
            else:
                st_name, _st_val, _st_size, st_info, _st_other, st_shndx = struct.unpack_from(
                    sym_fmt, data, pos
                )
            pos += sym_sz
            bind = st_info >> 4
            stype = st_info & 0xF
            if (
                st_name != 0
                and st_shndx != SHN_UNDEF
                and bind in (STB_GLOBAL, STB_WEAK)
                and stype not in (STT_FILE, STT_SECTION)
            ):
                nul = strtab.find(b"\x00", st_name)
                raw_name = strtab[st_name : nul if nul != -1 else len(strtab)]
                if raw_name:
                    syms.append(raw_name.decode("utf-8", "replace"))
    return syms


def _pack_ar_header(
    name: str, size: int, mtime: int = 0, uid: int = 0, gid: int = 0, mode: int = 0o100644
) -> bytes:
    nb = name.encode("utf-8")
    if len(nb) > 16:
        raise ValueError(f"ar header name field overflow ({len(nb)} > 16): {name!r}")
    hdr = (
        nb.ljust(16, b" ")
        + f"{mtime:<12d}".encode("ascii")[:12]
        + f"{uid:<6d}".encode("ascii")[:6]
        + f"{gid:<6d}".encode("ascii")[:6]
        + f"{mode:<8o}".encode("ascii")[:8]
        + f"{size:<10d}".encode("ascii")[:10]
        + ARFMAG
    )
    assert len(hdr) == ARHDR_SIZE
    return hdr


class ArArchive:
    """In-memory POSIX/GNU `ar` archive supporting direct sandbox reads and writes."""

    def __init__(
        self,
        members: Sequence[Tuple[str, bytes]] = (),
        symtab: Optional[Dict[str, str]] = None,
    ) -> None:
        self.members: List[Tuple[str, bytes]] = [(name, bytes(data)) for name, data in members]
        self._by_name: Dict[str, bytes] = {name: data for name, data in self.members}
        if symtab is not None:
            self.symtab: Dict[str, str] = dict(symtab)
        else:
            self.symtab = {}
            for name, data in self.members:
                for sym in extract_elf_defined_symbols(data):
                    self.symtab.setdefault(sym, name)

    @classmethod
    def build(cls, members: Iterable[Tuple[str, bytes]]) -> "ArArchive":
        return cls(list(members))

    @classmethod
    def from_bytes(cls, raw: bytes) -> "ArArchive":
        if len(raw) < len(ARMAG) or raw[: len(ARMAG)] != ARMAG:
            raise ValueError("not an ar archive (bad magic)")
        pos = len(ARMAG)
        ext_names = b""
        sym_entries: List[Tuple[int, str]] = []  # (member_offset, sym_name)
        offset_to_name: Dict[int, str] = {}
        members: List[Tuple[str, bytes]] = []

        while pos + ARHDR_SIZE <= len(raw):
            hdr_off = pos
            hdr = raw[pos : pos + ARHDR_SIZE]
            if hdr[58:60] != ARFMAG:
                raise ValueError(f"corrupt ar member header at offset {pos}")
            raw_name = hdr[0:16].rstrip(b" ")
            size = int(hdr[48:58].strip())
            pos += ARHDR_SIZE
            payload = raw[pos : pos + size]
            pos += size
            if size & 1:
                pos += 1

            if raw_name in (b"/", b"/SYM64/"):
                if size >= 4:
                    if raw_name == b"/":
                        n = struct.unpack_from(">I", payload, 0)[0]
                        offs = struct.unpack_from(f">{n}I", payload, 4)
                        str_off = 4 + 4 * n
                    else:
                        n = struct.unpack_from(">Q", payload, 0)[0]
                        offs = struct.unpack_from(f">{n}Q", payload, 8)
                        str_off = 8 + 8 * n
                    names_blob = payload[str_off:]
                    spos = 0
                    for mo in offs:
                        nul = names_blob.find(b"\x00", spos)
                        if nul == -1:
                            break
                        sname = names_blob[spos:nul].decode("utf-8", "replace")
                        spos = nul + 1
                        sym_entries.append((mo, sname))
                continue

            if raw_name == b"//":
                ext_names = payload
                continue

            if raw_name.startswith(b"/") and raw_name[1:].isdigit():
                eoff = int(raw_name[1:])
                end = ext_names.find(b"/\n", eoff)
                if end == -1:
                    end = ext_names.find(b"\n", eoff)
                if end == -1:
                    end = len(ext_names)
                name = ext_names[eoff:end].decode("utf-8", "replace")
            else:
                name = raw_name.rstrip(b"/").decode("utf-8", "replace")

            offset_to_name[hdr_off] = name
            members.append((name, payload))

        symtab: Dict[str, str] = {}
        for mo, sname in sym_entries:
            mname = offset_to_name.get(mo)
            if mname is not None:
                symtab.setdefault(sname, mname)
        return cls(members, symtab=symtab if sym_entries else None)

    @classmethod
    def from_file(cls, path: str | os.PathLike[str]) -> "ArArchive":
        return cls.from_bytes(Path(path).read_bytes())

    def get_member(self, name: str) -> Optional[bytes]:
        return self._by_name.get(name)

    def lookup(self, sym: str) -> Optional[Tuple[str, bytes]]:
        mname = self.symtab.get(sym)
        if mname is None:
            return None
        return mname, self._by_name[mname]

    def to_bytes(self, create_index: bool = True) -> bytes:
        # 1. Build GNU extended filename table (`//`) if any member name > 15 bytes
        ext_buf = bytearray()
        hdr_names: List[str] = []
        for name, _ in self.members:
            bname = os.path.basename(name)
            if len(bname.encode("utf-8")) <= 15:
                hdr_names.append(bname + "/")
            else:
                off = len(ext_buf)
                ext_buf.extend(bname.encode("utf-8") + b"/\n")
                hdr_names.append(f"/{off}")

        ext_block = b""
        if ext_buf:
            ext_block = _pack_ar_header("//", len(ext_buf), mode=0) + bytes(ext_buf)
            if len(ext_buf) & 1:
                ext_block += b"\n"

        # 2. Collect symbols per member
        sym_list: List[Tuple[int, bytes]] = []  # (member_index, sym_bytes)
        if create_index:
            for idx, (_, data) in enumerate(self.members):
                for sym in extract_elf_defined_symbols(data):
                    sym_list.append((idx, sym.encode("utf-8") + b"\x00"))

        # 3. Compute exact byte size of `/` symbol index section so member offsets are exact
        sym_payload_size = 0
        sym_section_total = 0
        if create_index and sym_list:
            n_syms = len(sym_list)
            names_len = sum(len(sb) for _, sb in sym_list)
            sym_payload_size = 4 + 4 * n_syms + names_len
            sym_section_total = ARHDR_SIZE + sym_payload_size + (sym_payload_size & 1)

        # 4. Compute exact file offset of each member header
        cur = len(ARMAG) + sym_section_total + len(ext_block)
        member_offsets: List[int] = []
        for _, data in self.members:
            member_offsets.append(cur)
            cur += ARHDR_SIZE + len(data) + (len(data) & 1)

        # 5. Assemble archive
        out = bytearray(ARMAG)
        if create_index and sym_list:
            sym_payload = bytearray()
            sym_payload.extend(struct.pack(">I", len(sym_list)))
            for idx, _ in sym_list:
                sym_payload.extend(struct.pack(">I", member_offsets[idx]))
            for _, sb in sym_list:
                sym_payload.extend(sb)
            assert len(sym_payload) == sym_payload_size
            out.extend(_pack_ar_header("/", sym_payload_size, mode=0))
            out.extend(sym_payload)
            if sym_payload_size & 1:
                out.extend(b"\n")

        if ext_block:
            out.extend(ext_block)

        for hname, (_, data) in zip(hdr_names, self.members):
            out.extend(_pack_ar_header(hname, len(data)))
            out.extend(data)
            if len(data) & 1:
                out.extend(b"\n")

        return bytes(out)


def _usage() -> int:
    sys.stderr.write(
        "usage: tcc_ar.py [crstvx] lib [files...]\n"
        "create, list, or extract standard POSIX/GNU static library (.a)\n"
    )
    return 1


def main(argv: Sequence[str]) -> int:
    ops_conflict = set("habdiopN")
    extract = False
    table = False
    verbose = False
    create_index = True
    i_lib: Optional[int] = None
    obj_args: List[str] = []

    for i, a in enumerate(argv[1:], start=1):
        if a.startswith("-") and "." in a:
            return _usage()
        if a.startswith("-") or (i == 1 and "." not in a and not os.path.exists(a)):
            if any(ch in ops_conflict for ch in a):
                return _usage()
            if "x" in a:
                extract = True
            if "t" in a:
                table = True
            if "v" in a:
                verbose = True
            if "S" in a:
                create_index = False
        else:
            if i_lib is None:
                i_lib = i
            else:
                obj_args.append(a)

    if i_lib is None:
        return _usage()
    lib_path = argv[i_lib]

    if extract or table:
        try:
            ar = ArArchive.from_file(lib_path)
        except Exception as exc:
            sys.stderr.write(f"tcc_ar: {exc}: {lib_path}\n")
            return 1
        wanted = set(obj_args)
        for name, data in ar.members:
            if wanted and name not in wanted:
                continue
            if table:
                if verbose:
                    print(f"rw-r--r-- 0/0 {len(data):8d} {name}")
                else:
                    print(name)
            elif extract:
                out_name = os.path.basename(name)
                Path(out_name).write_bytes(data)
                if verbose:
                    print(f"x - {out_name}")
        return 0

    members: List[Tuple[str, bytes]] = []
    for p in obj_args:
        path = Path(p)
        if not path.is_file():
            sys.stderr.write(f"tcc_ar: cannot open {p}\n")
            return 1
        members.append((path.name, path.read_bytes()))
        if verbose:
            print(f"a - {path.name}")

    ar = ArArchive.build(members)
    Path(lib_path).write_bytes(ar.to_bytes(create_index=create_index))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
