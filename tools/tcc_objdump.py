#!/usr/bin/env python3
"""objdump-style disassembler for Python-targeted TinyCC (.elf, .so, .o, .a, .py).

Displays CPython bytecode (dis) interleaved with original C source lines (-S)
and/or generated Python statements (--py), without executing any target code.

Examples:
    tools/tcc_objdump.py -S demo.elf
    tools/tcc_objdump.py -S --py demo.elf
    tools/tcc_objdump.py -S --py -f sq -f main demo.elf
    tools/tcc_objdump.py -t libfoo.a
    tools/tcc_objdump.py -S --member add.o libfoo.a
"""
from __future__ import annotations

import argparse
import ast
import dis
import os
import sys
import types
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

_TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

import crt0
from elf_ir import decode_astir_section, decode_pccir_section, read_elf64_sections
import pccir_to_py
from tcc_ar import ARMAG, ArArchive


@dataclass
class FuncCodeInfo:
    name: str
    code: types.CodeType
    py_by_c_line: Dict[int, List[str]]


def _collect_py_by_c_line(py_src: str) -> Dict[Tuple[str, int], Dict[int, List[str]]]:
    """Map (func_name, c_firstlineno) -> {c_lineno: [generated python lines]}."""
    lines = py_src.splitlines()
    py_to_c: Dict[int, int] = {}
    cur_c_line = 1
    for idx, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if stripped.startswith("#@line "):
            payload = stripped[7:].strip()
            if ":" in payload:
                _, l_part = payload.rsplit(":", 1)
                try:
                    cur_c_line = int(l_part)
                except ValueError:
                    pass
        py_to_c[idx] = cur_c_line

    has_markers = "#@line " in py_src
    tree = ast.parse(py_src)
    result: Dict[Tuple[str, int], Dict[int, List[str]]] = {}

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = node.lineno
            end = getattr(node, "end_lineno", start) or start
            c_first = py_to_c[start] if has_markers else start
            by_line: Dict[int, List[str]] = {}
            for py_ln in range(start + 1, end + 1):
                raw = lines[py_ln - 1]
                st = raw.strip()
                if not st or st.startswith("#@line "):
                    continue
                c_ln = py_to_c[py_ln] if has_markers else py_ln
                by_line.setdefault(c_ln, []).append(st)
            result[(node.name, c_first)] = by_line
    return result


def _walk_func_codes(
    mod_code: types.CodeType,
    py_map: Dict[Tuple[str, int], Dict[int, List[str]]],
    prefix: str = "",
) -> List[FuncCodeInfo]:
    out: List[FuncCodeInfo] = []
    for item in mod_code.co_consts:
        if isinstance(item, types.CodeType):
            qname = f"{prefix}.{item.co_name}" if prefix else item.co_name
            out.append(
                FuncCodeInfo(
                    name=qname,
                    code=item,
                    py_by_c_line=py_map.get((item.co_name, item.co_firstlineno), {}),
                )
            )
            out.extend(_walk_func_codes(item, py_map, qname))
    return out


def extract_py_and_ir(raw: bytes, label: str) -> Tuple[Optional[str], Optional[str], str]:
    """Return (py_src, ir_text, kind) from ELF64 or Python bytes without executing code."""
    if raw[:4] == b"\x7fELF":
        secs = read_elf64_sections(raw)
        if ".pycode" in secs:
            py_src = secs[".pycode"].decode("utf-8", "replace")
            ir_txt = decode_astir_section(secs[".astir"]) if ".astir" in secs else None
            return py_src, ir_txt, "astir-elf"
        if ".pccir" in secs:
            ir_txt = decode_pccir_section(secs[".pccir"])
            py_src = pccir_to_py.materialize_pccir(ir_txt)
            return py_src, ir_txt, "pccir-elf"
        if ".astir" in secs:
            ir_txt = decode_astir_section(secs[".astir"])
            return None, ir_txt, "astir-obj"
        raise ValueError(f"{label}: ELF has no .pycode, .pccir, or .astir section")
    return raw.decode("utf-8", "replace"), None, "py"


