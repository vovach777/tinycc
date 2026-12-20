#!/usr/bin/env python3
"""Pack a materialized ASTIR ELF executable into a self-contained pure-Python .pyz bundle.

Usage:
    python3 tools/pack_pyz.py <in.elf> -o <out.pyz> [--libpy <dir>] [--so <lib.so> ...]
                               [--sysinc-tcc <dir>] [--with-sdk] [--syslib <lib.a> ...]
    python3 tools/pack_pyz.py <in.elf> <out.pyz>

The resulting .pyz uses native Python zipapp + zipimport:
  - Python runtime modules (crt0.py, elf_ir.py, elf_run.py, libpy/*.py without headers)
    are stored with ZIP_DEFLATED so zipimport loads them natively.
  - The ELF binary, optional --so DT_NEEDED libraries, and optional --sysinc-tcc / --syslib
    in-memory VFS assets (mounted read-only under /__pyz__/) are stored with ZIP_LZMA
    and loaded directly into memory via zipfile (zero disk extraction).
  - Works under `python3 -I <out.pyz> ...` and direct `./<out.pyz> ...` shebang execution.
"""
from __future__ import annotations

import argparse
import os
import stat
import sys
import zipfile
from pathlib import Path

# Standard C headers from tinycc/include that complement libpy/include without duplicating it
# (excludes tccdefs.h [compiled in], varargs.h [pre-ANSI], stdarg/stdbool/stddef [in libpy/include],
# and stdatomic.h [replaced by an explicit unsupported-platform stub]).
TCC_USER_HEADERS = ("float.h", "stdalign.h", "stdnoreturn.h", "tgmath.h")
TCC_SDK_HEADERS = ("libpy_asm.h", "libpy_abi.h")

STDATOMIC_STUB = (
    "#ifndef _STDATOMIC_H\n"
    "#define _STDATOMIC_H\n"
    '#error "<stdatomic.h> is not supported yet on py313-cpython-libpy"\n'
    "#endif\n"
)

MAIN_PY = """#!/usr/bin/env python3
import os
import sys

if sys.version_info < (3, 13):
    sys.stderr.write(
        f"error: this .pyz bundle requires Python 3.13+ (py313-cpython-libpy), "
        f"got {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}\\n"
    )
    sys.exit(1)

import zipfile
import elf_run


def main() -> None:
    archive = os.path.dirname(os.path.abspath(__file__))
    with zipfile.ZipFile(archive, "r") as zf:
        raw = zf.read("prog.elf")
        deps = {}
        vfs = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            if info.filename.startswith("deps/"):
                deps[os.path.basename(info.filename)] = zf.read(info.filename)
            elif info.filename.startswith("vfs/"):
                rel = info.filename[4:]
                vfs["/__pyz__/" + rel] = zf.read(info.filename)
    rc = elf_run.run_elf_bytes(
        raw,
        os.path.basename(archive),
        sys.argv,
        read_dep=deps.get if deps else None,
        search_dirs=[os.getcwd()],
        vfs=vfs or None,
    )
    sys.exit(rc)


if __name__ == "__main__":
    main()
"""


def _find_libpy_pkg(explicit: str | None, tools_dir: Path) -> Path:
    candidates: list[Path] = []
    if explicit:
        p = Path(explicit).resolve()
        candidates.append(p / "libpy" if (p / "libpy" / "__init__.py").is_file() else p)
    env_root = os.environ.get("LIBPY_ROOT")
    if env_root:
        er = Path(env_root).resolve()
        candidates.append(er / "libpy" if (er / "libpy" / "__init__.py").is_file() else er)
    repo_parent = tools_dir.parent.parent
    candidates.append(repo_parent / "libpy_repo" / "libpy")
    candidates.append(repo_parent / "libpy" / "libpy")
    for c in candidates:
        if (c / "__init__.py").is_file():
            return c
    raise FileNotFoundError(
        "Could not locate libpy package; pass --libpy <path> or set LIBPY_ROOT"
    )


