#!/usr/bin/env python3
"""Port LibPy to a pure-C translation unit using __asm__(python) and compile it
directly with `./astir-tcc` (NO py2o.py required!) into standard ELF64 `.o` (.astir)
and `.so` (ET_DYN, .dynsym + .dynamic + .pycode).

How it works:
  1. Embeds `libpy/{alloc,stdio,libc,libm,process}.py` in an isolated `_libpy_ns`
     dict via top-level `__asm__(...)` so internal Python builtins (`open`, `format`,
     `pow`, `round`) never collide with exported C symbols.
  2. Mounts `ProcessRuntime` + `TLSFHeap` on top of the loader's single
     single process-wide LibPy `FlatMemory` (`crt0.M` / `crt0._heap`).
  3. Emits typed C wrapper functions (`malloc`, `free`, `calloc`, `realloc`, `putchar`,
     `puts`, `memcpy`, `memset`, `strlen`, `strcmp`, `sqrt`, `sin`, `cos`, `pow`,
     `floor`, `ceil`, `fabs`, `round`, `open`, `close`, ...) whose bodies are
     1-line GCC extended `__asm__(...)` calls into `_libpy_rt`.
  4. Compiles `libpy_c.c` via `./astir-tcc -c` -> `libpy_c.o` (pure `.astir` IR)
     and `./astir-tcc -shared` -> `libpy_c.so` (standard ELF64 ET_DYN).
"""

import base64
import re
import shutil
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
TINYCC_DIR = TOOLS_DIR.parent

REL_IMPORT_RE = re.compile(r"^\s*from\s+\.[A-Za-z0-9_]*\s+import\b.*$")
FUTURE_IMPORT_RE = re.compile(r"^\s*from\s+__future__\s+import\b.*$")


def strip_package_imports(src: str) -> str:
    return "\n".join(
        line
        for line in src.splitlines()
        if not (REL_IMPORT_RE.match(line) or FUTURE_IMPORT_RE.match(line))
    ) + "\n"


