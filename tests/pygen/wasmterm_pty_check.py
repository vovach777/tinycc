#!/usr/bin/env python3
"""Interactive terminal (pty) gate for the wasm build of busybox.

Runs busybox sh -i, less and vi through a real pseudo-terminal, both the
native busybox and `node tools/wasmhost.js busybox.wasm`, compares the exit
code and visible output and checks the files vi writes.

The same terminal scenarios without node and without a pty live in
wasmcore_vm_check.js (tools/wasmterm.js is the line discipline).

Usage: wasmterm_pty_check.py --native build/busybox.native \
           --node tools/node --host tinycc/tools/wasmhost.js \
           --wasm /path/to/busybox.wasm
"""
import argparse, errno, fcntl, os, pty, re, select, shutil, signal, struct, sys, tempfile, time, termios

ROWS, COLS = 24, 80
PROMPT = b"# "


def set_winsize(fd):
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
    except OSError:
        pass


def normalize(data):
    # Strip CSI escape sequences, turn CR into newline, drop NUL/backspaces
    # the way a terminal would show the text.
    data = re.sub(rb"\x1b\[[0-9;?]*[A-Za-z~]", b"", data)
    data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    out = bytearray()
    for b in data:
        if b == 8:
            if out and out[-1] != 10:
                out.pop()
        elif b != 0:
            out.append(b)
    return bytes(out)


def make_fixture(d):
    with open(os.path.join(d, "long.txt"), "w") as f:
        for i in range(1, 101):
            f.write("line %d\n" % i)
    with open(os.path.join(d, "v.txt"), "w") as f:
        f.write("line one\n")
    with open(os.path.join(d, "tabfile.txt"), "w") as f:
        f.write("TAB-CONTENTS\n")


def run_pty(argv, cwd, env, actions, timeout=15):
    """Run argv on a new pty.  Each action is a dict:
         wait:  bytes to wait for in the output (from the previous action)
         delay: seconds to wait after `wait` (or before sending)
         send:  bytes to write to the terminal
    Returns (exit_code, raw_output, timed_out)."""
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.chdir(cwd)
            os.execvpe(argv[0], argv, env)
        except Exception as e:
            os.write(2, ("exec failed: %r\n" % (e,)).encode())
            os._exit(127)
    set_winsize(fd)
    out = bytearray()
    start = time.time()
    idx = 0
    armed = False
    due = 0.0
    search_from = 0
    status = None
    timed_out = False
    while True:
        now = time.time()
        if now - start > timeout:
            timed_out = True
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
            break
        if status is None:
            try:
                wpid, st = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                wpid, st = pid, 0
            if wpid == pid:
                status = st
        if status is not None:
            while True:
                r, _, _ = select.select([fd], [], [], 0.05)
                if not r:
                    break
                try:
                    d = os.read(fd, 65536)
                except OSError:
                    d = b""
                if not d:
                    break
                out += d
            break
        if idx < len(actions):
            a = actions[idx]
            if not armed:
                if "wait" in a:
                    pos = out.find(a["wait"], search_from)
                    if pos >= 0:
                        search_from = pos + len(a["wait"])
                        armed = True
                        due = now + float(a.get("delay", 0))
                else:
                    armed = True
                    due = now + float(a.get("delay", 0))
            if armed and now >= due:
                if a.get("send"):
                    try:
                        os.write(fd, a["send"])
                    except OSError:
                        pass
                idx += 1
                armed = False
                search_from = len(out)
        r, _, _ = select.select([fd], [], [], 0.02)
        if r:
            try:
                d = os.read(fd, 65536)
            except OSError as e:
                if e.errno == errno.EIO:
                    d = b""
                else:
                    raise
            if not d:
                try:
                    _, st = os.waitpid(pid, 0)
                    status = st
                except ChildProcessError:
                    status = 0
                break
            out += d
    try:
        os.close(fd)
    except OSError:
        pass
    if status is None:
        try:
            _, status = os.waitpid(pid, 0)
        except ChildProcessError:
            status = 0
    code = os.waitstatus_to_exitcode(status)
    return code, bytes(out), timed_out


