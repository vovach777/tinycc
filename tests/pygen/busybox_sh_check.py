#!/usr/bin/env python3
"""Check busybox sh built for wasm (tools/wasmhost.js in node) against the
native busybox on shell features that need fork/exec/wait/pipe: pipes,
$(...), subshells, & and wait, trap, here-doc, kill %1, pipefail, xargs,
find -exec, a long pipeline with big data and 200 processes.

Usage: busybox_sh_check.py --native build/busybox.native            --node tools/node --host tinycc/tools/wasmhost.js            --wasm /path/to/busybox.wasm
"""
import argparse, os, re, shutil, signal, subprocess, sys, tempfile, time


def make_fixture(d, wasm):
    os.makedirs(os.path.join(d, "sub"))
    with open(os.path.join(d, "a.txt"), "w") as f:
        f.write("hello world\nfoo bar\nbaz qux\n")
    with open(os.path.join(d, "big.txt"), "w") as f:
        f.write("".join(f"line {i} abc {i*i}\n" for i in range(1, 5001)))
    with open(os.path.join(d, "utf8.txt"), "w", encoding="utf-8") as f:
        f.write("привет мир\n日本語テスト\n")
    with open(os.path.join(d, "empty.txt"), "w") as f:
        pass
    with open(os.path.join(d, "sub", "c.txt"), "w") as f:
        f.write("xyz\n")
    shutil.copy(wasm, os.path.join(d, "busybox.wasm"))


CASES = [
    ("pipes", r"printf 'a\nb\nc\n' | grep b"),
    ("cmdsubst", r'x=$(echo hi); echo "$x"'),
    ("subshell", "(echo a; echo b) | wc -l"),
    ("amp_wait", "sleep 0.05 & echo started; wait; echo done"),
    ("trap", "trap 'echo caught' TERM; kill -TERM $$; echo after"),
    ("heredoc", "cat <<EOF\nline1\nline2\nEOF"),
    ("kill_pct", "sleep 5 & kill %1; wait $!; echo rc=$?"),
    ("pipefail", "set -o pipefail; false | true; echo rc=$?"),
    ("xargs", r"printf 'a\nb\n' | xargs echo"),
    ("find_exec", r"find . -name '*.txt' -exec echo {} \; | sort"),
    ("yes_head", "yes | head -n 3"),
    ("seq_sort_awk", "seq 200000 | sort -rn | awk 'NR<=3 || NR==200000 {print NR, $1}'"),
    ("sort_desc", "seq 200000 -1 1 | sort -rn | head -n 2"),
    ("sort_equal", "yes 42 | head -n 200000 | sort -rn | uniq -c"),
    ("sort_saw", "awk 'BEGIN{for(i=0;i<200000;i++)print i%1000}' | sort -rn | head -n 3"),
    ("utf8", r"cat utf8.txt | wc -c; grep -c мир utf8.txt; sed 's/привет/ПРИВЕТ/' utf8.txt"),
    ("empty", r"wc -l empty.txt; cat empty.txt | wc -c"),
    ("big_pipe", "cat big.txt | sort -rn -k2 | head -n 3"),
    ("200_seq", "i=0; while [ $i -lt 200 ]; do (exit 0); i=$((i+1)); done; echo done"),
    ("200_bg", "i=0; while [ $i -lt 200 ]; do (exit 0) & i=$((i+1)); done; wait; echo done"),
    # environment / getcwd / stdin / scripts / umask
    ("pwd: PWD wrong", "mkdir d; cd d; pwd", {"env": {"PWD": "/nonexistent/pwd"}}),
    ("pwd: PWD wrong subshell", "(cd /; pwd); pwd", {"env": {"PWD": "/nonexistent/pwd"}}),
    ("pwd: no PWD", "mkdir d; cd d; pwd", {"unset_pwd": True}),
    ("pwd: getcwd loop", "i=0; while [ $i -lt 200 ]; do p=$(pwd); i=$((i+1)); done; echo $p",
     {"env": {"PWD": "/nonexistent/pwd"}}),
    ("read: stdin pipe", 'read x; echo "x=$x"', {"stdin": "hello\n"}),
    ("read: two lines", 'read a; read b; echo "$a/$b"', {"stdin": "one\ntwo\n"}),
    ("read: /dev/null", "read x; echo rc=$? x=$x"),
    ("sh from pipe", "sh", {"stdin": "cd /\npwd\necho alive\n"}),
    ("sh -i from pipe", "sh -i", {"stdin": "cd /\npwd\necho alive\n",
                                    "env": {"PS1": ""}}),
    ("sh script", r"printf 'echo script $1\n' > s.sh; sh s.sh arg"),
    ("sh script cd", r"mkdir d; printf 'cd d; pwd\n' > d/s.sh; sh d/s.sh",
     {"env": {"PWD": "/wrong"}}),
    ("umask inherited", "umask 027; (umask); sh -c 'umask; : > f; stat -c %a f'"),
]

