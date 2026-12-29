#!/bin/sh
# wasm gates for the wasm materializer (tools/wasmmat.py): the same programs,
# generators and check scripts as tests/pygen/run.sh. Stage 1-6 run in
# wasmtime (tools/py) through tools/wasmpy.py as a second judge; whole C
# programs run in node (tools/wasmhost.js) with the C library in wasm_libc.c.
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
NODE=${NODE:-$top/../tools/node}
WASMHOST="$top/tools/wasmhost.js"
run_wasm() { "$NODE" "$WASMHOST" "$@"; }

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

# ===================== C library in wasm, whole programs run in node
# Stages above use the wasmtime/Python host as a second judge; every whole
# program below runs in node through tools/wasmhost.js with wasm_libc.o.
if ! $PY "$top/tools/pycabi.py" -o "$t/libpy.a"; then
    echo "FAIL pycabi"
    exit 2
fi
if ! $PYTCC -c -w "$top/lib/wasm/wasm_libc.c" -o "$t/wasm_libc.o"; then
    echo "FAIL wasm_libc"
    exit 2
fi
LCC="$PYTCC -w -nostdlib -nostdinc -I$LIBPY/libpy/include -I$top/include"

# C library: the fixed printf/strtol/strings program and a generated one with
# random numbers and formats (fixed seed), both against gcc: stdout, stderr, exit code
if $CC -w -O0 "$here/libc_cmp.c" -o "$t/libc_cmp_ref" &&
   $LCC "$here/libc_cmp.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/libc_cmp.elf" &&
   $WASMMAT "$t/libc_cmp.elf" -o "$t/libc_cmp.wasm"; then
    rc=0; "$t/libc_cmp_ref" > "$t/libc_cmp_ref.txt" 2> "$t/libc_cmp_ref.err" || rc=$?
    rc2=0; run_wasm "$t/libc_cmp.wasm" > "$t/libc_cmp.txt" 2> "$t/libc_cmp.err" || rc2=$?
    if [ "$rc" = "$rc2" ] && cmp -s "$t/libc_cmp_ref.txt" "$t/libc_cmp.txt" &&
       cmp -s "$t/libc_cmp_ref.err" "$t/libc_cmp.err"; then
        ok "libc_cmp (exit $rc2)"
    else
        no "libc_cmp (exit $rc2, gcc $rc)"
    fi
else
    no "libc_cmp (compile/materialize)"
fi

if $PY "$here/gen_libc_fmt.py" "$t/libc_fmt.c" &&
   $CC -w -O0 "$t/libc_fmt.c" -o "$t/libc_fmt_ref" &&
   "$t/libc_fmt_ref" > "$t/libc_fmt_ref.txt" 2> "$t/libc_fmt_ref.err" &&
   $LCC "$t/libc_fmt.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/libc_fmt.elf" &&
   $WASMMAT "$t/libc_fmt.elf" -o "$t/libc_fmt.wasm"; then
    rc2=0; run_wasm "$t/libc_fmt.wasm" > "$t/libc_fmt.txt" 2> "$t/libc_fmt.err" || rc2=$?
    if [ "$rc2" = 0 ] && cmp -s "$t/libc_fmt_ref.txt" "$t/libc_fmt.txt" &&
       cmp -s "$t/libc_fmt_ref.err" "$t/libc_fmt.err"; then
        ok "libc printf/strtol/strings fuzz"
    else
        no "libc printf/strtol/strings fuzz (exit $rc2)"
        diff -u "$t/libc_fmt_ref.txt" "$t/libc_fmt.txt" | head -40
    fi
else
    no "libc printf/strtol/strings fuzz (compile/materialize)"
fi

# qsort: descending, equal, sawtooth and pseudo-random inputs, 200000 elements
if $CC -w -O0 "$here/qsort.c" -o "$t/qsort_ref" &&
   "$t/qsort_ref" > "$t/qsort_ref.txt" &&
   $LCC "$here/qsort.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/qsort.elf" &&
   $WASMMAT "$t/qsort.elf" -o "$t/qsort.wasm"; then
    rc2=0; run_wasm "$t/qsort.wasm" > "$t/qsort.txt" || rc2=$?
    if [ "$rc2" = 0 ] && cmp -s "$t/qsort_ref.txt" "$t/qsort.txt"; then
        ok "qsort (200000: descending, equal, sawtooth, random)"
    else
        no "qsort (exit $rc2)"
    fi
