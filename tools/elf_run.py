#!/usr/bin/env python3
"""Minimal pure-Python ELF64 dynamic loader & runner for materialized .pycode (.so / ET_EXEC)."""

import os
import struct
import sys
from typing import Dict, List, Set

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from elf_ir import read_elf64_sections

DT_NULL = 0
DT_NEEDED = 1


def read_dt_needed(secs: Dict[str, bytes]) -> List[str]:
    dyn = secs.get(".dynamic")
    dynstr = secs.get(".dynstr")
    if not dyn or not dynstr:
        return []
    needed: List[str] = []
    for off in range(0, len(dyn) - 15, 16):
        tag, val = struct.unpack_from("<qQ", dyn, off)
        if tag == DT_NULL:
            break
        if tag == DT_NEEDED:
            nul = dynstr.find(b"\x00", val)
            name = dynstr[val : nul if nul != -1 else len(dynstr)].decode("utf-8", "replace")
            needed.append(name)
    return needed


def find_so(name: str, search_dirs: List[str]) -> str:
    if os.path.isabs(name) and os.path.exists(name):
        return name
    for d in search_dirs:
        cand = os.path.join(d, name)
        if os.path.exists(cand):
            return cand
    raise FileNotFoundError(f"Shared library not found: {name} (searched: {search_dirs})")


def load_elf_into(path: str, ns: Dict, loaded: Set[str], search_dirs: List[str]) -> None:
    real = os.path.realpath(path)
    if real in loaded:
        return
    loaded.add(real)

    raw = open(real, "rb").read()
    secs = read_elf64_sections(raw)

    # 1. Recursively load DT_NEEDED dependencies first
    for dep in read_dt_needed(secs):
        dep_path = find_so(dep, search_dirs)
        load_elf_into(dep_path, ns, loaded, search_dirs)

    # 2. Execute materialized .pycode section
    pycode = secs.get(".pycode")
    if not pycode:
        raise ValueError(f"ELF file {path} has no materialized .pycode section")
    code_obj = compile(pycode.decode("utf-8"), real, "exec")
    exec(code_obj, ns)


def main() -> None:
    if len(sys.argv) < 2:
        sys.stderr.write("Usage: elf_run.py <app.elf> [args...]\n")
        sys.exit(2)

    exe_path = sys.argv[1]
    search_dirs = [os.path.dirname(os.path.abspath(exe_path))]
    env_ld = os.environ.get("LD_LIBRARY_PATH", "")
    if env_ld:
        search_dirs.extend(p for p in env_ld.split(":") if p)
    search_dirs.append(".")

    def _signed(v, bits):
        v = int(v) & ((1 << bits) - 1)
        return v - (1 << bits) if v >= (1 << (bits - 1)) else v

    ns: Dict = {
        "__name__": "__elf_main__",
        "i8": lambda v: _signed(v, 8),
        "u8": lambda v: int(v) & 0xFF,
        "i16": lambda v: _signed(v, 16),
        "u16": lambda v: int(v) & 0xFFFF,
        "i32": lambda v: _signed(v, 32),
        "u32": lambda v: int(v) & 0xFFFFFFFF,
        "i64": lambda v: _signed(v, 64),
        "u64": lambda v: int(v) & 0xFFFFFFFFFFFFFFFF,
        "f32": float,
        "f64": float,
    }
    loaded: Set[str] = set()
    load_elf_into(exe_path, ns, loaded, search_dirs)

    entry = ns.get("main")
    if entry is None:
        sys.stderr.write(f"No main() symbol found in {exe_path}\n")
        sys.exit(1)
    rc = entry()
    sys.exit((rc or 0) & 0xFF)


if __name__ == "__main__":
    main()
