#!/bin/sh
# pygen stage gates that exist so far (docs/PYGEN.md). Usage: tests/pygen/run.sh [py-tcc]
set -e
here=$(cd "$(dirname "$0")" && pwd)
top=$(cd "$here/../.." && pwd)
PYTCC=${1:-$top/py-tcc}
PYMAT="python3 $top/tools/pymat.py"
PYMOD="$PYMAT -fno-whole-program"      # for modules whose functions a test calls itself
CC=${CC:-gcc}
LIBPY="$top/lib/py"
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT

# stage 1: return 42 through compile -> link -> materialize -> run
$PYTCC -nostdlib "$here/return42.c" -o "$t/r42"
$PYMAT "$t/r42" -o "$t/r42.py"
rc=0; python3 "$t/r42.py" || rc=$?
[ "$rc" = 42 ] || { echo "FAIL return42: exit $rc"; exit 1; }
echo "PASS return42"

# stage 1: straight-line integer arithmetic against gcc -fwrapv
$PYTCC -nostdlib "$here/arith1.c" -o "$t/a1"
$PYMOD "$t/a1" -o "$t/arith1.py"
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
$PYMOD "$t/alu2.elf" -o "$t/alu2.py"
python3 "$here/alu2_check.py" "$t"

# stage 3: control flow (if/loops/switch/&&/||/?:/break/continue, goto) — every function over a value grid against gcc -fwrapv
python3 "$here/gen_grid_ref.py" ctl "$t/ctl_ref.c"
$CC -w -O0 -fwrapv -I"$here" "$t/ctl_ref.c" -o "$t/ctl_ref"
"$t/ctl_ref" > "$t/ctl_ref.txt"
$PYTCC -nostdlib "$here/ctl.c" -o "$t/ctl.elf"
$PYMOD "$t/ctl.elf" -o "$t/ctl.py"
python3 "$here/grid_check.py" "$t/ctl.py" "$t/ctl_ref.txt"

# stage 3: random nested loops and switches (fixed seed) against gcc
python3 "$here/gen_ctl_fuzz.py" 1 60 "$t/fuzz.c"
python3 "$here/gen_grid_ref.py" "$t/fuzz" "$t/fuzz_ref.c"
$CC -w -O0 -fwrapv -I"$t" "$t/fuzz_ref.c" -o "$t/fuzz_ref"
"$t/fuzz_ref" > "$t/fuzz_ref.txt"
$PYTCC -nostdlib "$t/fuzz.c" -o "$t/fuzz.elf"
$PYMOD "$t/fuzz.elf" -o "$t/fuzz.py"
python3 "$here/grid_check.py" "$t/fuzz.py" "$t/fuzz_ref.txt"
python3 "$top/tools/pycabi.py" -o "$t/libpy.a"
# the same as a whole program that prints the table itself: arguments known at every call
$PYTCC -w -nostdlib -nostdinc -I"$LIBPY/libpy/include" -I"$top/include" -I"$t" "$t/fuzz_ref.c" \
    "$t/libpy.a" -o "$t/fuzz_w.elf"
for f in "" -finline-functions; do
    $PYMAT $f "$t/fuzz_w.elf" -o "$t/fuzz_w.py"
    PYTHONPATH="$LIBPY" python3 "$t/fuzz_w.py" > "$t/fuzz_w.txt"
    cmp "$t/fuzz_w.txt" "$t/fuzz_ref.txt" && echo "PASS fuzz, whole program $f"
done

# goto (pygoto): the shapes by hand, then random jumps, with setjmp now and then
cp "$here/goto.c" "$t/goto_0.c"
for seed in 1 2 3; do python3 "$here/gen_goto_fuzz.py" $seed 60 "$t/goto_$seed.c"; done
for k in 0 1 2 3; do
    $CC -w -O0 -fwrapv "$t/goto_$k.c" -o "$t/goto_ref"
    "$t/goto_ref" > "$t/goto_ref.txt"
    $PYTCC -w -nostdlib -nostdinc -I"$LIBPY/libpy/include" -I"$top/include" "$t/goto_$k.c" \
        "$t/libpy.a" -o "$t/goto.elf"
    for f in "" -finline-functions; do
        $PYMAT $f "$t/goto.elf" -o "$t/goto.py"
        PYTHONPATH="$LIBPY" python3 "$t/goto.py" > "$t/goto.txt"
        cmp "$t/goto.txt" "$t/goto_ref.txt" && echo "PASS goto $k $f"
    done
done

