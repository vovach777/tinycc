#!/bin/sh
# wasm gates for the wasm materializer (tools/wasmmat.py): the same programs,
# generators and check scripts as tests/pygen/run.sh, materialized to wasm and
# run in wasmtime (tools/py) through tools/wasmpy.py.
# Usage: tests/pygen/run_wasm.sh [py-tcc]
here=$(cd "$(dirname "$0")" && pwd)
top=$(cd "$here/../.." && pwd)
PYTCC=${1:-$top/py-tcc}
PY=python3
WASMMAT="$PY $top/tools/wasmmat.py"
CC=${CC:-gcc}
LIBPY="$top/lib/py"
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
export PYTHONPATH="$top/tools:$LIBPY"

passed=0
failed=""
ok()  { passed=$((passed + 1)); echo "PASS $1"; }
no()  { failed="$failed
    $1"; echo "FAIL $1"; }

# ---- stage 1: return 42 through py-tcc -> ELF (IR) -> wasm -> run
if $PYTCC -nostdlib "$here/return42.c" -o "$t/r42" &&
   $WASMMAT "$t/r42" -o "$t/r42.py"; then
    rc=0; $PY "$t/r42.py" || rc=$?
    if [ "$rc" = 42 ]; then ok "return42 (exit $rc)"; else no "return42 (exit $rc, wanted 42)"; fi
else
    no "return42 (compile/materialize)"
fi

# ---- stage 1: straight-line integer arithmetic against gcc -fwrapv
if $PYTCC -nostdlib "$here/arith1.c" -o "$t/a1" &&
   $WASMMAT "$t/a1" -o "$t/arith1.py" &&
   $CC -O1 -fwrapv -I"$here" "$here/arith1_ref.c" -o "$t/ref" &&
   "$t/ref" > "$t/ref.txt"; then
    $PY - "$t" <<'PY'
import sys, importlib.util
t = sys.argv[1]
spec = importlib.util.spec_from_file_location("arith1", t + "/arith1.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
bad = n = 0
for line in open(t + "/ref.txt"):
    a, b, rf, A, B, rg = map(int, line.split())
    n += 2
    bad += (m.f(a, b) != rf) + (m.g(A, B) != rg)
print(f"arith1: {n - bad}/{n}")
sys.exit(1 if bad else 0)
PY
    if [ $? = 0 ]; then ok arith1; else no arith1; fi
else
    no "arith1 (compile/materialize)"
fi

# ---- stage 2: ALU gate -- every integer type x operator x boundary values vs gcc -fwrapv
if $PY "$here/gen_alu2.py" "$t" &&
   $CC -w -O0 -fwrapv -I"$t" "$t/alu2_ref.c" -o "$t/alu2_ref" &&
   "$t/alu2_ref" > "$t/ref.txt" &&
   $PYTCC -nostdlib "$t/alu2.c" -o "$t/alu2.elf" &&
   $WASMMAT "$t/alu2.elf" -o "$t/alu2.py"; then
    $PY "$here/alu2_check.py" "$t" && ok alu2 || no alu2
else
    no "alu2 (compile/materialize)"
fi

# ---- stage 3: control flow (if/loops/switch/&&/||/?:/break/continue) over a grid
if $PY "$here/gen_grid_ref.py" ctl "$t/ctl_ref.c" &&
   $CC -w -O0 -fwrapv -I"$here" "$t/ctl_ref.c" -o "$t/ctl_ref" &&
   "$t/ctl_ref" > "$t/ctl_ref.txt" &&
   $PYTCC -nostdlib "$here/ctl.c" -o "$t/ctl.elf" &&
   $WASMMAT "$t/ctl.elf" -o "$t/ctl.py"; then
    $PY "$here/grid_check.py" "$t/ctl.py" "$t/ctl_ref.txt" && ok ctl || no ctl
else
    no "ctl (compile/materialize)"
fi

# ---- stage 3: random nested loops and switches (fixed seed) against gcc
if $PY "$here/gen_ctl_fuzz.py" 1 60 "$t/fuzz.c" &&
   $PY "$here/gen_grid_ref.py" "$t/fuzz" "$t/fuzz_ref.c" &&
   $CC -w -O0 -fwrapv -I"$t" "$t/fuzz_ref.c" -o "$t/fuzz_ref" &&
   "$t/fuzz_ref" > "$t/fuzz_ref.txt" &&
   $PYTCC -nostdlib "$t/fuzz.c" -o "$t/fuzz.elf" &&
   $WASMMAT "$t/fuzz.elf" -o "$t/fuzz.py"; then
    $PY "$here/grid_check.py" "$t/fuzz.py" "$t/fuzz_ref.txt" && ok fuzz || no fuzz
else
    no "fuzz (compile/materialize)"
fi

# ---- stage 4: memory (frame objects, arrays, structs, unions, bitfields,
# packed, globals, pointers) through LibPy's intrinsics
if $PY "$here/gen_grid_ref.py" mem "$t/mem_ref.c" &&
   $CC -w -O0 -fwrapv -I"$here" "$t/mem_ref.c" -o "$t/mem_ref" &&
   "$t/mem_ref" > "$t/mem_ref.txt" &&
   $PYTCC -nostdlib "$here/mem.c" -o "$t/mem.elf" &&
   $WASMMAT "$t/mem.elf" -o "$t/mem.py"; then
    $PY "$here/grid_check.py" "$t/mem.py" "$t/mem_ref.txt" && ok mem || no mem
else
    no "mem (compile/materialize)"
fi

# ---- stage 5: calls (recursion, every parameter/result width, structures by
# value and as results, `...` with va_list, function pointers)
if $PY "$here/gen_grid_ref.py" call "$t/call_ref.c" &&
   $CC -w -O0 -fwrapv -I"$here" "$t/call_ref.c" -o "$t/call_ref" &&
   "$t/call_ref" > "$t/call_ref.txt" &&
   $PYTCC -nostdlib "$here/call.c" -o "$t/call.elf" &&
   $WASMMAT "$t/call.elf" -o "$t/call.py"; then
    $PY "$here/grid_check.py" "$t/call.py" "$t/call_ref.txt" && ok call || no call
else
    no "call (compile/materialize)"
fi

# ---- alignment: misaligned accesses on purpose, against gcc on x86-64.
# Unlike pymat there is no `_ok` fork to check: wasm memarg alignment is a hint
# and unaligned loads/stores are always valid (docs/WASMGEN.md).
if $PY "$here/gen_grid_ref.py" align "$t/align_ref.c" &&
   $CC -w -O0 -fwrapv -I"$here" "$t/align_ref.c" -o "$t/align_ref" &&
   "$t/align_ref" > "$t/align_ref.txt" &&
   $PYTCC -nostdlib "$here/align.c" -o "$t/align.elf" &&
   $WASMMAT "$t/align.elf" -o "$t/align.py"; then
    $PY "$here/grid_check.py" "$t/align.py" "$t/align_ref.txt" && ok align || no align
else
    no "align (compile/materialize)"
fi

# ---- stage 6: float and double -- operators, conversions, memory, calls, `...`
# over boundary values (signed zeros, subnormals, inf, NaN) against gcc
if $PY "$here/gen_flt.py" "$t" &&
   $CC -w -O0 -I"$t" "$t/flt_ref.c" -o "$t/flt_ref" &&
   "$t/flt_ref" > "$t/flt_ref.txt" &&
   $PYTCC -nostdlib "$t/flt.c" -o "$t/flt.elf" &&
   $WASMMAT "$t/flt.elf" -o "$t/flt.py"; then
    $PY "$here/flt_check.py" "$t" && ok flt || no flt
else
    no "flt (compile/materialize)"
fi

echo
echo "wasm gates passed: $passed"
if [ -n "$failed" ]; then
    echo "wasm gates failed:$failed"
    exit 1
fi
# Gates of tests/pygen/run.sh that wasmmat does not reach yet, and why:
cat <<'EOF'
not reached:
    goto (goto.c, goto fuzz): needs the LibPy C ABI (setjmp/longjmp) and .pycabi calls
    fuzz whole program, names, errno, dead, cond, exits, opt, inline, files,
    posix, signals, volatile, ainline, link, tasks, -fstacks, paren_str, ladder,
    scanf, getopt/regex: need the C library (LibPy) in wasm
    setjmp, setjmp_ub: need setjmp/longjmp from LibPy
    vla, vla fuzz: VLA (vla/vlasize/sp) is not implemented in wasmmat
    align_escape, align_refuted, align_trap, alloc_align, pyinsights:
        about the alignment analysis / -fsanitize=alignment; wasm needs none
    f2i_check: float -> integer trap/saturate harness, depends on the same
EOF
