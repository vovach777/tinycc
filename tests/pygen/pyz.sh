#!/bin/sh
# tcc.pyz: compiler, pymat, LibPy, headers and libpy.a in one file (docs/PYGEN.md, section 3).
# Usage: pyz.sh <tmpdir>, with PYTCC.  Everything runs in an empty directory, python3 -I.
set -e
here=$(cd "$(dirname "$0")" && pwd)
top=$(cd "$here/../.." && pwd)
make -s -C "$top" tcc.pyz > /dev/null
rm -rf "$1/box"; mkdir "$1/box"; cd "$1/box"
fail() { echo "FAIL pyz: $*"; exit 1; }
cp "$top/tcc.pyz" "$here"/link/*.c "$here/pyz_data.c" .
Z="python3 -I tcc.pyz"
export PYZ_CACHE_DIR="$PWD/cache"
unset PYTHONPATH
run() { PYTHONPATH=tcc.pyz python3 "$@"; }

# C to Python in one step; the link gate again, with -ar
$Z main.c add.c mul.c -o one.py
run one.py > one.txt
for f in main add mul unused; do $Z -c $f.c; done
$Z -ar rcs liblk.a add.o mul.o unused.o
$Z main.o -L. -llk -o lib.py
run lib.py | cmp - one.txt
cmp one.txt ../lk_ref.txt || fail "output"
$Z main.c add.c mul.c -o one.elf && [ "$(head -c 4 one.elf | tail -c 3)" = ELF ] || fail "-o x.elf"
$Z -c add.c -o obj.py && cmp obj.py add.o || fail "an object file stays one"

# -finline-functions reaches pymat, the last one counts, off by default
cp "$here/inline.c" .
$Z inline.c -o i0.py; $Z -finline-functions inline.c -o i1.py
$Z -finline-functions inline.c -fno-inline-functions -o i2.py
cmp i0.py i2.py && ! cmp -s i0.py i1.py || fail "-finline-functions"
run i0.py > i0.txt; run i1.py | cmp - i0.txt || fail "-finline-functions: output"

# errors: the exit code, the message, no output file
echo '#include <nothing.h>' > e1.c
echo 'int f(void); int main(void) { return f(); }' > e2.c
echo '#include <setjmp.h>
jmp_buf b; int main(void) { int x = setjmp(b); return x; }' > e3.c
for e in "e1 include file 'nothing.h' not found" "e2 unresolved reference to 'f'" "e3 ISO C 7.13.1.1"; do
    n=${e%% *}
    if $Z $n.c -o $n.py 2> err; then fail "$n accepted"; fi
    grep -q "${e#* }" err && [ ! -e $n.py ] || { cat err; fail $n; }
done

# a user header before the packed one
mkdir inc; echo '#define EOF 77' > inc/stdio.h
echo '#include <stdio.h>
int main(void) { return EOF; }' > h.c
$Z -Iinc h.c -o h.py; rc=0; run h.py || rc=$?
[ $rc = 77 ] || fail "-I"

# a program with its own files
mkdir data; printf 'one\ntwo\nthree' > data/text.txt
$Z pyz_data.c -o d.py
python3 "$top/tools/pack_pyz.py" d.py -o d.pyz --add data=data > /dev/null
python3 -I d.pyz > d.txt
printf '[one][two][three] t 5\n13 3 two\n0 -1\n1\nwrite 0 1\ncreate -1 1\nnone 0 1\noutside 0\n' | cmp - d.txt || fail "files"

# bytecode kept by the first run: used, dropped with another program, never needed
d() { python3 -I d.pyz | cmp - d.txt || fail "cache: $*"; }
c=$(ls cache/d.pyz.*) || fail "no cache"
stamp() { python3 -c 'import os, sys; print(os.stat(sys.argv[1]).st_mtime_ns)' "$c"; }
t=$(stamp); d hit; [ "$t" = "$(stamp)" ] || fail "cache: written again"
printf 'junk' > "$c"; d "a broken file"; [ "$(wc -c < "$c")" -gt 1000 ] || fail "cache: not repaired"
sed 's/three/THREE/' data/text.txt > x; mv x data/text.txt
{ echo 'print("other", flush=True)'; cat d.py; } > d2.py
python3 "$top/tools/pack_pyz.py" d2.py -o d.pyz --add data=data --xz > /dev/null
python3 -I d.pyz | head -2 | tr '\n' ' ' | grep -q '^other \[one\]\[two\]\[THREE\]' || fail "cache: another program"
echo 'def f(): return 1 // 0
f()' > t.py
python3 "$top/tools/pack_pyz.py" t.py -o t.pyz > /dev/null
# Python 3.12 does not look for the text of a line in an archive
want='def f(): return 1 // 0'; python3 -c 'import sys; sys.exit(sys.version_info >= (3, 13))' && want=', line 1, in f$'
for i in 1 2; do python3 -I t.pyz 2>&1 | grep -q "$want" || fail "traceback $i"; done
rm -rf cache; PYZ_NO_CACHE=1 python3 -I d.pyz > /dev/null; [ ! -e cache ] || fail "PYZ_NO_CACHE"
PYZ_CACHE_DIR=/dev/null/x python3 -I d.pyz > /dev/null || fail "cache: nowhere to write"

# the compiler itself
I="-I$top/lib/py/libpy/include -I$top/include"
D="-I$top -DTCC_TARGET_PY -DCONFIG_TCC_STATIC -DCONFIG_TCC_SEMLOCK=0 -DCONFIG_TCC_BACKTRACE=0"
$PYTCC -nostdinc $I $D -c "$top/tcc.c" -o n.o
$Z $D -c "$top/tcc.c" -o z.o
cmp n.o z.o || fail "tcc.o"
echo "PASS pyz: $(wc -c < tcc.pyz) bytes, C to Python with nothing but Python; tcc.o as native"