else
    no "qsort (compile/materialize)"
fi

# getcwd(NULL,n) and realpath(NULL) return program-owned memory that may be freed;
# random malloc/calloc/realloc/free with 16-byte alignment (hf.c) and 8-byte (hf8.c)
if $CC -w -O0 "$here/getcwd_free.c" -o "$t/gc_ref" &&
   "$t/gc_ref" > "$t/gc_ref.txt" &&
   $LCC "$here/getcwd_free.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/gc.elf" &&
   $WASMMAT "$t/gc.elf" -o "$t/gc.wasm" &&
   $CC -w -O0 "$here/malloc_fuzz.c" -o "$t/hf_ref" &&
   $CC -w -O0 "$here/malloc_fuzz8.c" -o "$t/hf8_ref" &&
   $LCC "$here/malloc_fuzz.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/hf.elf" &&
   $LCC "$here/malloc_fuzz8.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/hf8.elf" &&
   $WASMMAT "$t/hf.elf" -o "$t/hf.wasm" &&
   $WASMMAT "$t/hf8.elf" -o "$t/hf8.wasm"; then
    rc2=0; run_wasm "$t/gc.wasm" > "$t/gc.txt" || rc2=$?
    if [ "$rc2" = 0 ] && cmp -s "$t/gc_ref.txt" "$t/gc.txt" &&
       run_wasm "$t/hf.wasm" 200000 1 > "$t/hf.txt" &&
       "$t/hf_ref" 200000 1 > "$t/hf_ref.txt" &&
       cmp -s "$t/hf_ref.txt" "$t/hf.txt" &&
       run_wasm "$t/hf.wasm" 200000 77 > "$t/hf.txt" &&
       "$t/hf_ref" 200000 77 > "$t/hf_ref.txt" &&
       cmp -s "$t/hf_ref.txt" "$t/hf.txt" &&
       run_wasm "$t/hf8.wasm" 200000 77 > "$t/hf8.txt" &&
       "$t/hf8_ref" 200000 77 > "$t/hf8_ref.txt" &&
       cmp -s "$t/hf8_ref.txt" "$t/hf8.txt"; then
        ok "getcwd/free and malloc fuzz (hf.c, hf8.c, 200000 ops)"
    else
        no "getcwd/free and malloc fuzz (exit $rc2)"
    fi
else
    no "getcwd/free and malloc fuzz (compile/materialize)"
fi