# Typed C ABI wrappers compiled directly by astir-tcc using __asm__(python).
# Every function becomes a real STT_FUNC / STB_GLOBAL entry in ELF64 .dynsym.
C_WRAPPERS = r"""
/* --- Allocator (TLSFHeap on LibPy FlatMemory) --- */
long malloc(long n) {
    long r;
    __asm__("%0 = _libpy_rt.heap.malloc(%1)" : "=r"(r) : "r"(n));
    return r;
}
void free(long p) {
    __asm__("_libpy_rt.heap.free(%0)" : : "r"(p));
}
long calloc(long nmemb, long size) {
    long r;
    __asm__("%0 = _libpy_rt.heap.calloc(%1, %2)" : "=r"(r) : "r"(nmemb), "r"(size));
    return r;
}
long realloc(long p, long n) {
    long r;
    __asm__("%0 = _libpy_rt.heap.realloc(%1, %2)" : "=r"(r) : "r"(p), "r"(n));
    return r;
}

/* --- Stdio --- */
int printf(long fmt, ...) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.printf(%1, *_va)" : "=r"(r) : "r"(fmt));
    return r;
}
int fprintf(long stream, long fmt, ...) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.fprintf(%1, %2, *_va)" : "=r"(r) : "r"(stream), "r"(fmt));
    return r;
}
int sprintf(long dst, long fmt, ...) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.sprintf(%1, %2, *_va)" : "=r"(r) : "r"(dst), "r"(fmt));
    return r;
}
int snprintf(long dst, long n, long fmt, ...) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.snprintf(%1, %2, %3, *_va)" : "=r"(r) : "r"(dst), "r"(n), "r"(fmt));
    return r;
}
int vprintf(long fmt, long ap) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.vprintf(%1, %2)" : "=r"(r) : "r"(fmt), "r"(ap));
    return r;
}
int vfprintf(long stream, long fmt, long ap) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.vfprintf(%1, %2, %3)" : "=r"(r) : "r"(stream), "r"(fmt), "r"(ap));
    return r;
}
int vsprintf(long dst, long fmt, long ap) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.vsprintf(%1, %2, %3)" : "=r"(r) : "r"(dst), "r"(fmt), "r"(ap));
    return r;
}
int vsnprintf(long dst, long n, long fmt, long ap) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.vsnprintf(%1, %2, %3, %4)" : "=r"(r) : "r"(dst), "r"(n), "r"(fmt), "r"(ap));
    return r;
}
int putchar(int c) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.putchar(%1)" : "=r"(r) : "r"(c));
    return r;
}
int puts(long s) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.puts(%1)" : "=r"(r) : "r"(s));
    return r;
}
int fflush(long stream) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.fflush(%1)" : "=r"(r) : "r"(stream));
    return r;
}
long fopen(long path, long mode) {
    long r;
    __asm__("%0 = _libpy_rt.stdio.fopen(%1, %2)" : "=r"(r) : "r"(path), "r"(mode));
    return r;
}
int fclose(long fp) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.fclose(%1)" : "=r"(r) : "r"(fp));
    return r;
}
int fgetc(long fp) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.fgetc(%1)" : "=r"(r) : "r"(fp));
    return r;
}
int getc(long fp) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.fgetc(%1)" : "=r"(r) : "r"(fp));
    return r;
}
long fgets(long s, int size, long fp) {
    long r;
    __asm__("%0 = _libpy_rt.stdio.fgets(%1, %2, %3)" : "=r"(r) : "r"(s), "r"(size), "r"(fp));
    return r;
}
long fread(long ptr, long sz, long nmemb, long fp) {
    long r;
    __asm__("%0 = _libpy_rt.stdio.fread(%1, %2, %3, %4)" : "=r"(r) : "r"(ptr), "r"(sz), "r"(nmemb), "r"(fp));
    return r;
}
long fwrite(long ptr, long sz, long nmemb, long fp) {
    long r;
    __asm__("%0 = _libpy_rt.stdio.fwrite(%1, %2, %3, %4)" : "=r"(r) : "r"(ptr), "r"(sz), "r"(nmemb), "r"(fp));
    return r;
}

/* --- Libc memory & strings (direct builtin_mem __asm__ + _libpy_rt.libc) --- */
long memcpy(long dst, long src, long n) {
    __asm__("builtin_mem[%0:%0+%2] = builtin_mem[%1:%1+%2]" : : "r"(dst), "r"(src), "r"(n));
    return dst;
}
long memmove(long dst, long src, long n) {
    long r;
    __asm__("%0 = _libpy_rt.libc.memmove(%1, %2, %3)" : "=r"(r) : "r"(dst), "r"(src), "r"(n));
    return r;
}
long memset(long dst, int c, long n) {
    __asm__("builtin_mem[%0:%0+%2] = bytes([int(%1) & 0xFF]) * int(%2)" : : "r"(dst), "r"(c), "r"(n));
    return dst;
}
int memcmp(long a, long b, long n) {
    int r;
    __asm__("%0 = _libpy_rt.libc.memcmp(%1, %2, %3)" : "=r"(r) : "r"(a), "r"(b), "r"(n));
    return r;
}
long strlen(long s) {
    long r;
    __asm__("%0 = builtin_mem.find(b'\\x00', %1) - %1" : "=r"(r) : "r"(s));
    return r;
}
int strcmp(long a, long b) {
    int r;
    __asm__(
        "_ea = builtin_mem.find(b'\\x00', %1); _eb = builtin_mem.find(b'\\x00', %2)\n"
        "_sa = bytes(builtin_mem[%1:_ea]); _sb = bytes(builtin_mem[%2:_eb])\n"
        "%0 = (0 if _sa == _sb else (-1 if _sa < _sb else 1))"
        : "=r"(r) : "r"(a), "r"(b)
    );
    return r;
}
long strcpy(long dst, long src) {
    long r;
    __asm__("%0 = _libpy_rt.libc.strcpy(%1, %2)" : "=r"(r) : "r"(dst), "r"(src));
    return r;
}
long strncpy(long dst, long src, long n) {
    long r;
    __asm__("%0 = _libpy_rt.libc.strncpy(%1, %2, %3)" : "=r"(r) : "r"(dst), "r"(src), "r"(n));
    return r;
}
long strcat(long dst, long src) {
    long r;
    __asm__("%0 = _libpy_rt.libc.strcat(%1, %2)" : "=r"(r) : "r"(dst), "r"(src));
    return r;
}
long strncat(long dst, long src, long n) {
    long r;
    __asm__(
        "_e = builtin_mem.find(b'\\x00', %1); _s = builtin_mem.find(b'\\x00', %2); "
        "_b = bytes(builtin_mem[%2:_s])[:%3]; "
        "builtin_mem[_e:_e+len(_b)+1] = _b + b'\\x00'; %0 = %1"
        : "=r"(r) : "r"(dst), "r"(src), "r"(n)
    );
    return r;
}
int strncmp(long a, long b, long n) {
    int r;
    __asm__(
        "_ea = builtin_mem.find(b'\\x00', %1); _eb = builtin_mem.find(b'\\x00', %2); "
        "_sa = bytes(builtin_mem[%1:_ea])[:%3]; _sb = bytes(builtin_mem[%2:_eb])[:%3]; "
        "%0 = (0 if _sa == _sb else (-1 if _sa < _sb else 1))"
        : "=r"(r) : "r"(a), "r"(b), "r"(n)
    );
    return r;
}
long strchr(long s, int c) {
    long r;
    __asm__(
        "_e = builtin_mem.find(b'\\x00', %1); _ch = %2 & 0xff; "
        "_i = builtin_mem.find(bytes([_ch]), %1, _e + 1); "
        "%0 = (_i if _i >= 0 else 0)"
        : "=r"(r) : "r"(s), "r"(c)
    );
    return r;
}
long strrchr(long s, int c) {
    long r;
    __asm__("%0 = _libpy_rt.libc.strrchr(%1, %2)" : "=r"(r) : "r"(s), "r"(c));
    return r;
}
long strstr(long hay, long ndl) {
    long r;
    __asm__(
        "_eh = builtin_mem.find(b'\\x00', %1); _en = builtin_mem.find(b'\\x00', %2); "
        "_nb = bytes(builtin_mem[%2:_en]); "
        "_i = builtin_mem.find(_nb, %1, _eh); "
        "%0 = (%1 if not _nb else (_i if _i >= 0 else 0))"
        : "=r"(r) : "r"(hay), "r"(ndl)
    );
    return r;
}
int atoi(long s) {
    int r;
    __asm__("_e = builtin_mem.find(b'\\x00', %1); %0 = int(bytes(builtin_mem[%1:_e]).strip().split()[0])" : "=r"(r) : "r"(s));
    return r;
}
int abs(int x) {
    if (x < 0) return -x;
    return x;
}
int open(long path, int flags, ...) {
    int r;
    __asm__("%0 = _libpy_rt.libc.open(%1, %2, _va[0] if _va else 0o666)" : "=r"(r) : "r"(path), "r"(flags));
    return r;
}
int close(int fd) {
    int r;
    __asm__("%0 = _libpy_rt.libc.close(%1)" : "=r"(r) : "r"(fd));
    return r;
}
long read(int fd, long buf, long n) {
    long r;
    __asm__("%0 = _libpy_rt.libc.read(%1, %2, %3)" : "=r"(r) : "r"(fd), "r"(buf), "r"(n));
    return r;
}
long write(int fd, long buf, long n) {
    long r;
    __asm__("%0 = _libpy_rt.libc.write(%1, %2, %3)" : "=r"(r) : "r"(fd), "r"(buf), "r"(n));
    return r;
}

/* --- Libm --- */
double sqrt(double x)  { double r; __asm__("%0 = _libpy_rt.libm.sqrt(%1)"  : "=r"(r) : "r"(x)); return r; }
double sin(double x)   { double r; __asm__("%0 = _libpy_rt.libm.sin(%1)"   : "=r"(r) : "r"(x)); return r; }
double cos(double x)   { double r; __asm__("%0 = _libpy_rt.libm.cos(%1)"   : "=r"(r) : "r"(x)); return r; }
double tan(double x)   { double r; __asm__("%0 = _libpy_rt.libm.tan(%1)"   : "=r"(r) : "r"(x)); return r; }
double exp(double x)   { double r; __asm__("%0 = _libpy_rt.libm.exp(%1)"   : "=r"(r) : "r"(x)); return r; }
double log(double x)   { double r; __asm__("%0 = _libpy_rt.libm.log(%1)"   : "=r"(r) : "r"(x)); return r; }
double floor(double x) { double r; __asm__("%0 = _libpy_rt.libm.floor(%1)" : "=r"(r) : "r"(x)); return r; }
double ceil(double x)  { double r; __asm__("%0 = _libpy_rt.libm.ceil(%1)"  : "=r"(r) : "r"(x)); return r; }
double fabs(double x)  { double r; __asm__("%0 = _libpy_rt.libm.fabs(%1)"  : "=r"(r) : "r"(x)); return r; }
double round(double x) { double r; __asm__("%0 = _libpy_rt.libm.round(%1)" : "=r"(r) : "r"(x)); return r; }
double pow(double x, double y)   { double r; __asm__("%0 = _libpy_rt.libm.pow(%1, %2)"   : "=r"(r) : "r"(x), "r"(y)); return r; }
double fmod(double x, double y)  { double r; __asm__("%0 = _libpy_rt.libm.fmod(%1, %2)"  : "=r"(r) : "r"(x), "r"(y)); return r; }
double atan2(double y, double x) { double r; __asm__("%0 = _libpy_rt.libm.atan2(%1, %2)" : "=r"(r) : "r"(y), "r"(x)); return r; }
double hypot(double x, double y) { double r; __asm__("%0 = _libpy_rt.libm.hypot(%1, %2)" : "=r"(r) : "r"(x), "r"(y)); return r; }
double ldexp(double x, int e)    { double r; __asm__("%0 = _libpy_rt.libm.ldexp(%1, %2)" : "=r"(r) : "r"(x), "r"(e)); return r; }
double ldexpl(double x, int e)   { double r; __asm__("%0 = _libpy_rt.libm.ldexpl(%1, %2)" : "=r"(r) : "r"(x), "r"(e)); return r; }

/* --- Extended Stdio --- */
long fdopen(int fd, long mode) {
    long r;
    __asm__("%0 = _libpy_rt.stdio.fdopen(%1, %2)" : "=r"(r) : "r"(fd), "r"(mode));
    return r;
}
int fputc(int c, long fp) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.fputc(%1, %2)" : "=r"(r) : "r"(c), "r"(fp));
    return r;
}
int putc(int c, long fp) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.fputc(%1, %2)" : "=r"(r) : "r"(c), "r"(fp));
    return r;
}
int fputs(long s, long fp) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.fputs(%1, %2)" : "=r"(r) : "r"(s), "r"(fp));
    return r;
}
int fseek(long fp, long off, int whence) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.fseek(%1, %2, %3)" : "=r"(r) : "r"(fp), "r"(off), "r"(whence));
    return r;
}
long ftell(long fp) {
    long r;
    __asm__("%0 = _libpy_rt.stdio.ftell(%1)" : "=r"(r) : "r"(fp));
    return r;
}
int ungetc(int c, long fp) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.ungetc(%1, %2)" : "=r"(r) : "r"(c), "r"(fp));
    return r;
}
void rewind(long fp) {
    __asm__("_libpy_rt.stdio.rewind(%0)" : : "r"(fp));
}
int feof(long fp) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.feof(%1)" : "=r"(r) : "r"(fp));
    return r;
}
int ferror(long fp) {
    int r;
    __asm__("%0 = _libpy_rt.stdio.ferror(%1)" : "=r"(r) : "r"(fp));
    return r;
}
void clearerr(long fp) {
    __asm__("_libpy_rt.stdio.clearerr(%0)" : : "r"(fp));
}

/* --- Extended Libc (FS, env, strings, numbers, time, sort, process) --- */
long __errno_location(void) {
    long r;
    __asm__("%0 = _libpy_rt.libc.errno_location()" : "=r"(r));
    return r;
}
long strerror(int errnum) {
    long r;
    __asm__("%0 = _libpy_rt.libc.strerror(%1)" : "=r"(r) : "r"(errnum));
    return r;
}
long lseek(int fd, long off, int whence) {
    long r;
    __asm__("%0 = _libpy_rt.libc.lseek(%1, %2, %3)" : "=r"(r) : "r"(fd), "r"(off), "r"(whence));
    return r;
}
int remove(long path) {
    int r;
    __asm__("%0 = _libpy_rt.libc.remove(%1)" : "=r"(r) : "r"(path));
    return r;
}
int unlink(long path) {
    int r;
    __asm__("%0 = _libpy_rt.libc.unlink(%1)" : "=r"(r) : "r"(path));
    return r;
}
long getcwd(long buf, long sz) {
    long r;
    __asm__("%0 = _libpy_rt.libc.getcwd(%1, %2)" : "=r"(r) : "r"(buf), "r"(sz));
    return r;
}
long realpath(long path, long resolved) {
    long r;
    __asm__("%0 = _libpy_rt.libc.realpath(%1, %2)" : "=r"(r) : "r"(path), "r"(resolved));
    return r;
}
long getenv(long name) {
    long r;
    __asm__("%0 = _libpy_rt.libc.getenv(%1)" : "=r"(r) : "r"(name));
    return r;
}
long strpbrk(long s, long accept) {
    long r;
    __asm__("%0 = _libpy_rt.libc.strpbrk(%1, %2)" : "=r"(r) : "r"(s), "r"(accept));
    return r;
}
long memchr(long s, int c, long n) {
    long r;
    __asm__("%0 = _libpy_rt.libc.memchr(%1, %2, %3)" : "=r"(r) : "r"(s), "r"(c), "r"(n));
    return r;
}
long strtol(long s, long endp, int base) {
    long r;
    __asm__("%0 = _libpy_rt.libc.strtol(%1, %2, %3)" : "=r"(r) : "r"(s), "r"(endp), "r"(base));
    return r;
}
unsigned long strtoul(long s, long endp, int base) {
    unsigned long r;
    __asm__("%0 = _libpy_rt.libc.strtoul(%1, %2, %3)" : "=r"(r) : "r"(s), "r"(endp), "r"(base));
    return r;
}
unsigned long long strtoull(long s, long endp, int base) {
    unsigned long long r;
    __asm__("%0 = _libpy_rt.libc.strtoull(%1, %2, %3)" : "=r"(r) : "r"(s), "r"(endp), "r"(base));
    return r;
}
double strtod(long s, long endp) {
    double r;
    __asm__("%0 = _libpy_rt.libc.strtod(%1, %2)" : "=r"(r) : "r"(s), "r"(endp));
    return r;
}
float strtof(long s, long endp) {
    float r;
    __asm__("%0 = _libpy_rt.libc.strtof(%1, %2)" : "=r"(r) : "r"(s), "r"(endp));
    return r;
}
double strtold(long s, long endp) {
    double r;
    __asm__("%0 = _libpy_rt.libc.strtold(%1, %2)" : "=r"(r) : "r"(s), "r"(endp));
    return r;
}
long time(long tloc) {
    long r;
    __asm__("%0 = _libpy_rt.libc.time(%1)" : "=r"(r) : "r"(tloc));
    return r;
}
int gettimeofday(long tv, long tz) {
    int r;
    __asm__("%0 = _libpy_rt.libc.gettimeofday(%1, %2)" : "=r"(r) : "r"(tv), "r"(tz));
    return r;
}
long localtime(long tptr) {
    long r;
    __asm__("%0 = _libpy_rt.libc.localtime(%1)" : "=r"(r) : "r"(tptr));
    return r;
}
void qsort(long base, long nmemb, long size, long cmp) {
    __asm__("_libpy_rt.libc.qsort(%0, %1, %2, lambda _a, _b: _fn_call(%3, _a, _b))" : : "r"(base), "r"(nmemb), "r"(size), "r"(cmp));
}
int setjmp(long buf) {
    return 0;
}
void longjmp(long buf, int val) {
    __asm__("_libpy_rt.libc.longjmp(%0, %1)" : : "r"(buf), "r"(val));
}
void exit(int code) {
    __asm__("_libpy_rt.stdio.flush_out(); raise SystemExit(int(%0) & 0xFF)" : : "r"(code));
}
void __cpyast_assert_fail(long file, int line, long expr) {
    __asm__(
        "_ef = builtin_mem.find(b'\\x00', %0); _ee = builtin_mem.find(b'\\x00', %2)\n"
        "import sys as _sys\n"
        "_sf = bytes(builtin_mem[%0:_ef]).decode('latin1'); _se = bytes(builtin_mem[%2:_ee]).decode('latin1')\n"
        "_sys.stderr.write('Assertion failed: ' + _se + ' at ' + _sf + ':' + str(%1) + '\\n')\n"
        "raise SystemExit(1)"
        : : "r"(file), "r"(line), "r"(expr)
    );
}
int access(long path, int mode) {
    int r;
    __asm__("%0 = _libpy_rt.libc.access(%1, %2)" : "=r"(r) : "r"(path), "r"(mode));
    return r;
}
long readlink(long path, long buf, long bufsiz) {
    long r;
    __asm__(
        "import os as _os\n"
        "_ep = builtin_mem.find(b'\\x00', %1)\n"
        "_ps = bytes(builtin_mem[%1:_ep]).decode('latin1')\n"
        "try:\n"
        "    _tgt = _os.readlink(_ps).encode('latin1')\n"
        "    _n = min(len(_tgt), int(%3))\n"
        "    builtin_mem[%2:%2+_n] = _tgt[:_n]\n"
        "    %0 = _n\n"
        "except OSError:\n"
        "    %0 = -1"
        : "=r"(r) : "r"(path), "r"(buf), "r"(bufsiz)
    );
    return r;
}
int sscanf(long src, long fmt, ...) {
    int r;
    __asm__("%0 = _libpy_rt.libc.sscanf(%1, %2, *_va)" : "=r"(r) : "r"(src), "r"(fmt));
    return r;
}
int execvp(long file, long argv) {
    int r;
    __asm__(
        "import os as _os\n"
        "_ef = builtin_mem.find(b'\\x00', %1)\n"
        "_fn = bytes(builtin_mem[%1:_ef]).decode('latin1')\n"
        "_args = []; _p = %2\n"
        "while True:\n"
        "    _ap = ld_ptr(_p)\n"
        "    if not _ap: break\n"
        "    _ea = builtin_mem.find(b'\\x00', _ap)\n"
        "    _args.append(bytes(builtin_mem[_ap:_ea]).decode('latin1'))\n"
        "    _p += 8\n"
        "_os.execvp(_fn, _args)\n"
        "%0 = -1"
        : "=r"(r) : "r"(file), "r"(argv)
    );
    return r;
}
unsigned long long __fixunsdfdi(double x) {
    unsigned long long r;
    __asm__("%0 = int(%1) & 0xFFFFFFFFFFFFFFFF" : "=r"(r) : "r"(x));
    return r;
}
"""


