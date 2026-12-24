#!/usr/bin/env python3
"""Pack a program made by pymat, LibPy and data files into one .pyz.

    pack_pyz.py prog.py -o prog.pyz [--add SRC=DST ...] [--compiler] [--xz]

The .pyz runs with `python3 prog.pyz ...`; Python imports its modules from the archive.
Files of --add (a file or a directory; a later one wins) are what C code opens under
/__pyz__/DST (libpy/vfs.py); they stay in the archive.
Python does not keep the bytecode of what it runs from an archive, so the .pyz does: the first
run leaves it in $PYZ_CACHE_DIR, $XDG_CACHE_HOME/libpy_pyz, ~/.cache/libpy_pyz or a private
directory in /tmp, one file for a .pyz.  No place to write: compiled every time, as before.
PYZ_NO_CACHE=1 turns it off, PYTHONDONTWRITEBYTECODE only reads.
--xz: the program packed with lzma, for programs of many megabytes.
--compiler: prog.py is py-tcc.  pymat goes along, and an executable written to `-o x.py`
becomes Python.  Such a program needs LibPy: PYTHONPATH=tcc.pyz python3 x.py, or pack it."""

import argparse
import hashlib
import lzma
import os
import posixpath
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
LIBPY = os.path.join(HERE, os.pardir, "lib", "py")

MAIN = '''\
import importlib.util
import marshal
import os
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


def inline(argv):
    """The last of -finline-functions and -fno-inline-functions; tcc itself passes them by."""
    on = False
    for a in argv:
        if a in ("-finline-functions", "-fno-inline-functions"):
            on = a == "-finline-functions"
    return on


def to_python(path, argv):
    with open(path, "rb") as fp:
        elf = fp.read()
    if elf[:4] != b"\\x7fELF" or elf[16] != 2:           # an object file, -E, -v
        return 0
    os.unlink(path)
    import pymat
    try:
        src = pymat.materialize(elf, None, pymat.Options(inline=inline(argv)))
    except pymat.PymatError as e:
        print(f"pymat: {path}: {e}", file=sys.stderr)
        return 1
    with open(path, "w") as fp:
        fp.write(src)
    return 0


def cache_files(name):
    """Places for the bytecode, the best first."""
    env, places = os.environ.get, []
    if env("PYZ_CACHE_DIR"):
        places = [env("PYZ_CACHE_DIR")]
    else:
        if env("XDG_CACHE_HOME"):
            places.append(os.path.join(env("XDG_CACHE_HOME"), "libpy_pyz"))
        elif os.path.isabs(os.path.expanduser("~")):
            places.append(os.path.join(os.path.expanduser("~"), ".cache", "libpy_pyz"))
        if hasattr(os, "getuid"):
            places.append(f"/tmp/libpy_pyz_{os.getuid()}")
    for d in places:
        try:
            os.makedirs(d, 0o700, exist_ok=True)
            st = os.lstat(d)
            if hasattr(os, "getuid") and (st.st_uid != os.getuid() or st.st_mode & 0o022):
                continue                        # bytecode of somebody else is not run
        except OSError:
            continue
        yield os.path.join(d, name)


def build(z, path):
    """The program compiled in parts: one compile() of ffmpeg takes 2 GB."""
    if "prog.xz" in z.namelist():
        import lzma
        src = lzma.decompress(z.read("prog.xz"))
    else:
        src = z.read("prog.py")
    codes, p, line = [], 0, 0
    while p < len(src):
        q = src.find(b"\\ndef ", p + 400000) + 1 or len(src)
        codes.append(compile(b"\\n" * line + src[p:q], path, "exec", dont_inherit=True))
        line += src.count(b"\\n", p, q)
        p = q
    return codes


def load(z, path):
    if os.environ.get("PYZ_NO_CACHE"):
        return build(z, path)
    import zlib
    head = b"PYZ1" + importlib.util.MAGIC_NUMBER + bytes([sys.flags.optimize]) + \\
        z.read("prog.id") + path.encode("utf-8", "surrogateescape") + b"\\0"
    name = f"{os.path.basename(sys.argv[0])}.{zlib.crc32(path.encode('utf-8', 'surrogateescape')):08x}" \\
        f".{sys.implementation.cache_tag}"
    files = list(cache_files(name))
    for f in files:
        try:
            with open(f, "rb") as fp:
                if fp.read(len(head)) == head:
                    return marshal.loads(fp.read())
        except (OSError, ValueError, EOFError, TypeError):
            pass
    codes = build(z, path)
    for f in files if not sys.dont_write_bytecode else ():
        tmp = f"{f}.{os.getpid()}"
        try:
            with open(tmp, "wb") as fp:
                fp.write(head + marshal.dumps(codes))
            os.replace(tmp, f)                  # another run sees all of it or nothing
            break
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return codes


def main():
    with zipfile.ZipFile(sys.argv[0]) as z:
        names = z.namelist()
        vfs.mount({n[4:]: z.read(n) for n in names if n.startswith("vfs/")})
        path = os.path.join(os.path.abspath(sys.argv[0]), "prog.py")
        codes = load(z, path)
    out = output(sys.argv[1:]) if "pymat.py" in names else None
    try:
        g = {"__name__": "__main__", "__file__": path, "__builtins__": __builtins__}
        spec = importlib.util.find_spec("prog") if "prog.py" in names else None
        if spec:                                # a traceback shows lines of the source
            g |= {"__spec__": spec, "__loader__": spec.loader}
        for c in codes:
            exec(c, g)
        rc = 0
    except SystemExit as e:
        rc = e.code
    if not rc and out and os.path.isfile(out):
        rc = to_python(out, sys.argv[1:])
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
    ap.add_argument("--xz", action="store_true")
    ap.add_argument("--libpy", default=LIBPY)
    o = ap.parse_args(argv)
    files = {"prog.py": o.prog}
    pkg = os.path.join(o.libpy, "libpy")
    files |= {f"libpy/{n}": os.path.join(pkg, n) for n in os.listdir(pkg) if n.endswith(".py")}
    if o.compiler:
        files |= {n: os.path.join(HERE, n) for n in ("pymat.py", "pygoto.py", "pytask.py", "pyalign.py", "pyopt.py", "pyinline.py")}
    files |= {f"vfs/{k}": v for k, v in add_files(o.add).items()}
    data = {"__main__.py": MAIN.encode()}
    for name, path in files.items():
        with open(path, "rb") as fp:
            data[name] = fp.read()
    data["prog.id"] = hashlib.sha256(data["prog.py"]).digest()
    if o.xz:
        data["prog.xz"] = lzma.compress(data.pop("prog.py"), preset=9 | lzma.PRESET_EXTREME)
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
