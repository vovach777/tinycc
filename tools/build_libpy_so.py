#!/usr/bin/env python3
"""Build a real ELF64 shared library (`libpy.so`, ET_DYN) from the LibPy Python modules
using `tools/py2o.py` (Python -> ELF64 .o) and `./astir-tcc -shared` (tccelf.c linker).

The resulting `libpy.so`:
  - exports all public C runtime symbols (malloc, free, printf, putchar, sqrt, sin, memcpy, ...)
    as real STT_FUNC / STB_GLOBAL entries in `.dynsym`;
  - runs `ProcessRuntime` on top of the loader's single `FlatMemoryFabric` (`builtin_mem` /
    `builtin_malloc` / `builtin_free`);
  - calls `__elf_init__()` on load and `__elf_fini__()` (`flush_out`) on unload.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
TINYCC_DIR = TOOLS_DIR.parent
sys.path.insert(0, str(TOOLS_DIR))
from py2o import build_elf64_obj

REL_IMPORT_RE = re.compile(r"^\s*from\s+\.[A-Za-z0-9_]*\s+import\b.*$")
FUTURE_IMPORT_RE = re.compile(r"^\s*from\s+__future__\s+import\b.*$")


def strip_package_imports(src: str) -> str:
    out_lines = []
    for line in src.splitlines():
        if REL_IMPORT_RE.match(line) or FUTURE_IMPORT_RE.match(line):
            continue
        out_lines.append(line)
    return "\n".join(out_lines) + "\n"


def discover_c_exports(libpy_root: Path) -> list[str]:
    sys.path.insert(0, str(libpy_root))
    import libpy  # type: ignore

    rt = libpy.get_runtime()
    names: list[str] = []
    seen: set[str] = set()
    for obj in (rt.heap, rt.stdio, rt.libc, rt.libm):
        for k in sorted(dir(obj)):
            if k.startswith("_") or k in seen:
                continue
            if callable(getattr(obj, k)):
                seen.add(k)
                names.append(k)
    return names


EXPORTS_GLUE = """\
# LibPy ELF64 runtime glue: mounts ProcessRuntime on top of the loader's FlatMemoryFabric
# (builtin_mem / builtin_malloc / builtin_free) and publishes flat C symbols via __elf_exports__.

class _FabricFlatMemory(FlatMemory):
    def __init__(self, backing_mem):
        self.buf = backing_mem
        self._on_before_grow = []
        self._on_after_grow = []

    def reserve(self, need):
        if need <= len(self.buf):
            return True
        nl = len(self.buf) * 3 // 2
        if nl < need:
            nl = need
        for fn in self._on_before_grow:
            fn()
        self.buf.extend(bytes(nl - len(self.buf)))
        for fn in self._on_after_grow:
            fn()
        return True

_libpy_rt = None
__elf_exports__ = {}

def __elf_init__():
    global _libpy_rt
    if _libpy_rt is not None:
        return
    # Reserve a dedicated arena inside the single process-wide FlatMemoryFabric
    arena_base = builtin_malloc(262144)
    fmem = _FabricFlatMemory(builtin_mem)
    _libpy_rt = ProcessRuntime(mem=fmem, brk=arena_base)
    for _obj in (_libpy_rt.heap, _libpy_rt.stdio, _libpy_rt.libc, _libpy_rt.libm):
        for _k in dir(_obj):
            if not _k.startswith("_") and callable(getattr(_obj, _k)):
                if _k not in __elf_exports__:
                    __elf_exports__[_k] = getattr(_obj, _k)

def __elf_fini__():
    if _libpy_rt is not None:
        _libpy_rt.stdio.flush_out()
        _libpy_rt.stdio.close_files()
"""


def build_libpy_so(libpy_root: Path, out_so: Path, tcc_bin: Path) -> int:
    pkg_dir = libpy_root / "libpy"
    if not (pkg_dir / "process.py").exists():
        raise FileNotFoundError(f"Cannot find libpy package at {pkg_dir}")

    exports = discover_c_exports(libpy_root)
    tmp = Path(tempfile.mkdtemp(prefix="build_libpy_so_"))
    try:
        mod_order = ["alloc", "stdio", "libc", "libm", "process"]
        objs: list[str] = []
        for mod in mod_order:
            src = strip_package_imports((pkg_dir / f"{mod}.py").read_text(encoding="utf-8"))
            obj_path = tmp / f"{mod}.o"
            obj_path.write_bytes(build_elf64_obj(src, []))
            objs.append(str(obj_path))

        glue_o = tmp / "libpy_exports.o"
        glue_o.write_bytes(build_elf64_obj(EXPORTS_GLUE, exports))
        objs.append(str(glue_o))

        cmd = [str(tcc_bin), "-shared", *objs, "-o", str(out_so)]
        subprocess.check_call(cmd)
        return len(exports)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    libpy_root = Path(sys.argv[1]) if len(sys.argv) > 1 else (TINYCC_DIR.parent / "libpy_repo")
    out_so = Path(sys.argv[2]) if len(sys.argv) > 2 else (TINYCC_DIR / "libpy.so")
    tcc_bin = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else (TINYCC_DIR / "astir-tcc")
    n_exp = build_libpy_so(libpy_root, out_so, tcc_bin)
    print(f"Built {out_so} ({out_so.stat().st_size} B, {n_exp} exported C symbols in .dynsym)")


if __name__ == "__main__":
    main()