# The 42 scenarios from mysh.py, with stdin from /dev/null and PWD removed.
MYSH_CASES = [
    ("канал", "echo a | cat"),
    ("подстановка", "x=$(echo hi); echo $x"),
    ("вложенная подстановка", 'echo "$(echo "$(echo "$(echo deep)")")"'),
    ("код из подстановки", "x=$(exit 7); echo $?"),
    ("копия памяти", "x=1; (x=2; echo $x); echo $x"),
    ("копия в канале", "n=0; seq 5 | while read a; do n=$((n+a)); done; echo $n"),
    ("цикл в канал", "for i in 1 2 3; do echo $i; done | while read a; do echo \"<$a>\"; done"),
    ("PIPESTATUS через pipefail", "set -o pipefail; (exit 3) | (exit 0); echo $?"),
    ("sigpipe", "set -o pipefail; yes | head -n 1; echo $?"),
    ("2 МБ через канал", "head -c 2000000 /dev/zero | tr '\\0' x | wc -c"),
    ("2 МБ в подстановку", "x=$(head -c 300000 /dev/zero | tr '\\0' y); echo ${#x}"),
    ("5 звеньев", "seq 20000 | grep 7 | sed 's/7/_/' | sort -r | tail -n 2"),
    ("stderr в канал", "(echo out; echo err >&2) 2>&1 | sort"),
    ("stderr отдельно", "ls /нет 2>/dev/null; echo $?"),
    ("файл и дозапись", "echo a > f; echo b >> f; cat < f; rm f; ls"),
    ("exec заменяет", "(exec echo replaced; echo никогда); echo дальше"),
    ("exec файл", "exec 3> z; echo тест >&3; exec 3>&-; cat z"),
    ("here-doc с подстановкой", "v=7; cat <<E | tr a-z A-Z\nv=$v $(echo sub)\nE"),
    ("именованный канал", "mkfifo p; (echo через > p) & cat p; wait"),
    ("порядок фоновых", "(sleep 0.3; echo второй) & (sleep 0.1; echo первый) & wait; echo всё"),
    ("код фонового", "(exit 5) & wait $!; echo $?"),
    ("kill -9", "sleep 9 & p=$!; kill -9 $p; wait $p; echo $?"),
    ("trap EXIT", "trap 'echo пока' EXIT; echo работа; exit 4"),
    ("trap в родителе, сигнал из ребёнка", "trap 'echo поймал' USR1; (kill -USR1 $$); echo конец"),
    ("сигнал во время wait", "trap 'echo поймал' USR1; p=$$; (sleep 0.1; kill -USR1 $p) & wait; echo rc=$?"),
    ("timeout", "timeout 0.3 sleep 5; echo $?"),
    ("xargs по одному", "seq 5 | xargs -n 2 echo"),
    ("xargs sh", "printf 'a b\\0c' | xargs -0 -n 1 sh -c 'echo \"[$0]\"'"),
    ("find -exec +", "touch q1 q2 q3; find . -name 'q*' -exec echo {} + | tr ' ' '\\n' | sort"),
    ("tar через канал", "mkdir d; echo 1 > d/a; tar cf - d | (mkdir e; cd e; tar xf -); cat e/d/a"),
    ("gzip туда-обратно", "seq 5000 | gzip | gunzip | md5sum"),
    ("awk с каналом", "awk 'BEGIN{\"echo из\" | getline x; print x; print \"b\\na\" | \"sort\"}'"),
    ("рекурсия функций", 'f(){ [ $1 -eq 0 ] && return; echo $1 | cat; f $(($1-1)); }; f 6'),
    ("300 процессов", 'i=0; while [ $i -lt 300 ]; do x=$(echo $i); i=$((i+1)); done; echo $x'),
    ("код сигнала", "sh -c 'kill -TERM $$'; echo $?"),
    ("нет программы", "нетакой 2>/dev/null; echo $?"),
    ("окружение", "A=1 sh -c 'echo $A'; echo \"[$A]\"; export B=2; sh -c 'echo $B'"),
    ("cd в подоболочке", "mkdir d; (cd d; pwd | sed 's/.*\\///'); pwd | wc -l"),
    ("umask и права", "umask 077; echo > t; stat -c %a t"),
    ("read из канала пополам", "printf 'a\\nb\\nc\\n' | { read x; cat; echo \"x=$x\"; }"),
    ("tee", "echo hi | tee f1 f2 | cat; cat f1 f2"),
    ("sort 100 000", "seq 100000 | sort -rn -k1.2 | md5sum"),
]