# stage 4: memory (frame objects, arrays, structs, unions, bitfields, packed,
# globals, pointers) through LibPy's intrinsics
python3 "$LIBPY/tests/test_libpy.py" > "$t/libpy.txt" || { tail -20 "$t/libpy.txt"; exit 1; }
tail -1 "$t/libpy.txt"
python3 "$here/gen_grid_ref.py" mem "$t/mem_ref.c"
$CC -w -O0 -fwrapv -I"$here" "$t/mem_ref.c" -o "$t/mem_ref"
"$t/mem_ref" > "$t/mem_ref.txt"
$PYTCC -nostdlib "$here/mem.c" -o "$t/mem.elf"
$PYMOD "$t/mem.elf" -o "$t/mem.py"
PYTHONPATH="$LIBPY" python3 "$here/grid_check.py" "$t/mem.py" "$t/mem_ref.txt"

# stage 5: calls (recursion, every parameter/result width, structures by
# value and as results, `...` with va_list, function pointers)
python3 "$here/gen_grid_ref.py" call "$t/call_ref.c"
$CC -w -O0 -fwrapv -I"$here" "$t/call_ref.c" -o "$t/call_ref"
"$t/call_ref" > "$t/call_ref.txt"
$PYTCC -nostdlib "$here/call.c" -o "$t/call.elf"
$PYMOD "$t/call.elf" -o "$t/call.py"
PYTHONPATH="$LIBPY" python3 "$here/grid_check.py" "$t/call.py" "$t/call_ref.txt"

# alignment (docs/PYGEN.md, 21.12): forks (flag, versioned loops), slow where the
# check cannot leave the loop, packed fields, proven addresses — misaligned on
# purpose, against gcc on x86-64; then the avalanche (budget 0: every fork slow)
python3 "$here/gen_grid_ref.py" align "$t/align_ref.c"
$CC -w -O0 -fwrapv -I"$here" "$t/align_ref.c" -o "$t/align_ref"
"$t/align_ref" > "$t/align_ref.txt"
$PYTCC -nostdlib "$here/align.c" -o "$t/align.elf"
$PYMOD "$t/align.elf" -o "$t/align.py"
grep -q '_ok' "$t/align.py" || { echo "FAIL align: no fork in the code"; exit 1; }
PYTHONPATH="$LIBPY" python3 "$here/grid_check.py" "$t/align.py" "$t/align_ref.txt"
python3 - "$top/tools" "$t/align.elf" "$t/align_slow.py" "$LIBPY" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import pyalign, pymat
pyalign.BUDGET = 0.0
src = pymat.materialize(open(sys.argv[2], "rb").read(), sys.argv[4], pymat.Options(whole=False))
assert "if _ok" not in src, "avalanche: a loop is still versioned"
open(sys.argv[3], "w").write(src)
PY
PYTHONPATH="$LIBPY" python3 "$here/grid_check.py" "$t/align_slow.py" "$t/align_ref.txt" | sed 's/^/avalanche /'
# pyinsights (skeleton): the source with conversions and alignment facts
python3 "$top/tools/pyinsights.py" "$t/align.elf" > "$t/insights.txt"
grep -q "claim(4):[0-9]* + (≡ 0 (mod 4)) → loop version" "$t/insights.txt" \
    && grep -q "integer promotion" "$t/insights.txt" \
    && echo "PASS pyinsights" || { head -30 "$t/insights.txt"; exit 1; }
# a cast refuted by its address does not compile; -fsanitize=alignment traps
$PYTCC -nostdlib "$here/align_refuted.c" -o "$t/refuted.elf"
if $PYMAT "$t/refuted.elf" -o "$t/refuted.py" 2>"$t/refuted.err"; then
    echo "FAIL align_refuted: compiled"; exit 1
fi
grep -q "claims alignment 4, but the address 0x[0-9a-f]* is 2 mod 4" "$t/refuted.err" \
    && echo "PASS align_refuted" || { cat "$t/refuted.err"; exit 1; }
$PYTCC -nostdlib "$here/align_trap.c" -o "$t/trap.elf"
$PYMAT -fsanitize=alignment "$t/trap.elf" -o "$t/trap.py"
if PYTHONPATH="$LIBPY" python3 "$t/trap.py" 2>"$t/trap.err"; then
    echo "FAIL align_trap: no trap"; exit 1
fi
grep -q "misaligned address .* 4-byte access (-fsanitize=alignment" "$t/trap.err" \
    && echo "PASS align_trap" || { cat "$t/trap.err"; exit 1; }
# the same promise broken where the cast is not: a return, a parameter, memory, a loop,
# assume_aligned — gcc's sanitizer names every one, ours must too, and nothing when it holds
for off in 1 0; do
    $CC -w -O0 -DOFF=$off -fsanitize=alignment "$here/align_escape.c" -o "$t/esc$off.ref"
    $PYTCC -w -DOFF=$off -nostdlib "$here/align_escape.c" -o "$t/esc$off.elf"
    $PYMAT -fsanitize=alignment "$t/esc$off.elf" -o "$t/esc$off.py"
