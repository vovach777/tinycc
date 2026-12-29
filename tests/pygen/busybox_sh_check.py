#!/usr/bin/env python3
"""Check busybox sh built for wasm (tools/wasmhost.js in node) against the
native busybox on shell features that need fork/exec/wait/pipe: pipes,
$(...), subshells, & and wait, trap, here-doc, kill %1, pipefail, xargs,
find -exec, a long pipeline with big data and 200 processes.

Usage: busybox_sh_check.py --native build/busybox.native            --node tools/node --host tinycc/tools/wasmhost.js            --wasm /path/to/busybox.wasm
"""
import argparse, os, shutil, subprocess, sys, tempfile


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
    ("pipes", "printf 'a\\nb\\nc\\n' | grep b"),
    ("cmdsubst", "x=$(echo hi); echo \"$x\""),
    ("subshell", "(echo a; echo b) | wc -l"),
    ("amp_wait", "sleep 0.05 & echo started; wait; echo done"),
    ("trap", "trap 'echo caught' TERM; kill -TERM $$; echo after"),
    ("heredoc", "cat <<EOF\nline1\nline2\nEOF"),
    ("kill_pct", "sleep 5 & kill %1; wait $!; echo rc=$?"),
    ("pipefail", "set -o pipefail; false | true; echo rc=$?"),
    ("xargs", "printf 'a\\nb\\n' | xargs echo"),
    ("find_exec", "find . -name '*.txt' -exec echo {} \\; | sort"),
    ("yes_head", "yes | head -n 3"),
    ("seq_sort_awk", "seq 200000 | sort -rn | awk 'NR<=3 || NR==200000 {print NR, $1}'"),
    ("sort_desc", "seq 200000 -1 1 | sort -rn | head -n 2"),
    ("sort_equal", "yes 42 | head -n 200000 | sort -rn | uniq -c"),
    ("sort_saw", "awk 'BEGIN{for(i=0;i<200000;i++)print i%1000}' | sort -rn | head -n 3"),
    ("utf8", "cat utf8.txt | wc -c; grep -c мир utf8.txt; sed 's/привет/ПРИВЕТ/' utf8.txt"),
    ("empty", "wc -l empty.txt; cat empty.txt | wc -c"),
    ("big_pipe", "cat big.txt | sort -rn -k2 | head -n 3"),
    ("200_seq", "i=0; while [ $i -lt 200 ]; do (exit 0); i=$((i+1)); done; echo done"),
    ("200_bg", "i=0; while [ $i -lt 200 ]; do (exit 0) & i=$((i+1)); done; wait; echo done"),
]


def run_case(native, node, host, wasm, name, cmd):
    dn = tempfile.mkdtemp(prefix="shn_")
    try:
        make_fixture(dn, wasm)
        pn = subprocess.run([native, "sh", "-c", cmd], cwd=dn,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        rn, on, en = pn.returncode, pn.stdout, pn.stderr
    finally:
        shutil.rmtree(dn)
    dw = tempfile.mkdtemp(prefix="shw_")
    try:
        make_fixture(dw, wasm)
        pw = subprocess.run([node, host, os.path.join(dw, "busybox.wasm"), "sh", "-c", cmd],
                             cwd=dw, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
        rw, ow, ew = pw.returncode, pw.stdout, pw.stderr
    finally:
        shutil.rmtree(dw)
    ok = rn == rw and on == ow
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
    ap.add_argument("--only", nargs="*", default=None)
    a = ap.parse_args()
    a.native = os.path.abspath(a.native)
    a.node = os.path.abspath(a.node)
    a.host = os.path.abspath(a.host)
    a.wasm = os.path.abspath(a.wasm)
    bad = 0
    total = 0
    for name, cmd in CASES:
        if a.only and name not in a.only:
            continue
        total += 1
        if not run_case(a.native, a.node, a.host, a.wasm, name, cmd):
            bad += 1
    print(f"busybox sh: {total - bad}/{total} match native (stdout and exit code)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