# Ctrl-C: the terminal sends SIGINT to the foreground job, not to the shell
# itself.  Without a tty we start the shell in its own process group and send
# SIGINT to that group; native busybox puts the shell and its children there
# too (no job control on a pipe), and wasmhost delivers it to the running
# descendants.  The foreground sleep(5) must die quickly and the shell must
# survive and keep reading commands.
CTRL_C_CASES = [
    ("ctrl-c: sleep", "sleep 5"),
    ("ctrl-c: pipeline", "sleep 5 | cat"),
    ("ctrl-c: nested sh", "sh -c 'sleep 5'"),
]

# Scheduler scenarios: a pure counting loop in a child process must not
# starve the shell or other children.  They need busybox.wasm built with
# --yield-loops (tools/build_wasm.sh busybox-yield).
YIELD_CASES = [
    ("yield: count and kill",
     r"(while :; do :; done) & p=$!; sleep 0.3; kill $p; wait $p; echo rc=$?"),
    ("yield: count and timeout",
     r"(while :; do :; done) & p=$!; sleep 0.2; timeout 0.3 sleep 5; echo rc=$?; kill $p; wait $p"),
    ("yield: two counters and ticker",
     r"(while :; do :; done) & a=$!; (while :; do :; done) & b=$!; "
     r"i=0; while [ $i -lt 3 ]; do echo tick; i=$((i+1)); sleep 0.2; done; "
     r"kill $a $b; wait $a $b 2>/dev/null"),
]

CTRL_C_YIELD_CASES = [
    ("ctrl-c: counting loop", "while :; do :; done"),
]


def run_ctrlc(native, node, host, wasm, name, cmd, wasm_override=None):
    wasm = wasm_override or wasm
    def one(argv, extra_env):
        env = os.environ.copy()
        env.pop("PWD", None)
        env.update(extra_env)
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, start_new_session=True)
        try:
            p.stdin.write((cmd + "\n").encode())
            p.stdin.flush()
            time.sleep(0.5)
            t0 = time.time()
            os.killpg(p.pid, signal.SIGINT)
            time.sleep(0.3)
            p.stdin.write(b"echo alive\nexit 7\n")
            p.stdin.flush()
            out, err = p.communicate(timeout=5)
            elapsed = time.time() - t0
            return p.returncode, out, err, elapsed, False
        except subprocess.TimeoutExpired:
            p.kill()
            out, err = p.communicate()
            return p.returncode, out, err, 5.0, True

    rn, on, en, tn, timedn = one([native, "sh", "-i"], {})
    rw, ow, ew, tw, timedw = one([node, host, wasm, "sh", "-i"],
                                  {"WASMGEN_INTERACTIVE": "1"})
    # The wasm shell is built with FEATURE_EDITING (for the interactive
    # terminal), whose line editor prints the prompt to stdout; the given
    # native busybox has no line editing and prints it to stderr.  Compare
    # the command output itself, like run_ctrlc_bg does, and require that the
    # shell survived and read the next command.
    words = lambda b: re.findall(rb'alive', b)
    ok = (rn == rw == 7 and words(on) == words(ow) == [b'alive'] and
          not timedn and not timedw and tn < 3.0 and tw < 3.0)
    print(("PASS" if ok else "FAIL"), name,
          f"native_rc={rn} wasm_rc={rw} native_t={tn:.2f}s wasm_t={tw:.2f}s")
    if not ok:
        print("  native out:", on[:300], "err:", en[:300])
        print("  wasm   out:", ow[:300], "err:", ew[:300])
    return ok


