#!/usr/bin/env python3
"""Run real wasm programs (sqlite3, tcc, ffmpeg) from the busybox wasm shell
by PATH: the shell resolves bare command names through PATH, the host finds
NAME.wasm in WASMGEN_PROGDIR.  Checks sqlite queries, an ffmpeg ppm->bmp
picture byte for byte, and tcc compiling/linking pygen IR ELFs.

Usage: busybox_programs_check.py --native busybox.native --node tools/node
  --host tinycc/tools/wasmhost.js --busybox busybox.wasm
  --progdir DIR --pytcc tinycc/py-tcc --wasmmat tinycc/tools/wasmmat.py
"""
import argparse, os, shutil, subprocess, sys, tempfile


def main():
    ap = argparse.ArgumentParser()
    for k in ("native", "node", "host", "busybox", "progdir", "pytcc", "wasmmat"):
        ap.add_argument("--" + k, required=True)
    a = ap.parse_args()
    for k in ("native", "node", "host", "busybox", "progdir", "pytcc", "wasmmat"):
        setattr(a, k, os.path.abspath(getattr(a, k)))
    d = tempfile.mkdtemp(prefix="bbprog_")
    results = []
    try:
        bindir = os.path.join(d, "bin")
        os.makedirs(bindir)
        for n in ("sqlite3", "tcc", "ffmpeg"):
            p = os.path.join(bindir, n)
            with open(p, "w") as f:
                f.write("#!/bin/sh\n")
            os.chmod(p, 0o755)
        env = os.environ.copy()
        env["PATH"] = bindir + ":" + env.get("PATH", "/usr/bin:/bin")
        env["WASMGEN_PROGDIR"] = a.progdir
        # let wasmhost turn an ELF produced by tcc into wasm on exec
        env["WASMGEN_WASMMAT"] = a.wasmmat
        env.pop("PWD", None)

        def sh(cmd, stdin=None, timeout=120):
            kw = dict(cwd=d, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
            if stdin is None:
                kw["stdin"] = subprocess.DEVNULL
            else:
                kw["input"] = stdin
            return subprocess.run([a.node, a.host, a.busybox, "sh", "-c", cmd], **kw)

        def host(args, timeout=180):
            return subprocess.run([a.node, a.host] + args, cwd=d, env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)

        def check(name, ok, detail=""):
            results.append(ok)
            print(("PASS" if ok else "FAIL"), name, detail)
            if not ok:
                print("  detail:", detail)

        # sqlite3: expression from a pipe into an in-memory database
        r = sh("echo 'select 1+2, 6*7;' | sqlite3 :memory:")
        check("sqlite3 pipe: select 1+2, 6*7", r.returncode == 0 and r.stdout == b"3|42\n",
              f"rc={r.returncode} out={r.stdout!r} err={r.stderr[-200:]!r}")
        r = sh("echo 'select 1;' | sqlite3")
        check("sqlite3 pipe: select 1;", r.returncode == 0 and r.stdout == b"1\n",
              f"rc={r.returncode} out={r.stdout!r} err={r.stderr[-200:]!r}")

        # sqlite3: create a database in one invocation, query it in the next
        r = sh("sqlite3 db 'create table t(a,b); insert into t values(1,\"x\"),(2,\"y\");"
               "select a,b from t order by a desc;' && sqlite3 db 'select count(*), sum(a) from t;'")
        check("sqlite3 database file across invocations",
              r.returncode == 0 and r.stdout == b"2|y\n1|x\n2|3\n",
              f"rc={r.returncode} out={r.stdout!r} err={r.stderr[-200:]!r}")

        # ffmpeg: ppm -> bmp from the shell equals a direct ffmpeg.wasm run, byte for byte
        with open(os.path.join(d, "in.ppm"), "wb") as f:
            f.write(b"P6\n2 2\n255\n" + bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255]))
        rd = host([os.path.join(a.progdir, "ffmpeg.wasm"), "-y", "-i", "in.ppm", "direct.bmp"])
        r = sh("ffmpeg -y -i in.ppm shell.bmp >/dev/null 2>&1; echo rc=$?")
        pb = os.path.join(d, "shell.bmp")
        db = os.path.join(d, "direct.bmp")
        same = (os.path.exists(pb) and os.path.exists(db) and
                open(pb, "rb").read() == open(db, "rb").read())
        check("ffmpeg via shell: ppm -> bmp byte for byte",
              rd.returncode == 0 and r.returncode == 0 and r.stdout == b"rc=0\n" and same,
              f"direct_rc={rd.returncode} shell={r.stdout!r} same={same}")

        # tcc: compile an object from the shell; compare with native py-tcc
        with open(os.path.join(d, "hello.c"), "w") as f:
            f.write("int f(int a, int b){return a*b+3;}\n")
        r = sh("tcc -c hello.c -o hello.o; echo rc=$?")
        ref = subprocess.run([a.pytcc, "-c", "hello.c", "-o", "ref.o"],
                              cwd=d, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        ho = os.path.join(d, "hello.o")
        ro = os.path.join(d, "ref.o")
        same = (r.returncode == 0 and r.stdout == b"rc=0\n" and os.path.exists(ho)
                and os.path.exists(ro) and open(ho, "rb").read() == open(ro, "rb").read())
        check("tcc via shell: -c hello.c object equals py-tcc", same,
              f"rc={r.returncode} out={r.stdout!r} err={r.stderr[-200:]!r}")

        # tcc: link a pygen IR ELF from the shell, materialize it with wasmmat
        # (there is no JS/Pyodide materializer inside wasmhost), run it: exit 45
        with open(os.path.join(d, "main.c"), "w") as f:
            f.write("int main(){return 45;}\n")
        r = sh("tcc -nostdlib main.c -o a.out; echo rc=$?")
        outelf = os.path.join(d, "a.out")
        mat = None
        run = None
        if r.returncode == 0 and r.stdout == b"rc=0\n" and os.path.exists(outelf):
            mat = subprocess.run([sys.executable, a.wasmmat, outelf, "-o", outelf + ".wasm"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
            if mat.returncode == 0:
                run = host([outelf + ".wasm"])
        check("tcc via shell: linked ELF -> wasmmat -> run, exit 45",
              r.returncode == 0 and r.stdout == b"rc=0\n" and mat is not None and mat.returncode == 0
              and run is not None and run.returncode == 45,
              f"tcc={r.stdout!r} mat={None if mat is None else mat.returncode} "
              f"run={None if run is None else run.returncode}")

        # tcc hello.c && ./a.out: the ELF is inside cwd, so wasmhost materializes
        # it on exec (WASMGEN_WASMMAT) and runs it; the program has no libc
        # calls because wasm tcc has no headers linked in.
        with open(os.path.join(d, "m.c"), "w") as f:
            f.write("int main(){return 42;}\n")
        r = sh("tcc -nostdlib m.c -o a.out && ./a.out; echo rc=$?")
        check("tcc via shell then ./a.out: exit 42",
              r.returncode == 0 and r.stdout == b"rc=42\n",
              f"rc={r.returncode} out={r.stdout!r} err={r.stderr[-200:]!r}")
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print(f"busybox programs via PATH: {sum(results)}/{len(results)}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
