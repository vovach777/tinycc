"""POSIX of LibPy: descriptors, files, directories, processes, clocks.

Functions of the C ABI like those of `cabi.py` (ISO C lives there), found by tools/pycabi.py
the same way.  Each is Python's own `os` over the program's memory: OSError becomes -1 and
errno, a function the host does not have is ENOSYS.  Structures have the layout of
include/ (offsets: lib/py/tests/api).  What the memory of a program cannot give is an error, never a
pretended success: a file mapped MAP_SHARED is ENODEV, the kernel does not see this memory.
"""

from __future__ import annotations

import errno as _errno
import functools as _functools
import os as _os
import secrets as _secrets
import signal as _signal
import stat as _stat
import struct as _struct
import subprocess as _subprocess
import time as _time

from . import regex as _rx
from . import tasks as _tk
from . import vfs as _vfs
from .abi import cfunc, cgen

try:
    import fcntl as _fcntl
except ImportError:                 # not a POSIX host
    _fcntl = None
try:
    import resource as _resource
except ImportError:
    _resource = None

_mem = _heap = _io = _lc = _fn = None
_FAILED = (1 << 64) - 1             # MAP_FAILED


def bind(mem, heap, io, lc, fn=None):
    """The process runtime (cabi.memory); fn: address of a C function -> the function."""
    global _mem, _heap, _io, _lc, _fn
    _mem, _heap, _io, _lc, _fn = mem, heap, io, lc, fn


def _path(p):
    return _os.fsdecode(_mem.read_cstr(p))


def _fail(code):
    return OSError(code, _os.strerror(code))


def _posix(f=None, *, error=-1):
    """An OSError as `error` and errno; None as 0."""
    if f is None:
        return _functools.partial(_posix, error=error)

    @_functools.wraps(f)
    def g(*args):
        try:
            r = f(*args)
            return 0 if r is None else r
        except AttributeError as e:
            if e.obj not in (_os, _fcntl, _resource):
                raise
            _lc._set_errno(_errno.ENOSYS)
        except OSError as e:
            _lc._set_errno(e.errno or _errno.EIO)
        return error
    return g


# ---------------------------------------------------------------- descriptors

@cfunc
@_posix
def open(path, flags, *va):
    return _io.raw_open(_path(path), flags, va[0] if va else 0)


@cfunc
@_posix
def creat(path, mode):
    return _io.raw_open(_path(path), _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, mode)


@cfunc
@_posix
def close(fd):
    _tk.closing(fd)
    return _io.raw_close(fd)


@cfunc
@_posix
def read(fd, buf, n):
    data = _io.raw_read(fd, n) if n else b""
    _mem.write_bytes(buf, data)
    return len(data)


@cfunc
@_posix
def write(fd, buf, n):
    return _io.raw_write(fd, _mem.read_bytes(buf, n)) if n else 0


@cfunc
@_posix
def pread(fd, buf, n, off):
    fh = _vfs.fd_stream(fd)
    data = _os.pread(fd, n, off) if fh is None else fh.getvalue()[off:off + n]
    _mem.write_bytes(buf, data)
    return len(data)


@cfunc
@_posix
def pwrite(fd, buf, n, off):
    return _os.pwrite(fd, _mem.read_bytes(buf, n), off)


@cfunc
@_posix
def lseek(fd, off, whence):
    fh = _vfs.fd_stream(fd)
    return _os.lseek(fd, off, whence) if fh is None else fh.seek(off, whence)


@cfunc
@_posix
def ftruncate(fd, n):
    _os.ftruncate(fd, n)


@cfunc
@_posix
def fsync(fd):
    _os.fsync(fd)


@cfunc
@_posix
def fdatasync(fd):
    _os.fdatasync(fd)


@cfunc
@_posix
def fcntl(fd, cmd, *va):
    if fd < 0:
        raise _fail(_errno.EBADF)               # a ValueError of Python
    if cmd in (5, 6, 7):            # F_GETLK, F_SETLK, F_SETLKW: struct flock
        r = _fcntl.fcntl(fd, cmd, _mem.read_bytes(va[0], 32))
        if cmd == 5:
            _mem.write_bytes(va[0], r)
        return 0
    return _fcntl.fcntl(fd, cmd, va[0] if va else 0)


@cfunc
@_posix
def ioctl(fd, request, *va):
    if request != 0x5413:           # TIOCGWINSZ
        raise _fail(_errno.ENOTTY)
    s = _os.get_terminal_size(fd)
    _mem.write_bytes(va[0], _struct.pack("<HHHH", s.lines, s.columns, 0, 0))


@cfunc
@_posix
def pipe(fds):
    r, w = _os.pipe()
    _os.set_inheritable(r, True)                # as C does it; Python would not
    _os.set_inheritable(w, True)
    _mem.write_bytes(fds, _struct.pack("<ii", r, w))


@cfunc
@_posix
def dup(fd):
    if fd < 0:
        raise _fail(_errno.EBADF)
    new = _os.dup(fd)
    _os.set_inheritable(new, True)
    return new


@cfunc
@_posix
def dup2(fd, new):
    if fd < 0 or new < 0:
        raise _fail(_errno.EBADF)
    if fd == new:
        _os.fstat(fd)
    else:
        _os.fstat(fd)                           # `new` stays as it was if fd is not open
        _tk.closing(new)
        _vfs.close_fd(new)
        _os.dup2(fd, new)
    return new


@cfunc
@_posix(error=0)
def isatty(fd):
    if not _os.isatty(fd):
        _os.fstat(fd)                           # EBADF
        raise _fail(_errno.ENOTTY)
    return 1


_maps: dict = {}                                # address -> length


