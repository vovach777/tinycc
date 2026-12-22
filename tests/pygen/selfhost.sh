#!/bin/sh
# tcc in Python (docs/PYGEN.md, stages 6 and 7).  Usage: selfhost.sh <tmpdir>, with PYTCC.
#  1. tcc for x86-64, compiled by py-tcc and run by CPython, writes the same objects as
#     its native twin: hello.o, tcc.o, and (unless PYGEN_QUICK) every file of tests2,
#     the diagnostics included.
#  2. py-tcc in Python compiles itself: s1 == s2 (s1 is made by the native py-tcc).
#  3. The same from separate object files and libtcc.a (ONE_SOURCE=0), every file.
set -e
here=$(cd "$(dirname "$0")" && pwd)
top=$(cd "$here/../.." && pwd)
t=$1
CC=${CC:-gcc}
LIBPY="$top/lib/py"
PYMAT="python3 $top/tools/pymat.py"
INC="-nostdinc -I$LIBPY/libpy/include -I$top/include"
# a cross compiler: no -run, no threads (semaphore.h), no bounds checker
CFG="-I$top -DONE_SOURCE=1 -DCONFIG_TCC_STATIC
     -DCONFIG_TCC_SEMLOCK=0 -DCONFIG_TCC_BACKTRACE=0 -DCONFIG_TCC_BCHECK=0"
X86="$CFG -DTCC_TARGET_X86_64 -DTCC_USING_DOUBLE_FOR_LDOUBLE"
PY="$CFG -DTCC_TARGET_PY"
export PYTHONPATH="$LIBPY"

python3 "$top/tools/pycabi.py" -o "$t/libpy.a"

# the native twin: long double = double; glibc returns long double in x87, so strtold and
# ldexpl go to the double functions
cat > "$t/ld64.c" <<'C'
double strtod(const char *, char **);
double ldexp(double, int);
double ref_strtold(const char *s, char **e) { return strtod(s, e); }
double ref_ldexpl(double x, int e) { return ldexp(x, e); }
C
$CC -w -c -O1 "$t/ld64.c" -o "$t/ld64.o"
$CC -w -O1 -mlong-double-64 -Dstrtold=ref_strtold -Dldexpl=ref_ldexpl $X86 \
    "$top/tcc.c" "$t/ld64.o" -o "$t/tcc_ref" -lm
$PYTCC -nostdlib $INC $X86 "$top/tcc.c" "$t/libpy.a" -o "$t/tcc.elf"
$PYMAT "$t/tcc.elf" -o "$t/tcc_py.py"

same() {    # <name> <compiler arguments>: one .o from both compilers
    n=$1; shift
    "$t/tcc_ref" $INC "$@" -o "$t/$n.r.o"
    python3 "$t/tcc_py.py" $INC "$@" -o "$t/$n.p.o"
    cmp "$t/$n.r.o" "$t/$n.p.o" || { echo "FAIL tcc-in-Python: $n.o"; exit 1; }
}
echo 'int f(int a, int b) { return a * b + 3; }' > "$t/hello.c"
same hello -c "$t/hello.c"
same tcc -U__x86_64__ $X86 -c "$top/tcc.c"          # not native for itself: no tccrun.c
# constants out of range: tcc folds them itself (fold_ftoi), the same on every host
same foldub -c "$here/foldub.c"
echo "PASS tcc-in-Python: hello.o, tcc.o ($(wc -c < "$t/tcc.p.o") bytes) as the native tcc"

if [ -z "$PYGEN_QUICK" ]; then
    n=0; bad=0
    for f in "$top"/tests/tests2/[0-9]*.c; do
        n=$((n + 1)); rc=0; rc2=0; rm -f "$t/r.o" "$t/p.o"
        "$t/tcc_ref" $INC -c "$f" -o "$t/r.o" > "$t/r.txt" 2>&1 || rc=$?
        python3 "$t/tcc_py.py" $INC -c "$f" -o "$t/p.o" > "$t/p.txt" 2>&1 || rc2=$?
        if [ $rc != $rc2 ] || ! cmp -s "$t/r.txt" "$t/p.txt" \
           || { [ -f "$t/r.o" ] && ! cmp -s "$t/r.o" "$t/p.o"; }; then
            bad=$((bad + 1)); echo "differs: $(basename "$f")"
        fi
    done
    [ $bad = 0 ] || { echo "FAIL tcc-in-Python tests2: $bad of $n"; exit 1; }
    echo "PASS tcc-in-Python tests2: $n/$n objects and diagnostics as the native tcc"
fi

$PYTCC -nostdlib $INC $PY "$top/tcc.c" "$t/libpy.a" -o "$t/s1.elf"
$PYMAT "$t/s1.elf" -o "$t/s1.py"
python3 "$t/s1.py" -nostdlib $INC $PY "$top/tcc.c" "$t/libpy.a" -o "$t/s2.elf"
cmp "$t/s1.elf" "$t/s2.elf" || { echo "FAIL selfhost: s1 != s2"; exit 1; }
echo "PASS selfhost: s1 == s2 ($(wc -c < "$t/s1.elf") bytes)"

SRC="libtcc tccpp tccgen tccdbg tccelf tccasm py-gen py-link"
split() {   # <dir> <compiler>: tcc.o and libtcc.a into <dir>, linked
    d=$1; shift; mkdir -p "$d"; o=
    for f in tcc $SRC; do
        "$@" -nostdlib $INC $PY -UONE_SOURCE -DONE_SOURCE=0 -c "$top/$f.c" -o "$d/$f.o"
        [ $f = tcc ] || o="$o $d/$f.o"
    done
    "$@" -ar rcs "$d/libtcc.a" $o
    "$@" -nostdlib $INC "$d/tcc.o" -L"$d" -ltcc "$t/libpy.a" -o "$d/tcc.elf"
}
split "$t/o1" $PYTCC
$PYMAT "$t/o1/tcc.elf" -o "$t/o1.py"
split "$t/o2" python3 "$t/o1.py"
for f in "$t"/o1/*; do
    cmp "$f" "$t/o2/$(basename "$f")" || { echo "FAIL selfhost from objects"; exit 1; }
done
echo "PASS selfhost from objects and libtcc.a: $(ls "$t/o1" | wc -l) files the same"
