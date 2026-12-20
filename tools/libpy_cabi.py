"""libpy C library layer for the py313-cpython-libpy target (ASTIR).

Thin libc over the LibPy runtime. CPython is the "kernel"; LibPy (`crt0._lrt`:
memory, heap, stdio, libc, libm) helps it; this module is the C ABI on top.

Every exported C function is a plain Python `def` marked `@_crt0.cfunc`:
  * the Python name IS the C symbol;
  * `tools/py2o.py` reads the decorators statically (AST) and exports exactly
    these functions as STT_FUNC symbols, so `astir-tcc -shared` / `tcc_ar.py`
    turn this file into libpy.so / libpy.a with no C and no __asm__;
  * `@cfunc(pure=..., const=..., mode=...)` metadata is there for a materializer
    that may inline bodies at call sites later.

ABI (as emitted by astir-tcc): arguments arrive as Python int/float already
converted to the prototype types; pointers are int addresses into `builtin_mem`;
variadic arguments arrive as `*_va`; the caller converts the return value
(i32()/i64()/f32()), so bodies return plain Python values.

Private helpers use the `_libpy_` prefix: when this module is statically
linked, it shares one namespace with the program.
"""

_libpy_rt = _crt0._lrt
if _libpy_rt is None:
    raise ImportError("libpy: LibPy runtime is not importable (crt0._lrt is None); "
                      "put the libpy package on PYTHONPATH")
_libpy_heap = _libpy_rt.heap
_libpy_io = _libpy_rt.stdio
_libpy_lc = _libpy_rt.libc
_libpy_lm = _libpy_rt.libm


def __elf_fini__():
    _libpy_io.flush_out()
    _libpy_io.close_files()


@_crt0.cfunc
def malloc(n):
    return _libpy_heap.malloc(n)


@_crt0.cfunc
def free(p):
    _libpy_heap.free(p)


@_crt0.cfunc
def calloc(nmemb, size):
    return _libpy_heap.calloc(nmemb, size)


@_crt0.cfunc
def realloc(p, n):
    return _libpy_heap.realloc(p, n)


@_crt0.cfunc
def printf(fmt, *_va):
    return _libpy_io.printf(fmt, *_va)


@_crt0.cfunc
def fprintf(stream, fmt, *_va):
    return _libpy_io.fprintf(stream, fmt, *_va)


@_crt0.cfunc
def sprintf(dst, fmt, *_va):
    return _libpy_io.sprintf(dst, fmt, *_va)


@_crt0.cfunc
def snprintf(dst, n, fmt, *_va):
    return _libpy_io.snprintf(dst, n, fmt, *_va)


@_crt0.cfunc
def vprintf(fmt, ap):
    return _libpy_io.vprintf(fmt, ap)


@_crt0.cfunc
def vfprintf(stream, fmt, ap):
    return _libpy_io.vfprintf(stream, fmt, ap)


@_crt0.cfunc
def vsprintf(dst, fmt, ap):
    return _libpy_io.vsprintf(dst, fmt, ap)


@_crt0.cfunc
def vsnprintf(dst, n, fmt, ap):
    return _libpy_io.vsnprintf(dst, n, fmt, ap)


@_crt0.cfunc
def putchar(c):
    return _libpy_io.putchar(c)


@_crt0.cfunc
def puts(s):
    return _libpy_io.puts(s)


@_crt0.cfunc
def fflush(stream):
    return _libpy_io.fflush(stream)


@_crt0.cfunc
def fopen(path, mode):
    return _libpy_io.fopen(path, mode)


@_crt0.cfunc
def fclose(fp):
    return _libpy_io.fclose(fp)


@_crt0.cfunc
def fgetc(fp):
    return _libpy_io.fgetc(fp)


@_crt0.cfunc
def getc(fp):
    return _libpy_io.fgetc(fp)


@_crt0.cfunc
def fgets(s, size, fp):
    return _libpy_io.fgets(s, size, fp)


@_crt0.cfunc
def fread(ptr, sz, nmemb, fp):
    return _libpy_io.fread(ptr, sz, nmemb, fp)


@_crt0.cfunc
def fwrite(ptr, sz, nmemb, fp):
    return _libpy_io.fwrite(ptr, sz, nmemb, fp)


@_crt0.cfunc
def memcpy(dst, src, n):
    builtin_mem[dst:dst + n] = builtin_mem[src:src + n]
    return dst


@_crt0.cfunc
def memmove(dst, src, n):
    return _libpy_lc.memmove(dst, src, n)


@_crt0.cfunc
def memset(dst, c, n):
    builtin_mem[dst:dst + n] = bytes((c & 0xFF,)) * n
    return dst