def read_file(d, name):
    try:
        with open(os.path.join(d, name), "rb") as f:
            return f.read()
    except OSError:
        return b""


def scenario_actions(actions):
    # 'wait' is only an ordering barrier; all real checks are in check().
    return actions


SCENARIOS = [
    {
        "name": "prompt, echo, exit",
        "actions": [
            {"wait": PROMPT, "send": b"echo hello\n"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (b"hello" in o, "missing hello"),
                    lambda c, o, f: (PROMPT in o, "no prompt")],
        "compare_out": True,
    },
    {
        "name": "arrows and history",
        "actions": [
            {"wait": PROMPT, "send": b"echo first\n"},
            {"wait": PROMPT, "send": b"echo second\n"},
            {"wait": PROMPT, "send": b"\x1b[A\n"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (normalize(o).count(b"second") >= 2,
                                      "history did not repeat second")],
        "compare_out": True,
    },
    {
        "name": "tab completion",
        "actions": [
            {"wait": PROMPT, "send": b"cat tabf\t\n"},
            {"wait": b"TAB-CONTENTS"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (b"TAB-CONTENTS" in o, "file was not completed and printed")],
        "compare_out": True,
    },
    {
        "name": "backspace",
        "actions": [
            {"wait": PROMPT, "send": b"echo abX\x7f\n"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (b"ab" in normalize(o) and b"abX" not in normalize(o),
                                      "backspace did not erase X")],
        "compare_out": True,
    },
    {
        "name": "Ctrl-C at prompt keeps the shell",
        "actions": [
            {"wait": PROMPT, "send": b"\x03"},
            {"delay": 0.15, "send": b"echo alive\n"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (b"alive" in o, "shell died on Ctrl-C at prompt")],
        "compare_out": False,
    },
    {
        "name": "Ctrl-C interrupts cat, shell survives",
        "actions": [
            {"wait": PROMPT, "send": b"cat\n"},
            {"delay": 0.2, "send": b"abc\n"},
            {"delay": 0.2, "send": b"\x03"},
            {"delay": 0.2, "send": b"echo after\n"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (b"abc" in o, "cat did not read"),
                    lambda c, o, f: (b"after" in o, "shell did not survive Ctrl-C")],
        "compare_out": False,
    },
    {
        "name": "Ctrl-C kills sh -c before its next command",
        "actions": [
            {"wait": PROMPT, "send": b"sh -c 'sleep 5; echo no'\n"},
            {"delay": 0.4, "send": b"\x03"},
            {"delay": 0.3, "send": b"echo after\n"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (b"no\n" not in normalize(o), "sh -c printed no"),
                    lambda c, o, f: (b"after" in o, "shell did not survive")],
        "compare_out": False,
    },
    {
        "name": "trap INT in the shell",
        "actions": [
            {"wait": PROMPT, "send": b"sh -c \"trap 'echo caught' INT; sleep 5; echo after\"\n"},
            {"delay": 0.4, "send": b"\x03"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        # The interrupted inner sh leaves status 130 in the interactive shell,
        # and `exit` without an argument returns that status (native does the
        # same); the main loop also compares native and wasm codes.
        "checks": [lambda c, o, f: (c in (0, 130), "exit code %r" % c),
                    lambda c, o, f: (b"caught" in o, "trap did not run"),
                    lambda c, o, f: (b"after" in o, "script did not continue")],
        "compare_out": False,
    },
    {
        "name": "Ctrl-D exits",
        "actions": [
            {"wait": PROMPT, "send": b"\x04"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c)],
        "compare_out": True,
    },
    {
        "name": "stty size",
        "actions": [
            {"wait": PROMPT, "send": b"stty size\n"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (b"24 80" in o, "wrong window size")],
        "compare_out": True,
    },
    {
        "name": "stty -a",
        "actions": [
            {"wait": PROMPT, "send": b"stty -a\n"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (b"rows 24" in o and b"columns 80" in o,
                                      "window size missing in stty -a"),
                    lambda c, o, f: (b"icanon" in o and b"echo" in o,
                                      "canonical echo flags missing in stty -a")],
        "compare_out": False,
    },
    {
        "name": "less displays a file and quits on q",
        "actions": [
            {"wait": PROMPT, "send": b"less long.txt\n"},
            {"delay": 0.5, "send": b"q"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (b"line 1" in o, "less did not show line 1")],
        "compare_out": False,
    },
    {
        "name": "vi insert, escape, :wq writes the file",
        "actions": [
            {"wait": PROMPT, "send": b"vi v.txt\n"},
            {"delay": 0.5, "send": b"ihello "},
            {"delay": 0.2, "send": b"\x1b"},
            {"delay": 0.2, "send": b":wq\n"},
            {"wait": PROMPT, "send": b"exit\n"},
        ],
        "checks": [lambda c, o, f: (c == 0, "exit code %r" % c),
                    lambda c, o, f: (b"hello" in f.get("v.txt", b""),
                                      "vi did not write hello to v.txt"),
                    lambda c, o, f: (f.get("v.txt", b"") == b"hello line one\n",
                                      "unexpected v.txt content")],
        "compare_out": False,
    },
]


def run_one(kind, argv_prefix, native, node, host, wasm, name, sc):
    d = tempfile.mkdtemp(prefix="pty_%s_" % ("n" if kind == "native" else "w"))
    try:
        make_fixture(d)
        if kind == "native":
            argv = [native, "sh", "-i"]
        else:
            argv = [node, host, wasm, "sh", "-i"]
        env = os.environ.copy()
        env.pop("PWD", None)
        env.pop("ENV", None)
        env.pop("BASH_ENV", None)
        env.update({"PS1": "# ", "TERM": "dumb", "LC_ALL": "C", "LANG": "C"})
        if kind == "native":
            env["HOME"] = d
        code, out, timed_out = run_pty(argv, d, env, sc["actions"],
                                        timeout=sc.get("timeout", 15))
        files = {"v.txt": read_file(d, "v.txt")}
        failures = []
        if timed_out:
            failures.append("timeout")
        for fn in sc["checks"]:
            ok, msg = fn(code, out, files)
            if not ok:
                failures.append(msg)
        return {"kind": kind, "name": name, "code": code, "out": out,
                "files": files, "failures": failures, "timed_out": timed_out}
    finally:
        shutil.rmtree(d, ignore_errors=True)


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

    try:
        m, s = pty.openpty()
        os.close(m)
        os.close(s)
    except OSError as e:
        print("SKIP pty: no pseudo-terminal available in this environment: %s" % (e,))
        return 0

    scenarios = [sc for sc in SCENARIOS if not a.only or sc["name"] in a.only]
    good = 0
    bad = 0
    for sc in scenarios:
        rn = run_one("native", None, a.native, a.node, a.host, a.wasm, sc["name"], sc)
        rw = run_one("wasm", None, a.native, a.node, a.host, a.wasm, sc["name"], sc)
        failures = list(rn["failures"]) + ["wasm: " + x for x in rw["failures"]]
        if rn["code"] != rw["code"]:
            failures.append("exit code differs: native=%r wasm=%r" % (rn["code"], rw["code"]))
        if rn["files"] != rw["files"]:
            failures.append("files differ: native=%r wasm=%r" % (rn["files"], rw["files"]))
        if sc["compare_out"] and normalize(rn["out"]) != normalize(rw["out"]):
            failures.append("visible output differs")
        if failures:
            bad += 1
            print("FAIL", sc["name"], "native_rc=%r wasm_rc=%r" % (rn["code"], rw["code"]))
            for x in failures:
                print("  " + x)
            if sc["compare_out"]:
                print("  native out:", repr(normalize(rn["out"])[:600]))
                print("  wasm   out:", repr(normalize(rw["out"])[:600]))
        else:
            good += 1
            print("PASS", sc["name"], "native_rc=%r wasm_rc=%r" % (rn["code"], rw["code"]))
    print("pty scenarios: %d/%d match native" % (good, len(scenarios)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
