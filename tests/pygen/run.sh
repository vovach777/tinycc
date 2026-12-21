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

    # alignment (docs/PYGEN.md, 21.12): forks (flag, versioned loops), slow where the
    # check cannot leave the loop, packed fields, proven addresses — misaligned on
    # purpose, against gcc on x86-64; then the avalanche (budget 0: every fork slow)
    python3 "$here/gen_grid_ref.py" align "$t/align_ref.c"
    $CC -w -O0 -fwrapv -I"$here" "$t/align_ref.c" -o "$t/align_ref"
    "$t/align_ref" > "$t/align_ref.txt"
    $PYTCC -nostdlib "$here/align.c" -o "$t/align.elf"
    $PYMAT "$t/align.elf" -o "$t/align.py"
    grep -q '_ok' "$t/align.py" || { echo "FAIL align: no fork in the code"; exit 1; }
    PYTHONPATH="$LIBPY_ROOT" python3 "$here/grid_check.py" "$t/align.py" "$t/align_ref.txt"
    python3 - "$top/tools" "$t/align.elf" "$t/align_slow.py" "$LIBPY_ROOT" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import pyalign, pymat
pyalign.BUDGET = 0.0
src = pymat.materialize(open(sys.argv[2], "rb").read(), sys.argv[4])
assert "if _ok" not in src, "avalanche: a loop is still versioned"
open(sys.argv[3], "w").write(src)
PY
    PYTHONPATH="$LIBPY_ROOT" python3 "$here/grid_check.py" "$t/align_slow.py" "$t/align_ref.txt" | sed 's/^/avalanche /'
    # pyinsights (skeleton): the source with conversions and alignment facts
    rc=0; python3 "$top/tools/pyinsights.py" --libpy "$LIBPY_ROOT" "$t/align.elf" \
        > "$t/insights.txt" 2>/dev/null || rc=$?
    if [ "$rc" = 2 ]; then echo "SKIP pyinsights: compiler without CONFIG_PYGEN_DEBUG"; else
    grep -q "claim(4):[0-9]* + (≡ 0 (mod 4)) → loop version" "$t/insights.txt" \
        && grep -q "integer promotion" "$t/insights.txt" \
        && echo "PASS pyinsights" || { head -30 "$t/insights.txt"; exit 1; }
    fi
    # a cast refuted by its address does not compile; -fsanitize=alignment traps
    $PYTCC -nostdlib "$here/align_refuted.c" -o "$t/refuted.elf"
    if $PYMAT "$t/refuted.elf" -o "$t/refuted.py" 2>"$t/refuted.err"; then
        echo "FAIL align_refuted: compiled"; exit 1
    fi
    grep -q "claims alignment 4, but the address 0x[0-9a-f]* is 2 mod 4" "$t/refuted.err" \
        && echo "PASS align_refuted" || { cat "$t/refuted.err"; exit 1; }
    $PYTCC -nostdlib "$here/align_trap.c" -o "$t/trap.elf"
    $PYMAT -fsanitize=alignment "$t/trap.elf" -o "$t/trap.py"
    if PYTHONPATH="$LIBPY_ROOT" python3 "$t/trap.py" 2>"$t/trap.err"; then
        echo "FAIL align_trap: no trap"; exit 1
    fi
    grep -q "misaligned address .* 4-byte access (-fsanitize=alignment" "$t/trap.err" \
        && echo "PASS align_trap" || { cat "$t/trap.err"; exit 1; }

    # stage 5: tests2 against LibPy's C library (tools/pycabi.py) — every test of
    # tests2.pass must pass; the rest is reported with its reason (stage 6: float, ...)
    if [ -z "$PYGEN_QUICK" ]; then
        python3 "$here/tests2.py" --py-tcc "$PYTCC" --libpy "$LIBPY_ROOT" \
            --gate "$here/tests2.pass" | tail -3
    fi
else
    echo "SKIP mem, call: set LIBPY_ROOT"
fi
