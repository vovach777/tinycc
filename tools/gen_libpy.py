#!/usr/bin/env python3
"""Build libpy.so / libpy.a for the py313-cpython-libpy target (ASTIR).

The library source is plain Python: `tools/libpy_cabi.py`, one `@_crt0.cfunc`
`def` per exported C function, calling the LibPy runtime (`crt0._lrt`).
No C and no __asm__:

  libpy_cabi.py --py2o.py--> libpy.o (ELF64 ET_REL: .pycode + exported STT_FUNC
                                      + .pyabi: LibPy's inline-intrinsic table)
  libpy.o --astir-tcc -shared--> libpy.so      (or --tcc_ar.py rcs--> libpy.a)

Usage: gen_libpy.py <libpy_root> <out.so|out.a> [<astir-tcc>]
The LibPy runtime itself is not copied into the library (the loader provides it via
crt0); only its ABI resource `.pyabi` (libpy.abi.abi_text()) is, so that the linker can
substitute the bodies of LibPy's inline intrinsics (memory access) at call sites.
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
TINYCC_DIR = TOOLS_DIR.parent
CABI_SRC = TOOLS_DIR / "libpy_cabi.py"


def pyabi_text(libpy_root: Path) -> str:
    sys.path.insert(0, str(libpy_root))
    try:
        from libpy import abi  # the memory owner publishes its own table
    finally:
        sys.path.pop(0)
    return abi.abi_text()


def build_libpy(libpy_root: Path, out: Path, tcc_bin: Path) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="libpy_"))
    try:
        o_path = tmp / "libpy.o"
        abi_path = tmp / "libpy.pyabi"
        abi_path.write_text(pyabi_text(libpy_root), encoding="utf-8")
        subprocess.check_call([sys.executable, str(TOOLS_DIR / "py2o.py"),
                               "--section", f".pyabi={abi_path}", str(CABI_SRC), str(o_path)])
        if out.suffix == ".a":
            if out.exists():
                out.unlink()
            subprocess.check_call([sys.executable, str(TOOLS_DIR / "tcc_ar.py"), "rcs", str(out), str(o_path)])
        else:
            subprocess.check_call([str(tcc_bin), "-shared", "-nostdlib", str(o_path), "-o", str(out)])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    args = sys.argv[1:]
    libpy_root = Path(args[0]) if args else (TINYCC_DIR.parent / "libpy_repo")
    out = Path(args[1]) if len(args) > 1 else (TINYCC_DIR / "libpy.so")
    tcc_bin = Path(args[2]).resolve() if len(args) > 2 else (TINYCC_DIR / "astir-tcc")
    build_libpy(libpy_root, out, tcc_bin)
    print(f"Built {out} ({out.stat().st_size} B) from {CABI_SRC.name} via py2o")


if __name__ == "__main__":
    main()