@_crt0.cfunc(pure=True)
def memcmp(a, b, n):
    return _libpy_lc.memcmp(a, b, n)


@_crt0.cfunc(pure=True)
def strlen(s):
    return builtin_mem.find(b'\x00', s) - s


@_crt0.cfunc(pure=True)
def strcmp(a, b):
    sa = bytes(builtin_mem[a:builtin_mem.find(b'\x00', a)])
    sb = bytes(builtin_mem[b:builtin_mem.find(b'\x00', b)])
    return 0 if sa == sb else (-1 if sa < sb else 1)


@_crt0.cfunc
def strcpy(dst, src):
    return _libpy_lc.strcpy(dst, src)


@_crt0.cfunc
def strncpy(dst, src, n):
    return _libpy_lc.strncpy(dst, src, n)


@_crt0.cfunc
def strcat(dst, src):
    return _libpy_lc.strcat(dst, src)


@_crt0.cfunc
def strncat(dst, src, n):
    e = builtin_mem.find(b'\x00', dst)
    t = bytes(builtin_mem[src:builtin_mem.find(b'\x00', src)])[:n]
    builtin_mem[e:e + len(t) + 1] = t + b'\x00'
    return dst


@_crt0.cfunc(pure=True)
def strncmp(a, b, n):
    sa = bytes(builtin_mem[a:builtin_mem.find(b'\x00', a)])[:n]
    sb = bytes(builtin_mem[b:builtin_mem.find(b'\x00', b)])[:n]
    return 0 if sa == sb else (-1 if sa < sb else 1)


@_crt0.cfunc(pure=True)
def strchr(s, c):
    i = builtin_mem.find(bytes((c & 0xFF,)), s, builtin_mem.find(b'\x00', s) + 1)
    return i if i >= 0 else 0


@_crt0.cfunc(pure=True)
def strrchr(s, c):
    return _libpy_lc.strrchr(s, c)


@_crt0.cfunc(pure=True)
def strstr(hay, ndl):
    nb = bytes(builtin_mem[ndl:builtin_mem.find(b'\x00', ndl)])
    if not nb:
        return hay
    i = builtin_mem.find(nb, hay, builtin_mem.find(b'\x00', hay))
    return i if i >= 0 else 0


@_crt0.cfunc
def atoi(s):
    return _libpy_lc.strtol(s, 0, 10)


@_crt0.cfunc(const=True)
def abs(x):
    return -x if x < 0 else x


@_crt0.cfunc
def open(path, flags, *_va):
    return _libpy_lc.open(path, flags, _va[0] if _va else 0o666)


@_crt0.cfunc
def close(fd):
    return _libpy_lc.close(fd)


@_crt0.cfunc
def read(fd, buf, n):
    return _libpy_lc.read(fd, buf, n)


@_crt0.cfunc
def write(fd, buf, n):
    return _libpy_lc.write(fd, buf, n)


@_crt0.cfunc
def sqrt(x):
    return _libpy_lm.sqrt(x)


@_crt0.cfunc
def sin(x):
    return _libpy_lm.sin(x)


@_crt0.cfunc
def cos(x):
    return _libpy_lm.cos(x)


@_crt0.cfunc
def tan(x):
    return _libpy_lm.tan(x)


@_crt0.cfunc
def exp(x):
    return _libpy_lm.exp(x)


@_crt0.cfunc
def log(x):
    return _libpy_lm.log(x)


@_crt0.cfunc
def floor(x):
    return _libpy_lm.floor(x)


@_crt0.cfunc
def ceil(x):
    return _libpy_lm.ceil(x)


@_crt0.cfunc
def fabs(x):
    return _libpy_lm.fabs(x)


@_crt0.cfunc
def round(x):
    return _libpy_lm.round(x)


@_crt0.cfunc
def pow(x, y):
    return _libpy_lm.pow(x, y)


@_crt0.cfunc
def fmod(x, y):
    return _libpy_lm.fmod(x, y)


@_crt0.cfunc
def atan2(y, x):
    return _libpy_lm.atan2(y, x)


@_crt0.cfunc
def hypot(x, y):
    return _libpy_lm.hypot(x, y)


@_crt0.cfunc
def ldexp(x, e):
    return _libpy_lm.ldexp(x, e)


@_crt0.cfunc
def ldexpl(x, e):
    return _libpy_lm.ldexpl(x, e)


@_crt0.cfunc
def fdopen(fd, mode):
    return _libpy_io.fdopen(fd, mode)


@_crt0.cfunc
def fputc(c, fp):
    return _libpy_io.fputc(c, fp)