def generate_libpy_c(libpy_root: Path) -> str:
    pkg_dir = libpy_root / "libpy"
    if not (pkg_dir / "process.py").exists():
        raise FileNotFoundError(f"Cannot find libpy package at {pkg_dir}")

    mod_order = ["alloc", "stdio", "libc", "libm", "process"]
    combined_py = "\n\n".join(
        strip_package_imports((pkg_dir / f"{m}.py").read_text(encoding="utf-8"))
        for m in mod_order
    )
    # Compress Python runtime bundle with zlib+base64 so libpy_c.c stays compact (~25 KB)
    # and runs in an isolated _libpy_ns dict (zero builtin shadowing with C open/pow/round/format).
    z_b64 = base64.b64encode(zlib.compress(combined_py.encode("utf-8"), 9)).decode("ascii")
    chunks = [z_b64[i : i + 100] for i in range(0, len(z_b64), 100)]
    b64_lines = "\n".join(f'    "    \\"{c}\\"\\n"' for c in chunks)

    c_src = f"""/* Auto-generated C port of LibPy using astir-tcc __asm__(python).
 * Compiles directly with `./astir-tcc -c libpy_c.c -o libpy_c.o` and
 * `./astir-tcc -shared libpy_c.o -o libpy_c.so` (zero py2o.py needed).
 */

__asm__(
    "import base64 as _b64, zlib as _zlib\\n"
    "_LIBPY_Z = (\\n"
{b64_lines}
    ")\\n"
    "_libpy_ns = {{}}\\n"
    "exec(_zlib.decompress(_b64.b64decode(_LIBPY_Z)).decode('utf-8'), _libpy_ns)\\n"
    "_libpy_rt = None\\n"
    "def __elf_init__():\\n"
    "    global _libpy_rt\\n"
    "    if _libpy_rt is not None: return\\n"
    "    if getattr(_crt0, '_lrt', None) is not None:\\n"
    "        _libpy_rt = _crt0._lrt\\n"
    "    else:\\n"
    "        _libpy_rt = _libpy_ns['ProcessRuntime'](mem=M)\\n"
    "def __elf_fini__():\\n"
    "    if _libpy_rt is not None:\\n"
    "        _libpy_rt.stdio.flush_out()\\n"
    "        _libpy_rt.stdio.close_files()\\n"
);

{C_WRAPPERS}
"""
    return c_src