def pack_elf_to_pyz(
    elf_path: Path,
    out_path: Path,
    *,
    libpy_dir: Path | None = None,
    so_paths: list[Path] | None = None,
    sysinc_tcc_dir: Path | None = None,
    with_sdk: bool = False,
    syslib_paths: list[Path] | None = None,
) -> int:
    tools_dir = Path(__file__).resolve().parent
    libpy_pkg = _find_libpy_pkg(str(libpy_dir) if libpy_dir else None, tools_dir)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as out_f:
        out_f.write(b"#!/usr/bin/env python3\n")
        with zipfile.ZipFile(out_f, "w") as zf:
            zf.writestr(
                "__main__.py",
                MAIN_PY,
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=9,
            )
            for mod in ("crt0.py", "elf_ir.py", "elf_run.py"):
                zf.write(
                    tools_dir / mod,
                    mod,
                    compress_type=zipfile.ZIP_DEFLATED,
                    compresslevel=9,
                )
            for pyf in sorted(libpy_pkg.glob("*.py")):
                zf.write(
                    pyf,
                    f"libpy/{pyf.name}",
                    compress_type=zipfile.ZIP_DEFLATED,
                    compresslevel=9,
                )
            zf.write(elf_path, "prog.elf", compress_type=zipfile.ZIP_LZMA)
            for sp in so_paths or []:
                zf.write(sp, f"deps/{sp.name}", compress_type=zipfile.ZIP_LZMA)

            if sysinc_tcc_dir is not None:
                added_inc: set[str] = set()
                libpy_inc = libpy_pkg / "include"
                if libpy_inc.is_dir():
                    for hf in sorted(libpy_inc.rglob("*.h")):
                        rel = hf.relative_to(libpy_inc).as_posix()
                        zf.write(hf, f"vfs/include/{rel}", compress_type=zipfile.ZIP_LZMA)
                        added_inc.add(rel)
                names = list(TCC_USER_HEADERS) + (list(TCC_SDK_HEADERS) if with_sdk else [])
                for name in names:
                    hf = sysinc_tcc_dir / name
                    if hf.is_file() and name not in added_inc:
                        zf.write(hf, f"vfs/include/{name}", compress_type=zipfile.ZIP_LZMA)
                        added_inc.add(name)
                zf.writestr(
                    "vfs/include/stdatomic.h",
                    STDATOMIC_STUB,
                    compress_type=zipfile.ZIP_LZMA,
                )

            for lp in syslib_paths or []:
                zf.write(lp, f"vfs/{lp.name}", compress_type=zipfile.ZIP_LZMA)

    out_path.chmod(out_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return out_path.stat().st_size


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pack an ASTIR ELF into a standalone .pyz bundle.")
    ap.add_argument("elf", help="Input materialized ASTIR ELF executable")
    ap.add_argument("out_pos", nargs="?", help="Output .pyz path (positional)")
    ap.add_argument("-o", "--output", dest="out_opt", help="Output .pyz path")
    ap.add_argument("--libpy", default=None, help="Path to libpy package or repo root")
    ap.add_argument("--so", action="append", default=[], help="Optional DT_NEEDED .so file to bundle")
    ap.add_argument(
        "--sysinc-tcc",
        default=None,
        help="Bundle user system headers (libpy/include + selected tinycc/include + stdatomic.h stub) under /__pyz__/include",
    )
    ap.add_argument(
        "--with-sdk",
        action="store_true",
        help="Also bundle libpy_asm.h and libpy_abi.h (requires --sysinc-tcc)",
    )
    ap.add_argument(
        "--syslib",
        action="append",
        default=[],
        help="Optional system archive/library (e.g. libpy_c.a) to mount under /__pyz__/<name>",
    )
    args = ap.parse_args(argv)

    out = args.out_opt or args.out_pos
    if not out:
        ap.error("output .pyz path is required (-o or positional)")

    size = pack_elf_to_pyz(
        Path(args.elf).resolve(),
        Path(out).resolve(),
        libpy_dir=Path(args.libpy).resolve() if args.libpy else None,
        so_paths=[Path(s).resolve() for s in args.so],
        sysinc_tcc_dir=Path(args.sysinc_tcc).resolve() if args.sysinc_tcc else None,
        with_sdk=bool(args.with_sdk),
        syslib_paths=[Path(s).resolve() for s in args.syslib],
    )
    print(f"Packed {out} ({size} B)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