@_crt0.cfunc
def putc(c, fp):
    return _libpy_io.fputc(c, fp)


@_crt0.cfunc
def fputs(s, fp):
    return _libpy_io.fputs(s, fp)


@_crt0.cfunc
def fseek(fp, off, whence):
    return _libpy_io.fseek(fp, off, whence)


@_crt0.cfunc
def ftell(fp):
    return _libpy_io.ftell(fp)


@_crt0.cfunc
def ungetc(c, fp):
    return _libpy_io.ungetc(c, fp)


@_crt0.cfunc
def rewind(fp):
    _libpy_io.rewind(fp)


@_crt0.cfunc
def feof(fp):
    return _libpy_io.feof(fp)


@_crt0.cfunc
def ferror(fp):
    return _libpy_io.ferror(fp)


@_crt0.cfunc
def clearerr(fp):
    _libpy_io.clearerr(fp)


@_crt0.cfunc
def __errno_location():
    return _libpy_lc.errno_location()


@_crt0.cfunc
def strerror(errnum):
    return _libpy_lc.strerror(errnum)


@_crt0.cfunc
def lseek(fd, off, whence):
    return _libpy_lc.lseek(fd, off, whence)


@_crt0.cfunc
def remove(path):
    return _libpy_lc.remove(path)


@_crt0.cfunc
def unlink(path):
    return _libpy_lc.unlink(path)


@_crt0.cfunc
def getcwd(buf, sz):
    return _libpy_lc.getcwd(buf, sz)


@_crt0.cfunc
def realpath(path, resolved):
    return _libpy_lc.realpath(path, resolved)


@_crt0.cfunc
def getenv(name):
    return _libpy_lc.getenv(name)


@_crt0.cfunc(pure=True)
def strpbrk(s, accept):
    return _libpy_lc.strpbrk(s, accept)


@_crt0.cfunc(pure=True)
def memchr(s, c, n):
    return _libpy_lc.memchr(s, c, n)


@_crt0.cfunc
def strtol(s, endp, base):
    return _libpy_lc.strtol(s, endp, base)


@_crt0.cfunc
def strtoul(s, endp, base):
    return _libpy_lc.strtoul(s, endp, base)


@_crt0.cfunc
def strtoull(s, endp, base):
    return _libpy_lc.strtoull(s, endp, base)


@_crt0.cfunc
def strtod(s, endp):
    return _libpy_lc.strtod(s, endp)


@_crt0.cfunc
def strtof(s, endp):
    return _libpy_lc.strtof(s, endp)


@_crt0.cfunc
def strtold(s, endp):
    return _libpy_lc.strtold(s, endp)


@_crt0.cfunc
def time(tloc):
    return _libpy_lc.time(tloc)


@_crt0.cfunc
def gettimeofday(tv, tz):
    return _libpy_lc.gettimeofday(tv, tz)


@_crt0.cfunc
def localtime(tptr):
    return _libpy_lc.localtime(tptr)


@_crt0.cfunc
def qsort(base, nmemb, size, cmp):
    _libpy_lc.qsort(base, nmemb, size, lambda a, b: _fn_call(cmp, a, b))


@_crt0.cfunc
def setjmp(buf):
    # setjmp/longjmp are lowered structurally by the compiler; a call that reaches
    # the library is the plain "first return" of setjmp.
    return 0


@_crt0.cfunc
def longjmp(buf, val):
    _libpy_lc.longjmp(buf, val)


@_crt0.cfunc
def exit(code):
    _libpy_io.flush_out()
    raise SystemExit(code & 0xFF)


@_crt0.cfunc
def __cpyast_assert_fail(file, line, expr):
    f = bytes(builtin_mem[file:builtin_mem.find(b'\x00', file)]).decode('latin1')
    e = bytes(builtin_mem[expr:builtin_mem.find(b'\x00', expr)]).decode('latin1')
    __import__('sys').stderr.write('Assertion failed: ' + e + ' at ' + f + ':' + str(line) + '\n')
    raise SystemExit(1)


@_crt0.cfunc
def access(path, mode):
    return _libpy_lc.access(path, mode)


@_crt0.cfunc
def readlink(path, buf, bufsiz):
    return _libpy_lc.readlink(path, buf, bufsiz)


@_crt0.cfunc
def sscanf(src, fmt, *_va):
    return _libpy_lc.sscanf(src, fmt, *_va)


@_crt0.cfunc
def execvp(file, argv):
    return _libpy_lc.execvp(file, argv)


@_crt0.cfunc
def __fixunsdfdi(x):
    return int(x) & 0xFFFFFFFFFFFFFFFF
