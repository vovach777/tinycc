"""A mock-up of an operating system inside one Python: processes are stacks that switch, each has
a libc of its own, files and pipes are here.  No fork, no exec, no files of the host.

LibPy talks to the system through the module `os`; each program gets a fresh copy of LibPy whose
`os` is a Sys below.  A process that waits is left with all its frames (libpy/stacks.py)."""
import builtins, collections, contextlib, heapq, copy, ctypes, errno, hashlib, importlib.util, io, marshal, os, posixpath
import signal, stat as _stat, sys, time, types
LIB = os.environ.get("VOS_LIB")                  # LibPy as a folder; else the one beside us
if LIB:
    sys.path.insert(0, LIB)
from libpy import stacks as S
if why := S.probe():
    sys.exit(f"vos: {why}")
Q, I = S.Q, S.I
STAT = collections.Counter()


def err(code, *path):
    return OSError(code, os.strerror(code), *path)


# ------------------------------------------------------------------ files
class Node:
    def __init__(self, mode, data=None):
        self.mode, self.ino = mode, id(self) & 0xffffffff
        self.data = {} if _stat.S_ISDIR(mode) else bytearray(data or b"") if _stat.S_ISREG(mode) else data
        self.mtime = time.time()
        self.links = 1


ROOT = Node(0o40755)


def walk(path, cwd="/", follow=True, _depth=0):
    path = posixpath.join(cwd, os.fsdecode(path))
    if path != "/" and not os.fsdecode(path):
        raise err(errno.ENOENT, path)
    names, at = [p for p in path.split("/") if p and p != "."], [ROOT]
    while names:
        name, n = names.pop(0), at[-1]
        if not _stat.S_ISDIR(n.mode):
            raise err(errno.ENOTDIR, path)
        if name == "..":
            if len(at) > 1:
                at.pop()
            continue
        if name not in n.data:
            raise err(errno.ENOENT, path)
        n = n.data[name]
        if _stat.S_ISLNK(n.mode) and (names or follow or path.endswith("/")):
            _depth += 1
            if _depth > 40:
                raise err(errno.ELOOP, path)
            if n.data.startswith("/"):
                del at[1:]
            names[:0] = [p for p in n.data.split("/") if p and p != "."]
            continue
        at.append(n)
    return at[-1]


def realpath(path):
    names, out = [p for p in path.split("/") if p and p != "."], []
    while names:
        name = names.pop(0)
        if name == "..":
            del out[-1:]
            continue
        n = walk("/" + "/".join(out + [name]), "/", False)
        if _stat.S_ISLNK(n.mode):
            if n.data.startswith("/"):
                out = []
            names[:0] = [p for p in n.data.split("/") if p and p != "."]
        else:
            out.append(name)
    return "/" + "/".join(out)


def parent(path, cwd="/"):
    path = posixpath.join(cwd, os.fsdecode(path)).rstrip("/")
    d = walk(posixpath.dirname(path) or "/")
    if not _stat.S_ISDIR(d.mode):
        raise err(errno.ENOTDIR, path)
    return d, posixpath.basename(path)


class File:                                     # an open file: shared by dup and fork
    tty = False

    def __init__(self, node, flags):
        self.node, self.flags, self.pos, self.refs = node, flags, 0, 1

    def read(self, n):
        d = bytes(self.node.data[self.pos:self.pos + n])
        self.pos += len(d)
        return d

    def write(self, d):
        if self.flags & os.O_APPEND:
            self.pos = len(self.node.data)
        if self.pos > len(self.node.data):
            self.node.data.extend(bytes(self.pos - len(self.node.data)))
        self.node.data[self.pos:self.pos + len(d)] = d
        self.pos += len(d)
        return len(d)

    def closed(self):
        pass


class Null:
    tty, node, flags = False, None, 0
    def __init__(self): self.refs = 1
    def read(self, n): return bytes(n) if self.node.data == "zero" else b""
    def closed(self): pass

    def write(self, d):
        if self.node.data == "full":
            raise err(errno.ENOSPC)
        return len(d)


class Pipe:
    def __init__(self):
        self.data, self.ends, self.waiters = bytearray(), [1, 1], []

    def stir(self):
        ready.extend(self.waiters)
        self.waiters = []


class End:
    tty, node, flags = False, None, 0

    def __init__(self, pipe, w):
        self.pipe, self.w, self.refs = pipe, w, 1

    def read(self, n):
        p = self.pipe
        while not p.data and p.ends[1]:
            p.waiters.append(cur)
            pause()
        d = bytes(p.data[:n])
        del p.data[:n]
        p.stir()
        return d

    def write(self, d):
        p = self.pipe
        while len(p.data) >= 65536 and p.ends[0]:
            p.waiters.append(cur)
            pause()
        if not p.ends[0]:
            if cur.actions.get(13, 0) == 0:
                raise Killed(13)                # SIGPIPE
            raise err(errno.EPIPE)
        d = d[:65536 - len(p.data)]
        p.data += d
        p.stir()
        return len(d)

    def closed(self):
        self.pipe.ends[self.w] -= 1
        self.pipe.stir()


class Console:
    tty, node, flags = False, None, 0

    def __init__(self, inp=b""):
        self.inp, self.out, self.refs = bytearray(inp), bytearray(), 1

    def read(self, n):
        d = bytes(self.inp[:n])
        del self.inp[:n]
        return d

    def write(self, d):
        self.out += d
        return len(d)

    def closed(self):
        pass


