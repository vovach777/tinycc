#!/usr/bin/env python3
"""Pure-Python ELF64 section reader and binary IR decoder for TinyCC .pccir (PIR\\x01) and .astir (AIR\\x01)."""

import re
import struct
import sys
from typing import Dict, List, Tuple

AIR_MARK_NAMES = [
    None,
    "IF_BEGIN", "IF_THEN", "IF_ELSE", "IF_END",
    "WHILE_BEGIN", "WHILE_BODY", "WHILE_END",
    "FOR_BEGIN", "FOR_COND", "FOR_STEP", "FOR_BODY", "FOR_END",
    "DO_BEGIN", "DO_COND", "DO_END",
    "BREAK", "CONTINUE",
]


PT_GNU_STACK = 0x6474E551


def read_elf64_stack_size(data: bytes) -> int:
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return 0
    e_phoff = struct.unpack_from("<Q", data, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
    if e_phoff == 0 or e_phnum == 0 or e_phentsize < 56:
        return 0
    for i in range(e_phnum):
        hdr = e_phoff + i * e_phentsize
        if hdr + 56 > len(data):
            break
        p_type = struct.unpack_from("<I", data, hdr)[0]
        if p_type == PT_GNU_STACK:
            p_memsz = struct.unpack_from("<Q", data, hdr + 40)[0]
            return int(p_memsz)
    return 0


def read_elf64_sections(data: bytes) -> Dict[str, bytes]:
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise ValueError("Not a 64-bit little-endian ELF file")
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    if e_shoff == 0 or e_shnum == 0:
        return {}

    shstr_hdr = e_shoff + e_shstrndx * e_shentsize
    shstr_off, shstr_size = struct.unpack_from("<QQ", data, shstr_hdr + 24)
    shstr = data[shstr_off : shstr_off + shstr_size]

    out: Dict[str, bytes] = {}
    for i in range(e_shnum):
        hdr = e_shoff + i * e_shentsize
        sh_name, sh_type = struct.unpack_from("<II", data, hdr)
        sh_off, sh_size = struct.unpack_from("<QQ", data, hdr + 24)
        nul = shstr.find(b"\x00", sh_name)
        name = shstr[sh_name : nul if nul != -1 else len(shstr)].decode("utf-8", "replace")
        if sh_type != 8:  # != SHT_NOBITS
            out[name] = data[sh_off : sh_off + sh_size]
    return out


def _read_uleb(buf: bytes, pos: int) -> Tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def _read_sleb(buf: bytes, pos: int) -> Tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        shift += 7
        if not (b & 0x80):
            if b & 0x40:
                val -= 1 << shift
            return val, pos


def _iter_chunks(sec: bytes, expected_magic: bytes):
    pos = 0
    n = len(sec)
    while pos + 8 <= n:
        magic = sec[pos : pos + 4]
        if magic != expected_magic:
            raise ValueError(f"Bad chunk magic {magic!r} at offset {pos}, expected {expected_magic!r}")
        plen = struct.unpack_from("<I", sec, pos + 4)[0]
        pos += 8
        payload = sec[pos : pos + plen]
        pos += plen
        p = 0
        scount, p = _read_uleb(payload, p)
        strtab: List[str] = [""]
        for _ in range(scount):
            slen, p = _read_uleb(payload, p)
            strtab.append(payload[p : p + slen].decode("utf-8", "replace"))
            p += slen
        yield strtab, payload, p


_LOCAL_SYM_RE = re.compile(r"~([A-Za-z_][A-Za-z0-9_]*)")


def decode_pccir_section(sec: bytes) -> str:
    lines: List[str] = []
    for u_idx, (strtab, payload, p) in enumerate(_iter_chunks(sec, b"PIR\x01")):
        # Scope STB_LOCAL symbols (~name) per translation-unit chunk, like LTO internal linkage
        strtab = [_LOCAL_SYM_RE.sub(rf"_u{u_idx}_\1", s) if "~" in s else s for s in strtab]
        end = len(payload)
        while p < end:
            tag = payload[p]
            p += 1
            if tag == 0x01:  # PIR_NODE_BIN
                op, ty = payload[p], payload[p + 1]
                p += 2
                lines.append(f'" {op} {ty} 0')
            elif tag == 0x02:  # PIR_NODE_UN
                op, ty = payload[p], payload[p + 1]
                p += 2
                lines.append(f'" {op} {ty} 0 0')
            elif tag == 0x03:  # PIR_NODE_VAL
                op, ty = payload[p], payload[p + 1]
                p += 2
                v1, p = _read_sleb(payload, p)
                lines.append(f'" {op} {ty} 0 {v1}')
            elif tag == 0x04:  # PIR_NODE_VAL2
                op, ty = payload[p], payload[p + 1]
                p += 2
                v2, p = _read_sleb(payload, p)
                lines.append(f'" {op} {ty} 0 0 {v2}')
            elif tag == 0x05:  # PIR_NODE_TAIL
                op, ty = payload[p], payload[p + 1]
                p += 2
                v1, p = _read_sleb(payload, p)
                sidx, p = _read_uleb(payload, p)
                lines.append(f'" {op} {ty} 0 {v1} {strtab[sidx]}')
            elif tag == 0x06:  # PIR_LABEL
                lbl, p = _read_uleb(payload, p)
                lines.append(f"^ {lbl}")
            elif tag == 0x07:  # PIR_PROLOG
                sidx, p = _read_uleb(payload, p)
                lines.append(f"! {strtab[sidx]}")
            elif tag == 0x08:  # PIR_EPILOG
                sidx, p = _read_uleb(payload, p)
                lines.append(f"% {strtab[sidx]}")
            elif tag == 0x09:  # PIR_PRAGMA
                sidx, p = _read_uleb(payload, p)
                lines.append(f"$ {strtab[sidx]}")
            elif tag == 0x0A:  # PIR_DATA_BYTES
                cnt, p = _read_uleb(payload, p)
                raw = payload[p : p + cnt]
                p += cnt
                lines.append(".byte " + ",".join(f"{b:o}" for b in raw))
            elif tag == 0x0B:  # PIR_RAW_LINE
                sidx, p = _read_uleb(payload, p)
                lines.append(strtab[sidx])
            else:
                raise ValueError(f"Unknown PIR tag 0x{tag:02x}")
    return "\n".join(lines) + ("\n" if lines else "")


def decode_astir_section(sec: bytes) -> str:
    lines: List[str] = []
    for strtab, payload, p in _iter_chunks(sec, b"AIR\x01"):
        end = len(payload)
        while p < end:
            tag = payload[p]
            p += 1
            if tag == 0x10:  # AIR_FUNC_BEGIN
                nidx, p = _read_uleb(payload, p)
                ridx, p = _read_uleb(payload, p)
                nparams, p = _read_uleb(payload, p)
                params = []
                for _ in range(nparams):
                    pn, p = _read_uleb(payload, p)
                    pt, p = _read_uleb(payload, p)
                    params.append(f"{strtab[pn]}:{strtab[pt]}")
                lines.append(f"FUNC {strtab[nidx]} ({', '.join(params)}) -> {strtab[ridx]} {{")
            elif tag == 0x11:  # AIR_FUNC_END
                lines.append("}\n")
            elif tag == 0x12:  # AIR_MARK
                mid = payload[p]
                p += 1
                if mid == 0:
                    sidx, p = _read_uleb(payload, p)
                    mname = strtab[sidx]
                else:
                    mname = AIR_MARK_NAMES[mid]
                lines.append(f"  @{mname}")
            elif tag == 0x13:  # AIR_COND
                eidx, p = _read_uleb(payload, p)
                lines.append(f"  COND {strtab[eidx]}")
            elif tag == 0x14:  # AIR_SET
                nidx, p = _read_uleb(payload, p)
                tidx, p = _read_uleb(payload, p)
                eidx, p = _read_uleb(payload, p)
                lines.append(f"  SET {strtab[nidx]}:{strtab[tidx]} = {strtab[eidx]}")
            elif tag == 0x15:  # AIR_CALL
                eidx, p = _read_uleb(payload, p)
                lines.append(f"  CALL {strtab[eidx]}")
            elif tag == 0x16:  # AIR_RETURN
                eidx, p = _read_uleb(payload, p)
                lines.append(f"  RETURN {strtab[eidx]}" if eidx else "  RETURN")
            elif tag == 0x17:  # AIR_STORE
                tidx, p = _read_uleb(payload, p)
                aidx, p = _read_uleb(payload, p)
                vidx, p = _read_uleb(payload, p)
                lines.append(f"  STORE {strtab[tidx]} [{strtab[aidx]}] = {strtab[vidx]}")
            elif tag == 0x18:  # AIR_TRY_BEGIN
                lines.append("  @TRY_BEGIN")
            elif tag == 0x19:  # AIR_EXCEPT
                eidx, p = _read_uleb(payload, p)
                lines.append(f"  EXCEPT {strtab[eidx]}")
            elif tag == 0x1A:  # AIR_TRY_END
                lines.append("  @TRY_END")
            elif tag == 0x1B:  # AIR_RAISE
                eidx, p = _read_uleb(payload, p)
                lines.append(f"  RAISE {strtab[eidx]}")
            elif tag == 0x1C:  # AIR_PY_TOP
                sidx, p = _read_uleb(payload, p)
                lines.append(f"PYTOP {strtab[sidx]}")
            elif tag == 0x1D:  # AIR_PY_STMT
                sidx, p = _read_uleb(payload, p)
                lines.append(f"  PYSTMT {strtab[sidx]}")
            elif tag == 0x1E:  # AIR_LINE
                fidx, p = _read_uleb(payload, p)
                lnum, p = _read_uleb(payload, p)
                lines.append(f"  LINE {strtab[fidx]}:{lnum}")
            else:
                raise ValueError(f"Unknown AIR tag 0x{tag:02x}")
    return "\n".join(lines) + ("\n" if lines else "")


def decode_elf_file(path: str) -> Tuple[str, str]:
    data = open(path, "rb").read()
    secs = read_elf64_sections(data)
    if ".pccir" in secs:
        return ".pccir", decode_pccir_section(secs[".pccir"])
    if ".astir" in secs:
        return ".astir", decode_astir_section(secs[".astir"])
    raise ValueError(f"No .pccir or .astir section found in {path}")


def main() -> None:
    if len(sys.argv) < 2:
        sys.stderr.write("Usage: elf_ir.py <file.o|file.elf> [output]\n")
        sys.exit(2)
    _, text = decode_elf_file(sys.argv[1])
    if len(sys.argv) > 2:
        open(sys.argv[2], "w").write(text)
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