@cfunc
@_posix(error=_FAILED)
def mmap(addr, n, prot, flags, fd, off):
    """A private mapping is a copy; one shared with a file would need the kernel."""
    anonymous = flags & 0x20
    if n == 0 or off & 4095 or flags & 0x10 or flags & 3 not in (1, 2):    # MAP_FIXED
        raise _fail(_errno.EINVAL)
    if not anonymous and flags & 1:
        raise _fail(_errno.ENODEV)
    data = b""
    if not anonymous:
        fh = _vfs.fd_stream(fd)
        if fh is not None:
            data = fh.getvalue()[off:off + n]
        else:
            while len(data) < n and (b := _os.pread(fd, n - len(data), off + len(data))):
                data += b
    size = n + 4095 & -4096
    p = _heap.memalign(4096, size)
    if not p:
        raise _fail(_errno.ENOMEM)
    _mem.write_bytes(p, data + bytes(size - len(data)))
    _maps[p] = size
    return p


@cfunc
def posix_memalign(res, align, n):
    """The error is the result, errno stays."""
    if align < 8 or align & align - 1:
        return _errno.EINVAL
    p = _heap.memalign(align, n)
    if not p:
        return _errno.ENOMEM
    _mem.write_bytes(res, p.to_bytes(8, "little"))
    return 0


@cfunc
@_posix
def munmap(addr, n):
    """The whole mapping, not a part of it."""
    if _maps.get(addr) != n + 4095 & -4096:
        raise _fail(_errno.EINVAL)
    del _maps[addr]
    _heap.free(addr)


# ---------------------------------------------------------------- FILE * over them

@cfunc
def fdopen(fd, mode):
    return _io.fdopen(fd, _mem.read_cstr(mode).decode("latin1"))


@cfunc
def setlinebuf(f):
    return _io.setlinebuf(f)


_procs: dict = {}


@cfunc
@_posix(error=0)
def popen(cmd, mode):
    out = _mem.read_cstr(mode)[:1] == b"w"
    _io.flush_out()
    p = _subprocess.Popen(_path(cmd), shell=True,
                          **{"stdin" if out else "stdout": _subprocess.PIPE})
    pipe = p.stdin if out else p.stdout
    fd = _os.dup(pipe.fileno())
    pipe.close()
    f = _io.fdopen(fd, "w" if out else "r")
    _procs[f] = p
    return f


@cfunc
def pclose(f):
    p = _procs.pop(f, None)
    if p is None:
        _lc._set_errno(_errno.ECHILD)
        return -1
    _io.fclose(f)
    rc = p.wait()
    return rc << 8 if rc >= 0 else -rc          # as wait() reports it


# host entry points of wasm_libc.c's popen/pclose; only the wasm host calls them
@cfunc
def __wasmgen_popen(cmd, mode):
    _lc._set_errno(_errno.ENOSYS)
    return -1


@cfunc
def __wasmgen_pclose(fd):
    _lc._set_errno(_errno.ECHILD)
    return -1


# ---------------------------------------------------------------- files by name

def _put_stat(p, s):
    _mem.write_bytes(p, _struct.pack(
        "<QQIxxxxQIIQqqqqqq", s.st_dev, s.st_ino, s.st_mode, s.st_nlink, s.st_uid, s.st_gid,
        getattr(s, "st_rdev", 0), s.st_size, getattr(s, "st_blksize", 4096),
        getattr(s, "st_blocks", s.st_size + 511 >> 9), int(s.st_atime), int(s.st_mtime),
        int(s.st_ctime)))


def _packed(size):
    """The status of a file of the .pyz (None: a directory)."""
    mode = _stat.S_IFDIR | 0o555 if size is None else _stat.S_IFREG | 0o444
    return _os.stat_result((mode, 0, 0, 1, 0, 0, size or 0, 0, 0, 0))


@cfunc
@_posix
def stat(path, buf):
    p = _path(path)
    _put_stat(buf, _packed(_vfs.size(p)) if _vfs.owns(p) else _os.stat(p))


@cfunc
@_posix
def lstat(path, buf):
    p = _path(path)
    _put_stat(buf, _packed(_vfs.size(p)) if _vfs.owns(p) else _os.lstat(p))


@cfunc
@_posix
def fstat(fd, buf):
    fh = _vfs.fd_stream(fd)
    _put_stat(buf, _os.fstat(fd) if fh is None else _packed(len(fh.getvalue())))


@cfunc
@_posix
def access(path, mode):
    p = _path(path)
    if _vfs.owns(p):
        _vfs.size(p)
        if mode & _os.W_OK:
            raise _fail(_errno.EROFS)
    elif not _os.access(p, mode):
        _os.stat(p)                             # says why, if the file is not there
        raise _fail(_errno.EACCES)


@cfunc
@_posix
def chmod(path, mode):
    _os.chmod(_path(path), mode)


@cfunc
@_posix
def fchmod(fd, mode):
    _os.fchmod(fd, mode)


@cfunc
@_posix
def fchown(fd, uid, gid):
    _os.fchown(fd, uid, gid)


@cfunc
@_posix
def utime(path, times):
    t = _struct.unpack("<2q", _mem.read_bytes(times, 16)) if times else None
    _os.utime(_path(path), t)


@cfunc
@_posix
def utimes(path, tv):
    ns = None
    if tv:
        a, b, c, d = _struct.unpack("<4q", _mem.read_bytes(tv, 32))
        ns = a * 10**9 + b * 1000, c * 10**9 + d * 1000
    _os.utime(_path(path), ns=ns) if ns else _os.utime(_path(path))


@cfunc
@_posix
def mkdir(path, mode):
    _os.mkdir(_path(path), mode)


@cfunc
@_posix
def rmdir(path):
    _os.rmdir(_path(path))


@cfunc
@_posix
def unlink(path):
    _os.unlink(_path(path))