# ------------------------------------------------------------------ processes
class Killed(BaseException):
    pass


class Left(BaseException):
    pass


class Gone(BaseException):
    """exec: the old program unwinds its stack, then the new one is loaded."""


class Proc:
    def __init__(self, pid, parent):
        self.pid, self.parent, self.fds, self.cwd = pid, parent, {}, "/"
        self.image = self.saved = self.stack = self.status = self.answer = self.ask = None
        self.waiting, self.keep, self.umask = False, set(), 0o22
        self.actions, self.pending, self.caught, self.group = {}, [], 0, pid


def pause():
    """Let the others run; then, what signals have come."""
    S.switch(S.home)
    deliver()


def tick():
    """At a system call: who has worked long enough lets the others in."""
    if time.monotonic() - since > SLICE and (ready or sleepers and sleepers[0][0] <= time.monotonic()):
        ready.append(cur)
        pause()
    elif cur.pending:
        deliver()


def wake(p):
    ready.append(p)


QUIET = {17, 18, 23, 28}                        # CHLD CONT URG WINCH: ignored unless handled


def post(p, sig):
    """A signal for a process: it wakes up if it waits, and gets it at its next call."""
    if p.status is None:
        h = p.actions.get(sig, 0)
        if sig != 9 and (h == 1 or h == 0 and sig in QUIET):
            return
        p.pending.append(sig)
        wake(p)


def deliver():
    p = cur
    while p.pending:
        sig = p.pending.pop(0)
        h = p.actions.get(sig, 0)
        if sig == 9 or h == 0 and sig not in QUIET:
            raise Killed(sig)
        if callable(h):
            p.caught += 1
            h(sig, None)


cur, since, SLICE = None, 0.0, 0.02
last = None                                     # process 1 of the command before
procs: dict = {}
ready = collections.deque()
sleepers: list = []
_pids = iter(range(1, 1 << 30))


class Stream:
    """What LibPy takes for sys.stdin.buffer and the like."""
    raw = None

    def __init__(self, sys_, fd):
        self.sys, self.fd, self.buffer = sys_, fd, self

    def write(self, d):
        d = bytes(d)
        while d:
            d = d[self.sys.write(self.fd, d):]

    def read1(self, n=65536):
        return self.sys.read(self.fd, n)

    read = read1
    def flush(self): pass
    def fileno(self): return self.fd
    def isatty(self): return self.sys.isatty(self.fd)


class FH:
    """fopen, fdopen: a file of the kernel as LibPy wants it."""
    def __init__(self, sys_, fd, mode):
        self.sys, self.fd, self.mode, self.buf = sys_, fd, mode, b""

    def readable(self): return "r" in self.mode or "+" in self.mode
    def fileno(self): return self.fd
    def flush(self): pass
    def tell(self): return self.sys.lseek(self.fd, 0, 1) - len(self.buf)

    def seek(self, off, how=0):
        if how == 1:
            off -= len(self.buf)
        self.buf = b""
        return self.sys.lseek(self.fd, off, how)

    def read(self, n=-1):
        out = b""
        while n < 0 or len(out) < n:
            if not self.buf and not (d := self.sys.read(self.fd, 65536)):
                break
            elif not self.buf:
                self.buf = d
            k = len(self.buf) if n < 0 else n - len(out)
            out, self.buf = out + self.buf[:k], self.buf[k:]
        return out

    def readline(self, n=-1):
        out = b""
        while n < 0 or len(out) < n:
            if not self.buf and not (d := self.sys.read(self.fd, 65536)):
                break
            elif not self.buf:
                self.buf = d
            k = self.buf.find(b"\n") + 1 or len(self.buf)
            if n >= 0:
                k = min(k, n - len(out))
            out, self.buf = out + self.buf[:k], self.buf[k:]
            if out.endswith(b"\n"):
                break
        return out

    def write(self, d):
        d, n = bytes(d), len(d)
        while d:
            d = d[self.sys.write(self.fd, d):]
        return n

    def close(self): self.sys.close(self.fd)


class Fcntl:
    """The module fcntl.  Locks always succeed: a mock-up."""
    def __init__(self, sys_): self.sys = sys_

    def fcntl(self, fd, cmd, arg=0):
        if cmd == 1778:                         # umask, which LibPy has not got
            return self.sys.umask(arg)
        f = self.sys._fd(fd)
        if cmd in (0, 1030):                    # F_DUPFD, with CLOEXEC
            f.refs += 1
            new = self.sys._new(f, arg)
            self.sys.set_inheritable(new, cmd == 0)
            return new
        if cmd == 1: return int(fd in cur.keep)
        if cmd == 2: self.sys.set_inheritable(fd, not arg & 1); return 0
        if cmd == 3: return f.flags
        if cmd == 4: return 0
        if cmd == 5: return b"\2\0" + arg[2:]
        if cmd in (6, 7): return arg
        if cmd == 1777:                         # poll for reading, arg ms: what C asks through fcntl
            return self.sys._readable(f, arg)
        raise err(errno.EINVAL)