def run_ctrlc_bg(native, node, host, wasm, name):
    # A background job started with & must be in its own process group and
    # survive Ctrl-C; the shell and the job finish normally afterwards.
    pre = "sleep 2 & echo started\n"
    post = "echo alive\nwait\necho done\nexit 7\n"
    def one(argv, extra_env):
        env = os.environ.copy()
        env.pop("PWD", None)
        env.update(extra_env)
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, start_new_session=True)
        try:
            p.stdin.write(pre.encode())
            p.stdin.flush()
            time.sleep(0.5)
            os.killpg(p.pid, signal.SIGINT)
            time.sleep(0.3)
            p.stdin.write(post.encode())
            p.stdin.flush()
        except BrokenPipeError:
            pass
        try:
            out, err = p.communicate(timeout=8)
            return p.returncode, out, err, False
        except subprocess.TimeoutExpired:
            p.kill()
            out, err = p.communicate()
            return p.returncode, out, err, True
    rn, on, en, timedn = one([native, "sh", "-i"], {})
    rw, ow, ew, timedw = one([node, host, wasm, "sh", "-i"],
                              {"WASMGEN_INTERACTIVE": "1"})
    # Native interactive ash echoes ^C when it gets SIGINT at the prompt; the
    # wasm shell has no terminal echo on a pipe.  Compare the command output
    # itself, in order.
    import re as _re
    words = lambda b: _re.findall(rb'started|alive|done', b)
    ok = (rn == rw == 7 and words(on) == words(ow) == [b"started", b"alive", b"done"] and
          not timedn and not timedw)
    print(("PASS" if ok else "FAIL"), name,
          f"native_rc={rn} wasm_rc={rw} native_out={on!r} wasm_out={ow!r}")
    if not ok:
        print("  native err:", en[-300:])
        print("  wasm   err:", ew[-300:])
    return ok


# SIGINT to a non-interactive shell: the shell itself is in the foreground
# group and must die (unless it catches the signal with trap).
CTRL_C_ARGV_CASES = [
    ("ctrl-c: sh -c dies", "sleep 5; echo нет", b""),
    ("ctrl-c: trap in sh -c", "trap 'echo caught' INT; sleep 5; echo after",
     b"caught\nafter\n"),
]


def run_ctrlc_argv(native, node, host, wasm, name, cmd, expected):
    def one(argv, extra_env):
        env = os.environ.copy()
        env.pop("PWD", None)
        env.update(extra_env)
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, start_new_session=True)
        time.sleep(0.4)
        os.killpg(p.pid, signal.SIGINT)
        try:
            out, err = p.communicate(timeout=5)
            timed = False
        except subprocess.TimeoutExpired:
            p.kill()
            out, err = p.communicate()
            timed = True
        rc = 128 - p.returncode if p.returncode < 0 else p.returncode
        return rc, out, err, timed

    rn, on, en, tn = one([native, "sh", "-c", cmd], {})
    rw, ow, ew, tw = one([node, host, wasm, "sh", "-c", cmd],
                          {"WASMGEN_INTERACTIVE": "1"})
    ok = (rn == rw and on == ow == expected and not tn and not tw)
    print(("PASS" if ok else "FAIL"), name,
          f"native_rc={rn} wasm_rc={rw} native_out={on!r} wasm_out={ow!r}")
    if not ok:
        print("  native err:", en[-300:])
        print("  wasm   err:", ew[-300:])
    return ok


def run_one(native, node, host, wasm, name, cmd, opts, wasm_override=None):
    wasm = wasm_override or wasm
    env = os.environ.copy()
    env.pop("PWD", None)
    env.update(opts.get("env", {}))
    stdin_data = opts.get("stdin")
    kw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, env=env)
    if stdin_data is None:
        kw["stdin"] = subprocess.DEVNULL
    else:
        kw["input"] = stdin_data.encode("utf-8") if isinstance(stdin_data, str) else stdin_data

    dn = tempfile.mkdtemp(prefix="shn_")
    try:
        make_fixture(dn, wasm)
        pn = subprocess.run([native, "sh", "-c", cmd], cwd=dn, **kw)
        rn, on, en = pn.returncode, pn.stdout, pn.stderr
    finally:
        shutil.rmtree(dn)
    dw = tempfile.mkdtemp(prefix="shw_")
    try:
        make_fixture(dw, wasm)
        pw = subprocess.run([node, host, os.path.join(dw, "busybox.wasm"), "sh", "-c", cmd],
                             cwd=dw, **kw)
        rw, ow, ew = pw.returncode, pw.stdout, pw.stderr
    finally:
        shutil.rmtree(dw)
    # pwd prints the fixture directory; normalize it so native and wasm compare
    on = on.replace(dn.encode(), b"<DIR>")
    ow = ow.replace(dw.encode(), b"<DIR>")
    ok = rn == rw and on == ow
    return ok, name, rn, rw, on, ow, en, ew


