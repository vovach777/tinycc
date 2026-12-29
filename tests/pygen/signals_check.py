"""signals.c with an argument: how it dies, natively and in Python (or wasm+node), and what it leaves."""
import os
import signal
import subprocess
import sys

ref, module = sys.argv[1:]
top = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if module.endswith(".wasm"):
    module_cmd = [os.path.join(top, os.pardir, "tools", "node"),
                   os.path.join(top, "tools", "wasmhost.js"), module]
else:
    module_cmd = [sys.executable, module]
SIGNALS = signal.SIGINT, signal.SIGTERM, signal.SIGPIPE, signal.SIGXFSZ, signal.SIGHUP


def fresh():
    """What this process was started to ignore (nohup) is not for the child."""
    for s in SIGNALS:
        signal.signal(s, signal.SIG_DFL)


for sig in SIGNALS:
    got = []
    for cmd in [ref], module_cmd:
        p = subprocess.Popen([*cmd, str(int(sig))], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             preexec_fn=fresh)
        if sig == signal.SIGPIPE:
            p.stdout.readline()
            p.stdout.close()
            got.append((p.wait(60), p.stderr.read()))
        else:
            got.append((p.wait(60), p.stdout.read(), p.stderr.read()))
    if got[0] != got[1] or got[0][0] != -sig:
        sys.exit(f"FAIL signals: {sig.name}: native {got[0]}, Python {got[1]}")
print("PASS signals")