class Sys:
    """`os` for the programs."""
    stat_result = os.stat_result
    fsdecode, fsencode, strerror = map(staticmethod, (os.fsdecode, os.fsencode, os.strerror))
    environ: dict

    def __init__(self, env):
        self.environ = env

    def __getattr__(self, name):
        if name.isupper() or name.startswith(("W", "O_")):
            return getattr(os, name)
        raise AttributeError(name, name=name, obj=self)  # LibPy makes it an ENOSYS

    def _fd(self, fd):
        if fd not in cur.fds:
            raise err(errno.EBADF)
        return cur.fds[fd]

    def _free(self):
        return next(k for k in range(1 << 20) if k not in cur.fds)

    def _new(self, f, at=0):
        while at in cur.fds:
            at += 1
        cur.fds[at] = f
        cur.keep.discard(at)
        return at

    def open(self, path, flags, mode=0o777):
        STAT["open"] += 1
        tick()
        p = posixpath.join(cur.cwd, os.fsdecode(path))
        if p.startswith(("/dev/fd/", "/proc/self/fd/")) and p.rsplit("/", 1)[1].isdigit():
            return self.dup(int(p.rsplit("/", 1)[1]))
        try:
            n = walk(path, cur.cwd)
            if flags & os.O_CREAT and flags & os.O_EXCL:
                raise err(errno.EEXIST, path)
        except FileNotFoundError:
            if not flags & os.O_CREAT:
                raise
            d, name = parent(path, cur.cwd)
            n = d.data[name] = Node(0o100000 | mode & 0o777 & ~cur.umask)
            d.mtime = time.time()
        if _stat.S_ISCHR(n.mode):
            f = Null()
            f.node, f.pos = n, 0
            return self._new(f)
        if _stat.S_ISDIR(n.mode) and flags & 3:
            raise err(errno.EISDIR, path)
        if flags & os.O_TRUNC:
            del n.data[:]
        fd = self._new(File(n, flags))
        cur.keep.add(fd)
        return fd

    def set_inheritable(self, fd, on):
        (cur.keep.discard if on else cur.keep.add)(fd)

    def fopen(self, path, mode):
        fl = {"r": 0, "w": os.O_CREAT | os.O_TRUNC, "a": os.O_CREAT | os.O_APPEND}[mode[0]]
        fl |= os.O_RDWR if "+" in mode else 0 if mode[0] == "r" else os.O_WRONLY
        return FH(self, self.open(path, fl, 0o666), mode)

    def fdopen(self, fd, mode="r"):
        self._fd(fd)
        return FH(self, fd, mode)

    def read(self, fd, n):
        tick()
        return self._fd(fd).read(n)

    def write(self, fd, d):
        tick()
        return self._fd(fd).write(bytes(d))

    def close(self, fd):
        f = self._fd(fd)
        del cur.fds[fd]
        drop(f)

    def lseek(self, fd, off, how):
        f = self._fd(fd)
        if f.node is None:
            raise err(errno.ESPIPE)
        if _stat.S_ISCHR(f.node.mode):
            return 0
        f.pos = off + (0, f.pos, len(f.node.data))[how]
        return f.pos

    def pipe(self):
        STAT["pipe"] += 1
        p = Pipe()
        fds = self._new(End(p, 0)), self._new(End(p, 1))
        cur.keep.update(fds)
        return fds

    def dup(self, fd):
        f = self._fd(fd)
        f.refs += 1
        return self._new(f)

    def dup2(self, fd, new, inheritable=True):
        f = self._fd(fd)
        if fd != new:
            f.refs += 1
            if new in cur.fds:
                self.close(new)
            cur.fds[new] = f
        cur.keep.discard(new)
        return new

    def _st(self, n):
        if n is None:
            return types.SimpleNamespace(st_mode=0o10600, st_ino=0, st_dev=0, st_nlink=1, st_uid=0, st_gid=0,
                                         st_size=0, st_atime=0, st_mtime=0, st_ctime=0, st_blksize=4096)
        size, t = len(n.data) if not _stat.S_ISDIR(n.mode) and n.data is not None else 4096 if n.data is not None else 0, int(n.mtime)
        return types.SimpleNamespace(st_mode=n.mode, st_ino=n.ino, st_dev=1, st_nlink=n.links if not _stat.S_ISDIR(n.mode) else 2 + sum(_stat.S_ISDIR(k.mode) for k in n.data.values()), st_uid=0, st_gid=0,
                                     st_size=size, st_atime=t, st_mtime=t, st_ctime=t, st_blksize=4096)

    def pread(self, fd, n, off):
        d = self._fd(fd).node.data
        return bytes(d[off:off + n])

    def pwrite(self, fd, d, off):
        f = self._fd(fd)
        f.pos, was = off, f.pos
        try:
            return f.write(bytes(d))
        finally:
            f.pos = was

    def ftruncate(self, fd, n):
        d = self._fd(fd).node.data
        if n < len(d): del d[n:]
        else: d.extend(bytes(n - len(d)))

    def fchown(self, fd, *a): self._fd(fd)
    def chmod(self, path, mode, **k): n = walk(path, cur.cwd); n.mode = n.mode & ~0o7777 | mode & 0o7777

    def utime(self, path, times=None, *, ns=None, **k):
        walk(path, cur.cwd).mtime = ns[1] / 1e9 if ns else times[1] if times else time.time()

    def fchmod(self, fd, mode):
        n = self._fd(fd).node
        if n: n.mode = n.mode & ~0o7777 | mode & 0o7777

    def umask(self, m): m, cur.umask = cur.umask, m & 0o777; return m
    def fsync(self, fd): self._fd(fd)
    fdatasync = fsync
    def fstat(self, fd): return self._st(self._fd(fd).node)
    def stat(self, path, **k):
        p = posixpath.join(cur.cwd, os.fsdecode(path))
        if p.startswith(("/dev/fd/", "/proc/self/fd/")) and (k := p.rsplit("/", 1)[1]).isdigit():
            return self.fstat(int(k)) if int(k) in cur.fds else self._st(None)
        return self._st(walk(path, cur.cwd))


    def lstat(self, path, **k):
        if os.fsdecode(path).startswith(("/dev/fd/", "/proc/self/fd/")):
            return self.stat(path)
        return self._st(walk(path, cur.cwd, False))

    def scandir(self, path):
        if posixpath.normpath(posixpath.join(cur.cwd, os.fsdecode(path))) in ("/proc/self/fd", "/dev/fd"):
            no = lambda: False
            return contextlib.nullcontext([types.SimpleNamespace(name=str(int(k)), inode=lambda k=k: k + 1, is_symlink=lambda: True,
                                           is_dir=no, is_file=no) for k in sorted([*cur.fds, self._free()])])
        d = walk(path, cur.cwd)
        if not _stat.S_ISDIR(d.mode):
            raise err(errno.ENOTDIR, path)
        return contextlib.nullcontext([types.SimpleNamespace(
            name=k, inode=lambda n=n: n.ino, is_symlink=lambda n=n: _stat.S_ISLNK(n.mode),
            is_dir=lambda n=n: _stat.S_ISDIR(n.mode), is_file=lambda n=n: _stat.S_ISREG(n.mode)) for k, n in list(d.data.items())])

    def readlink(self, path):
        n = walk(path, cur.cwd, False)
        if not _stat.S_ISLNK(n.mode):
            raise err(errno.EINVAL, path)
        return os.fsencode(n.data) if isinstance(path, bytes) else n.data

    def symlink(self, target, path, *a):
        if os.fsdecode(target).startswith("\1hard:"):       # link(2), which LibPy has not got: port.c
            return self.link(os.fsdecode(target)[6:], path)
        d, name = parent(path, cur.cwd)
        if name in d.data:
            raise err(errno.EEXIST, path)
        d.data[name] = Node(0o120777, os.fsdecode(target))

    def link(self, a, b, **k):
        n = walk(a, cur.cwd, False)
        d, name = parent(b, cur.cwd)
        if name in d.data:
            raise err(errno.EEXIST, b)
        d.data[name] = n
        n.links += 1

    def rename(self, a, b):
        n = walk(a, cur.cwd, False)
        (d, x), (e, y) = parent(a, cur.cwd), parent(b, cur.cwd)
        old = e.data.get(y)
        if old is n:
            return
        if old is not None:
            if _stat.S_ISDIR(old.mode):
                if not _stat.S_ISDIR(n.mode):
                    raise err(errno.EISDIR, b)
                if old.data:
                    raise err(errno.ENOTEMPTY, b)
            elif _stat.S_ISDIR(n.mode):
                raise err(errno.ENOTDIR, b)
            old.links -= 1
        del d.data[x]
        e.data[y] = n
    replace = rename

    def rmdir(self, path):
        n = walk(path, cur.cwd, False)
        if not _stat.S_ISDIR(n.mode):
            raise err(errno.ENOTDIR, path)
        if n.data:
            raise err(errno.ENOTEMPTY, path)
        d, name = parent(path, cur.cwd)
        del d.data[name]
    def isatty(self, fd): return self._fd(fd).tty
    def access(self, path, mode):
        n = walk(path, cur.cwd)
        return not mode & 1 or bool(n.mode & 0o40111)
    def getcwd(self): return cur.cwd
    def getpid(self): tick(); return cur.pid
    def getppid(self): return cur.parent.pid if cur.parent else 0
    def getuid(self): return 0
    geteuid = getgid = getegid = getuid

    def chdir(self, path):
        if not _stat.S_ISDIR(walk(path, cur.cwd).mode):
            raise err(errno.ENOTDIR, path)
        cur.cwd = realpath(posixpath.join(cur.cwd, os.fsdecode(path)))

    def mkdir(self, path, mode=0o777):
        d, name = parent(path, cur.cwd)
        if name in d.data:
            raise err(errno.EEXIST, path)
        d.data[name] = Node(0o40000 | mode & 0o777 & ~cur.umask)
        d.mtime = time.time()

    def unlink(self, path):
        n = walk(path, cur.cwd, False)
        if _stat.S_ISDIR(n.mode):
            raise err(errno.EISDIR, path)
        d, name = parent(path, cur.cwd)
        del d.data[name]
        n.links -= 1

    def _readable(self, f, ms):
        p = getattr(f, "pipe", None)
        if p is None or f.w:
            return 1
        until, was = time.monotonic() + ms / 1000, cur.caught
        while not p.data and p.ends[1]:
            if ms >= 0:
                if time.monotonic() >= until:
                    return 0
                heapq.heappush(sleepers, (until, next(_pids), cur))
            p.waiters.append(cur)
            pause()
            if cur.caught != was:
                raise err(errno.EINTR)
        return 1

    def kill(self, pid, sig):
        to = [p for p in procs.values() if p.pid == pid or pid in (0, -1) or pid < -1 and p.group == -pid]
        if not to:
            raise err(errno.ESRCH)
        for p in to:
            if sig:
                post(p, sig)
        deliver()

    def _exit(self, status):
        raise Left(status)

    def _ask(self, *what):
        """Something the scheduler does while this process stands still."""
        cur.ask = what
        S.switch(S.home)
        a = cur.answer
        if isinstance(a, OSError):
            raise a
        return a

    def fork(self):
        return self._ask("fork")

    def execve(self, path, argv, env):
        n = walk(path, cur.cwd)                 # the errors, before there is no way back
        if not runnable(n):
            if not _stat.S_ISREG(n.mode) or not n.mode & 0o111:
                raise err(errno.EACCES, path)
            if n.data[:2] == b"#!":
                it = os.fsdecode(bytes(n.data[2:n.data.index(b"\n")])).split(None, 1)
                return self.execve(it[0], it + [path] + list(argv)[1:], env)
            raise err(errno.ENOEXEC, path)
        try:
            code = code_of(n)
        except Exception as e:                  # an ELF file, but not of ours
            if n.data[:4] != b"\x7fELF":
                raise
            self.write(2, f"{os.fsdecode(path)}: {type(e).__name__}: {e}\n".encode())
            raise err(errno.ENOEXEC, path) from None
        raise Gone(code, [os.fsdecode(a) for a in argv], {os.fsdecode(k): os.fsdecode(v) for k, v in env.items()})

    def execv(self, path, argv):
        self.execve(path, argv, self.environ)

    def execvp(self, file, argv):
        file = os.fsdecode(file)
        for d in [""] if "/" in file else self.environ.get("PATH", "/bin").split(":"):
            with contextlib.suppress(FileNotFoundError):
                return self.execve(posixpath.join(d, file), argv, self.environ)
        raise err(errno.ENOENT, file)

    def waitpid(self, pid, options):
        while True:
            mine = [p for p in procs.values() if p.parent is cur and pid in (-1, p.pid)]
            if not mine:
                raise err(errno.ECHILD)
            for p in mine:
                if p.status is not None:
                    if options & 0x1000000:     # WNOWAIT: just until somebody ends
                        return 0, 0
                    del procs[p.pid]
                    return p.pid, p.status
            if options & os.WNOHANG:
                return 0, 0
            cur.waiting, was = True, cur.caught
            pause()
            if options & 0x1000000 and cur.caught != was:
                return 0, 0


