#!/bin/sh
# Old PALIC decoder bugs (palic main 823f804) in C: does pygen catch them like gcc ASan+UBSan?
# Usage: research/palic_ub/run.sh [py-tcc]   (from a built tree: make py-tcc)
# Result 23.12: pygen (plain and pymat -fsanitize=alignment) prints exactly what the native
# build without sanitizers prints: OOB read of 14 words and 1u << 32 pass silently.
set -e
here=$(cd "$(dirname "$0")" && pwd); top=$(cd "$here/../.." && pwd)
PYTCC=${1:-$top/py-tcc}; t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
python3 "$top/tools/pycabi.py" -o "$t/libpy.a"
$PYTCC -nostdlib -nostdinc -I"$top/lib/py/libpy/include" -I"$top/include" \
    "$here/palic_dec_ub.c" "$t/libpy.a" -o "$t/py.elf"
python3 "$top/tools/pymat.py" -fsanitize=alignment "$t/py.elf" -o "$t/py.py"
gcc -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all "$here/palic_dec_ub.c" -o "$t/san"
gcc -O1 "$here/palic_dec_ub.c" -o "$t/nat"
for c in 0 1 2; do
    echo "== case $c"
    printf 'native : '; "$t/nat" $c
    printf 'pygen  : '; PYTHONPATH="$top/lib/py" python3 "$t/py.py" $c || echo "exit $?"
    printf 'asan   : '; "$t/san" $c 2>&1 | grep -m1 -E '^case|ERROR|runtime error' || true
done
