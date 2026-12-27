"""Commands for the virtual system one after another: the files stay, and so do the directory and
what has been compiled.  A session can live in a file, an ordinary tar with the files changed
since the start; what comes with the system and the packages is not in it."""
import importlib.util, io, json, lzma, marshal, os, posixpath, stat, sys, tarfile, time, zipfile
import vos_kernel as K

HERE = os.path.dirname(os.path.abspath(__file__))       # vos.pyz, or the folder of the sources
MAGIC = importlib.util.MAGIC_NUMBER
ENV = {"PATH": "/bin", "HOME": "/root", "USER": "root", "TERM": "dumb", "LANG": "C"}
STATE, CODE = ".vos/state.json", ".vos/code/"
packages: dict = {}                                     # name -> its description
_base: dict = {}                                        # path -> (mode, contents) at the start


class Error(Exception):
    pass


def _put(path, data, mode=0o100644, at=None):
    d = K.ROOT
    *way, name = path.strip("/").split("/")
    for k in way:
        d = d.data.setdefault(k, K.Node(0o40755))
        if not stat.S_ISDIR(d.mode):
            raise Error(f"{path}: not a directory")
    n = d.data[name] = K.Node(mode, data)
    if at is not None:
        n.mtime = at
    return n


def _package(name, z, prefix=""):
    """One package: a zip with package.json, code/PROGRAM.xz (bytecode) and files/PATH."""
    about = json.loads(z.read(prefix + "package.json"))
    if about["magic"] != MAGIC.hex():
        raise Error(f"{name}: made for Python {about['python']}, this is {sys.version.split()[0]}")

    def bring(member):
        return lambda: marshal.loads(lzma.decompress(z.read(member)))
    for m in z.namelist():
        if m.startswith(prefix + "code/"):
            K.install("/bin/" + m[len(prefix) + 5:-3], bring(m))
        elif m.startswith(prefix + "files/") and not m.endswith("/"):
            _put(m[len(prefix) + 5:], z.read(m))
    for new, old in about.get("links", {}).items():
        d, k = K.parent(new)
        d.data[k] = K.walk(old)
    packages[about["name"]] = about


def _tree(d=K.ROOT, at=""):
    for k, n in d.data.items():
        yield f"{at}/{k}", n
        if stat.S_ISDIR(n.mode):
            yield from _tree(n, f"{at}/{k}")


def _what(n):
    return n.mode, None if stat.S_ISDIR(n.mode) else bytes(n.data) if stat.S_ISREG(n.mode) else n.data


def boot(folders=None):
    """The system and its packages: those inside vos.pyz and the *.vpk beside it."""
    if _base:
        return
    if zipfile.is_zipfile(HERE):
        z = zipfile.ZipFile(HERE)
        if z.read("magic") != MAGIC:
            raise Error(f"vos.pyz is made for another Python, this is {sys.version.split()[0]}")
        K.made_by = z.read("version")
        for m in z.namelist():
            if m.startswith("libpy/") and m.endswith(".pyc") and m != "libpy/stacks.pyc":
                K._code["" if m == "libpy/__init__.pyc" else m[6:-4]] = marshal.loads(z.read(m)[16:])
        for m in z.namelist():
            if m.startswith("packages/") and m.endswith("/package.json"):
                _package(m, z, m[:-12])
        folders = [os.path.dirname(HERE)] if folders is None else folders
    for f in folders or [HERE]:
        for k in sorted(os.listdir(f)):
            if k.endswith(".vpk"):
                _package(k, zipfile.ZipFile(os.path.join(f, k)))
    if "busybox" not in packages:
        raise Error("no package busybox: there is no shell")
    d = K.ROOT.data["proc"].data["self"] = K.Node(0o40755)
    d.data["fd"] = K.ROOT.data["dev"].data["fd"] = K.Node(0o40755)
    d.data["exe"] = K.walk("/bin/busybox")
    _base.update((p, _what(n)) for p, n in _tree())


class Result:
    def __init__(self, code, out, err, seconds):
        self.code, self.out, self.err, self.seconds = code, out, err, seconds

    text = property(lambda self: self.out.decode("utf-8", "replace"))
    errors = property(lambda self: self.err.decode("utf-8", "replace"))

    def __repr__(self):
        return f"Result(code={self.code}, out={self.out[:80]!r}, err={self.err[:80]!r})"


