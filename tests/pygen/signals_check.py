"""signals.c with an argument: how it dies, natively and in Python, and what it leaves."""
import signal
import subprocess
import sys

ref, module = sys.argv[1:]
SIGNALS = signal.SIGINT, signal.SIGTERM, signal.SIGPIPE, signal.SIGXFSZ, signal.SIGHUP


def fresh():
    """What this process was started to ignore (nohup) is not for the child."""
    for s in SIGNALS:
        signal.signal(s, signal.SIG_DFL)


for sig in SIGNALS:
    got = []
    for cmd in [ref], [sys.executable, module]:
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