done
bad=""; n=0; a=""
for way in 0 1 2 3 4 5 6 7 8 9 10 11; do
    for off in 1 0; do
        ref=-; ! "$t/esc$off.ref" $a 2>&1 | grep -q "runtime error" || ref=trap
        got=-; rc=0; PYTHONPATH="$LIBPY" python3 "$t/esc$off.py" $a > "$t/esc.txt" 2>&1 || rc=$?
        if grep -q "misaligned address .*-fsanitize=alignment" "$t/esc.txt"; then got=trap
        elif [ $rc != 0 ]; then got="exit $rc"; fi
        n=$((n + 1)); [ "$ref" = "$got" ] || bad="$bad
    way $way, off $off: gcc $ref, pygen $got"
    done
    a="$a x"
done
[ -z "$bad" ] && echo "PASS align_escape: $n/$n" || { echo "FAIL align_escape:$bad"; exit 1; }
# memory from an allocator is aligned, also behind wrappers and `void *`: -Walign names the
# lines marked UNPROVEN and no other
$CC -w "$here/alloc_align.c" -o "$t/aa.ref" && "$t/aa.ref" > "$t/aa_ref.txt"
$PYTCC -w -nostdlib -nostdinc -I"$LIBPY/libpy/include" "$here/alloc_align.c" "$t/libpy.a" -o "$t/aa.elf"
$PYMAT -Walign "$t/aa.elf" -o "$t/aa.py" 2>"$t/aa.err" || { cat "$t/aa.err"; exit 1; }
PYTHONPATH="$LIBPY" python3 "$t/aa.py" > "$t/aa_our.txt"
grep -n UNPROVEN "$here/alloc_align.c" | grep -v "^[1-9]:" | cut -d: -f1 > "$t/aa_want"
sed -n 's/.*alloc_align.c:\([0-9]*\): alignment.*not proven.*/\1/p' "$t/aa.err" | sort -nu > "$t/aa_got"
$PYTCC -w -DOWN -nostdlib "$here/alloc_align.c" "$t/libpy.a" -o "$t/own.elf"
if $PYMAT "$t/own.elf" -o "$t/own.py" 2>"$t/own.err"; then
    echo "FAIL alloc_align: a crooked malloc of the program's own compiled"; exit 1
fi
grep -q "claims alignment 8, but the address .* 4 mod 8" "$t/own.err" || { cat "$t/own.err"; exit 1; }
# the table of the translator against the allocators themselves
PYTHONPATH="$LIBPY:$top/tools:$t" python3 - <<'PY'
import random, pyalign, aa
from libpy import cabi as c
r = random.Random(1)
live = []
for k in range(3000):
    n = r.choice((0, 1, 7, 8, 9, 24, 100, 255, 256, 1000, 5000))
    al = 1 << r.randrange(0, 13)
    s = c._heap.malloc(16)
    aa.M.buf[s:s + 4] = b"abc\0"
    got = {"malloc": c.malloc(n), "calloc": c.calloc(n, 3), "realloc": c.realloc(c.malloc(5), n + 1),
           "strdup": c.strdup(s), "strndup": c.strndup(s, 2), "aligned_alloc": c.aligned_alloc(al, n)}
    if k % 100 == 0:
        got["mmap"] = c.mmap(0, n + 1, 3, 0x22, -1, 0)
    for nm, p in got.items():
        want = pyalign.RETURNS[nm] or max(al, 8)
        assert p and p % want == 0, (nm, n, al, p)
        if nm != "mmap":
            live.append(p)
    while len(live) > 60:
        c.free(live.pop(r.randrange(len(live))))
assert set(got) | {"alloca", "mmap"} == set(pyalign.RETURNS), "a name without a check"
d = c._heap.malloc(64)
aa.M.buf[d:d + 8] = b"ab\0ab\0\0\0"
for nm in sorted(pyalign.SAME):
    a = (d, d + 3) if nm in ("strcpy", "strcat") else (d, 0, 4) if nm == "memset" else (d, d + 3, 2)
    assert getattr(c, nm)(*a) == d, nm
PY
cmp "$t/aa_ref.txt" "$t/aa_our.txt" && cmp "$t/aa_want" "$t/aa_got" && echo "PASS alloc_align" \
    || { echo "FAIL alloc_align: unproven lines, wanted" $(cat "$t/aa_want") "got" $(cat "$t/aa_got"); exit 1; }

