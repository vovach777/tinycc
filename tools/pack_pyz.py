#!/usr/bin/env python3
"""Pack a materialized ASTIR ELF executable into a self-contained pure-Python .pyz bundle.

Usage:
    python3 tools/pack_pyz.py <in.elf> -o <out.pyz> [--libpy <dir>] [--so <lib.so> ...]
                               [--add <host_path>=<vfs_path> ...]
    python3 tools/pack_pyz.py <in.elf> <out.pyz>

The resulting .pyz uses native Python zipapp + zipimport:
  - Python runtime modules (crt0.py, elf_ir.py, elf_run.py, libpy/*.py)
    are stored with ZIP_DEFLATED so zipimport loads them natively.
  - The ELF binary, optional --so DT_NEEDED libraries, and optional --add
    in-memory VFS assets (mounted read-only under /__pyz__/) are stored with
    ZIP_LZMA and loaded directly into memory via zipfile (zero disk extraction).
  - --add <host_path>=<vfs_path> accepts either a file or a directory (packed
    recursively) and may be repeated; later entries override earlier ones for
    the same VFS path. Leading '/' or '/__pyz__/' in <vfs_path> is normalized.
  - Works under `python3 -I <out.pyz> ...` and direct `./<out.pyz> ...` shebang execution.
"""
from __future__ import annotations

import argparse
import os
import posixpath
import stat
import sys
import zipfile
from pathlib import Path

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


def _normalize_vfs_rel(dst: str) -> str:
    d = dst.strip().replace("\\", "/")
    if d.startswith("/__pyz__/"):
        d = d[len("/__pyz__/"):]
    elif d == "/__pyz__":
        d = ""
    d = d.lstrip("/")
    if not d:
        return ""
    norm = posixpath.normpath(d)
    if norm in (".", "..") or norm.startswith("../"):
        raise ValueError(f"Invalid VFS destination path: {dst!r}")
    return norm


def parse_add_spec(spec: str) -> tuple[Path, str]:
    if "=" not in spec:
        raise ValueError(f"Invalid --add specification {spec!r}; expected <host_path>=<vfs_path>")
    src_s, dst_s = spec.rsplit("=", 1)
    src = Path(src_s).resolve()
    if not src.exists():
        raise FileNotFoundError(f"--add source does not exist: {src_s}")
    dst_rel = _normalize_vfs_rel(dst_s)
    if src.is_file() and not dst_rel:
        dst_rel = src.name
    return src, dst_rel


def _collect_vfs_entries(add_specs: list[tuple[Path, str]]) -> dict[str, Path]:
    entries: dict[str, Path] = {}
    for src, dst_rel in add_specs:
        if src.is_file():
            entries[dst_rel] = src
        elif src.is_dir():
            for f in sorted(src.rglob("*")):
                if f.is_file():
                    rel = f.relative_to(src).as_posix()
                    key = f"{dst_rel}/{rel}" if dst_rel else rel
                    entries[key] = f
        else:
            raise ValueError(f"--add source must be a regular file or directory: {src}")
    return entries


def pack_elf_to_pyz(
    elf_path: Path,
    out_path: Path,
    *,
    libpy_dir: Path | None = None,
    so_paths: list[Path] | None = None,
    add_entries: list[tuple[Path, str]] | None = None,
) -> int:
    tools_dir = Path(__file__).resolve().parent
    libpy_pkg = _find_libpy_pkg(str(libpy_dir) if libpy_dir else None, tools_dir)
    vfs_entries = _collect_vfs_entries(add_entries or [])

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
            for rel_key, host_path in vfs_entries.items():
                zf.write(host_path, f"vfs/{rel_key}", compress_type=zipfile.ZIP_LZMA)

    out_path.chmod(out_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return out_path.stat().st_size


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Pack an ASTIR ELF into a standalone .pyz bundle with optional /__pyz__/ VFS assets."
    )
    ap.add_argument("elf", help="Input materialized ASTIR ELF executable")
    ap.add_argument("out_pos", nargs="?", help="Output .pyz path (positional)")
    ap.add_argument("-o", "--output", dest="out_opt", help="Output .pyz path")
    ap.add_argument("--libpy", default=None, help="Path to libpy package or repo root")
    ap.add_argument("--so", action="append", default=[], help="Optional DT_NEEDED .so file to bundle")
    ap.add_argument(
        "--add",
        action="append",
        default=[],
        metavar="SRC=DST",
        help="Add a host file or directory into read-only VFS at /__pyz__/DST (repeatable)",
    )
    args = ap.parse_args(argv)

    out = args.out_opt or args.out_pos
    if not out:
        ap.error("output .pyz path is required (-o or positional)")

    try:
        add_entries = [parse_add_spec(s) for s in args.add]
    except (ValueError, FileNotFoundError) as exc:
        ap.error(str(exc))

    size = pack_elf_to_pyz(
        Path(args.elf).resolve(),
        Path(out).resolve(),
        libpy_dir=Path(args.libpy).resolve() if args.libpy else None,
        so_paths=[Path(s).resolve() for s in args.so],
        add_entries=add_entries,
    )
    print(f"Packed {out} ({size} B)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