def drop(f):
    f.refs -= 1
    if not f.refs:
        f.closed()


# ------------------------------------------------------------------ programs: a libc for each
MARK = b"\0program "                             # a program of ours as a file: this and its name
programs: dict = {}                             # what is in the file -> code, or a function that brings it
made: dict = {}                                 # key of an ELF file of tcc -> its code
made_by = b""                                   # who makes it: the versions of Python and pymat


def key(n):
    return hashlib.sha256(made_by + bytes(n.data)).hexdigest()


def compiled(text, name):
    """The code of a module of pymat, a tuple of pieces: Python keeps the tree of everything it
    compiles at once, for ffmpeg 1.3 GB; in pieces of whole functions it is 0.1 GB."""
    text = text.split("\nif __name__ ==")[0] + "\n"
    out, at = [], 0
    while at < len(text):
        to = text.find("\n\ndef ", at + 200000) + 1 or len(text)
        out.append(compile(text[at:to], name, "exec"))
        at = to
    return tuple(out)


def runnable(n):
    if not _stat.S_ISREG(n.mode) or not n.mode & 0o111:
        return False
    return n.data[:4] == b"\x7fELF" or bytes(n.data[:64]) in programs


def code_of(n):
    """The code of a program.  What tcc has linked is an ELF file with the IR of pygen: pymat
    makes Python of it at the first start; the contents are the key, so a rebuilt program is new."""
    d = bytes(n.data[:64])
    if d in programs:
        c = programs[d]
        if callable(c):
            c = programs[d] = c()
        return c
    k = key(n)
    if k not in made:
        import pymat
        STAT["made"] += 1
        text = pymat.materialize(bytes(n.data), LIB, pymat.Options())
        made[k] = compiled(text, "program")
    elif isinstance(made[k], bytes):            # from the file of a session
        made[k] = marshal.loads(made[k])
    return made[k]


