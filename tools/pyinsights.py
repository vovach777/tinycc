#!/usr/bin/env python3
"""pyinsights: the C source as pygen sees it — a skeleton (idea of 21.12, after cppinsights.io).

For every source line that has code, the conversions pygen generated for it and the
alignment pymat proved for its memory accesses, next to the line:

    pyinsights.py a.out [--libpy ROOT] [--all] [--source-root DIR]

Reads a linked pygen ELF (py-tcc output, the same as pymat) and runs pymat's analysis
without writing Python, so the generated code does not change.  What it shows today comes
from the IR: `cvt` ops, narrow loads and stores (integer promotion / conversion on
assignment), `claim` (a cast the front end could not prove) and the facts and decisions
of tools/pyalign.py.  What the IR does not carry — implicit vs explicit, the expression
the conversion belongs to, usual arithmetic conversions folded into an op's width — needs
markers from the front end (docs/PYGEN.md, backlog).
"""

import argparse
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pymat  # noqa: E402
from pyalign import SIZE, EXACT  # noqa: E402

NARROW = {"i8": "signed char", "u8": "unsigned char", "i16": "short", "u16": "unsigned short"}
CTYPE = {"i8": "signed char", "u8": "unsigned char", "i16": "short", "u16": "unsigned short",
         "i32": "int", "u32": "unsigned", "i64": "long", "u64": "unsigned long",
         "f32": "float", "f64": "double"}


def fact_text(g, f):
    root, a, r = f
    mod = "exact" if a == EXACT else f"≡ {r} (mod {a})"
    if a == EXACT:
        mod = f"= 0x{r:x}"
    if root is None:
        return "addr unknown" if a == 1 else f"addr {mod}"
    info = g.roots[root]
    where = f":{info['line']}" if info.get("line") else ""
    if info["kind"] == "claim":
        base = f"claim({info['n']}){where}"
    elif root[0] == "param":
        base = f"param {pymat.slot_var(root[1])}"
    else:
        base = f"{root[0]}{where}"
    if a == EXACT:
        off = f" + {r}" if r else ""
    elif a == 1:
        off = " + ?"
    else:
        off = f" + ({mod})"
    return base + off


def decision_text(g, i):
    d = g.acc_dec.get(i, "slow")
    if isinstance(d, str):
        return d
    _, grp, unit = d
    if unit is None:
        c = g.unit_choice.get((grp, None), "slow")
        if c == "flag" and grp in g.flag_of:
            return f"fork: flag {g.flag_of[grp]}"
        return "trap" if c == "trap" else "slow (estimator)"
    return "loop version" if unit in g.versioned else "slow (estimator, loop)"


def standard(g, i, ins, f):
    """The access is what its type alone says: an aligned type, fast, nothing proven else."""
    root, a, r = f
    n = SIZE[ins.ty]
    tag = ins.args[2] if len(ins.args) > 2 else "a1"
    return g.acc_dec.get(i) == "fast" and tag[0] == "a" and (
        root is not None or (a >= n and r % n == 0))


def insights(g, show_all):
    """{line: [note]} for one function."""
    notes = defaultdict(list)
    body = g.f.body
    for i, ins in enumerate(body):
        line = ins.line
        if ins.op == "cvt":
            s, d = ins.ty.split(".")
            notes[line].append(f"conversion {CTYPE.get(s, s)} → {CTYPE.get(d, d)}")
        elif ins.op == "ld" and ins.ty in NARROW:
            notes[line].append(f"load {NARROW[ins.ty]} → int (integer promotion)")
        elif ins.op == "st" and ins.ty in NARROW:
            notes[line].append(f"store int → {NARROW[ins.ty]} (conversion on assignment)")
        elif ins.op == "claim":
            n = int(ins.args[1][1:])
            notes[line].append(f"cast claims alignment {n} (not proven by the front end)")
        if i in g.acc_fact:
            f = g.acc_fact[i]
            if show_all or not standard(g, i, ins, f):
                kind = "load" if ins.op == "ld" else "store"
                notes[line].append(f"align: {kind} {CTYPE.get(ins.ty, ins.ty)}, "
                                   f"{fact_text(g, f)} → {decision_text(g, i)}")
    return notes


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("elf")
    ap.add_argument("--libpy", default=os.environ.get("LIBPY_ROOT"))
    ap.add_argument("--all", action="store_true",
                    help="every access, also those that are what their type says")
    ap.add_argument("--source-root", default=".", help="where the .file names are relative to")
    o = ap.parse_args(argv)
    opts = pymat.Options(refuted_warn=True)
    try:
        _, funcs, gens, *_ = pymat.analyze(open(o.elf, "rb").read(), o.libpy, opts)
    except pymat.PymatError as e:
        sys.exit(f"pyinsights: {o.elf}: {e}")
    if not any(f.line for f in funcs):
        print("pyinsights: no source positions in the IR: a compiler built without "
              "CONFIG_PYGEN_DEBUG (the debug aids are the cross compiler's)", file=sys.stderr)
        sys.exit(2)
    by_file = defaultdict(lambda: defaultdict(list))
    for g in gens:
        for line, ns in insights(g, o.all).items():
            if line is not None:
                by_file[g.f.file][line] += [n + f"   [{g.f.name}]" for n in dict.fromkeys(ns)]
    for fname, lines in by_file.items():
        path = os.path.join(o.source_root, fname) if fname else None
        try:
            src = open(path, errors="replace").read().split("\n")
        except (OSError, TypeError):
            src = []
        print(f"== {fname}")
        for line in sorted(lines):
            text = src[line - 1] if 0 < line <= len(src) else ""
            print(f"{line:5} | {text}")
            for n in lines[line]:
                print(f"      |     // {n}")


if __name__ == "__main__":
    main(sys.argv[1:])
