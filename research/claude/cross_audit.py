#!/usr/bin/env python3
"""Crossed-label audit: pairs (forward goto F -> label A, backward goto B -> label L) in one function
whose intervals overlap without nesting: F < L < A <= B  ("jump into backward-goto loop" for ASTIR).
Positions are source offsets; labels/gotos inside macros are reported at expansion.
Usage: cross_audit.py <tinycc_dir> [--upstream] [-D...]"""
import sys, os, collections
import clang.cindex as ci
from clang.cindex import CursorKind as K
SRC = os.path.abspath(sys.argv[1]); extra = sys.argv[2:]
args = ["-I", SRC, "-I", os.path.join(SRC, "include"), "-isystem", "/usr/lib/llvm-18/lib/clang/18/include",
        "-DONE_SOURCE=1", "-DTCC_TARGET_X86_64"] + [a for a in extra if a != "--upstream"]
tu = ci.Index.create().parse(os.path.join(SRC, "tcc.c"), args=args)
def mine(c):
    f = c.location.file
    return f is not None and os.path.abspath(f.name).startswith(SRC)
funcs = collections.defaultdict(lambda: {"lab": {}, "goto": []})
def key(c): return (c.location.file.name, c.location.offset)
def walk(c, fn):
    if c.kind == K.FUNCTION_DECL and c.is_definition():
        fn = c.spelling
    elif c.kind == K.LABEL_STMT and fn and mine(c):
        funcs[fn]["lab"][c.spelling] = c
    elif c.kind == K.GOTO_STMT and fn and mine(c):
        t = [x for x in c.get_children() if x.kind == K.LABEL_REF]
        if t: funcs[fn]["goto"].append((c, t[0].spelling))
    for ch in c.get_children(): walk(ch, fn)
walk(tu.cursor, None)
total = 0
for fn, d in sorted(funcs.items()):
    fw, bw = [], []
    for g, t in d["goto"]:
        L = d["lab"].get(t)
        if not L or L.location.file.name != g.location.file.name: continue
        (fw if L.location.offset > g.location.offset else bw).append((g, L))
    hits = set()
    for g1, A in fw:
        for g2, Lb in bw:
            a1, a, l, b = g1.location.offset, A.location.offset, Lb.location.offset, g2.location.offset
            if a1 < l < a <= b:   # forward goto from before a backward-goto loop start into its body (ASTIR: jump into backward-goto loop)
                hits.add((os.path.basename(g1.location.file.name), g1.location.line, A.spelling, g2.location.line, Lb.spelling))
    for h in sorted(hits):
        total += 1; print(f"{h[0]}:{fn}: goto {h[2]} (line {h[1]}) crosses loop {h[4]}<-goto line {h[3]}")
print("crossings:", total)