# WASM_LIBC_DEBUG: free() of a foreign, interior or already free pointer reports at once
if $PYTCC -c -w -DWASM_LIBC_DEBUG "$top/lib/wasm/wasm_libc.c" -o "$t/wasm_libc_dbg.o" &&
   $LCC "$here/heap_debug.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/hd.elf" &&
   $LCC "$here/heap_debug.c" "$t/wasm_libc_dbg.o" "$t/libpy.a" -o "$t/hdd.elf" &&
   $WASMMAT "$t/hd.elf" -o "$t/hd.wasm" &&
   $WASMMAT "$t/hdd.elf" -o "$t/hdd.wasm" &&
   run_wasm "$t/hd.wasm" > "$t/hd.txt" && grep -q '^ok$' "$t/hd.txt" &&
   run_wasm "$t/hdd.wasm" > "$t/hd.txt" 2>&1 && grep -q '^ok$' "$t/hd.txt"; then
    hdok=1
    for m in 2:double\ free 3:pointer\ is\ not\ in\ the\ malloc\ heap 4:pointer\ is\ not\ a\ malloc\ block 5:pointer\ is\ not\ a\ malloc\ block; do
        c=${m%%:*}; msg=${m#*:}
        rc2=0; run_wasm "$t/hdd.wasm" "$c" > "$t/hd.txt" 2>&1 || rc2=$?
        if [ "$rc2" = 0 ] || ! grep -q "free: $msg" "$t/hd.txt"; then hdok=0; fi
    done
    if [ "$hdok" = 1 ]; then ok "malloc debug: bad free reported at once"; else no "malloc debug: bad free"; fi
else
    no "malloc debug (compile/materialize)"
fi

# a million getenv/strerror/strsignal calls: no growth of the host scratch arena
if $CC -w -O0 "$here/scratch_loop.c" -o "$t/scratch_ref" &&
   $LCC "$here/scratch_loop.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/scratch.elf" &&
   $WASMMAT "$t/scratch.elf" -o "$t/scratch.wasm" &&
   $PY "$here/scratch_loop_check.py" --node "$NODE" --host "$WASMHOST" \
        --wasm "$t/scratch.wasm" --ref "$t/scratch_ref" > "$t/scratch.txt" 2>&1; then
    cat "$t/scratch.txt"
    ok "million getenv/strerror/strsignal: no scratch growth"
else
    cat "$t/scratch.txt" 2>/dev/null; no "million getenv/strerror/strsignal"
fi

# the same grid and control-flow fuzz as a whole program that prints the table itself
if $PYTCC -w -nostdlib -nostdinc -I"$LIBPY/libpy/include" -I"$top/include" -I"$t" "$t/fuzz_ref.c" \
        "$t/wasm_libc.o" "$t/libpy.a" -o "$t/fuzz_w.elf" &&
   $WASMMAT "$t/fuzz_w.elf" -o "$t/fuzz_w.wasm" &&
   run_wasm "$t/fuzz_w.wasm" > "$t/fuzz_w.txt" &&
   cmp -s "$t/fuzz_w.txt" "$t/fuzz_ref.txt"; then
    ok "fuzz, whole program"
else
    no "fuzz, whole program"
fi

# goto: the shapes by hand, then random jumps, with setjmp now and then
cp "$here/goto.c" "$t/goto_0.c"
for seed in 1 2 3; do $PY "$here/gen_goto_fuzz.py" $seed 60 "$t/goto_$seed.c"; done
for k in 0 1 2 3; do
    if $CC -w -O0 -fwrapv "$t/goto_$k.c" -o "$t/goto_ref" &&
       "$t/goto_ref" > "$t/goto_ref.txt" &&
       $LCC "$t/goto_$k.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/goto.elf" &&
       $WASMMAT "$t/goto.elf" -o "$t/goto.wasm"; then
        rc=0; run_wasm "$t/goto.wasm" > "$t/goto.txt" || rc=$?
        if [ $rc = 0 ] && cmp -s "$t/goto.txt" "$t/goto_ref.txt"; then ok "goto $k"; else no "goto $k (exit $rc)"; fi
    else
        no "goto $k (compile/materialize)"
    fi
done

# setjmp / longjmp against gcc (output and exit status)
if $CC -w -O0 "$here/sj.c" -o "$t/sj_ref" &&
   $LCC "$here/sj.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/sj.elf" &&
   $WASMMAT "$t/sj.elf" -o "$t/sj.wasm"; then
    rc=0; "$t/sj_ref" > "$t/sj_ref.txt" || rc=$?
    rc2=0; run_wasm "$t/sj.wasm" > "$t/sj.txt" || rc2=$?
    if [ "$rc" = "$rc2" ] && cmp -s "$t/sj_ref.txt" "$t/sj.txt"; then
        ok "setjmp (exit $rc2)"
    else
        no "setjmp (exit $rc2, gcc $rc)"
    fi
else
    no "setjmp (compile/materialize)"
fi

# setjmp UB: 3 compile errors, 3 traps (ISO C 7.13.1.1/7.13.2.1)
sjub=1
for c in 1 2 3; do
    $LCC -DCASE=$c "$here/sj_ub.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/sjub.elf" || sjub=0
    if $WASMMAT "$t/sjub.elf" -o "$t/sjub.wasm" 2>"$t/sjub.err"; then sjub=0; fi
    grep -q "ISO C 7.13.1.1 .*(UB)" "$t/sjub.err" || sjub=0
done
for c in 4 5 6; do
    $LCC -DCASE=$c "$here/sj_ub.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/sjub.elf" || sjub=0
    $WASMMAT "$t/sjub.elf" -o "$t/sjub.wasm" || sjub=0
    rc=0; run_wasm "$t/sjub.wasm" >/dev/null 2>"$t/sjub.err" || rc=$?
    if [ "$rc" != 134 ] || ! grep -q "(UB, ISO C 7.13" "$t/sjub.err"; then sjub=0; fi
done
if [ $sjub = 1 ]; then ok "setjmp_ub: 3 compile errors, 3 traps"; else no "setjmp_ub"; fi

# names, errno, dead, cond, exits, opt, inline, files: stdout and exit status as gcc
for k in names errno dead cond exits opt inline files; do
    kf=""; [ "$k" = names ] && kf="-fno-builtin"
    if $CC -w -O0 $kf "$here/$k.c" -o "$t/${k}_ref" &&
       $LCC "$here/$k.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/$k.elf" &&
       $WASMMAT "$t/$k.elf" -o "$t/$k.wasm"; then
        rc=0; "$t/${k}_ref" > "$t/${k}_ref.txt" || rc=$?
        rc2=0; run_wasm "$t/$k.wasm" > "$t/$k.txt" || rc2=$?
        if [ "$rc" = "$rc2" ] && cmp -s "$t/${k}_ref.txt" "$t/$k.txt"; then ok "$k"; else no "$k (exit $rc2, gcc $rc)"; fi
    else
        no "$k (compile/materialize)"
    fi
done

# files.c with stdout to a full disk
rc=0; rc2=0
"$t/files_ref" full 2> "$t/files_ref.err" > /dev/full || rc=$?
run_wasm "$t/files.wasm" full 2> "$t/files.err" > /dev/full || rc2=$?
if [ "$rc $rc2" = "3 3" ] && cmp -s "$t/files_ref.err" "$t/files.err"; then
    ok "files, stdout to a full disk"
else
    no "files, stdout to a full disk (gcc $rc, wasm $rc2)"
fi

# variable length arrays: scopes, UB, jumps; and a random scope fuzz
if $PY "$here/vla_check_wasm.py" "$t" "$CC" "$t/wasm_libc.o" "$t/libpy.a" \
        "$NODE" "$WASMHOST" "$top/tools/wasmmat.py" \
        $LCC > "$t/vla.log" 2>&1; then
    ok "vla: vla.c, stack.c, 7 UB cases, 17 jumps as gcc"
else
    cat "$t/vla.log"
    no "vla"
fi

if $PY "$here/gen_vla_fuzz.py" 1 25 "$t/vfuzz.c" &&
   $CC -w -O0 -fwrapv "$t/vfuzz.c" -o "$t/vfuzz_ref" && "$t/vfuzz_ref" > "$t/vfuzz_ref.txt" &&
   $LCC "$t/vfuzz.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/vfuzz.elf" &&
   $WASMMAT "$t/vfuzz.elf" -o "$t/vfuzz.wasm" &&
   run_wasm "$t/vfuzz.wasm" > "$t/vfuzz.txt" &&
   cmp -s "$t/vfuzz.txt" "$t/vfuzz_ref.txt"; then
    ok "vla fuzz"
else
    no "vla fuzz"
fi

# POSIX results, errno, structures; _exit(7)
if $CC -w "$here/posix.c" -o "$t/px_ref" &&
   $LCC "$here/posix.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/px.elf" &&
   $WASMMAT "$t/px.elf" -o "$t/px.wasm"; then
    rc=0; (cd "$t"; ./px_ref) > "$t/px_ref.txt" || rc=$?
    rc2=0; (cd "$t"; run_wasm "$t/px.wasm") > "$t/px.txt" || rc2=$?
    if [ "$rc" = 7 ] && [ "$rc2" = 7 ] && cmp -s "$t/px_ref.txt" "$t/px.txt"; then ok "posix"; else no "posix (gcc $rc, wasm $rc2)"; fi
else
    no "posix (compile/materialize)"
fi


# real programs from vos/programs, built without the network by tools/build_wasm.sh:
# busybox applets and shell scenarios against busybox.native, ffmpeg against build/ffmpeg.py
if sh "$top/tools/build_wasm.sh" "$t/wbuild" busybox busybox-yield ffmpeg sqlite3 tinycc > "$t/wbuild.log" 2>&1; then
    if $PY "$here/busybox_wasm_check.py" --native "$t/wbuild/busybox.native" \
            --node "$NODE" --host "$WASMHOST" --wasm "$t/wbuild/busybox.wasm" > "$t/bb.txt" 2>&1; then
        ok "busybox applets vs native"
    else
        cat "$t/bb.txt"; no "busybox applets vs native"
    fi
    if $PY "$here/busybox_sh_check.py" --native "$t/wbuild/busybox.native" \
            --node "$NODE" --host "$WASMHOST" --wasm "$t/wbuild/busybox.wasm" \
            --wasm-yield "$t/wbuild/busybox_yield.wasm" > "$t/bsh.txt" 2>&1; then
        ok "busybox sh: pipes, fork, wait, trap, 200 processes, scheduler yielding vs native"
    else
        cat "$t/bsh.txt"; no "busybox sh"
    fi
    # Interactive terminal through a real pty: prompt, arrows/history, Tab,
    # Backspace, Ctrl-C, Ctrl-D, stty, less, vi.  Without /dev/ptmx the script
    # prints SKIP and is not counted as a pass.
    if $PY "$here/wasmterm_pty_check.py" --native "$t/wbuild/busybox.native" \
            --node "$NODE" --host "$WASMHOST" --wasm "$t/wbuild/busybox.wasm" \
            > "$t/pty.txt" 2>&1; then
        if grep -q '^SKIP ' "$t/pty.txt"; then
            cat "$t/pty.txt"
        else
            ok "busybox pty: prompt, history, Tab, Ctrl-C, Ctrl-D, stty, less, vi vs native"
        fi
    else
        cat "$t/pty.txt"; no "busybox pty"
    fi
    if $PY "$here/ffmpeg_wasm_check.py" --node "$NODE" --host "$WASMHOST" \
            --wasm "$t/wbuild/ffmpeg.wasm" --ffmpeg-py "$top/../build/ffmpeg.py" \
            --libpy "$LIBPY" > "$t/ff.txt" 2>&1; then
        ok "ffmpeg ppm->bmp vs build/ffmpeg.py"
    else
        cat "$t/ff.txt"; no "ffmpeg"
    fi
    if $PY "$here/busybox_programs_check.py" --native "$t/wbuild/busybox.native" \
            --node "$NODE" --host "$WASMHOST" --busybox "$t/wbuild/busybox.wasm" \
            --progdir "$t/wbuild" --pytcc "$PYTCC" --wasmmat "$top/tools/wasmmat.py" \
            > "$t/bp.txt" 2>&1; then
        ok "busybox sh: sqlite3, tcc, ffmpeg by PATH"
    else
        cat "$t/bp.txt"; no "busybox programs by PATH"
    fi
    if $NODE "$here/wasmcore_vm_check.js" --busybox "$t/wbuild/busybox.wasm" \
            --busybox-yield "$t/wbuild/busybox_yield.wasm" \
            --sqlite3 "$t/wbuild/sqlite3.wasm" --tcc "$t/wbuild/tcc.wasm" \
            --pytcc "$PYTCC" > "$t/vm.txt" 2>&1; then
        grep '^MEASURE' "$t/vm.txt" || true
        ok "wasm core in vm (no node globals, in-memory fs)"
    else
        cat "$t/vm.txt"; no "wasm core in vm"
    fi
else
    tail -20 "$t/wbuild.log"; no "build_wasm.sh busybox ffmpeg"
fi

# fork/exec/pipe/dup2/waitpid as a shell uses them; forks.c and pipes.c need
# pthread_create and are listed at the end.  The commands procs.c execs
# (printf, sort, head, yes, sh, true) are busybox applets from $t/wbuild,
# built by the real-programs block above.
if $CC -w "$here/procs.c" -o "$t/procs_ref" &&
   "$t/procs_ref" > "$t/procs_ref.txt" &&
   $LCC "$here/procs.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/procs.elf" &&
   $WASMMAT "$t/procs.elf" -o "$t/procs.wasm" --copy-stack; then
    rc2=0; WASMGEN_PROGDIR="$t/wbuild" run_wasm "$t/procs.wasm" > "$t/procs.txt" || rc2=$?
    if [ "$rc2" = 0 ] && cmp -s "$t/procs_ref.txt" "$t/procs.txt"; then
        ok "procs (fork/exec/pipe/dup2/waitpid)"
    else
        no "procs (exit $rc2)"
    fi
else
    no "procs (compile/materialize)"
fi

# signals: handlers and masks; without a handler the signal ends the program
if $CC -w "$here/signals.c" -o "$t/sg_ref" &&
   $LCC "$here/signals.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/sg.elf" &&
   $WASMMAT "$t/sg.elf" -o "$t/sg.wasm"; then
    rc=0; "$t/sg_ref" > "$t/sg_ref.txt" 2>&1 || rc=$?
    rc2=0; run_wasm "$t/sg.wasm" > "$t/sg.txt" 2>&1 || rc2=$?
    if [ "$rc" = "$rc2" ] && cmp -s "$t/sg_ref.txt" "$t/sg.txt" &&
       $PY "$here/signals_check.py" "$t/sg_ref" "$t/sg.wasm" >/dev/null; then
        ok "signals"
    else
        no "signals (gcc $rc, wasm $rc2)"
    fi
else
    no "signals (compile/materialize)"
fi

# volatile: every access in the IR (behavior; the source-level check is pymat's)
if $CC -w "$here/volatile.c" -o "$t/vol_ref" &&
   $LCC "$here/volatile.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/vol.elf" &&
   $WASMMAT "$t/vol.elf" -o "$t/vol.wasm"; then
    rc=0; "$t/vol_ref" > "$t/vol_ref.txt" || rc=$?
    rc2=0; run_wasm "$t/vol.wasm" > "$t/vol.txt" || rc2=$?
    if [ "$rc" = "$rc2" ] && cmp -s "$t/vol_ref.txt" "$t/vol.txt"; then ok "volatile (exit $rc2)"; else no "volatile (gcc $rc, wasm $rc2)"; fi
else
    no "volatile (compile/materialize)"
fi

# always_inline: behavior against the reference
if $CC -w -fno-builtin -Dinline= "-D__attribute__(x)=" "$here/ainline.c" -o "$t/ai_ref" &&
   $LCC "$here/ainline.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/ai.elf" &&
   $WASMMAT "$t/ai.elf" -o "$t/ai.wasm"; then
    "$t/ai_ref" > "$t/ai_ref.txt"
    rc2=0; run_wasm "$t/ai.wasm" > "$t/ai.txt" || rc2=$?
    if [ $rc2 = 0 ] && cmp -s "$t/ai_ref.txt" "$t/ai.txt"; then ok "ainline"; else no "ainline (exit $rc2)"; fi
else
    no "ainline (compile/materialize)"
fi

# scanf and a format with more conversions than pointers
if $CC -w "$here/scanf.c" -o "$t/scanf.ref" &&
   "$t/scanf.ref" "$t/sf.tmp" < "$here/scanf.txt" > "$t/scanf_ref.txt" &&
   $LCC "$here/scanf.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/scanf.elf" &&
   $WASMMAT "$t/scanf.elf" -o "$t/scanf.wasm"; then
    rc2=0; run_wasm "$t/scanf.wasm" "$t/sf.tmp" < "$here/scanf.txt" > "$t/scanf.txt" || rc2=$?
    if [ $rc2 = 0 ] && cmp -s "$t/scanf_ref.txt" "$t/scanf.txt"; then ok "scanf"; else no "scanf (exit $rc2)"; fi
else
    no "scanf (compile/materialize)"
fi
printf '#include <stdio.h>\nint main() { int a; return sscanf("1 2", "%%d %%d", &a); }\n' > "$t/sfew.c"
if $LCC "$t/sfew.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/sfew.elf" &&
   $WASMMAT "$t/sfew.elf" -o "$t/sfew.wasm"; then
    rc2=0; run_wasm "$t/sfew.wasm" > "$t/sfew.txt" 2>&1 || rc2=$?
    if [ $rc2 != 0 ] && grep -q "more pointers" "$t/sfew.txt"; then ok "scanf: a missing pointer"; else no "scanf: a missing pointer (exit $rc2)"; fi
else
    no "scanf: a missing pointer (compile/materialize)"
fi

# getopt/optarg/optind and regular expressions
for n in getopt getopt_own regex; do
    if $CC -w "$here/$n.c" -o "$t/$n.ref" &&
       "$t/$n.ref" > "$t/${n}_ref.txt" 2> "$t/${n}_ref.err" &&
       $LCC -w "$here/$n.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/$n.elf" &&
       $WASMMAT "$t/$n.elf" -o "$t/$n.wasm"; then
        rc2=0; run_wasm "$t/$n.wasm" > "$t/$n.txt" 2> "$t/$n.err" || rc2=$?
        if [ $rc2 = 0 ] && cmp -s "$t/$n.txt" "$t/${n}_ref.txt" &&
           cmp -s "$t/$n.err" "$t/${n}_ref.err"; then ok "$n"; else no "$n (exit $rc2)"; fi
    else
        no "$n (compile/materialize)"
    fi
done

# addresses at the end of an object of a frame, and outside of it
for n in frame_ends frame_outside; do
    if $CC -w "$here/$n.c" -o "$t/$n.ref" &&
       "$t/$n.ref" > "$t/${n}_ref.txt" &&
       $LCC -w "$here/$n.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/$n.elf" &&
       $WASMMAT "$t/$n.elf" -o "$t/$n.wasm"; then
        rc2=0; run_wasm "$t/$n.wasm" > "$t/$n.txt" || rc2=$?
        if [ $rc2 = 0 ] && cmp -s "$t/$n.txt" "$t/${n}_ref.txt"; then ok "$n"; else no "$n (exit $rc2)"; fi
    else
        no "$n (compile/materialize)"
    fi
done

# noreturn: the normal return path (the trap path has no message in wasm, see below)
if $LCC "$here/noreturn.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/nr.elf" &&
   $WASMMAT "$t/nr.elf" -o "$t/nr.wasm"; then
    rc2=0; run_wasm "$t/nr.wasm" > "$t/nr.txt" || rc2=$?
    if [ "$rc2" = 7 ] && [ "$(cat "$t/nr.txt")" = "2 2 2 3 4 5 " ]; then ok "noreturn (exit 7)"; else no "noreturn (exit $rc2)"; fi
else
    no "noreturn (compile/materialize)"
fi

# parentheses in string initializers; a long ladder of early returns
for n in paren_str ladder; do
    if $CC -w -O0 "$here/$n.c" -o "$t/${n}_ref" &&
       "$t/${n}_ref" > "$t/${n}_ref.txt" &&
       $LCC "$here/$n.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/$n.elf" &&
       $WASMMAT "$t/$n.elf" -o "$t/$n.wasm"; then
        rc2=0; run_wasm "$t/$n.wasm" > "$t/$n.txt" || rc2=$?
        if [ $rc2 = 0 ] && cmp -s "$t/$n.txt" "$t/${n}_ref.txt"; then ok "$n"; else no "$n (exit $rc2)"; fi
    else
        no "$n (compile/materialize)"
    fi
done

# objects, a library (ar), a partial link (-r); an unused library member is not linked
if $CC -w "$here/link/main.c" "$here/link/add.c" "$here/link/mul.c" -o "$t/lk_ref" &&
   "$t/lk_ref" > "$t/lk_ref.txt"; then
    lk=1
    for f in main add mul unused; do $LCC -c "$here/link/$f.c" -o "$t/lk_$f.o" || lk=0; done
    $PYTCC -ar rcs "$t/liblk.a" "$t/lk_add.o" "$t/lk_mul.o" "$t/lk_unused.o" || lk=0
    $LCC -r "$t/lk_add.o" "$t/lk_mul.o" -o "$t/lk_r.o" || lk=0
    $LCC "$t/lk_main.o" "$t/lk_add.o" "$t/lk_mul.o" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/lk_objs.elf" || lk=0
    $LCC "$t/lk_main.o" -L"$t" -llk "$t/wasm_libc.o" "$t/libpy.a" -o "$t/lk_lib.elf" || lk=0
    $LCC "$t/lk_main.o" "$t/lk_r.o" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/lk_part.elf" || lk=0
    for k in objs lib part; do
        if [ $lk = 1 ] && $WASMMAT "$t/lk_$k.elf" -o "$t/lk_$k.wasm" &&
           run_wasm "$t/lk_$k.wasm" > "$t/lk_$k.txt" && cmp -s "$t/lk_$k.txt" "$t/lk_ref.txt"; then
            :
        else
            lk=0
        fi
    done
    if [ $lk = 1 ] && grep -q never_used "$t/lk_lib.wasm"; then lk=0; fi
    if [ $lk = 1 ]; then ok "link: objects, library, partial link"; else no "link"; fi
else
    no "link (gcc reference)"
fi

# --yield-loops: loop back edges count down a global budget and ask the
# scheduler for a slice; the output must stay as gcc's
cat > "$t/yl.c" <<'C'
#include <stdio.h>
int main(void) {
    unsigned long h = 0;
    for (int i = 0; i < 200000; i++)
        for (int j = 0; j < 3; j++)
            h = h * 33 + (unsigned long)(i ^ j);
    printf("%lu\n", h);
    return 0;
}
C
if $CC -w -O0 "$t/yl.c" -o "$t/yl_ref" && "$t/yl_ref" > "$t/yl_ref.txt" &&
   $LCC "$t/yl.c" "$t/wasm_libc.o" "$t/libpy.a" -o "$t/yl.elf" &&
   $WASMMAT "$t/yl.elf" -o "$t/yl.wasm" --copy-stack --yield-loops 1000 &&
   run_wasm "$t/yl.wasm" > "$t/yl.txt" &&
   cmp -s "$t/yl_ref.txt" "$t/yl.txt"; then
    ok "--yield-loops: loop budget yields, output as gcc"
else
    no "--yield-loops"
fi

# tcc in wasm compiling hello.c, tcc.c and foldub.c byte by byte as its native twin
if PYTCC="$PYTCC" sh "$here/selfhost_wasm.sh" "$t/sh" "$t/libpy.a" "$t/wasm_libc.o"; then
    ok "selfhost wasm: hello.o, tcc.o, foldub.o, target PY tcc.o"
else
    no "selfhost wasm"
fi

# tests2 against the C library: tests2.pass, with the known wasm non-passing listed
$PY "$here/tests2.py" --py-tcc "$PYTCC" --materializer "$top/tools/wasmmat.py" \
    --node "$NODE" --wasmhost "$WASMHOST" --wasm-libc "$t/wasm_libc.o" \
    --gate "$here/tests2.pass" --allow-fail "$here/tests2.wasm.fail" > "$t/tests2.txt" 2>&1
rc=$?
grep -E '^(FAIL|ERR|tests2 gate|  not passing)' "$t/tests2.txt"
if [ $rc = 0 ]; then ok "tests2"; else no "tests2"; fi

echo
echo "wasm gates passed: $passed"
# Gates of tests/pygen/run.sh that wasmmat/node does not cover yet (not failures):
cat <<'EOF'
gates of tests/pygen/run.sh not covered by run_wasm.sh:
    tasks, -fstacks, scanf_tasks: LibPy tasks need threads/generators across the
        host boundary; node runs one synchronous wasm stack, and Atomics.wait is
        not available without SharedArrayBuffer on a foreign page
    noreturn trap: `.noreturn` becomes wasm `unreachable`, a trap without the
        LibPy message "noreturn function returned to pick (UB...)"
    volatile_check: checks the generated Python source for reads; wasmmat has no
        Python source, its runtime behavior matches (PASS volatile)
    ainline inline checks: pymat inlines always_inline functions in the generated
        Python source; wasmmat compiles every IR function, behavior matches
    align_escape, align_refuted, align_trap, alloc_align, pyinsights:
        about the alignment analysis / -fsanitize=alignment; wasm needs none
    f2i_check: float -> integer trap/saturate harness, depends on the same
    tests2: 124_atomic_counter and 144_tls fail with "pthread_create is not
        supported in node" (no threads without SharedArrayBuffer);
        90_struct-init and 119_random_stuff are outside tests2.pass and give
        ERR compile
    forks.c, pipes.c: multithreaded fork and pipe tests; pthread_create is not
        supported in node without SharedArrayBuffer/threads (procs.c passes)
EOF
if [ -n "$failed" ]; then
    echo "wasm gates failed:$failed"
    exit 1
fi
