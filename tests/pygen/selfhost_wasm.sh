#!/bin/sh
# tcc in wasm (the wasm twin of the first part of selfhost.sh).
# Usage: selfhost_wasm.sh <tmpdir> <libpy.a>, with PYTCC.
#  1. tcc for x86-64, compiled by py-tcc, materialized by wasmmat and run by wasmpy,
#     writes the same objects as its native twin: hello.o, tcc.o, foldub.o.
set -e
here=$(cd "$(dirname "$0")" && pwd)
top=$(cd "$here/../.." && pwd)
t=$1
libpy_a=$2
CC=${CC:-gcc}
LIBPY="$top/lib/py"
PYMAT="python3 $top/tools/wasmmat.py"
INC="-nostdinc -I$LIBPY/libpy/include -I$top/include"
CFG="-I$top -DONE_SOURCE=1 -DCONFIG_TCC_STATIC
     -DCONFIG_TCC_SEMLOCK=0 -DCONFIG_TCC_BACKTRACE=0 -DCONFIG_TCC_BCHECK=0"
X86="$CFG -DTCC_TARGET_X86_64 -DTCC_USING_DOUBLE_FOR_LDOUBLE"
export PYTHONPATH="$top/tools:$LIBPY"

mkdir -p "$t"
cat > "$t/ld64.c" <<'C'
double strtod(const char *, char **);
double ldexp(double, int);
double ref_strtold(const char *s, char **e) { return strtod(s, e); }
double ref_ldexpl(double x, int e) { return ldexp(x, e); }
C
$CC -w -c -O1 "$t/ld64.c" -o "$t/ld64.o"
$CC -w -O1 -mlong-double-64 -Dstrtold=ref_strtold -Dldexpl=ref_ldexpl $X86 \
    "$top/tcc.c" "$t/ld64.o" -o "$t/tcc_ref" -lm
$PYTCC -nostdlib $INC $X86 "$top/tcc.c" "$libpy_a" -o "$t/tcc.elf"
$PYMAT "$t/tcc.elf" -o "$t/tcc_py.py"

same() {    # <name> <compiler arguments>: one .o from both compilers
    n=$1; shift
    "$t/tcc_ref" $INC "$@" -o "$t/$n.r.o"
    python3 "$t/tcc_py.py" $INC "$@" -o "$t/$n.p.o"
    cmp "$t/$n.r.o" "$t/$n.p.o" || { echo "FAIL selfhost wasm: $n.o"; exit 1; }
}
echo 'int f(int a, int b) { return a * b + 3; }' > "$t/hello.c"
same hello -c "$t/hello.c"
same tcc -U__x86_64__ $X86 -c "$top/tcc.c"
same foldub -c "$here/foldub.c"
echo "PASS selfhost wasm: hello.o, tcc.o ($(wc -c < "$t/tcc.p.o") bytes), foldub.o as the native tcc"