_n = iter(range(1 << 30))


class Paths:
    """os.path: the pure functions are posixpath's, the questions go to our files."""
    def __init__(self, sys_): self.sys = sys_
    def __getattr__(self, name): return getattr(posixpath, name)

    def _mode(self, path, follow=True):
        try:
            return walk(path, cur.cwd, follow).mode
        except OSError:
            return 0

    def exists(self, p): return bool(self._mode(p))
    def lexists(self, p): return bool(self._mode(p, False))
    def isdir(self, p): return _stat.S_ISDIR(self._mode(p))
    def isfile(self, p): return _stat.S_ISREG(self._mode(p))
    def islink(self, p): return _stat.S_ISLNK(self._mode(p, False))
    def getsize(self, p): return self.sys.stat(p).st_size

    def realpath(self, p, *, strict=False):
        r = realpath(posixpath.join(cur.cwd, os.fsdecode(p)))
        return os.fsencode(r) if isinstance(p, bytes) else r

    def abspath(self, p): return posixpath.normpath(posixpath.join(cur.cwd, p))


class Time:
    """The module time, but sleep lets the others run."""
    def __init__(self, sys_): self.sys = sys_
    def __getattr__(self, name): return getattr(time, name)

    def sleep(self, s):
        until, was = time.monotonic() + s, cur.caught
        while time.monotonic() < until and cur.caught == was:
            heapq.heappush(sleepers, (until, next(_pids), cur))
            pause()


