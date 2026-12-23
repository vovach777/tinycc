#!/usr/bin/env python3
"""Pack a program made by pymat, LibPy and data files into one .pyz.

    pack_pyz.py prog.py -o prog.pyz [--add SRC=DST ...] [--compiler]

The .pyz runs with `python3 prog.pyz ...`; Python imports its modules from the archive.
Files of --add (a file or a directory; a later one wins) are what C code opens under
/__pyz__/DST (libpy/vfs.py); they stay in the archive, nothing goes to the disk.
--compiler: prog.py is py-tcc.  pymat goes along, and an executable written to `-o x.py`
becomes Python.  Such a program needs LibPy: PYTHONPATH=tcc.pyz python3 x.py, or pack it."""

import argparse
import os
import posixpath
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
LIBPY = os.path.join(HERE, os.pardir, "lib", "py")

MAIN = '''\
import os
import runpy
import sys
import zipfile

if sys.version_info < (3, 13):
    sys.exit("Python 3.13+ required (py313-cpython-libpy)")

from libpy import vfs


def output(argv):
    """The file of -o, if it is to be Python."""
    out = None
    for i, a in enumerate(argv):
        if a == "-o" and i + 1 < len(argv):
            out = argv[i + 1]
        elif a.startswith("-o") and len(a) > 2:
            out = a[2:]
    return out if out and out.endswith(".py") else None


def to_python(path):
    with open(path, "rb") as fp:
        elf = fp.read()
    if elf[:4] != b"\\x7fELF" or elf[16] != 2:           # an object file, -E, -v
        return 0
    os.unlink(path)
    import pymat
    try:
        src = pymat.materialize(elf, None)
    except pymat.PymatError as e:
        print(f"pymat: {path}: {e}", file=sys.stderr)
        return 1
    with open(path, "w") as fp:
        fp.write(src)
    return 0


def main():
    with zipfile.ZipFile(sys.argv[0]) as z:
        names = z.namelist()
        vfs.mount({n[4:]: z.read(n) for n in names if n.startswith("vfs/")})
    out = output(sys.argv[1:]) if "pymat.py" in names else None
    try:
        runpy.run_module("prog", run_name="__main__")
        rc = 0
    except SystemExit as e:
        rc = e.code
    if not rc and out and os.path.isfile(out):
        rc = to_python(out)
    sys.exit(rc)


main()
'''


def add_files(specs):
    files = {}
    for spec in specs:
        src, sep, dst = spec.rpartition("=")
        if not sep:
            sys.exit(f"pack_pyz: --add {spec}: SRC=DST expected")
        dst = posixpath.normpath(dst or ".")
        if dst.startswith(("/", "..")):
            sys.exit(f"pack_pyz: --add {spec}: DST is relative to /__pyz__/")
        if os.path.isdir(src):
            for d, _, names in os.walk(src):
                for n in names:
                    p = os.path.join(d, n)
                    rel = os.path.relpath(p, src).replace(os.sep, "/")
                    files[posixpath.normpath(f"{dst}/{rel}")] = p
        elif os.path.isfile(src):
            files[os.path.basename(src) if dst == "." else dst] = src
        else:
            sys.exit(f"pack_pyz: --add {spec}: no such file")
    return files


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("prog")
    ap.add_argument("-o", dest="out", required=True)
    ap.add_argument("--add", action="append", default=[], metavar="SRC=DST")
    ap.add_argument("--compiler", action="store_true")
    ap.add_argument("--libpy", default=LIBPY)
    o = ap.parse_args(argv)
    files = {"prog.py": o.prog}
    pkg = os.path.join(o.libpy, "libpy")
    files |= {f"libpy/{n}": os.path.join(pkg, n) for n in os.listdir(pkg) if n.endswith(".py")}
    if o.compiler:
        files |= {n: os.path.join(HERE, n) for n in ("pymat.py", "pyalign.py", "pyopt.py", "pyinline.py")}
    files |= {f"vfs/{k}": v for k, v in add_files(o.add).items()}
    data = {"__main__.py": MAIN.encode()}
    for name, path in files.items():
        with open(path, "rb") as fp:
            data[name] = fp.read()
    with open(o.out, "wb") as fp:
        fp.write(b"#!/usr/bin/env python3\n")
        with zipfile.ZipFile(fp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for name in sorted(data):                   # the same input, the same bytes
                info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                z.writestr(info, data[name], compresslevel=9)
    os.chmod(o.out, 0o755)
    print(f"{o.out}: {os.path.getsize(o.out)} bytes, {len(data)} files")


if __name__ == "__main__":
    main(sys.argv[1:])
