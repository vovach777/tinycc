# Part of run.sh, by its variables: programs with threads and processes.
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