class Signals:
    """The module signal: of this process, not of Python."""
    SIG_DFL, SIG_IGN, SIG_BLOCK, SIG_UNBLOCK, SIG_SETMASK = 0, 1, 0, 1, 2
    def __getattr__(self, name):
        if name.startswith("SIG"):
            return int(getattr(signal, name))
        raise AttributeError(name, name=name, obj=self)
    default_int_handler = None
    def valid_signals(self): return range(1, 65)
    def signal(self, sig, h): old = cur.actions.get(sig, 0); cur.actions[sig] = h; return old
    def getsignal(self, sig): return cur.actions.get(sig, 0)
    def siginterrupt(self, sig, on): pass
    def raise_signal(self, sig): post(cur, sig); deliver()


class Nothing:
    """subprocess: there is none here."""
    PIPE = DEVNULL = STDOUT = -1
    class SubprocessError(Exception): pass
    @staticmethod
    def Popen(*a, **k): raise err(errno.ENOSYS)
    run = Popen


_code: dict = {}
PURE = {"_io", "struct", "re", "functools", "decimal", "fractions", "array", "math", "errno", "stat", "secrets", "random",
        "types", "ast", "hashlib", "pathlib", "io", "posixpath", "collections", "typing", "__future__", "select",
        "resource", "mmap", "asyncio", "encodings", "warnings", "string", "itertools", "operator"}


class Image:
    """A program in memory with its own LibPy, which sees of the host only what is given to it."""
    def __init__(self, code, env):
        STAT["exec"] += 1
        t = time.perf_counter()
        self.sys = Sys(env)
        self.sys.path = Paths(self.sys)
        self.name = name = f"libpy_{next(_n)}"
        fake = self.fake = types.SimpleNamespace(**{k: getattr(sys, k) for k in dir(sys)})
        fake.stdin, fake.stdout, fake.stderr = (Stream(self.sys, k) for k in range(3))
        fake.stderr.write = lambda d, w=fake.stderr.write: w(d.encode() if isinstance(d, str) else d)
        self.names = fake.modules = {}
        self.given = {"os": self.sys, "sys": fake, "time": Time(self.sys), "fcntl": Fcntl(self.sys), "signal": Signals(), "subprocess": Nothing}
        self.builtins = {**vars(builtins), "__import__": self.imp, "open": self.sys.fopen}
        self.module("")
        self.module("cabi")
        self.mods = {k[len(name) + 1:]: m for k, m in self.names.items()}
        self.mods["posix"].DefaultSignals = contextlib.nullcontext
        self.mods["cabi"]._arguments = self.arguments
        self.g = {"__name__": "program", "__builtins__": self.builtins}
        self.roots = [m.__dict__ for m in self.mods.values()] + [self.g]
        self.active = None
        self.code = code
        STAT["exec us"] += int(1e6 * (time.perf_counter() - t))

    def module(self, sub):
        full = f"{self.name}.{sub}" if sub else self.name
        m = self.names.get(full)
        if m is None:
            file = f"{LIB or ''}/libpy/{sub or '__init__'}.py"
            if sub not in _code:
                if not LIB or not os.path.exists(file):
                    return None
                with open(file, "rb") as f:
                    _code[sub] = compile(f.read(), file, "exec")
            m = self.names[full] = types.ModuleType(full)
            m.__dict__.update(__builtins__=self.builtins, __package__=self.name, __file__=file)
            exec(_code[sub], m.__dict__)
            if sub:
                setattr(self.names[self.name], sub, m)
        return m

    def imp(self, n, g=None, l=None, fromlist=(), level=0):
        if level or n.split(".")[0] == "libpy":
            sub = n if level else n[6:]
            m = self.module(sub)
            for k in fromlist or ():
                if not sub and not hasattr(m, k):
                    self.module(k)
            return m
        if n in self.given:
            return self.given[n]
        if n.split(".")[0] not in PURE:
            raise ImportError(f"vos: {n} is not for programs")
        return builtins.__import__(n, g, l, fromlist, level)

    def arguments(self, nparams, argv):
        """argc, argv, envp"""
        if not nparams:                         # and there may be no heap to lay them out in
            return ()
        mem, heap = self.mods["cabi"]._mem, self.mods["cabi"]._heap

        def vector(strings):
            ptrs = []
            for a in strings:
                b = os.fsencode(a) + b"\0"
                ptrs.append(heap.malloc(len(b)))
                mem.write_bytes(ptrs[-1], b)
            v = heap.malloc(8 * len(ptrs) + 8)
            mem.write_bytes(v, b"".join(p.to_bytes(8, "little") for p in ptrs + [0]))
            return v
        return (len(argv), vector(argv), vector(f"{k}={v}" for k, v in self.sys.environ.items()))[:nparams]

    def run(self, argv):
        for c in self.code if isinstance(self.code, tuple) else (self.code,):
            exec(c, self.g)
        c = self.mods["cabi"]
        return c.start(self.g["main"], self.g["main"].__code__.co_argcount, argv)


