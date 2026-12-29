#!/usr/bin/env python3
"""tests2 through pygen: compile with py-tcc against LibPy, materialize, run, compare
with the .expect file (whitespace-insensitive, as `diff -b` in tests2/Makefile).

usage: tests2.py [--py-tcc PATH] [--libpy ROOT] [-v] [TEST ...]

Each test ends in one class: PASS, FAIL (output differs), and for the rest the reason
the toolchain gave (a pygen "not implemented yet" names its stage).  Tests the
tests2/Makefile runs in another way (-dt snippets, -b, several files, pthread, TLS,
inline asm of a real CPU) are SKIP here.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter

here = os.path.dirname(os.path.abspath(__file__))
top = os.path.dirname(os.path.dirname(here))
t2 = os.path.join(top, "tests", "tests2")

# not runnable this way (see tests2/Makefile): snippet tests (-dt), bounds checking (-b),
# several files, fork, shared objects, CPU asm, ELF/DWARF linker tests, other compilers
SKIP = {
    "34_array_assignment", "60_errors_and_warnings", "96_nodata_wanted",
    "158_const_member_assignment", "112_backtrace", "113_btdll", "114_bound_signal",
    "115_bound_setjmp", "116_bound_setjmp2", "117_builtins", "126_bound_global",
    "132_bound_test", "125_atomic_misc", "128_run_atexit",
    "106_versym", "147_tls_shared",
    "148_linker_symbols", "159_eh_frame_dwarf", "160_r_eh_frame", "95_bitfields_ms",
    "85_asm-outside-function", "127_asm_goto", "98_al_ax_extend", "99_fastcall",
    "138_arm64_encoding", "139_arm64_errors", "140_arm64_extasm", "141_riscv_asm",
    "145_winarm64_interlocked", "108_constructor",
}
# a second source file (tests2/Makefile)
MORE = {"104_inline": ["104+_inline.c"], "120_alias": ["120+_alias.c"]}
# the same source once more, with this
AGAIN = {"146_tls_extern": "-DDEFS"}
# (int *)49 is a misaligned pointer on purpose
PYMAT = {"144_tls": ["--align-refuted=warn"]}
ARGS = {"31_args": ["arg1", "arg2", "arg3", "arg4", "arg5"],
        "46_grep": ["[^* ]*[:a:d: ]+\\:\\*-/: $", os.path.join(t2, "46_grep.c")]}
FLAGS = {"76_dollars_in_identifiers": ["-fdollars-in-identifiers"],
         "163_packed_scalar_typedef_gcc": ["-fno-packed-scalar-typedef"],
         "156_typeof_unqual": ["-Wall", "-Werror"]}


def norm(text):
    text = text.replace(t2 + "/", "")
    return [re.sub(r"[ \t]+", " ", ln).rstrip() for ln in text.rstrip("\n").split("\n")]


def reason(text):
    for ln in text.splitlines():
        m = re.search(r"not (?:implemented|materialized) yet \(docs/PYGEN.md, stage (\d+)\)", ln)
        if m:
            what = re.sub(r".*(?:pygen|pymat): (?:[^:]*: )?", "", ln)
            return f"stage {m.group(1)}: " + what.split(" is not")[0]
    for ln in reversed(text.splitlines()):
        if ln.strip():
            return re.sub(r"0x[0-9a-f]+", "0x…", ln.strip())[:110]
    return "?"


o_diff = False


def run_one(name, pytcc, libpy, cabi, tmp, materializer=None,
             node=None, wasmhost=None, wasm_libc=None):
    src = os.path.join(t2, name + ".c")
    exe = os.path.join(tmp, name)
    extra = [wasm_libc] if wasm_libc else []
    cc = [pytcc, "-nostdlib", "-nostdinc", "-I" + os.path.join(libpy, "libpy", "include"),
          "-I" + os.path.join(top, "include")] + FLAGS.get(name, []) + [src] \
        + [os.path.join(t2, f) for f in MORE.get(name, [])] + extra + [cabi, "-o", exe]
    if name in AGAIN:
        more = os.path.join(tmp, name + "-more.o")
        subprocess.run(cc[:5] + [AGAIN[name], "-c", src, "-o", more], check=True)
        cc.insert(-2, more)
    r = subprocess.run(cc, capture_output=True, text=True, cwd=tmp)
    if r.returncode:
        return "ERR compile", reason(r.stderr + r.stdout), r.stderr
    warnings = r.stderr               # tcc -run prints them before the program's output
    mat = materializer or os.path.join(top, "tools", "pymat.py")
    use_node = os.path.basename(mat) == "wasmmat.py" and node and wasmhost
    if os.path.basename(mat) == "wasmmat.py":
        mcmd = [sys.executable, mat, exe, "-o", exe + (".wasm" if use_node else ".py")]
    else:
        mcmd = [sys.executable, mat, "--libpy", libpy, exe, "-o", exe + ".py"] + PYMAT.get(name, [])
    r = subprocess.run(mcmd, capture_output=True, text=True)
    if r.returncode:
        return "ERR " + os.path.basename(mat).replace(".py", ""), reason(r.stderr), r.stderr
    env = dict(os.environ, PYTHONPATH=libpy)
    try:
        if use_node:
            r = subprocess.run([node, wasmhost, exe + ".wasm"] + ARGS.get(name, []),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               errors="replace", cwd=t2, timeout=120)
        else:
            r = subprocess.run([sys.executable, exe + ".py"] + ARGS.get(name, []),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               errors="replace", env=env, cwd=t2, timeout=120)
    except subprocess.TimeoutExpired:
        return "ERR run", "timeout 120 s", ""
    want = open(os.path.join(t2, name + ".expect"), errors="replace").read()
    out = warnings + r.stdout
    if norm(out) == norm(want):
        return "PASS", "", ""
    if "Traceback" in r.stdout:
        return "ERR run", reason(r.stdout), r.stdout
    if o_diff:
        import difflib
        sys.stdout.writelines(difflib.unified_diff(norm(want), norm(out), "expect", "pygen",
                                                   lineterm="\n", n=1))
    return "FAIL", "output differs", out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--py-tcc", default=os.path.join(top, "py-tcc"))
    ap.add_argument("--libpy", default=os.path.join(top, "lib", "py"))
    ap.add_argument("--materializer", default=None,
                    help="pymat.py (default) or wasmmat.py")
    ap.add_argument("--node", default=None,
                    help="run wasmmat programs in this node (with --wasmhost)")
    ap.add_argument("--wasmhost", default=None,
                    help="tools/wasmhost.js for --node")
    ap.add_argument("--wasm-libc", default=None,
                    help="wasm_libc.o to link into wasm programs")
    ap.add_argument("-v", action="store_true")
    ap.add_argument("tests", nargs="*")
    ap.add_argument("--diff", action="store_true", help="show the difference of a FAIL")
    ap.add_argument("--gate", help="file of tests that must PASS (exit 1 if one does not)")
    ap.add_argument("--allow-fail", help="file of tests that may not PASS, with the reason: name: reason")
    o = ap.parse_args()
    global o_diff
    o_diff = o.diff
    names = sorted((f[:-2] for f in os.listdir(t2)
                    if re.match(r"\d\d\d?_.*\.c$", f) and os.path.exists(os.path.join(t2, f[:-2] + ".expect"))),
                   key=lambda n: int(n.split("_")[0]))
    if o.tests:
        names = [n for n in names if any(n.startswith(t) for t in o.tests)]
    res = {}
    with tempfile.TemporaryDirectory() as tmp:
        cabi = os.path.join(tmp, "libpy.a")
        subprocess.run([sys.executable, os.path.join(top, "tools", "pycabi.py"),
                        "--libpy", o.libpy, "-o", cabi], check=True)
        for n in names:
            if n in SKIP and not o.tests:
                res[n] = ("SKIP", "", "")
                continue
            res[n] = run_one(n, o.py_tcc, o.libpy, cabi, tmp, o.materializer,
                              o.node, o.wasmhost, o.wasm_libc)
            k, why, out = res[n]
            print(f"{k:12} {n}" + (f"  — {why}" if why else ""), flush=True)
            if o.v and k != "PASS":
                print("    " + "\n    ".join(out.splitlines()[-12:]))
    c = Counter(k for k, _, _ in res.values())
    print("tests2:", ", ".join(f"{k} {v}" for k, v in sorted(c.items())))
    why = Counter(w for k, w, _ in res.values() if k.startswith("ERR"))
    for w, v in why.most_common():
        print(f"  {v:3}  {w}")
    if o.gate:
        must = [ln.strip() for ln in open(o.gate) if ln.strip() and not ln.startswith("#")]
        lost = [n for n in must if res.get(n, ("?",))[0] != "PASS"]
        new = [n for n, r in res.items() if r[0] == "PASS" and n not in must]
        if new:
            print("tests2 gate: newly passing:", " ".join(new))
        allowed = {}
        if o.allow_fail:
            for ln in open(o.allow_fail):
                ln = ln.strip()
                if not ln or ln.startswith("#"):
                    continue
                name, _, why = ln.partition(":")
                allowed[name.strip()] = why.strip()
        unexpected = [n for n in lost if n not in allowed]
        known = [n for n in lost if n in allowed]
        print(("FAIL" if unexpected else "PASS")
              + f" tests2 gate: {len(must) - len(lost)}/{len(must)} PASS")
        for n in known:
            print(f"  not passing (known): {n}: {allowed[n]}")
        for n in unexpected:
            print(f"  not passing (UNEXPECTED): {n}: {res[n][0]} {res[n][1]}")
        sys.exit(1 if unexpected else 0)


if __name__ == "__main__":
    main()
