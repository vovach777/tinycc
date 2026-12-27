"""Makes vos.pyz (kernel, LibPy, pymat, BusyBox) and the packages *.vpk.
    build.py TREE OUT busybox=bb.py sqlite3=shell.py ffmpeg=ff.py tcc=tcc.py libpy.a=py-libpy.a
TREE: tinycc with -fstacks.  The programs are texts made by pymat."""
import glob, hashlib, importlib._bootstrap_external as B, importlib.util, io, json, lzma, marshal, os, sys, types, zipfile
HERE = os.path.dirname(os.path.abspath(__file__))
TREE, OUT = sys.argv[1:3]
SRC = dict(a.split("=", 1) for a in sys.argv[3:])
MAGIC = importlib.util.MAGIC_NUMBER
WHAT = {"busybox": ("1.36.1", "sh and a hundred and fifty commands"), "sqlite3": ("3.52.0", "the database and its shell"),
        "ffmpeg": ("mini", "mkv mp3 h264 mjpeg bmp ppm rawvideo image2; scale crop format"),
        "tinycc": ("0.9.28rc", "the C compiler tcc (cc) with its headers and library")}


def bare(c):
    """Without the table of lines: a third of the size."""
    return c.replace(co_linetable=b"", co_consts=tuple(bare(k) if isinstance(k, types.CodeType) else k for k in c.co_consts))


def xz(d):
    return lzma.compress(d, preset=9 | lzma.PRESET_EXTREME)


def code(text, name):
    sys.path.insert(0, TREE + "/lib/py")
    from vos_kernel import compiled
    return xz(marshal.dumps(tuple(bare(c) for c in compiled(open(text).read(), "/bin/" + name))))


def package(z, name, prog, files={}, links={}, prefix=""):
    v, about = WHAT[name]
    z.writestr(prefix + "package.json", json.dumps(dict(name=name, version=v, about=about, magic=MAGIC.hex(), python="3.13", links=links)))
    z.writestr(f"{prefix}code/{prog}.xz", code(SRC[prog], prog))
    for p, d in files.items():
        z.writestr(f"{prefix}files{p}", d, zipfile.ZIP_DEFLATED)


def main():
    lib = TREE + "/lib/py/libpy"
    names = [f"{TREE}/tools/{m}.py" for m in ("pymat", "pyalign", "pygoto", "pyinline", "pyopt", "pytask")]
    libs = sorted(glob.glob(lib + "/*.py"))
    os.makedirs(OUT, exist_ok=True)
    h = hashlib.sha256(MAGIC)
    for f in names + libs:
        h.update(open(f, "rb").read())
    pyc = lambda f, n: bytes(B._code_to_hash_pyc(compile(open(f, "rb").read(), n, "exec"), bytes(8), False))
    with open(OUT + "/vos.pyz", "wb") as o:
        o.write(b"#!/usr/bin/env python3\n")
        with zipfile.ZipFile(o, "w") as z:
            put = lambda n, d: z.writestr(n, d, zipfile.ZIP_DEFLATED)
            put("__main__.py", open(HERE + "/__main__.py").read())      # a text: it can say what is wrong
            put("magic", MAGIC); put("version", h.digest())
            for f in [HERE + "/vos.py", HERE + "/vos_kernel.py"] + names:
                n = os.path.basename(f); put(n + "c", pyc(f, n))
            for f in libs:
                n = os.path.basename(f); put(f"libpy/{n}c", pyc(f, "libpy/" + n))
                put(f"libpy/{n}", open(f, "rb").read())             # pymat reads the text
            links = {"/bin/" + a: "/bin/busybox" for a in open(HERE + "/applets.txt").read().split()}
            package(z, "busybox", "busybox", links=links, prefix="packages/busybox/")
    for n in "sqlite3", "ffmpeg":
        with zipfile.ZipFile(f"{OUT}/{n}.vpk", "w") as z:
            package(z, n, n)
    files = {"/usr/lib/tcc/libpy.a": open(SRC["libpy.a"], "rb").read()}
    for d in TREE + "/include", lib + "/include":           # LibPy's go over those of tcc
        for f in glob.glob(d + "/**/*.h", recursive=True):
            files["/usr/lib/tcc/include/" + os.path.relpath(f, d)] = open(f, "rb").read()
    with zipfile.ZipFile(OUT + "/tinycc.vpk", "w") as z:
        package(z, "tinycc", "tcc", files, {"/bin/cc": "/bin/tcc"})
    for f in sorted(os.listdir(OUT)):
        print(f"{os.path.getsize(OUT + '/' + f) / 1e6:6.2f} MB  {f}")


if __name__ == "__main__":
    main()