ATOMS = (types.FunctionType, types.ModuleType, type, types.BuiltinFunctionType, str, bytes, int, float,
         memoryview, types.CodeType, Sys, Stream, Image, Proc, FH, Paths, Time, Signals, types.SimpleNamespace, Fcntl, io.IOBase, frozenset)


def snapshot(image):
    """What is in every object of the program that can change: its address space.  The objects
    stay who they are, so whatever a frame holds is good in each of the processes."""
    t = time.perf_counter()
    seen, out, todo = set(), [], list(image.roots)
    while todo:
        o = todo.pop()
        if id(o) in seen or o is None or o is True or o is False:
            continue
        seen.add(id(o))
        T = type(o)
        if T is types.FunctionType:
            todo.extend(o.__closure__ or ())
        elif T is types.CellType:
            with contextlib.suppress(ValueError):
                out.append((o, o.cell_contents)); todo.append(o.cell_contents)
        elif T is types.MethodType:
            todo.append(o.__self__)
        elif isinstance(o, ATOMS):
            pass
        elif isinstance(o, dict):
            if o is image.g["__builtins__"]:
                continue
            c = dict(o); out.append((o, c)); todo.extend(c.values())
        elif isinstance(o, (list, bytearray, collections.deque)):
            c = T(o) if T is not collections.deque else list(o)
            out.append((o, c))
            if T is not bytearray:
                todo.extend(c)
        elif isinstance(o, set):
            out.append((o, set(o)))
        elif isinstance(o, tuple):
            todo.extend(o)
        elif T.__module__.startswith("libpy_"):
            names = [n for k in T.__mro__ for n in getattr(k, "__slots__", ())] + list(getattr(o, "__dict__", ()))
            c = {n: getattr(o, n) for n in names if hasattr(o, n)}
            if T.__name__ == "FlatMemory":      # it only grows; the views belong to the size of today
                out.append((o, {"\0": bytes(o.buf)}))
            else:
                out.append((o, c)); todo.extend(c.values())
    STAT["snapshots"] += 1; STAT["snapshot us"] += int(1e6 * (time.perf_counter() - t)); STAT["objects"] = len(out)
    return out


def restore(saved):
    for o, c in saved:
        if type(o) is types.CellType:
            o.cell_contents = c
        elif isinstance(o, dict):
            for k in [k for k in o if k not in c]:
                del o[k]
            for k, v in c.items():
                if k not in o or o[k] is not v:
                    o[k] = v
        elif isinstance(o, (list, bytearray)):
            o[:] = c
        elif isinstance(o, (set, collections.deque)):
            o.clear(); (o.update if isinstance(o, set) else o.extend)(c)
        else:
            for k, v in c.items():
                if k != "\0":
                    setattr(o, k, v)
            if "\0" in c:
                n = len(c["\0"])
                o.buf[:n] = c["\0"]
                o.buf[n:] = bytes(len(o.buf) - n)


# ------------------------------------------------------------------ a copy of a stack, for fork
_inc = ctypes.pythonapi.Py_IncRef
_inc.argtypes = [ctypes.c_size_t]
_obj = lambda a: ctypes.cast(a, ctypes.py_object).value


def clone(t):
    child = S.Stack()
    if not S._free:
        S.switch(S.Stack(lambda: None))
    chunk, base, end = S._free.pop()
    assert Q[t.chunk >> 3] == 0, "vos: fork deeper than one chunk of frames"
    move = chunk - t.chunk
    Q[chunk + 24 >> 3:chunk + t.top - t.chunk >> 3] = Q[t.chunk + 24 >> 3:t.top >> 3]
    f = t.frame
    while t.chunk < f < t.top:
        g, a = f + move >> 3, f >> 3
        code = _obj(Q[a])
        _inc(Q[a]); _inc(Q[a + 2])
        if Q[a + 5]:
            _inc(Q[a + 5])
        Q[g + 6] = 0
        fixed = len(code.co_varnames) + len(set(code.co_cellvars) - set(code.co_varnames)) + len(code.co_freevars)
        for k in range(I[f + 64 >> 2]):
            v = Q[a + 9 + k]
            if v:
                if v == id(t):                  # in switch and in _run: who this stack is
                    v = id(child)
                elif k >= fixed:
                    o = _obj(v)
                    if hasattr(o, "__next__") and type(o) is not types.GeneratorType:
                        o = copy.copy(o); v = id(o)
                _inc(v)
                Q[g + 9 + k] = v
        p = Q[a + 1]
        if t.chunk < p < t.top:
            Q[g + 1] = p + move
        f = p
    child.frame, child.chunk, child.top, child.end, child.depth, child.exc = \
        t.frame + move, chunk, t.top + move, end, t.depth, t.exc
    if t.exc:
        _inc(t.exc)
    return child