@cfunc
@_posix
def mkstemp(template):
    t = _mem.read_cstr(template)
    if t[-6:] != b"XXXXXX":
        raise _fail(_errno.EINVAL)
    for _ in range(1000):
        name = t[:-6] + _secrets.token_hex(3).encode()
        try:
            fd = _os.open(_os.fsdecode(name), _os.O_RDWR | _os.O_CREAT | _os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        _mem.write_bytes(template, name)
        return fd
    raise _fail(_errno.EEXIST)


@cfunc
@_posix
def symlink(target, path):
    _os.symlink(_path(target), _path(path))


@cfunc
@_posix
def readlink(path, buf, n):
    b = _os.fsencode(_os.readlink(_path(path)))[:n]
    _mem.write_bytes(buf, b)
    return len(b)


@cfunc
@_posix(error=0)
def realpath(path, resolved):
    p = _path(path)
    if _vfs.owns(p) and _vfs.exists(p):
        p = _os.path.normpath(p)
    else:
        p = _os.path.realpath(p, strict=True)
    b = _os.fsencode(p) + b"\0"
    if not resolved:
        resolved = _heap.malloc(max(len(b), 4096))
    _mem.write_bytes(resolved, b)
    return resolved


@cfunc
@_posix
def chdir(path):
    _os.chdir(_path(path))


@cfunc
@_posix(error=0)
def getcwd(buf, size):
    b = _os.fsencode(_os.getcwd()) + b"\0"
    if not buf:
        buf = _heap.malloc(max(len(b), size))
    elif len(b) > size:
        raise _fail(_errno.ERANGE)
    _mem.write_bytes(buf, b)
    return buf


_dirs: dict = {}                                # DIR * -> what is left; it is its own dirent


@cfunc
@_posix(error=0)
def opendir(path):
    p = _path(path)
    entries = [(".", _os.stat(p).st_ino, 4), ("..", _os.stat(_os.path.join(p, "..")).st_ino, 4)]
    with _os.scandir(p) as it:
        entries += [(e.name, e.inode(), 10 if e.is_symlink() else 4 if e.is_dir() else
                     8 if e.is_file() else 0) for e in it]
    d = _heap.malloc(280)
    _dirs[d] = iter(entries)
    return d


@cfunc
def readdir(d):
    e = next(_dirs[d], None)
    if e is None:
        return 0
    name, ino, kind = e
    _mem.write_bytes(d, _struct.pack("<QqHB", ino, 0, 280, kind) + _os.fsencode(name)[:255] + b"\0")
    return d


@cfunc
def closedir(d):
    del _dirs[d]
    _heap.free(d)
    return 0


# ---------------------------------------------------------------- process

@cfunc
def _exit(status):
    _os._exit(status & 0xFF)


@cfunc
def getpid():
    return _os.getpid()


@cfunc
def getppid():
    return _os.getppid()


@cfunc
def getuid():
    return _os.getuid() if hasattr(_os, "getuid") else 0


@cfunc
def geteuid():
    return _os.geteuid() if hasattr(_os, "geteuid") else 0


@cfunc
def getgid():
    return _os.getgid() if hasattr(_os, "getgid") else 0


_passwd = 0


@cfunc
def getpwuid(uid):
    """struct passwd in one static block, the strings after it."""
    global _passwd
    try:
        import pwd
        e = pwd.getpwuid(uid)
    except (ImportError, KeyError):
        return 0
    strings = [_os.fsencode(s) + b"\0" for s in
               (e.pw_name, e.pw_passwd, e.pw_gecos, e.pw_dir, e.pw_shell)]
    if _passwd:
        _heap.free(_passwd)
    p = _passwd = _heap.malloc(48 + sum(map(len, strings)))
    at, ptrs = p + 48, []
    for s in strings:
        ptrs.append(at)
        at += len(s)
    _mem.write_bytes(p, _struct.pack("<QQIIQQQ", *ptrs[:2], e.pw_uid, e.pw_gid, *ptrs[2:])
                     + b"".join(strings))
    return p


@cfunc
@_posix
def fork():
    """The child has its own copy of everything, also of what stdio has not written yet."""
    pid = _os.fork()
    if not pid:
        _tk.forked()
    return pid


def _strings(p):
    out = []
    while p and (a := int.from_bytes(_mem.read_bytes(p, 8), "little")):
        out.append(_mem.read_cstr(a))
        p += 8
    return out


def _exec(call, file, argv, *env):
    """What stdio holds is lost, as in C: after a fork the parent has it too."""
    ticking = _tk.exec_clock(False)             # a timer outlives exec
    try:
        call(_path(file), _strings(argv) or [_path(file)], *env)
    finally:
        _tk.exec_clock(ticking)


@cfunc
@_posix
def execv(path, argv):
    _exec(_os.execv, path, argv)


@cfunc
@_posix
def execvp(file, argv):
    _exec(_os.execvp, file, argv)


@cfunc
@_posix
def execve(path, argv, envp):
    env = dict(e.split(b"=", 1) for e in _strings(envp) if b"=" in e[1:])
    _exec(_os.execve, path, argv, env)


@cfunc
@_posix
def waitpid(pid, status, options):
    pid, st = _os.waitpid(pid, options)
    if status and pid:
        _mem.write_bytes(status, _struct.pack("<i", st))
    return pid


@cfunc
def wait(status):
    return waitpid(-1, status, 0)


@cfunc
def sysconf(name):
    if name == 30:                              # _SC_PAGESIZE
        return 4096
    _lc._set_errno(_errno.EINVAL)
    return -1


@cfunc
@_posix
def getrusage(who, buf):
    r = _resource.getrusage(who)
    _mem.write_bytes(buf, _struct.pack(
        "<18q", int(r.ru_utime), int(r.ru_utime % 1 * 10**6), int(r.ru_stime),
        int(r.ru_stime % 1 * 10**6), *map(int, r[2:16])))


# ---------------------------------------------------------------- signals
# Python runs a handler between two operations of the program, never inside one, and
# restarts an interrupted call by itself (PEP 475): that is SA_RESTART.  Without it C
# expects EINTR, which Python does not show, so sigaction refuses it.  What else Python
# cannot do (SA_SIGINFO) is not in signal.h.

SA_RESTART, SA_NODEFER, SA_RESETHAND = 0x10000000, 0x40000000, 0x80000000
_actions: dict = {}                             # signal -> (handler, mask, flags)


def _signals(mask):
    return [n for n in _signal.valid_signals() if mask >> n - 1 & 1]


def _mask_of(signals):
    return sum(1 << n - 1 for n in signals)


def _with_mask(mask, f, *args):
    if not hasattr(_signal, "pthread_sigmask"):
        return f(*args)
    old = _signal.pthread_sigmask(_signal.SIG_BLOCK, _signals(mask))
    try:
        return f(*args)
    finally:
        _signal.pthread_sigmask(_signal.SIG_SETMASK, old)


def install(sig, handler, mask=0, flags=SA_RESTART):
    """The old (handler, mask, flags)."""
    old = _actions.get(sig, (0, 0, 0))

    def run(n, frame):
        if flags & SA_RESETHAND:
            install(sig, 0)
        _with_mask(mask | (0 if flags & SA_NODEFER else 1 << n - 1), _fn[handler], n)
    try:
        _signal.signal(sig, (_signal.SIG_DFL, _signal.SIG_IGN)[handler] if handler < 2 else run)
    except ValueError:                          # no such signal; not the main thread
        raise _fail(_errno.EINVAL)
    _actions[sig] = handler, mask, flags
    return old


@cfunc
@_posix
def sigaction(sig, act, old):
    was = _actions.get(sig, (0, 0, 0))
    if act:
        handler, mask, flags = _struct.unpack("<QQI", _mem.read_bytes(act, 20))
        if flags & ~(SA_RESTART | SA_NODEFER | SA_RESETHAND) or \
                handler > 1 and not flags & SA_RESTART or sig in (9, 19):
            raise _fail(_errno.EINVAL)
        install(sig, handler, mask, flags)
    elif not 0 < sig < 65:
        raise _fail(_errno.EINVAL)
    if old:
        _mem.write_bytes(old, _struct.pack("<QQIxxxx", *was))


@cfunc
def sigemptyset(s):
    _mem.write_bytes(s, bytes(8))
    return 0


@cfunc
def sigfillset(s):
    _mem.write_bytes(s, b"\xff" * 8)
    return 0


def _set_bit(s, sig, on):
    if not 0 < sig < 65:
        raise _fail(_errno.EINVAL)
    v = int.from_bytes(_mem.read_bytes(s, 8), "little")
    if on is None:
        return v >> sig - 1 & 1
    v = v | 1 << sig - 1 if on else v & ~(1 << sig - 1)
    _mem.write_bytes(s, v.to_bytes(8, "little"))


@cfunc
@_posix
def sigaddset(s, sig):
    return _set_bit(s, sig, True)


@cfunc
@_posix
def sigdelset(s, sig):
    return _set_bit(s, sig, False)


@cfunc
@_posix
def sigismember(s, sig):
    return _set_bit(s, sig, None)


@cfunc
@_posix
def sigprocmask(how, s, old):
    new = _signals(int.from_bytes(_mem.read_bytes(s, 8), "little")) if s else []
    was = _signal.pthread_sigmask(how if s else _signal.SIG_BLOCK, new)
    if old:
        _mem.write_bytes(old, _mask_of(was).to_bytes(8, "little"))


@cfunc
@_posix
def kill(pid, sig):
    _os.kill(pid, sig)


class DefaultSignals:
    """While a C program is the process: Ctrl-C and a closed pipe end it, as the kernel does
    it, instead of a KeyboardInterrupt and an EPIPE.  Put back after it."""

    def __enter__(self):
        self.old = []
        for n in "SIGINT", "SIGPIPE", "SIGXFSZ":
            sig = getattr(_signal, n, None)
            was = None if sig is None else _signal.getsignal(sig)
            if was is _signal.default_int_handler or was == _signal.SIG_IGN and n != "SIGINT":
                try:
                    _signal.signal(sig, _signal.SIG_DFL)
                    self.old.append((sig, was))
                except ValueError:              # not the main thread: not our process
                    return

    def __exit__(self, *exc):
        for sig in list(_actions):
            install(sig, 0)
        _actions.clear()
        for sig, was in self.old:
            _signal.signal(sig, was)


# ---------------------------------------------------------------- clocks

@cfunc
def gettimeofday(tv, tz):
    if tv:
        t = _time.time_ns() // 1000
        _mem.write_bytes(tv, _struct.pack("<qq", *divmod(t, 10**6)))
    return 0


@cfunc
@_posix
def clock_gettime(clk, tp):
    if clk not in (0, 1):
        raise _fail(_errno.EINVAL)
    t = _time.monotonic_ns() if clk else _time.time_ns()
    _mem.write_bytes(tp, _struct.pack("<qq", *divmod(t, 10**9)))


@cfunc
@_posix
def nanosleep(req, rem):
    sec, nsec = _struct.unpack("<qq", _mem.read_bytes(req, 16))
    if sec < 0 or not 0 <= nsec < 10**9:
        raise _fail(_errno.EINVAL)
    _time.sleep(sec + nsec / 1e9)
    if rem:
        _mem.write_bytes(rem, bytes(16))


@cfunc
def sleep(s):
    _time.sleep(s)
    return 0


@cfunc
def usleep(us):
    _time.sleep(us / 1e6)
    return 0


@cfunc
def localtime_r(timep, res):
    return _lc.localtime_r(timep, res)


@cfunc
def gmtime_r(timep, res):
    return _lc.gmtime_r(timep, res)


# ---------------------------------------------------------------- strings

@cfunc
def strcasecmp(a, b):
    x, y = _mem.read_cstr(a).lower(), _mem.read_cstr(b).lower()
    return (x > y) - (x < y)


@cfunc
def strncasecmp(a, b, n):
    x, y = _mem.read_cstr(a)[:n].lower(), _mem.read_cstr(b)[:n].lower()
    return (x > y) - (x < y)


@cfunc
def strtok_r(s, delim, saveptr):
    return _lc.strtok_r(s, delim, saveptr)




# ---------------------------------------------------------------- pthread
#
# On the tasks of tasks.py.  Results are error numbers, errno is not touched; what POSIX
# leaves undefined is a trap there, except for mutexes of the kinds ERRORCHECK, RECURSIVE.

_EPERM, _EAGAIN, _EBUSY, _EINVAL, _EDEADLK, _ENOTSUP, _ETIMEDOUT = 1, 11, 16, 22, 35, 95, 110


def _put(p, v, size=4):
    _mem.write_bytes(p, (v & (1 << 8 * size) - 1).to_bytes(size, "little"))


# what tools/pytask.py puts in the place of the calls that would stop every task

def _sleeps(fd):
    """A call on fd may wait: a pipe, a terminal; not a file of the disk or in memory."""
    return _tk.can_wait() and _tk.others() and _vfs.fd_stream(fd) is None and \
        not _stat.S_ISREG(_os.fstat(fd).st_mode)


def read_gen(fd, buf, n):
    try:
        if n and fd == 0:
            src = _io.stdin_fd()                # None: there are bytes in the buffer of stdin
        else:
            src = fd if n else None
        if src is None or not _sleeps(src):
            return read(fd, buf, n)
        yield from _tk.ready(src, f"read({fd})")
        data = _os.read(src, n)
    except OSError as e:
        _lc._set_errno(e.errno or _errno.EIO)
        return -1
    _mem.write_bytes(buf, data)
    return len(data)


def write_gen(fd, buf, n):
    try:
        if not n or fd in (1, 2) and _io.captured() or not _sleeps(fd):
            return write(fd, buf, n)
        done = 0
        while done < n:                 # that much never waits when the pipe is ready
            yield from _tk.ready(fd, f"write({fd})", True)
            done += _os.write(fd, _mem.read_bytes(buf + done, min(n - done, 4096)))
        return n
    except OSError as e:
        _lc._set_errno(e.errno or _errno.EIO)
        return -1


def pclose_gen(f):
    p = _procs.get(f)
    if p is not None:
        _tk.closing(_io.source(f))
        _io.fclose(f)
        yield from _tk.ended(p)
    return pclose(f)


def waitpid_gen(pid, status, options):
    while not options & 1 and _tk.can_wait() and _tk.others():
        r = waitpid(pid, status, options | 1)   # WNOHANG
        if r:
            return r
        yield from _tk.child(pid if not options else 0)
    return waitpid(pid, status, options)


def wait_gen(status):
    return (yield from waitpid_gen(-1, status, 0))


read.gen, write.gen, pclose.gen = read_gen, write_gen, pclose_gen
waitpid.gen, wait.gen = waitpid_gen, wait_gen


def sleep_gen(s):
    yield from _tk.sleep(s)
    return 0


def usleep_gen(us):
    yield from _tk.sleep(us / 1e6)
    return 0


def nanosleep_gen(req, rem):
    sec, nsec = _struct.unpack("<qq", _mem.read_bytes(req, 16))
    if sec < 0 or not 0 <= nsec < 10**9:
        _lc._set_errno(_EINVAL)
        return -1
    yield from _tk.sleep(sec + nsec / 1e9)
    if rem:
        _mem.write_bytes(rem, bytes(16))
    return 0


sleep.gen, usleep.gen, nanosleep.gen = sleep_gen, usleep_gen, nanosleep_gen


@cgen
def sched_yield():
    yield from _tk.thrd_yield()
    return 0


@cfunc
def pthread_create(t, attr, func, arg):
    new = _tk.create(func, arg)
    if new is None:
        return _EAGAIN
    if attr and _mem.u64[attr >> 3] & 1:
        new.detached = True
    _put(t, new.id, 8)
    return 0


@cgen
def pthread_exit(res):
    yield from _tk.thrd_exit(res)


@cgen
def pthread_join(t, res):
    r = yield from _tk.join(t, "pthread_join")
    if res:
        _put(res, r, 8)
    return 0


@cfunc
def pthread_detach(t):
    _tk.detach(t, "pthread_detach")
    return 0


@cfunc
def pthread_self():
    return _tk.thrd_current()


@cfunc
def pthread_equal(a, b):
    return int(a == b)


@cfunc
def pthread_setname_np(t, name):
    """The name is what a trap calls the task."""
    text = _mem.read_cstr(name)
    if len(text) > 15:
        return 34                       # ERANGE
    _tk.task(t, "pthread_setname_np").name = f"task {t} ({_os.fsdecode(text)})"
    return 0


@cfunc
def pthread_attr_init(a):
    _mem.write_bytes(a, _struct.pack("<QQ", 0, 8 << 20))
    return 0


@cfunc
def pthread_attr_destroy(a):
    return 0


@cfunc
def pthread_attr_setdetachstate(a, state):
    if state not in (0, 1):
        return _EINVAL
    _put(a, state, 8)
    return 0


@cfunc
def pthread_attr_getdetachstate(a, state):
    _put(state, _mem.u64[a >> 3], 4)
    return 0


@cfunc
def pthread_attr_setstacksize(a, size):
    """Kept and not used: a stack grows by itself (_more of the generated code)."""
    if size < 16384:
        return _EINVAL
    _put(a + 8, size, 8)
    return 0


@cfunc
def pthread_attr_getstacksize(a, size):
    _put(size, _mem.u64[(a >> 3) + 1], 8)
    return 0


@cfunc
def pthread_mutexattr_init(a):
    _put(a, 0, 4)
    return 0


pthread_condattr_init = pthread_mutexattr_init


@cfunc
def pthread_mutexattr_destroy(a):
    return 0


pthread_condattr_destroy = pthread_mutexattr_destroy


@cfunc
def pthread_mutexattr_settype(a, kind):
    if kind not in (0, 1, 2):
        return _EINVAL
    _put(a, kind, 4)
    return 0


@cfunc
def pthread_mutexattr_gettype(a, kind):
    _put(kind, _mem.i32[a >> 2], 4)
    return 0


@cfunc
def pthread_mutex_init(m, attr):
    _tk.new_mutex(m, _mem.i32[attr >> 2] if attr else 0)
    return 0


@cfunc
def pthread_mutex_destroy(m):
    _tk.destroy_mutex(m, "pthread_mutex_destroy")
    return 0


@cgen
def pthread_mutex_lock(m):
    x = _tk.mutex(m, "pthread_mutex_lock")
    if (yield from _tk.lock(x, "pthread_mutex_lock")) is None:
        return _EDEADLK
    return 0


pthread_mutex_lock.fast = _tk.mtx_lock.fast


@cgen
def pthread_mutex_timedlock(m, t):
    x = _tk.mutex(m, "pthread_mutex_timedlock")
    r = yield from _tk.lock(x, "pthread_mutex_timedlock", _tk.timespec(t))
    return 0 if r else _EDEADLK if r is None else _ETIMEDOUT


@cfunc
def pthread_mutex_trylock(m):
    return 0 if _tk.trylock(_tk.mutex(m, "pthread_mutex_trylock")) else _EBUSY


@cfunc
def pthread_mutex_unlock(m):
    x = _tk.mutex(m, "pthread_mutex_unlock")
    return 0 if _tk.unlock(x, "pthread_mutex_unlock") else _EPERM


@cfunc
def pthread_condattr_setclock(a, clock):
    if clock not in (0, 1):
        return _EINVAL
    _put(a, clock, 4)
    return 0


@cfunc
def pthread_condattr_getclock(a, clock):
    _put(clock, _mem.i32[a >> 2], 4)
    return 0


@cfunc
def pthread_cond_init(c, attr):
    _tk.new_cond(c, bool(attr and _mem.i32[attr >> 2]))
    return 0


@cfunc
def pthread_cond_destroy(c):
    _tk.destroy_cond(c, "pthread_cond_destroy")
    return 0


@cgen
def pthread_cond_wait(c, m):
    yield from _tk.wait(c, m, 0, "pthread_cond_wait")
    return 0


@cgen
def pthread_cond_timedwait(c, m, t):
    return 0 if (yield from _tk.wait(c, m, t, "pthread_cond_timedwait")) else _ETIMEDOUT


@cfunc
def pthread_cond_signal(c):
    _tk.signal(c, "pthread_cond_signal")
    return 0


@cfunc
def pthread_cond_broadcast(c):
    _tk.broadcast(c, "pthread_cond_broadcast")
    return 0


class _RwLock:
    """In line, first come first served; readers next to each other go in together.  Who holds
    it for reading may do so again past a waiting writer."""
    def __init__(self):
        self.writer, self.readers, self.queue = None, {}, _tk.Cond().queue

    def free(self, me, write):
        if write:
            return not (self.writer or self.readers or self.queue)
        return not self.writer and (not self.queue or me in self.readers)

    def take(self, me, write):
        if write:
            self.writer = me
        else:
            self.readers[me] = self.readers.get(me, 0) + 1

    def grant(self):
        while self.queue and not self.writer:
            t, write = self.queue[0]
            if write and self.readers:
                break
            self.queue.popleft()
            self.take(t.id, write)
            _tk.wake(t)


_rw: dict = {}
_barriers: dict = {}
_sems: dict = {}


def _rwlock(p, what):
    x = _rw.get(k := _mem.u64[p >> 3])
    if x is None:
        if k:
            _tk.trap(f"{what}: no lock at {p:#x} (not initialised, or destroyed)")
        x = _tk.number(_rw, p, _RwLock())
    return x


def _rw_lock(p, write, what):
    x, t = _rwlock(p, what), _tk.current()
    if x.writer == t.id or write and t.id in x.readers:
        return _EDEADLK
    if x.free(t.id, write):
        x.take(t.id, write)
    else:
        x.queue.append((t, write))
        yield from _tk.pause(f"the lock at {p:#x}")
    return 0


@cfunc
def pthread_rwlock_init(p, attr):
    _tk.number(_rw, p, _RwLock())
    return 0


@cfunc
def pthread_rwlock_destroy(p):
    x = _rwlock(p, "pthread_rwlock_destroy")
    if x.writer or x.readers or x.queue:
        _tk.trap(f"pthread_rwlock_destroy: the lock at {p:#x} is held")
    del _rw[_mem.u64[p >> 3]]
    _put(p, -1, 8)
    return 0


@cgen
def pthread_rwlock_rdlock(p):
    return (yield from _rw_lock(p, False, "pthread_rwlock_rdlock"))


@cgen
def pthread_rwlock_wrlock(p):
    return (yield from _rw_lock(p, True, "pthread_rwlock_wrlock"))


@cfunc
def pthread_rwlock_tryrdlock(p):
    x, me = _rwlock(p, "pthread_rwlock_tryrdlock"), _tk.thrd_current()
    if not x.free(me, False):
        return _EBUSY
    x.take(me, False)
    return 0


@cfunc
def pthread_rwlock_trywrlock(p):
    x, me = _rwlock(p, "pthread_rwlock_trywrlock"), _tk.thrd_current()
    if not x.free(me, True):
        return _EBUSY
    x.take(me, True)
    return 0


@cfunc
def pthread_rwlock_unlock(p):
    x, me = _rwlock(p, "pthread_rwlock_unlock"), _tk.thrd_current()
    if x.writer == me:
        x.writer = None
    elif me in x.readers:
        x.readers[me] -= 1
        if not x.readers[me]:
            del x.readers[me]
    else:
        _tk.trap(f"pthread_rwlock_unlock: {_tk.current().name} does not hold the lock at {p:#x}")
    x.grant()
    return 0


@cfunc
def pthread_barrier_init(p, attr, n):
    if not n:
        return _EINVAL
    _tk.number(_barriers, p, [n, []])
    return 0


def _barrier(p, what):
    b = _barriers.get(_mem.u64[p >> 3])
    if b is None:
        _tk.trap(f"{what}: no barrier at {p:#x}")
    return b


@cgen
def pthread_barrier_wait(p):
    b = _barrier(p, "pthread_barrier_wait")
    if len(b[1]) + 1 == b[0]:
        q, b[1] = b[1], []
        for t in q:
            _tk.wake(t)
        return -1                       # PTHREAD_BARRIER_SERIAL_THREAD
    b[1].append(_tk.current())
    yield from _tk.pause(f"the barrier at {p:#x}")
    return 0


@cfunc
def pthread_barrier_destroy(p):
    if _barrier(p, "pthread_barrier_destroy")[1]:
        _tk.trap(f"pthread_barrier_destroy: tasks wait at the barrier at {p:#x}")
    del _barriers[_mem.u64[p >> 3]]
    _put(p, -1, 8)
    return 0


# a spin lock: free 0, held: the task

@cfunc
def pthread_spin_init(p, shared):
    _put(p, 0, 4)
    return 0


@cfunc
def pthread_spin_destroy(p):
    return 0


@cgen
def pthread_spin_lock(p):
    k, me = p >> 2, _tk.thrd_current()
    if _mem.i32[k] == me:
        _tk.trap(f"pthread_spin_lock: {_tk.current().name} already holds the lock at {p:#x}")
    while _mem.i32[k]:
        yield from _tk.thrd_yield()
    _mem.i32[k] = me
    return 0


@cfunc
def pthread_spin_trylock(p):
    if _mem.i32[p >> 2]:
        return _EBUSY
    _mem.i32[p >> 2] = _tk.thrd_current()
    return 0


@cfunc
def pthread_spin_unlock(p):
    if _mem.i32[p >> 2] != _tk.thrd_current():
        _tk.trap(f"pthread_spin_unlock: {_tk.current().name} does not hold the lock at {p:#x}")
    _mem.i32[p >> 2] = 0
    return 0


@cgen
def pthread_once(once, f):
    yield from _tk.call_once(once, f)
    return 0


@cfunc
def pthread_key_create(key, drop):
    return _tk.tss_create(key, drop)


@cfunc
def pthread_key_delete(key):
    _tk.tss_delete(key)
    return 0


@cfunc
def pthread_getspecific(key):
    return _tk.tss_get(key)


@cfunc
def pthread_setspecific(key, val):
    return _tk.tss_set(key, val)


# semaphores: the value is in memory, who waits is here

def _sem(p, what):
    q = _sems.get(_mem.u32[(p >> 2) + 1])
    if q is None:
        _tk.trap(f"{what}: no semaphore at {p:#x} (sem_init was not called)")
    return q


@cfunc
def sem_init(p, shared, value):
    if shared or value > 0x7FFFFFFF:
        _lc._set_errno(_EINVAL if not shared else _ENOTSUP)
        return -1
    k = len(_sems) + 1
    _sems[k] = _tk.Cond().queue
    _mem.u32[p >> 2], _mem.u32[(p >> 2) + 1] = value, k
    return 0


@cfunc
def sem_destroy(p):
    if _sem(p, "sem_destroy"):
        _tk.trap(f"sem_destroy: tasks wait for the semaphore at {p:#x}")
    _mem.u32[(p >> 2) + 1] = 0
    return 0


def _sem_wait(p, until, what):
    q, k = _sem(p, what), p >> 2
    if _mem.u32[k]:
        _mem.u32[k] -= 1
        return 0
    q.append(_tk.current())
    if (yield from _tk.pause(f"the semaphore at {p:#x}", until, q)):
        return 0                        # sem_post gave it to this task
    _lc._set_errno(_ETIMEDOUT)
    return -1


@cgen
def sem_wait(p):
    return (yield from _sem_wait(p, None, "sem_wait"))


@cgen
def sem_timedwait(p, t):
    return (yield from _sem_wait(p, _tk.timespec(t), "sem_timedwait"))


@cfunc
def sem_trywait(p):
    _sem(p, "sem_trywait")
    if not _mem.u32[p >> 2]:
        _lc._set_errno(_EAGAIN)
        return -1
    _mem.u32[p >> 2] -= 1
    return 0


@cfunc
def sem_post(p):
    q = _sem(p, "sem_post")
    if q:
        _tk.wake(q.popleft())
    else:
        _mem.u32[p >> 2] += 1
    return 0


@cfunc
def sem_getvalue(p, value):
    _put(value, _mem.u32[p >> 2], 4)
    return 0


# ---------------------------------------------------------------- variables, getopt

VARS = {"optarg": 0, "optind": 1, "opterr": 1, "optopt": 63}      # 8 bytes each, read by tools/pycabi.py


def vars_at(base):
    """The linker has put VARS at base: V.optind is the address of optind."""
    for i, n in enumerate(VARS):
        setattr(V, n, base + 8 * i)


class V:
    """Addresses of the variables."""


def _get(p, n=4):
    return int.from_bytes(_mem.read_bytes(p, n), "little")


class _Options:
    """What getopt remembers from call to call.  As in glibc, what is no option goes behind the
    options in its order, unless the string of options begins with + or -."""
    started = False
    rest = 0                            # what is left of a cluster like -abc
    first = last = 1                    # argv[first:last]: passed over, no options
    wrong = 0                           # optopt

    def next(self, argc, argv, spec, longs, index, only):
        def arg(i):
            return _get(argv + 8 * i, 8)

        def text(i):
            return _mem.read_cstr(arg(i))

        def plain(i):
            s = text(i)
            return s[:1] != b"-" or s == b"-"

        def leave(r, i):
            _put(V.optind, i)
            _put(V.optopt, self.wrong)
            return r

        def behind(i):                  # argv[first:last] and argv[last:i] change places
            a, b = self.first, self.last
            if a == b:
                self.first = i
            elif b != i:
                _mem.write_bytes(argv + 8 * a, _mem.read_bytes(argv + 8 * b, 8 * (i - b))
                                 + _mem.read_bytes(argv + 8 * a, 8 * (b - a)))
                self.first = a + i - b
            self.last = i

        i, order = _get(V.optind), spec[:1]
        if argc < 1:
            return -1
        _put(V.optarg, 0, 8)
        if i == 0 or not self.started:
            i = i or 1
            self.started, self.rest, self.first, self.last = True, 0, i, i
        if order in (b"+", b"-"):
            spec = spec[1:]
        elif "POSIXLY_CORRECT" in _os.environ:
            order = b"+"
        say = _get(V.opterr) and spec[:1] != b":"

        def bad(message, wrong, i, r=63):
            if say:
                _io.write_stderr(text(0) + b": " + message + b"\n")
            self.wrong = wrong
            return leave(r, i)

        if not self.rest:
            self.first, self.last = min(self.first, i), min(self.last, i)
            if order not in (b"+", b"-"):
                behind(i)
                while i < argc and plain(i):
                    i += 1
                self.last = i
            if i < argc and text(i) == b"--":
                behind(i + 1)
                self.last = i = argc
            if i >= argc:
                return leave(-1, self.first if self.first != self.last else i)
            if plain(i):
                if order == b"+":
                    return leave(-1, i)
                _put(V.optarg, arg(i), 8)
                return leave(1, i + 1)
            s = text(i)
            if longs and (s[1:2] == b"-" or only and (len(s) > 2 or s[1:2] not in spec)):
                r = self.long(argc, arg, i, spec, longs, index, only, bad, leave)
                if r is not None:
                    return r
            self.rest = arg(i) + 1
        c = _mem.read_bytes(self.rest, 1)
        char = c[0] - 256 if c[0] > 127 else c[0]
        self.rest += 1
        k = spec.find(c) if c not in b":;" else -1
        if not _get(self.rest, 1):
            self.rest, i = 0, i + 1
        if k < 0:
            return bad(b"invalid option -- '" + c + b"'", char, i)
        if spec[k + 1:k + 2] == b":":
            rest, self.rest = self.rest, 0
            if rest:
                _put(V.optarg, rest, 8)
                i += 1
            elif spec[k + 2:k + 3] != b":":
                if i >= argc:
                    return bad(b"option requires an argument -- '" + c + b"'", char, i,
                               58 if spec[:1] == b":" else 63)
                _put(V.optarg, arg(i), 8)
                i += 1
        return leave(char, i)

    def long(self, argc, arg, i, spec, longs, index, only, bad, leave):
        """The option argv[i] by its name or by a beginning of it; None: it is a short one."""
        s = _mem.read_cstr(arg(i))
        dash = b"--" if s[1:2] == b"-" else b"-"
        given = s[len(dash):]
        want, eq, _ = given.partition(b"=")
        table, p = [], longs
        while name := _get(p, 8):
            table.append((_mem.read_cstr(name), _get(p + 8), _get(p + 16, 8), _get(p + 24)))
            p += 32
        found = [k for k, o in enumerate(table) if o[0] == want][:1]
        if not found:
            found = [k for k, o in enumerate(table) if o[0].startswith(want)]
            found = [k for n, k in enumerate(found) if not n or only or table[k][1:] != table[found[0]][1:]]
        if len(found) > 1:
            return bad(b"option '" + dash + given + b"' is ambiguous; possibilities:"
                       + b"".join(b" '" + dash + table[k][0] + b"'" for k in found), 0, i + 1)
        if not found:
            if only and dash == b"-" and given[:1] in spec:
                return None
            return bad(b"unrecognized option '" + dash + given + b"'", 0, i + 1)
        name, has, flag, val = table[found[0]]
        full = b"option '" + dash + name + b"' "
        i += 1
        if eq:
            if not has:
                return bad(full + b"doesn't allow an argument", val, i)
            _put(V.optarg, arg(i - 1) + len(dash) + len(want) + 1, 8)
        elif has == 1:
            if i >= argc:
                return bad(full + b"requires an argument", val, i, 58 if spec[:1] == b":" else 63)
            _put(V.optarg, arg(i), 8)
            i += 1
        if index:
            _put(index, found[0])
        if flag:
            _put(flag, val)
            val = 0
        return leave(val - (val >> 31 << 32), i)


_options = _Options()


@cfunc
def getopt(argc, argv, spec):
    return _options.next(argc, argv, _mem.read_cstr(spec), 0, 0, False)


@cfunc
def getopt_long(argc, argv, spec, longs, index):
    return _options.next(argc, argv, _mem.read_cstr(spec), longs, index, False)


@cfunc
def getopt_long_only(argc, argv, spec, longs, index):
    return _options.next(argc, argv, _mem.read_cstr(spec), longs, index, True)


# ---------------------------------------------------------------- <regex.h>: the engine is regex.py

_regexes: dict = {}                     # the number in regex_t -> what regcomp was given


@cfunc
def regcomp(preg, pattern, cflags):
    src = _mem.read_cstr(pattern)
    try:
        r = _rx.compile(src, cflags & 0xFFFFFFFF)
    except _rx.Error as e:
        return e.code
    n = max(_regexes, default=0) + 1
    _regexes[n] = src, cflags & 0xFFFFFFFF
    _mem.write_bytes(preg, bytes(64))
    _put(preg, n, 8)
    _put(preg + 48, r.groups, 8)
    return 0


@cfunc
def regexec(preg, text, nmatch, pmatch, eflags):
    what = _regexes.get(_get(preg, 8))
    if what is None:
        raise SystemExit("regexec: this regex_t has no expression: not compiled, or freed (UB)")
    begin = 0
    if eflags & _rx.STARTEND:
        begin, end = _get(pmatch), _get(pmatch + 4)
        s = _mem.read_bytes(text, end)
    else:
        s = _mem.read_cstr(text)
    if what[1] & _rx.NOSUB:
        nmatch = 0
    m = _rx.compile(*what).search(s, eflags & 3, nmatch > 1, begin)
    if m is None:
        return _rx.NOMATCH
    if nmatch:
        m = m[:nmatch] + [(-1, -1)] * (nmatch - len(m))
        _mem.write_bytes(pmatch, _struct.pack(f"<{2 * nmatch}i", *(x for g in m for x in g)))
    return 0


@cfunc
def regfree(preg):
    _regexes.pop(_get(preg, 8), None)
    _put(preg, 0, 8)


@cfunc
def regerror(code, preg, buf, size):
    s = _rx.MESSAGES[code].encode() + b"\0" if 0 <= code < len(_rx.MESSAGES) else b"Unknown error\0"
    if size:
        _mem.write_bytes(buf, s if len(s) <= size else s[:size - 1] + b"\0")
    return len(s)



__all__ = [_n for _n, _f in list(globals().items()) if hasattr(_f, "__cfunc__")] + [
    _n for _n in list(globals()) if _n.endswith("_gen")] + ["vars_at"]