# frames: only what lives in memory; a leaf may take the whole stack
$CC -w "$here/frames.c" -o "$t/frames.ref" && "$t/frames.ref" > "$t/frames_ref.txt"
$PYTCC -w -nostdlib -nostdinc -I"$LIBPY/libpy/include" "$here/frames.c" "$t/libpy.a" -o "$t/frames.elf"
$PYMAT "$t/frames.elf" -o "$t/frames.py"
PYTHONPATH="$LIBPY" python3 "$t/frames.py" > "$t/frames_our.txt"
cmp "$t/frames_ref.txt" "$t/frames_our.txt" && python3 "$here/frames_check.py" "$here/frames.c" "$t/frames.py" \
    && echo "PASS frames" || { echo "FAIL frames"; exit 1; }
# stage 6: float and double — operators, conversions, memory, calls, `...` over
# boundary values (signed zeros, subnormals, inf, NaN) against gcc
python3 "$here/gen_flt.py" "$t"
$CC -w -O0 -I"$t" "$t/flt_ref.c" -o "$t/flt_ref"
"$t/flt_ref" > "$t/flt_ref.txt"
$PYTCC -nostdlib "$t/flt.c" -o "$t/flt.elf"
$PYMOD "$t/flt.elf" -o "$t/flt.py"
PYTHONPATH="$LIBPY" python3 "$here/flt_check.py" "$t"

# float -> integer out of range: trap (against gcc's sanitizer) or saturate; the same
# in a constant and at run time
python3 "$here/f2i_check.py" "$t" "$CC" $PYTCC $PYMOD

# stage 6: setjmp / longjmp against gcc (output and exit status), and the UB of
# ISO C 7.13 that pygen stops: a compile error or a trap
LCC="$PYTCC -nostdlib -nostdinc -I$LIBPY/libpy/include -I$top/include"
$CC -w -O0 "$here/sj.c" -o "$t/sj_ref"
rc=0; "$t/sj_ref" > "$t/sj_ref.txt" || rc=$?
$LCC "$here/sj.c" "$t/libpy.a" -o "$t/sj.elf"
$PYMAT "$t/sj.elf" -o "$t/sj.py"
rc2=0; PYTHONPATH="$LIBPY" python3 "$t/sj.py" > "$t/sj.txt" || rc2=$?
if cmp -s "$t/sj_ref.txt" "$t/sj.txt" && [ "$rc" = "$rc2" ]; then echo "PASS setjmp"
else diff "$t/sj_ref.txt" "$t/sj.txt"; echo "FAIL setjmp: exit $rc2, gcc $rc"; exit 1; fi
for c in 1 2 3; do
    $LCC -DCASE=$c "$here/sj_ub.c" "$t/libpy.a" -o "$t/sjub.elf"
    if $PYMAT "$t/sjub.elf" -o "$t/sjub.py" 2>"$t/sjub.err"; then
        echo "FAIL setjmp_ub $c: compiled"; exit 1; fi
    grep -q "ISO C 7.13.1.1 .*(UB)" "$t/sjub.err" || { cat "$t/sjub.err"; exit 1; }
done
for c in 4 5 6; do
    $LCC -DCASE=$c "$here/sj_ub.c" "$t/libpy.a" -o "$t/sjub.elf"
    $PYMAT "$t/sjub.elf" -o "$t/sjub.py"
    rc=0; PYTHONPATH="$LIBPY" python3 "$t/sjub.py" >/dev/null 2>"$t/sjub.err" || rc=$?
    [ "$rc" = 134 ] && grep -q "(UB, ISO C 7.13" "$t/sjub.err" \
        || { cat "$t/sjub.err"; echo "FAIL setjmp_ub $c: exit $rc"; exit 1; }
done
echo "PASS setjmp_ub: 3 compile errors, 3 traps"

# C functions named like Python builtins, keywords and the names of the generated code
$CC -w -O0 -fno-builtin "$here/names.c" -o "$t/names_ref"
"$t/names_ref" > "$t/names_ref.txt"
$LCC "$here/names.c" "$t/libpy.a" -o "$t/names.elf"
$PYMAT "$t/names.elf" -o "$t/names.py"
PYTHONPATH="$LIBPY" python3 "$t/names.py" > "$t/names.txt"
cmp "$t/names.txt" "$t/names_ref.txt" && echo "PASS names"

# errno.c: the first error of a program is seen in errno; write() to a bad descriptor
# returns.  dead.c: calls in branches that are not compiled.  cond.c: shapes of && and ||;
# exits.c: branches that leave by return, break, continue.  opt.c: what pyopt may not break
# inline.c: what pyinline may not break.  files.c: LibPy on a full disk, names of files
for k in errno dead cond exits opt inline files; do
    $CC -w "$here/$k.c" -o "$t/${k}_ref"
    "$t/${k}_ref" > "$t/${k}_ref.txt"
    $LCC "$here/$k.c" "$t/libpy.a" -o "$t/$k.elf"
    for f in "" -finline-functions; do
        $PYMAT $f "$t/$k.elf" -o "$t/$k.py"
        PYTHONPATH="$LIBPY" python3 "$t/$k.py" > "$t/$k.txt"
        cmp "$t/$k.txt" "$t/${k}_ref.txt" && echo "PASS $k $f"
    done
