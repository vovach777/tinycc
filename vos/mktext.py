"""mktext.py FOLDER OUT: everything as text, for places that take only text.
OUT/vos_base.py is the system with the shell, OUT/NAME.vpk.txt a package to put beside it."""
import base64, hashlib, os, sys
src, out = sys.argv[1:3]
os.makedirs(out, exist_ok=True)


def lines(d):
    t = base64.b85encode(d).decode()
    return "\n".join(t[i:i + 120] for i in range(0, len(t), 120)) + "\n"


for n in sorted(os.listdir(src)):
    if n.endswith(".vpk"):
        d = open(os.path.join(src, n), "rb").read()
        open(os.path.join(out, n + ".txt"), "w").write(f"vpk {n} {hashlib.sha256(d).hexdigest()}\n" + lines(d))
d = open(os.path.join(src, "vos.pyz"), "rb").read()
open(os.path.join(out, "vos_base.py"), "w").write('''"""vos, the system alone, as text:  python3 vos_base.py 'ls -la | wc -l'      (--help: the rest)
Packages (NAME.vpk.txt) are put beside this file, into the current folder or into attachments/;
the next command sees them, whatever the files have been renamed to.  All is unpacked into the
folder vos_files, here or among the temporary files; the session is ./vos.tar or outputs/vos.tar."""
import base64, hashlib, os, runpy, sys, tempfile
here = os.path.dirname(os.path.abspath(__file__))
D = None
ID = "%s"
''' % hashlib.sha256(d).hexdigest() + '''

def read(name, mode="r"):
    try:
        with open(os.path.join(D, name), mode) as f:
            return f.read()
    except OSError:
        return None


def write(name, data):
    t = os.path.join(D, f"{name}.{os.getpid()}")
    with open(t, "wb") as f:
        f.write(data)
    os.replace(t, os.path.join(D, name))


def writable(d):
    try:
        with tempfile.TemporaryFile(dir=d):
            return True
    except OSError:
        return False


def package(path):
    """The name of a package and its contents.  A text cut on its way is told from a whole one."""
    with open(path, "rb") as f:
        head, _, text = f.read().partition(b"\\n")
    try:
        _, name, want = head.decode().split()
        d = base64.b85decode(b"".join(text.split()))
        if hashlib.sha256(d).hexdigest() == want:
            return os.path.basename(name), d
    except ValueError:
        pass
    print(f"vos: {os.path.basename(path)}: damaged or not whole, left out", file=sys.stderr)
    return None


def found():
    """Every text that begins as a package does; the name of the file means nothing."""
    out = {}
    for d in dict.fromkeys(os.path.realpath(p) for p in (here, os.path.join(here, "..", "attachments"),
                                                         ".", "attachments")):
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else ():
            p = os.path.join(d, n)
            if n.endswith(".txt") and os.path.isfile(p):
                try:
                    with open(p, "rb") as f:
                        h = f.read(200).split(b"\\n")[0].split()
                except OSError:
                    continue
                if len(h) == 3 and h[0] == b"vpk" and h[1].endswith(b".vpk"):
                    s = os.stat(p)
                    out[os.path.basename(h[1].decode())] = p, f"{p} {s.st_size} {s.st_mtime_ns}"
    return out


def prepare():
    global D
    D = os.path.join(here if writable(here) else tempfile.gettempdir(), "vos_files")
    os.makedirs(D, exist_ok=True)
    if read("id") != ID or not os.path.exists(os.path.join(D, "vos.pyz")):
        write("vos.pyz", base64.b85decode("".join(BASE.split())))
        write("id", ID.encode())
    want = found()
    for n in os.listdir(D):                     # taken away, or changed
        if n.endswith(".vpk") and (n not in want or read(n + ".from") != want[n][1]):
            os.unlink(os.path.join(D, n))
    for n, (path, stamp) in want.items():
        if not os.path.exists(os.path.join(D, n)) and (p := package(path)):
            write(n, p[1])
            write(n + ".from", stamp.encode())


def session():
    """Where the session goes when nobody has said."""
    for d in ".", "outputs", os.path.join(here, "..", "outputs"), D:
        if os.path.isdir(d) and writable(d):
            return os.path.join(d, "vos.tar")


BASE = """
''' + lines(d) + '''"""
prepare()
if __name__ == "__main__":
    if not writable("."):                       # a -s of the command comes later and wins
        sys.argv[1:1] = ["-s", session()]
    runpy.run_path(os.path.join(D, "vos.pyz"), run_name="__main__")
else:                                           # import vos_base; vos_base.vos.Session(...)
    sys.path.insert(0, os.path.join(D, "vos.pyz"))
    import vos
''')
