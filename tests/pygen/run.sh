#!/bin/sh
# pygen stage gates that exist so far (docs/PYGEN.md). Usage: tests/pygen/run.sh [py-tcc]
set -e
here=$(cd "$(dirname "$0")" && pwd)
top=$(cd "$here/../.." && pwd)
PYTCC=${1:-$top/py-tcc}
PYMAT="python3 $top/tools/pymat.py"
CC=${CC:-gcc}
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT

# stage 1: return 42 through compile -> link -> materialize -> run
$PYTCC -nostdlib "$here/return42.c" -o "$t/r42"
$PYMAT "$t/r42" -o "$t/r42.py"
rc=0; python3 "$t/r42.py" || rc=$?
[ "$rc" = 42 ] || { echo "FAIL return42: exit $rc"; exit 1; }
echo "PASS return42"

# stage 1: straight-line integer arithmetic against gcc -fwrapv
$PYTCC -nostdlib "$here/arith1.c" -o "$t/a1"
$PYMAT "$t/a1" -o "$t/arith1.py"
$CC -O1 -fwrapv -I"$here" "$here/arith1_ref.c" -o "$t/ref"
"$t/ref" > "$t/ref.txt"
python3 - "$t" <<'PY'
import sys, importlib.util
t = sys.argv[1]
spec = importlib.util.spec_from_file_location("arith1", t + "/arith1.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
bad = n = 0
for line in open(t + "/ref.txt"):
    a, b, rf, A, B, rg = map(int, line.split())
    n += 2
    bad += (m.f(a, b) != rf) + (m.g(A, B) != rg)
print(("PASS" if not bad else "FAIL") + f" arith1: {n - bad}/{n}")
sys.exit(1 if bad else 0)
PY

# stage 2: ALU gate — every integer type x operator x boundary values vs gcc -fwrapv
python3 "$here/gen_alu2.py" "$t"
$CC -w -O0 -fwrapv -I"$t" "$t/alu2_ref.c" -o "$t/alu2_ref"
"$t/alu2_ref" > "$t/ref.txt"
$PYTCC -nostdlib "$t/alu2.c" -o "$t/alu2.elf"
$PYMAT "$t/alu2.elf" -o "$t/alu2.py"
python3 "$here/alu2_check.py" "$t"

# stage 3: control flow (if/loops/switch/&&/||/?:/break/continue, goto via the
# state machine) — every function over a value grid against gcc -fwrapv
python3 "$here/gen_grid_ref.py" ctl "$t/ctl_ref.c"
$CC -w -O0 -fwrapv -I"$here" "$t/ctl_ref.c" -o "$t/ctl_ref"
"$t/ctl_ref" > "$t/ctl_ref.txt"
$PYTCC -nostdlib "$here/ctl.c" -o "$t/ctl.elf"
$PYMAT "$t/ctl.elf" -o "$t/ctl.py"
python3 "$here/grid_check.py" "$t/ctl.py" "$t/ctl_ref.txt"

# stage 4: memory (frame objects, arrays, structs, unions, bitfields, packed,
# globals, pointers) through LibPy's intrinsics — needs LIBPY_ROOT
if [ -n "$LIBPY_ROOT" ]; then
    python3 "$here/gen_grid_ref.py" mem "$t/mem_ref.c"
    $CC -w -O0 -fwrapv -I"$here" "$t/mem_ref.c" -o "$t/mem_ref"
    "$t/mem_ref" > "$t/mem_ref.txt"
    $PYTCC -nostdlib "$here/mem.c" -o "$t/mem.elf"
    $PYMAT "$t/mem.elf" -o "$t/mem.py"
    PYTHONPATH="$LIBPY_ROOT" python3 "$here/grid_check.py" "$t/mem.py" "$t/mem_ref.txt"

    # stage 5: calls (recursion, every parameter/result width, structures by
    # value and as results, `...` with va_list, function pointers)
    python3 "$here/gen_grid_ref.py" call "$t/call_ref.c"
    $CC -w -O0 -fwrapv -I"$here" "$t/call_ref.c" -o "$t/call_ref"
    "$t/call_ref" > "$t/call_ref.txt"
    $PYTCC -nostdlib "$here/call.c" -o "$t/call.elf"
    $PYMAT "$t/call.elf" -o "$t/call.py"
    PYTHONPATH="$LIBPY_ROOT" python3 "$here/grid_check.py" "$t/call.py" "$t/call_ref.txt"

    # stage 5: tests2 against LibPy's C library (tools/pycabi.py) — every test of
    # tests2.pass must pass; the rest is reported with its reason (stage 6: float, ...)
    if [ -z "$PYGEN_QUICK" ]; then
        python3 "$here/tests2.py" --py-tcc "$PYTCC" --libpy "$LIBPY_ROOT" \
            --gate "$here/tests2.pass" | tail -3
    fi
else
    echo "SKIP mem, call: set LIBPY_ROOT"
fi