done

# POSIX: results, errno, structures as in glibc; _exit(7) loses what is not flushed
$CC -w "$here/posix.c" -o "$t/px_ref"
$LCC "$here/posix.c" "$t/libpy.a" -o "$t/px.elf"
$PYMAT "$t/px.elf" -o "$t/px.py"
rc=0; (cd "$t"; ./px_ref) > "$t/px_ref.txt" || rc=$?; [ "$rc" = 7 ]
rc=0; (cd "$t"; PYTHONPATH="$LIBPY" python3 "$t/px.py") > "$t/px.txt" || rc=$?; [ "$rc" = 7 ]
cmp "$t/px.txt" "$t/px_ref.txt" && echo "PASS posix"

# signals: handlers and masks as with glibc; without a handler the signal ends the program
$CC -w "$here/signals.c" -o "$t/sg_ref"
$LCC "$here/signals.c" "$t/libpy.a" -o "$t/sg.elf"
$PYMAT "$t/sg.elf" -o "$t/sg.py"
"$t/sg_ref" > "$t/sg_ref.txt" 2>&1
PYTHONPATH="$LIBPY" python3 "$t/sg.py" > "$t/sg.txt" 2>&1
cmp "$t/sg.txt" "$t/sg_ref.txt"
PYTHONPATH="$LIBPY" python3 "$here/signals_check.py" "$t/sg_ref" "$t/sg.py"

# volatile: every access in the IR, and as many reads in the module
$CC -w "$here/volatile.c" -o "$t/vol_ref"
$LCC "$here/volatile.c" "$t/libpy.a" -o "$t/vol.elf"
rc=0; "$t/vol_ref" || rc=$?
for o in -O0 -O1 -fno-whole-program; do
    $PYMAT $o "$t/vol.elf" -o "$t/vol$o.py"
    rc2=0; PYTHONPATH="$LIBPY" python3 "$t/vol$o.py" || rc2=$?
    [ $rc = $rc2 ] || { echo "FAIL volatile $o: exit $rc2, gcc $rc"; exit 1; }
done
python3 "$here/volatile_check.py" "$here/volatile.c" "$t/vol.elf" "$t"/vol-*.py

# always_inline: from the source to the module, without a key
$CC -w -fno-builtin -Dinline= "-D__attribute__(x)=" "$here/ainline.c" -o "$t/ai_ref"
$LCC "$here/ainline.c" "$t/libpy.a" -o "$t/ai.elf"
for f in "" -fno-inline-functions -finline-functions; do
    $PYMAT $f "$t/ai.elf" -o "$t/ai.py"
    PYTHONPATH="$LIBPY" python3 "$t/ai.py" > "$t/ai.txt"
    "$t/ai_ref" | cmp - "$t/ai.txt"
    if grep "^def in_" "$t/ai.py"; then echo "FAIL ainline $f: still there"; exit 1; fi
    [ "$f" = -finline-functions ] || [ "$(grep -c "^def out_" "$t/ai.py")" = 4 ] \
        || { echo "FAIL ainline $f: too much is gone"; exit 1; }
    echo "PASS ainline $f"
done

rc=0; rc2=0
"$t/files_ref" full 2> "$t/files_ref.txt" > /dev/full || rc=$?
PYTHONPATH="$LIBPY" python3 "$t/files.py" full 2> "$t/files.txt" > /dev/full || rc2=$?
cmp "$t/files.txt" "$t/files_ref.txt" && [ "$rc $rc2" = "3 3" ] && echo "PASS files, stdout to a full disk"

# variable length arrays: scopes, UB, jumps
python3 "$here/vla_check.py" "$t" "$CC" "$t/libpy.a" "$LIBPY" "$top/tools/pymat.py" $LCC

# random scopes of arrays on both sides of the stack limit (fixed seed) against gcc
python3 "$here/gen_vla_fuzz.py" 1 25 "$t/vfuzz.c"
$CC -w -O0 -fwrapv "$t/vfuzz.c" -o "$t/vfuzz_ref"
"$t/vfuzz_ref" > "$t/vfuzz_ref.txt"
$LCC "$t/vfuzz.c" "$t/libpy.a" -o "$t/vfuzz.elf"
$PYMAT "$t/vfuzz.elf" -o "$t/vfuzz.py"
PYTHONPATH="$LIBPY" python3 "$t/vfuzz.py" > "$t/vfuzz.txt"
cmp "$t/vfuzz.txt" "$t/vfuzz_ref.txt" && echo "PASS vla fuzz"