def build_libpy_c_so(libpy_root: Path, out_so: Path, tcc_bin: Path) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="libpy_c_"))
    try:
        c_path = tmp / "libpy_c.c"
        o_path = tmp / "libpy_c.o"
        c_path.write_text(generate_libpy_c(libpy_root), encoding="utf-8")
        subprocess.check_call([str(tcc_bin), "-c", str(c_path), "-o", str(o_path)])
        if out_so.suffix == ".a":
            ar_py = TINYCC_DIR / "tools" / "tcc_ar.py"
            subprocess.check_call([sys.executable, str(ar_py), "rcs", str(out_so), str(o_path)])
        else:
            subprocess.check_call([str(tcc_bin), "-shared", str(o_path), "-o", str(out_so)])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    libpy_root = Path(sys.argv[1]) if len(sys.argv) > 1 else (TINYCC_DIR.parent / "libpy_repo")
    out_so = Path(sys.argv[2]) if len(sys.argv) > 2 else (TINYCC_DIR / "libpy_c.so")
    tcc_bin = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else (TINYCC_DIR / "astir-tcc")
    build_libpy_c_so(libpy_root, out_so, tcc_bin)
    print(f"Built {out_so} ({out_so.stat().st_size} B) via pure C + __asm__(python) + astir-tcc")


if __name__ == "__main__":
    main()
