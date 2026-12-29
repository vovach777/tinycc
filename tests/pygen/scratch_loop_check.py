#!/usr/bin/env python3
"""Check that a million getenv/strerror/strsignal calls do not grow the host
process: runs the wasm program with 1000 and with 1000000 iterations in fresh
node processes and compares their peak RSS (resource.RUSAGE_CHILDREN)."""
import argparse, os, resource, subprocess, sys


def maxrss():
    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", required=True)
    ap.add_argument("--host", required=True)
    ap.add_argument("--wasm", required=True)
    ap.add_argument("--ref", required=True)
    ap.add_argument("--max-growth-kb", type=int, default=24576)
    a = ap.parse_args()
    env = os.environ.copy()
    env["HOME"] = "/home/test"
    env["PATH"] = "/usr/bin"
    env.pop("PWD", None)
    rr = subprocess.run([a.ref, "1000"], env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, timeout=60)
    if rr.returncode != 0 or not rr.stdout.startswith(b"ok "):
        print("FAIL native reference:", rr.returncode, rr.stdout[:200], rr.stderr[:200])
        return 1
    r1 = subprocess.run([a.node, a.host, a.wasm, "1000"], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    m1 = maxrss()
    if r1.returncode != 0 or not r1.stdout.startswith(b"ok "):
        print("FAIL 1000 calls:", r1.returncode, r1.stdout[:200], r1.stderr[:300])
        return 1
    r2 = subprocess.run([a.node, a.host, a.wasm, "1000000"], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    m2 = maxrss()
    if r2.returncode != 0 or not r2.stdout.startswith(b"ok "):
        print("FAIL 1000000 calls:", r2.returncode, r2.stdout[:200], r2.stderr[:300])
        return 1
    growth = m2 - m1
    print(f"scratch loop: 1000 calls rss={m1} KiB, 1000000 calls rss={m2} KiB, "
          f"growth={growth} KiB (limit {a.max_growth_kb})")
    if growth > a.max_growth_kb:
        print("FAIL scratch arena grew")
        return 1
    print("PASS million getenv/strerror/strsignal: no scratch growth")
    return 0


if __name__ == "__main__":
    sys.exit(main())