# a noreturn function: no way on after the call; one that returns traps
$LCC "$here/noreturn.c" "$t/libpy.a" -o "$t/nr.elf"
$PYMAT "$t/nr.elf" -o "$t/nr.py"
rc=0; PYTHONPATH="$LIBPY" python3 "$t/nr.py" > "$t/nr.txt" || rc=$?
[ "$rc" = 7 ] && [ "$(cat "$t/nr.txt")" = "2 2 2 3 4 5 " ] \
    || { cat "$t/nr.txt"; echo "FAIL noreturn: exit $rc"; exit 1; }
rc=0; PYTHONPATH="$LIBPY" python3 "$t/nr.py" trap > /dev/null 2>"$t/nr.err" || rc=$?
[ "$rc" != 0 ] && grep -q "noreturn function returned to pick (UB" "$t/nr.err" \
    && echo "PASS noreturn" || { cat "$t/nr.err"; exit 1; }

# object files, a library (ar), a partial link (-r); static functions of the same name
for f in main add mul unused; do $LCC -c "$here/link/$f.c" -o "$t/lk_$f.o"; done
$PYTCC -ar rcs "$t/liblk.a" "$t/lk_add.o" "$t/lk_mul.o" "$t/lk_unused.o"
$LCC -r "$t/lk_add.o" "$t/lk_mul.o" -o "$t/lk_r.o"
$CC -w "$here/link/main.c" "$here/link/add.c" "$here/link/mul.c" -o "$t/lk_ref"
"$t/lk_ref" > "$t/lk_ref.txt"
$LCC "$t/lk_main.o" "$t/lk_add.o" "$t/lk_mul.o" "$t/libpy.a" -o "$t/lk_objs.elf"
$LCC "$t/lk_main.o" -L"$t" -llk "$t/libpy.a" -o "$t/lk_lib.elf"
$LCC "$t/lk_main.o" "$t/lk_r.o" "$t/libpy.a" -o "$t/lk_part.elf"
for k in objs lib part; do
    $PYMAT "$t/lk_$k.elf" -o "$t/lk_$k.py"
    PYTHONPATH="$LIBPY" python3 "$t/lk_$k.py" > "$t/lk_$k.txt"
    cmp "$t/lk_$k.txt" "$t/lk_ref.txt" || { echo "FAIL link: $k"; exit 1; }
done
if grep -q never_used "$t/lk_lib.py"; then echo "FAIL link: an unused library member"; exit 1; fi
echo "PASS link: objects, library, partial link"

# <threads.h>, <pthread.h>: tasks preempted at the compiler's points, the same output with
# any seed; locks without tasks make no generators
for n in tasks pthreads timeouts; do
    $CC -w "$here/$n.c" -o "$t/tk_ref" -pthread
    "$t/tk_ref" > "$t/tk_ref.txt" || test $? = 3
    $LCC "$here/$n.c" "$t/libpy.a" -o "$t/tk.elf"
    for f in "" -finline-functions -O0; do
        $PYMAT $f "$t/tk.elf" -o "$t/tk.py"
        for seed in "" 1 2 3 4; do
            PYGEN_SEED=$seed PYTHONPATH="$LIBPY" python3 "$t/tk.py" > "$t/tk.txt" || test $? = 3
            cmp "$t/tk.txt" "$t/tk_ref.txt" || { echo "FAIL $n $f seed $seed"; exit 1; }
        done
        echo "PASS $n $f"
    done
    # not in the main thread of Python: no signals, the quantum is counted in points
    PYTHONPATH="$LIBPY" python3 - "$t/tk.py" > "$t/tk.txt" <<'EOF'
import runpy, sys, threading
def run():
    try:
        runpy.run_path(sys.argv[1], run_name="__main__")
    except SystemExit:
        pass
t = threading.Thread(target=run)
t.start()
t.join()
EOF
    cmp "$t/tk.txt" "$t/tk_ref.txt" && echo "PASS $n, not in the main thread"
    cp "$t/tk.py" "$t/$n.py"
    cp "$t/tk_ref.txt" "$t/$n.txt"
done
# a task that waits for a pipe, stdin or a process does not hold the others
feed() { sleep .3; echo one; sleep .3; printf 'two\nthree'; }
$CC -w "$here/waits.c" -o "$t/tk_ref" -pthread
feed | "$t/tk_ref" > "$t/tk_ref.txt"
$LCC "$here/waits.c" "$t/libpy.a" -o "$t/tk.elf"
$PYMAT "$t/tk.elf" -o "$t/tk.py"
for seed in "" 1 2; do
    feed | PYGEN_SEED=$seed PYTHONPATH="$LIBPY" python3 "$t/tk.py" > "$t/tk.txt"
    cmp "$t/tk.txt" "$t/tk_ref.txt"