class _SourceCache:
    def __init__(self, search_dirs: Sequence[str] = ()) -> None:
        self._search_dirs = [d for d in search_dirs if d]
        self._cache: Dict[str, Optional[List[str]]] = {}

    def _resolve(self, filename: str) -> Optional[str]:
        if not filename:
            return None
        if os.path.isfile(filename):
            return filename
        if not os.path.isabs(filename):
            for d in self._search_dirs:
                cand = os.path.join(d, filename)
                if os.path.isfile(cand):
                    return cand
        return None

    def get_line(self, filename: str, lineno: int) -> Optional[str]:
        if filename not in self._cache:
            resolved = self._resolve(filename)
            if resolved is not None:
                try:
                    self._cache[filename] = open(resolved, "r", encoding="utf-8", errors="replace").read().splitlines()
                except OSError:
                    self._cache[filename] = None
            else:
                self._cache[filename] = None
        lines = self._cache[filename]
        if lines is not None and 1 <= lineno <= len(lines):
            return lines[lineno - 1]
        return None


def _style(text: str, code: str, use_color: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if use_color else text


def format_disassembly(
    py_src: str,
    default_filename: str,
    *,
    show_source: bool = True,
    show_py: bool = False,
    syms_only: bool = False,
    func_filters: Sequence[str] = (),
    search_dirs: Sequence[str] = (),
    use_color: bool = False,
) -> str:
    """Compile py_src with crt0.compile_c_py and format objdump-style output."""
    mod_code = crt0.compile_c_py(py_src, default_filename)
    py_map = _collect_py_by_c_line(py_src) if show_py else {}
    funcs = _walk_func_codes(mod_code, py_map)

    if func_filters:
        fset = set(func_filters)
        funcs = [
            f
            for f in funcs
            if f.name in fset or f.name.lstrip("_") in fset or any(flt in f.name for flt in func_filters)
        ]

    out: List[str] = []
    if syms_only:
        out.append(f"{'FUNCTION':<28s} {'SOURCE':<32s} {'BYTES':>6s} {'INSNS':>6s}")
        for f in funcs:
            c = f.code
            ins_cnt = sum(1 for _ in dis.get_instructions(c))
            src_loc = f"{os.path.basename(c.co_filename)}:{c.co_firstlineno}"
            out.append(f"{f.name:<28s} {src_loc:<32s} {len(c.co_code):6d} {ins_cnt:6d}")
        return "\n".join(out) + ("\n" if out else "")

    src_cache = _SourceCache(search_dirs)
    for f in funcs:
        c = f.code
        base = os.path.basename(c.co_filename)
        hdr = f"<{f.name}> ({base}:{c.co_firstlineno}, {len(c.co_code)} bytes):"
        out.append(_style(hdr, "1;36", use_color))

        cur_ln: Optional[int] = None
        for ins in dis.get_instructions(c):
            # Python 3.13+: starts_line is bool, the number is in line_number;
            # Python <= 3.12: starts_line is the line number or None.
            if isinstance(ins.starts_line, bool):
                ln = ins.line_number if ins.starts_line else None
            else:
                ln = ins.starts_line
            if ln is not None and ln != cur_ln:
                cur_ln = ln
                if show_source:
                    c_txt = src_cache.get_line(c.co_filename, cur_ln)
                    if c_txt is not None:
                        line_hdr = f"{base}:{cur_ln}:  {c_txt}"
                    else:
                        line_hdr = f"{base}:{cur_ln}:"
                    out.append("")
                    out.append(_style(line_hdr, "1;33", use_color))
                if show_py:
                    for py_stmt in f.py_by_c_line.get(cur_ln, ()):
                        out.append(_style(f"  ; py: {py_stmt}", "32", use_color))
            target_mark = ">> " if ins.is_jump_target else "   "
            arg_str = f" {ins.argrepr}" if ins.argrepr else ""
            out.append(f"  {target_mark}{ins.offset:4d}  {ins.opname:<22s}{arg_str}")
        out.append("")

    return "\n".join(out)


def dump_blob(
    raw: bytes,
    label: str,
    *,
    show_source: bool = True,
    show_py: bool = False,
    show_ir: bool = False,
    syms_only: bool = False,
    func_filters: Sequence[str] = (),
    search_dirs: Sequence[str] = (),
    use_color: bool = False,
) -> str:
    py_src, ir_txt, kind = extract_py_and_ir(raw, label)
    parts: List[str] = [f"=== {label} [{kind}] ==="]
    if show_ir:
        if ir_txt is not None:
            parts.append(ir_txt.rstrip("\n"))
        else:
            parts.append("(no binary IR section)")
    if py_src is not None:
        parts.append(
            format_disassembly(
                py_src,
                label,
                show_source=show_source,
                show_py=show_py,
                syms_only=syms_only,
                func_filters=func_filters,
                search_dirs=search_dirs,
                use_color=use_color,
            ).rstrip("\n")
        )
    elif not show_ir:
        parts.append("(unlinked ASTIR .o has no .pycode yet; pass --ir to inspect AIR or link first)")
    return "\n".join(parts) + "\n"


def dump_file(
    path: str,
    *,
    show_source: bool = True,
    show_py: bool = False,
    show_ir: bool = False,
    syms_only: bool = False,
    func_filters: Sequence[str] = (),
    member_filters: Sequence[str] = (),
    search_dirs: Sequence[str] = (),
    use_color: bool = False,
) -> str:
    eff_dirs = list(search_dirs) + [os.path.dirname(os.path.abspath(path))]
    raw = open(path, "rb").read()
    if raw.startswith(ARMAG):
        ar = ArArchive.from_bytes(raw)
        chunks: List[str] = []
        mset = set(member_filters)
        for m_name, m_data in ar.members:
            if mset and m_name not in mset:
                continue
            chunks.append(
                dump_blob(
                    m_data,
                    f"{path}({m_name})",
                    show_source=show_source,
                    show_py=show_py,
                    show_ir=show_ir,
                    syms_only=syms_only,
                    func_filters=func_filters,
                    search_dirs=eff_dirs,
                    use_color=use_color,
                )
            )
        return "\n".join(chunks)
    return dump_blob(
        raw,
        path,
        show_source=show_source,
        show_py=show_py,
        show_ir=show_ir,
        syms_only=syms_only,
        func_filters=func_filters,
        search_dirs=eff_dirs,
        use_color=use_color,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="tcc_objdump.py",
        description="objdump -S/-d style disassembler for TinyCC Python-target ELF/.o/.a/.py files.",
    )
    ap.add_argument("-d", "--disassemble", action="store_true", help="Disassemble CPython bytecode")
    ap.add_argument("-S", "--source", action="store_true", help="Interleave C source lines with bytecode")
    ap.add_argument("--py", action="store_true", help="Also show generated Python lines between C and bytecode")
    ap.add_argument("--ir", action="store_true", help="Show decoded binary IR (.astir/.pccir)")
    ap.add_argument("-t", "--syms", action="store_true", help="List function symbol table only")
    ap.add_argument("-f", "--func", action="append", default=[], help="Filter by function name (repeatable)")
    ap.add_argument("--member", action="append", default=[], help="Filter member inside .a archive (repeatable)")
    ap.add_argument("-I", "--source-dir", action="append", default=[], help="Extra directory to search for C source files")
    ap.add_argument("--color", action="store_true", help="Enable ANSI color output")
    ap.add_argument("files", nargs="+", help="Input .elf, .so, .o, .a, or .py files")
    ns = ap.parse_args(argv)

    show_source = ns.source or (not ns.disassemble and not ns.syms and not ns.ir)
    for path in ns.files:
        sys.stdout.write(
            dump_file(
                path,
                show_source=show_source,
                show_py=ns.py,
                show_ir=ns.ir,
                syms_only=ns.syms,
                func_filters=ns.func,
                member_filters=ns.member,
                search_dirs=ns.source_dir,
                use_color=ns.color,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
