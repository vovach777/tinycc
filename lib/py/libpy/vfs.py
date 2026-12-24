"""Read-only files in memory under /__pyz__/ (docs/PYGEN.md, section 3).

A packed program (tools/pack_pyz.py) mounts the files of its archive here; C code opens
them like any other file: open, read, lseek, close, fopen, fdopen, access, realpath.
Nothing is unpacked to the disk."""

import errno
import io
import os
import posixpath

ROOT = "/__pyz__"
_files = {}             # absolute path -> bytes
_fds = {}               # descriptor -> BytesIO
_FD0 = 1 << 20          # above the descriptors of the system


def mount(files):
    """files: path relative to ROOT -> bytes."""
    for name, data in files.items():
        _files[posixpath.normpath(f"{ROOT}/{name}")] = data


def owns(path):
    return bool(_files) and (path == ROOT or path.startswith(ROOT + "/"))


def _error(code, path):
    return OSError(code, os.strerror(code), path)


def stream(path, write=False):
    p = posixpath.normpath(path)
    if write:
        raise _error(errno.EROFS, path)
    if p in _files:
        return io.BytesIO(_files[p])
    raise _error(errno.EISDIR if isdir(p) else errno.ENOENT, path)


def isdir(path):
    p = posixpath.normpath(path)
    return p == ROOT or any(f.startswith(p + "/") for f in _files)


def exists(path):
    return posixpath.normpath(path) in _files or isdir(path)


def size(path):
    """Of a file; None for a directory."""
    p = posixpath.normpath(path)
    if p in _files:
        return len(_files[p])
    if isdir(p):
        return None
    raise _error(errno.ENOENT, path)


def open_fd(path, flags):
    fh = stream(path, flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
    fd = _FD0
    while fd in _fds:
        fd += 1
    _fds[fd] = fh
    return fd


def fd_stream(fd):
    return _fds.get(fd)


def close_fd(fd):
    return _fds.pop(fd, None)