done
rc=0
sleep 5 | PYTHONPATH="$LIBPY" timeout 4 python3 "$t/tk.py" leave > "$t/tk.txt" || rc=$?
[ $rc = 7 ] || { echo "FAIL waits: exit $rc with a task waiting"; exit 1; }
# the same program as a guest of asyncio
feed | PYTHONPATH="$LIBPY" python3 "$here/host.py" "$t/tk.py" > "$t/tk.txt"
echo "status 0, beside True, OS threads 1" | cat "$t/tk_ref.txt" - | cmp - "$t/tk.txt"
drip() { for k in 1 2 3 4 5 6 7 8; do printf 'abcdefg'; sleep .03; done; }
slow() { sleep .5; cat; }
$CC -w "$here/pipes.c" -o "$t/tk_ref" -pthread
drip | "$t/tk_ref" | slow > "$t/tk_ref.txt"
$LCC "$here/pipes.c" "$t/libpy.a" -o "$t/tk.elf"
$PYMAT "$t/tk.elf" -o "$t/tk.py"
drip | PYTHONPATH="$LIBPY" python3 "$t/tk.py" | slow > "$t/tk.txt"
cmp "$t/tk.txt" "$t/tk_ref.txt"
echo "PASS waits for the system"
# Windows, played on Linux: a warning, a question at a terminal, and the program goes on
PYTHONPATH="$LIBPY" python3 "$here/windows.py" "$t/pthreads.py" < /dev/null > "$t/tk.txt" 2> "$t/win.txt"
cmp "$t/tk.txt" "$t/pthreads.txt"
grep -q "blocking I/O stops all threads" "$t/win.txt"
PYTHONPATH="$LIBPY" python3 "$here/windows.py" "$t/pthreads.py" y 2> "$t/win.txt" | cmp - "$t/pthreads.txt"
grep -q "at your own risk" "$t/win.txt"
if PYTHONPATH="$LIBPY" python3 "$here/windows.py" "$t/pthreads.py" n > "$t/tk.txt" 2> /dev/null || [ -s "$t/tk.txt" ]; then
    echo "FAIL Windows: went on after no"; exit 1
fi
echo "PASS threads on Windows: at your own risk"
$CC -w "$here/lonely.c" -o "$t/tk_ref" -pthread
"$t/tk_ref" > "$t/tk_ref.txt"
$LCC "$here/lonely.c" "$t/libpy.a" -o "$t/tk.elf"
$PYMAT "$t/tk.elf" -o "$t/tk.py"
PYTHONPATH="$LIBPY" python3 "$t/tk.py" > "$t/tk.txt"
cmp "$t/tk.txt" "$t/tk_ref.txt"
if grep -q "yield from\|if _T" "$t/tk.py"; then echo "FAIL lonely: generators"; exit 1; fi
echo "PASS locks without tasks"
$LCC "$here/tasks_ub.c" "$t/libpy.a" -o "$t/tu.elf"
$PYMAT "$t/tu.elf" -o "$t/tu.py"
k=0
for what in deadlock "already holds" "does not hold" "no mutex" "is held by" "was joined" \
        "inside a call"; do
    k=$((k + 1))
    PYTHONPATH="$LIBPY" python3 "$t/tu.py" $k > "$t/tu.txt" 2>&1 || true
    grep -q "^pygen: .*$what" "$t/tu.txt" || { echo "FAIL tasks: no trap $k"; exit 1; }
done
for seed in 5 6; do                         # a race, twice the same
    for k in 1 2; do PYGEN_SEED=$seed PYTHONPATH="$LIBPY" python3 "$t/tu.py" 0 > "$t/tu_$k.txt"; done
    cmp "$t/tu_1.txt" "$t/tu_2.txt"
done
echo "PASS tasks: traps, a race repeated by its seed"
$CC -w "$here/tls.c" -o "$t/tls_ref"
$LCC "$here/tls.c" "$t/libpy.a" -o "$t/tls.elf"
$PYMAT "$t/tls.elf" -o "$t/tls.py"
"$t/tls_ref" > "$t/tls_ref.txt"
PYTHONPATH="$LIBPY" python3 "$t/tls.py" > "$t/tls.txt"
cmp "$t/tls.txt" "$t/tls_ref.txt" && echo "PASS thread-local objects"