def show(res):
    ok, name, rn, rw, on, ow, en, ew = res
    print(("PASS" if ok else "FAIL"), name, f"native_rc={rn} wasm_rc={rw}")
    if not ok:
        print("  native out:", on[:500])
        print("  wasm   out:", ow[:500])
        print("  native err:", en[:500])
        print("  wasm   err:", ew[:500])
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--native", required=True)
    ap.add_argument("--node", required=True)
    ap.add_argument("--host", required=True)
    ap.add_argument("--wasm", required=True)
    ap.add_argument("--wasm-yield", default=None,
                    help="busybox.wasm built with --yield-loops")
    ap.add_argument("--only", nargs="*", default=None)
    a = ap.parse_args()
    a.native = os.path.abspath(a.native)
    a.node = os.path.abspath(a.node)
    a.host = os.path.abspath(a.host)
    a.wasm = os.path.abspath(a.wasm)
    a.wasm_yield = os.path.abspath(a.wasm_yield) if a.wasm_yield else None

    def filtered(items):
        out = []
        for it in items:
            name, cmd = it[0], it[1]
            opts = it[2] if len(it) > 2 else {}
            if a.only and name not in a.only:
                continue
            out.append((name, cmd, opts))
        return out

    from concurrent.futures import ThreadPoolExecutor
    base = filtered(CASES)
    mysh = filtered(MYSH_CASES)
    ctrlc = [(n, c) for n, c in CTRL_C_CASES
              if not a.only or n in a.only]
    yield_cases = filtered(YIELD_CASES) if a.wasm_yield else []
    ctrlc_yield = [(n, c) for n, c in CTRL_C_YIELD_CASES
                    if a.wasm_yield and (not a.only or n in a.only)]
    with ThreadPoolExecutor(max_workers=3) as ex:
        base_res = list(ex.map(lambda x: run_one(a.native, a.node, a.host, a.wasm, *x), base))
        mysh_res = list(ex.map(lambda x: run_one(a.native, a.node, a.host, a.wasm, *x), mysh))
        ctrlc_res = list(ex.map(lambda x: run_ctrlc(a.native, a.node, a.host, a.wasm, *x), ctrlc))
        yield_res = list(ex.map(lambda x: run_one(a.native, a.node, a.host, a.wasm, *x,
                                                   wasm_override=a.wasm_yield), yield_cases))
        ctrlc_yield_res = list(ex.map(lambda x: run_ctrlc(a.native, a.node, a.host, a.wasm, *x,
                                                           wasm_override=a.wasm_yield), ctrlc_yield))
        ctrlc_bg_ok = run_ctrlc_bg(a.native, a.node, a.host, a.wasm,
                                    "ctrl-c: background job survives")
    ctrlc_argv = [(n, c, e) for n, c, e in CTRL_C_ARGV_CASES
                   if not a.only or n in a.only]
    ctrlc_argv_res = [run_ctrlc_argv(a.native, a.node, a.host, a.wasm, *x)
                       for x in ctrlc_argv]
    bad = 0
    for res in base_res:
        if not show(res):
            bad += 1
    print("--- mysh.py scenarios ---")
    myok = 0
    for res in mysh_res:
        if show(res):
            myok += 1
    print(f"mysh: {myok}/{len(mysh)} match native")
    print("--- Ctrl-C (SIGINT to the foreground process group) ---")
    ctrlc_ok = sum(1 for ok in ctrlc_res if ok)
    for ok in ctrlc_res:
        if not ok:
            bad += 1
    print(f"ctrl-c: {ctrlc_ok}/{len(ctrlc_res)} interrupted the foreground job")
    if not ctrlc_bg_ok:
        bad += 1
    if not all(ctrlc_argv_res):
        bad += sum(1 for x in ctrlc_argv_res if not x)
    if a.wasm_yield:
        print("--- scheduler (--yield-loops) ---")
        yield_ok = 0
        for res in yield_res:
            if show(res):
                yield_ok += 1
            else:
                bad += 1
        print(f"yield scheduler: {yield_ok}/{len(yield_res)} match native")
        ctrlc_yield_ok = sum(1 for ok in ctrlc_yield_res if ok)
        print(f"ctrl-c counting loop: {ctrlc_yield_ok}/{len(ctrlc_yield_res)} interrupted")
        if not all(ctrlc_yield_res):
            bad += sum(1 for x in ctrlc_yield_res if not x)
    else:
        yield_ok = len(yield_res)
        ctrlc_yield_ok = len(ctrlc_yield_res)
    total = len(base_res) + len(mysh_res)
    good = sum(1 for r in base_res + mysh_res if r[0])
    print(f"busybox sh: {good}/{total} match native (stdout and exit code)")
    return 1 if (good != total or ctrlc_ok != len(ctrlc_res) or
                  not ctrlc_bg_ok or not all(ctrlc_argv_res) or
                  yield_ok != len(yield_res) or
                  ctrlc_yield_ok != len(ctrlc_yield_res)) else 0


if __name__ == "__main__":
    sys.exit(main())
