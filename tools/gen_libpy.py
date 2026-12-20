#!/usr/bin/env python3
"""Build libpy.so / libpy.a for the py313-cpython-libpy target (ASTIR).

The library source is plain Python: `tools/libpy_cabi.py`, one `@_crt0.cfunc`
`def` per exported C function, calling the LibPy runtime (`crt0._lrt`).
No C and no __asm__:

  libpy_cabi.py --py2o.py--> libpy.o (ELF64 ET_REL: .pycode + exported STT_FUNC)
  libpy.o --astir-tcc -shared--> libpy.so      (or --tcc_ar.py rcs--> libpy.a)

Usage: gen_libpy.py [<libpy_root>] <out.so|out.a> [<astir-tcc>]
<libpy_root> is accepted for command-line compatibility and not used: the LibPy
runtime is not copied into the library, it is provided by the loader (crt0).
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
TINYCC_DIR = TOOLS_DIR.parent
CABI_SRC = TOOLS_DIR / "libpy_cabi.py"


def build_libpy(out: Path, tcc_bin: Path) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="libpy_"))
    try:
        o_path = tmp / "libpy.o"
        subprocess.check_call([sys.executable, str(TOOLS_DIR / "py2o.py"), str(CABI_SRC), str(o_path)])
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
    if len(args) >= 2 and args[1].endswith((".so", ".a")):
        args = args[1:]  # drop legacy <libpy_root>
    out = Path(args[0]) if args else (TINYCC_DIR / "libpy.so")
    tcc_bin = Path(args[1]).resolve() if len(args) > 1 else (TINYCC_DIR / "astir-tcc")
    build_libpy(out, tcc_bin)
    print(f"Built {out} ({out.stat().st_size} B) from {CABI_SRC.name} via py2o")


if __name__ == "__main__":
    main()