# pipe, fork, dup2, exec, waitpid as with glibc; out of a program with threads too
for n in procs forks; do
    $CC -w "$here/$n.c" -o "$t/${n}_ref" -pthread
    "$t/${n}_ref" > "$t/${n}_ref.txt"
    $LCC "$here/$n.c" "$t/libpy.a" -o "$t/$n.elf"
    $PYMAT "$t/$n.elf" -o "$t/$n.py"
    PYTHONPATH="$LIBPY" python3 "$t/$n.py" > "$t/$n.txt"
    cmp "$t/$n.txt" "$t/${n}_ref.txt" && echo "PASS $n"
done
PYTHONPATH="$LIBPY" python3 "$here/hostfork.py" "$t/procs.py" > "$t/procs.txt"
echo "status 0" | cat "$t/procs_ref.txt" - | cmp - "$t/procs.txt"
PYGEN_SEED=1 PYTHONPATH="$LIBPY" python3 "$t/forks.py" | cmp - "$t/forks_ref.txt"

# strings in parentheses as initializers; a long ladder of early returns against Python's
# 100 levels of indentation (both from CPython)
for n in paren_str ladder; do
    $CC -w -O0 "$here/$n.c" -o "$t/${n}_ref"
    "$t/${n}_ref" > "$t/${n}_ref.txt"
    $LCC "$here/$n.c" "$t/libpy.a" -o "$t/$n.elf"
    for f in "" -finline-functions; do
        $PYMAT $f "$t/$n.elf" -o "$t/$n.py"
        PYTHONPATH="$LIBPY" python3 "$t/$n.py" > "$t/$n.txt"
        cmp "$t/$n.txt" "$t/${n}_ref.txt"
    done
    echo "PASS $n"
done

# scanf, fscanf, vscanf, vfscanf, vsscanf; with tasks the reader waits and the others run
$CC -w "$here/scanf.c" -o "$t/scanf.ref" && "$t/scanf.ref" "$t/sf.tmp" < "$here/scanf.txt" > "$t/scanf_ref.txt"
$CC -w "$here/scanf_tasks.c" -pthread -o "$t/scanft.ref" && "$t/scanft.ref" > "$t/scanft_ref.txt"
for n in scanf scanf_tasks; do
    $LCC -Wall -Werror "$here/$n.c" "$t/libpy.a" -o "$t/$n.elf" && $PYMAT "$t/$n.elf" -o "$t/$n.py" \
        || { echo "FAIL $n"; exit 1; }
done
PYTHONPATH="$LIBPY" python3 "$t/scanf.py" "$t/sf.tmp" < "$here/scanf.txt" | cmp - "$t/scanf_ref.txt" \
    && PYTHONPATH="$LIBPY" timeout 20 python3 "$t/scanf_tasks.py" | cmp - "$t/scanft_ref.txt" \
    || { echo "FAIL scanf"; exit 1; }
printf '#include <stdio.h>\nint main() { int a; return sscanf("1 2", "%%d %%d", &a); }\n' > "$t/sfew.c"
$LCC "$t/sfew.c" "$t/libpy.a" -o "$t/sfew.elf" && $PYMAT "$t/sfew.elf" -o "$t/sfew.py"
PYTHONPATH="$LIBPY" python3 "$t/sfew.py" 2>&1 | grep -q "more pointers" && echo "PASS scanf" \
    || { echo "FAIL scanf: a missing pointer"; exit 1; }

# variables of the library: getopt with optarg, optind, opterr, optopt; regular expressions
for n in getopt getopt_own regex; do
    $CC -w "$here/$n.c" -o "$t/$n.ref" && "$t/$n.ref" > "$t/${n}_ref.txt" 2> "$t/${n}_ref.err"
    $LCC -w "$here/$n.c" "$t/libpy.a" -o "$t/$n.elf" && $PYMAT "$t/$n.elf" -o "$t/$n.py" \
        && PYTHONPATH="$LIBPY" python3 "$t/$n.py" > "$t/$n.txt" 2> "$t/$n.err" \
        && cmp "$t/$n.txt" "$t/${n}_ref.txt" && cmp "$t/$n.err" "$t/${n}_ref.err" \
        && echo "PASS $n" || { echo "FAIL $n"; exit 1; }
done

# stages 6, 7: tcc in Python against its native twin, byte by byte; the fixed point
PYTCC="$PYTCC" sh "$here/selfhost.sh" "$t"

# the same compiler as one .pyz with its headers and library in memory
PYTCC="$PYTCC" sh "$here/pyz.sh" "$t"

# stage 5: tests2 against LibPy's C library (tools/pycabi.py) — every test of
# tests2.pass must pass; the rest is reported with its reason (atomics, computed goto)
if [ -z "$PYGEN_QUICK" ]; then
    python3 "$here/tests2.py" --py-tcc "$PYTCC" \
        --gate "$here/tests2.pass" > "$t/tests2.txt" || { tail -3 "$t/tests2.txt"; exit 1; }
    tail -3 "$t/tests2.txt"
fi
