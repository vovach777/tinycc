/* Header-only Python bindings for astir-tcc using __asm__(python).
 * Demonstrates top-level module imports, static inline wrappers,
 * GCC extended asm operands (%0, %1, %[name]), and macro statement-expressions.
 */
#ifndef LIBPY_ASM_H
#define LIBPY_ASM_H

__asm__(
    "import math as _py_math\n"
    "import struct as _py_struct\n"
    "import sys as _py_sys\n"
);

/* --- Direct LibPy FlatMemory (builtin_mem / builtin_malloc / builtin_free) --- */

static inline long py_malloc(long n) {
    long p;
    __asm__("%0 = builtin_malloc(%1)" : "=r"(p) : "r"(n));
    return p;
}

static inline void py_free(long p) {
    __asm__("builtin_free(%0)" : : "r"(p));
}

static inline long py_realloc(long p, long n) {
    long r;
    __asm__("%0 = builtin_realloc(%1, %2)" : "=r"(r) : "r"(p), "r"(n));
    return r;
}

static inline void py_store_i32(long addr, int val) {
    __asm__("_py_struct.pack_into('<i', builtin_mem, %0, int(%1))" : : "r"(addr), "r"(val));
}

static inline int py_load_i32(long addr) {
    int v;
    __asm__("%0 = _py_struct.unpack_from('<i', builtin_mem, %1)[0]" : "=r"(v) : "r"(addr));
    return v;
}

static inline void py_store_u8(long addr, int val) {
    __asm__("builtin_mem[%0] = int(%1) & 0xFF" : : "r"(addr), "r"(val));
}

static inline int py_load_u8(long addr) {
    int v;
    __asm__("%0 = builtin_mem[%1]" : "=r"(v) : "r"(addr));
    return v;
}

static inline void py_store_f64(long addr, double val) {
    __asm__("_py_struct.pack_into('<d', builtin_mem, %0, float(%1))" : : "r"(addr), "r"(val));
}

static inline double py_load_f64(long addr) {
    double v;
    __asm__("%0 = _py_struct.unpack_from('<d', builtin_mem, %1)[0]" : "=r"(v) : "r"(addr));
    return v;
}

/* --- Direct math inline & macro bindings --- */

static inline double py_hypot(double a, double b) {
    double r;
    __asm__("%0 = _py_math.hypot(%1, %2)" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

static inline double py_pow(double a, double b) {
    double r;
    __asm__("%0 = _py_math.pow(%1, %2)" : "=r"(r) : "r"(a), "r"(b));
    return r;
}

#define PY_SQRT(x)  ({ double _r; __asm__("%0 = _py_math.sqrt(%1)"  : "=r"(_r) : "r"(x)); _r; })
#define PY_FLOOR(x) ({ double _r; __asm__("%0 = _py_math.floor(%1)" : "=r"(_r) : "r"(x)); _r; })
#define PY_FABS(x)  ({ double _r; __asm__("%0 = _py_math.fabs(%1)"  : "=r"(_r) : "r"(x)); _r; })
#define PY_SIN(x)   ({ double _r; __asm__("%0 = _py_math.sin(%1)"   : "=r"(_r) : "r"(x)); _r; })
#define PY_COS(x)   ({ double _r; __asm__("%0 = _py_math.cos(%1)"   : "=r"(_r) : "r"(x)); _r; })

/* --- Direct stdio binding --- */

static inline int py_putchar(int ch) {
    __asm__("_py_sys.stdout.write(chr(%0 & 0xFF)); _py_sys.stdout.flush()" : : "r"(ch));
    return ch & 0xFF;
}

#endif /* LIBPY_ASM_H */