class Session:
    """There is one system in a Python, and so one session."""
    only = None

    def __init__(self, file=None):
        if Session.only:
            raise Error("there is a session in this Python already")
        boot()
        Session.only = self
        self.file, self.cwd, self.env, self.seen = file, "/root", dict(ENV), None
        if file and os.path.exists(file):
            self._load()

    def run(self, command, stdin=b""):
        """The command for sh.  Afterwards the session is written to its file."""
        t = time.perf_counter()
        if isinstance(stdin, str):
            stdin = stdin.encode()
        try:
            K.walk(self.cwd)
        except OSError:
            self.cwd = "/"
        st, out, err = K.run("/bin/sh", ["sh", "-c", command], self.env, stdin=stdin, cwd=self.cwd)
        self.cwd = K.last.cwd
        self.save()
        return Result(st >> 8 if not st & 127 else 128 + (st & 127), out, err, time.perf_counter() - t)

    def _path(self, path):
        return posixpath.normpath(posixpath.join(self.cwd, path))

    def write(self, path, data):
        """A file from outside."""
        p = self._path(path)
        try:
            if stat.S_ISDIR(K.walk(p).mode):
                raise Error(f"{p}: a directory")
        except FileNotFoundError:
            pass
        _put(p, data.encode() if isinstance(data, str) else data)
        self.save()

    def read(self, path):
        n = K.walk(self._path(path))
        if not stat.S_ISREG(n.mode):
            raise Error(f"{path}: not a file")
        return bytes(n.data)

    def save(self):
        if not self.file:
            return
        gone, now, seen, codes = set(_base), {}, {}, set()
        tmp = f"{self.file}.{os.getpid()}.new"
        try:
            with tarfile.open(tmp, "w", format=tarfile.PAX_FORMAT) as t:
                def add(name, data=b"", **k):
                    i = tarfile.TarInfo(name)
                    i.size = len(data)
                    for a, v in k.items():
                        setattr(i, a, v)
                    t.addfile(i, io.BytesIO(data) if data else None)
                for p, n in _tree():
                    gone.discard(p)
                    if stat.S_ISCHR(n.mode) or p.startswith("/proc/") or _base.get(p) == _what(n):
                        continue
                    k = dict(mode=n.mode & 0o7777, mtime=n.mtime)
                    if stat.S_ISDIR(n.mode):
                        add(p[1:], type=tarfile.DIRTYPE, **k)
                    elif stat.S_ISLNK(n.mode):
                        add(p[1:], type=tarfile.SYMTYPE, linkname=n.data, **k)
                    elif id(n) in seen:
                        add(p[1:], type=tarfile.LNKTYPE, linkname=seen[id(n)], **k)
                    else:
                        seen[id(n)] = p[1:]
                        add(p[1:], bytes(n.data), **k)
                        if n.data[:4] == b"\x7fELF" and K.made:
                            codes.add(K.key(n))
                for c in codes & set(K.made):
                    m = K.made[c]
                    add(CODE + c, m if isinstance(m, bytes) else marshal.dumps(m))
                now.update(cwd=self.cwd, env=self.env, gone=sorted(gone))
                add(STATE, json.dumps(now, ensure_ascii=False).encode())
            if self._stamp() != self.seen:
                raise Error(f"{self.file}: another process has written it meanwhile; this one is not saved")
            os.replace(tmp, self.file)
            self.seen = self._stamp()
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _stamp(self):
        try:
            s = os.stat(self.file)
            return s.st_mtime_ns, s.st_size, s.st_ino
        except FileNotFoundError:
            return None

    def _load(self):
        self.seen = self._stamp()
        with tarfile.open(self.file) as t:
            for i in t:
                if i.name.startswith(CODE):
                    K.made[i.name[len(CODE):]] = t.extractfile(i).read()
                elif i.name == STATE:
                    s = json.loads(t.extractfile(i).read())
                    self.cwd, self.env = s["cwd"], s["env"]
                    for p in reversed(s["gone"]):
                        try:
                            d, k = K.parent(p)
                            d.data.pop(k, None)
                        except OSError:
                            pass
                elif i.isdir():
                    try:
                        n = K.walk("/" + i.name, follow=False)
                    except OSError:
                        n = None
                    if n and stat.S_ISDIR(n.mode):
                        n.mode, n.mtime = 0o40000 | i.mode, i.mtime
                    else:
                        _put(i.name, None, 0o40000 | i.mode, i.mtime)
                elif i.issym():
                    _put(i.name, i.linkname, 0o120777, i.mtime)
                elif i.islnk():
                    d, k = K.parent("/" + i.name)
                    n = d.data[k] = K.walk("/" + i.linkname, follow=False)
                    n.links += 1
                else:
                    _put(i.name, t.extractfile(i).read(), 0o100000 | i.mode, i.mtime)