# ------------------------------------------------------------------ the scheduler
def activate(p):
    im = p.image
    if im.active is not p:
        if im.active is not None:
            im.active.saved = snapshot(im)
        if p.saved is not None:
            restore(p.saved)
            p.saved = None
        im.active = p


def load(p, code, argv, env):
    p.image = Image(code, env)
    p.saved = None
    p.stack = S.Stack(lambda im=p.image: im.run(argv))


def leave_image(p):
    if p.image.active is p:
        p.image.active = None


def ended(p):
    global cur
    r, p.stack = p.stack.result, None
    cur = p
    if isinstance(r, Gone):
        p.actions = {k: v for k, v in p.actions.items() if v == 1}
        for fd in [fd for fd in p.fds if fd in p.keep]:
            drop(p.fds.pop(fd))
        p.keep.clear()
        leave_image(p)
        load(p, *r.args)
        ready.append(p)
        return
    if isinstance(r, Killed):
        st = r.args[0]
    elif isinstance(r, Left):
        st = (r.args[0] & 255) << 8
    elif isinstance(r, BaseException):
        import traceback
        for s in traceback.format_exception(r)[-6:]:
            sys.stderr.write(s)
        st = 11
    else:
        st = (r & 255) << 8
    p.status = st
    for f in list(p.fds.values()):
        drop(f)
    p.fds.clear()
    leave_image(p)
    p.image = p.saved = None
    for k in [k for k in procs.values() if k.parent is p]:
        k.parent = None
        if k.status is not None:
            del procs[k.pid]
    if p.parent is None:
        del procs[p.pid]
    else:
        post(p.parent, 17)
        if p.parent.waiting:
            p.parent.waiting = False
            ready.append(p.parent)


def answer(p):
    what, p.ask = p.ask, None
    if what[0] == "fork":
        STAT["fork"] += 1
        t = time.perf_counter()
        c = Proc(next(_pids), p)
        c.umask, c.actions, c.group = p.umask, dict(p.actions), p.group
        c.cwd, c.fds, c.keep, c.image = p.cwd, dict(p.fds), set(p.keep), p.image
        for f in c.fds.values():
            f.refs += 1
        c.stack = clone(p.stack)
        c.saved = snapshot(p.image)
        c.answer, p.answer = 0, c.pid
        procs[c.pid] = c
        ready.extend((p, c))
        STAT["fork us"] += int(1e6 * (time.perf_counter() - t))


def run(path, argv, env=None, stdin=b"", cwd="/", merge=False):
    """The program at path as process 1; (status, stdout, stderr).  `last` is its process."""
    global last
    S.begin()
    p = Proc(next(_pids), None)
    p.cwd = cwd
    out, er = Console(stdin), Console()
    p.fds = {0: out, 1: out, 2: out if merge else er}
    out.refs = 3
    procs[p.pid] = p
    load(p, code_of(walk(path)), argv, dict(env or {"PATH": "/bin", "HOME": "/"}))
    ready.append(p)
    turn(p)
    if p.status is None:
        why = "everybody waits: " + ", ".join(str(q.pid) for q in procs.values())
        er.write(f"vos: {why}\n".encode())
    for q in [q for q in procs.values() if q.status is None]:   # who is left goes with the command
        post(q, 9)
    turn(p)
    sleepers.clear()
    procs.clear()
    last = p
    return 11 if p.status is None else p.status, bytes(out.out), bytes(er.out)


def turn(p):
    """Everybody in turn, until p has ended and nobody is ready."""
    global cur, since
    while (ready or sleepers) and p.status is None or ready:
        while sleepers and (not ready or sleepers[0][0] <= time.monotonic()):
            t = sleepers[0][0] - time.monotonic()
            if t > 0:
                time.sleep(t)
            ready.append(heapq.heappop(sleepers)[2])
        q = ready.popleft()
        if q.status is not None:
            continue
        cur, since = q, time.monotonic()
        if q.stack is None:
            continue
        activate(q)
        S.switch(q.stack)
        STAT["turns"] += 1
        if q.stack.done:
            ended(q)
        elif q.ask:
            answer(q)


def warm():
    for f in os.listdir(f"{LIB}/libpy"):
        if f.endswith(".py") and (n := f[:-3]) not in ("__init__", "stacks"):
            with open(f"{LIB}/libpy/{f}", "rb") as h:
                _code[n] = compile(h.read(), f"{LIB}/libpy/{f}", "exec")


def install(path, src):
    """A program made by pymat, at path.  src: its text, its code in a .bin, or a function that
    brings the code when it is wanted."""
    if not _code:
        warm()
    if isinstance(src, str) and src.endswith(".bin"):       # compiled beforehand: a tenth of the memory
        with open(src, "rb") as f:
            src = marshal.load(f)
    elif isinstance(src, str):
        src = compiled(open(src).read(), path)
    d, name = parent(path)
    mark = MARK + name.encode()[:40] + b"\n"
    d.data[name] = Node(0o100755, mark)
    programs[mark] = src


for d in "bin", "tmp", "dev", "etc", "proc", "root":
    ROOT.data[d] = Node(0o40755)
ROOT.data["tmp"].mode = 0o41777
ROOT.data["dev"].data["null"] = Node(0o20666)
ROOT.data["dev"].data["zero"] = Node(0o20666, "zero")
ROOT.data["dev"].data["full"] = Node(0o20666, "full")
