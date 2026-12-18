#!/usr/bin/env python3
"""Audit of unstructured control flow in TinyCC sources (as compiled into astir-tcc).

For every goto: target label, direction, and whether it jumps INTO a block
(label nested in a statement that does not enclose the goto).
For every case/default: whether it sits deeper than the switch body
(jump into block via switch, Duff-style).

Usage: goto_audit.py <tinycc_dir> [-DTCC_TARGET_ASTIR ...]
"""
import sys, os, collections
import clang.cindex as ci
from clang.cindex import CursorKind as K

SRC = os.path.abspath(sys.argv[1])
extra = sys.argv[2:] or ["-DTCC_TARGET_ASTIR"]
base = ["-I", SRC, "-I", os.path.join(SRC, "include"), "-isystem", "/usr/lib/llvm-18/lib/clang/18/include", "-DONE_SOURCE=1"]
if "--upstream" in extra:
    args = base + [a for a in extra if a != "--upstream"]
else:
    args = base + ["-DCONFIG_TCC_STATIC", "-DCONFIG_TCC_BACKTRACE=0", "-DCONFIG_TCC_BCHECK=0", "-DCONFIG_TCC_SEMLOCK=0", *extra]
tu = ci.Index.create().parse(os.path.join(SRC, "tcc.c"), args=args,
                             options=ci.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD)
errs = [d for d in tu.diagnostics if d.severity >= 3]
for d in errs[:5]: print("DIAG", d)

STMT = {K.COMPOUND_STMT, K.IF_STMT, K.WHILE_STMT, K.DO_STMT, K.FOR_STMT, K.SWITCH_STMT,
        K.CASE_STMT, K.DEFAULT_STMT, K.LABEL_STMT}
LOOPS = {K.WHILE_STMT, K.DO_STMT, K.FOR_STMT}

labels = {}      # (func, name) -> (cursor, ancestors)
gotos = []       # (func, cursor, target, ancestors)
cases = []       # (func, cursor, depth_info)

def mine(c):
    f = c.location.file
    return f is not None and os.path.abspath(f.name).startswith(SRC)

def walk(c, func, anc):
    k = c.kind
    if k == K.FUNCTION_DECL and c.is_definition():
        if not mine(c): return
        func = c.spelling; anc = []
    if func:
        if k == K.LABEL_STMT:
            labels[(func, c.spelling)] = (c, list(anc))
        elif k == K.GOTO_STMT:
            tgt = next((ch.spelling for ch in c.get_children() if ch.kind == K.LABEL_REF), None)
            gotos.append((func, c, tgt, list(anc)))
        elif k in (K.CASE_STMT, K.DEFAULT_STMT):
            # path back to nearest switch
            path = []
            for a in reversed(anc):
                if a.kind == K.SWITCH_STMT: break
                if a.kind != K.CASE_STMT and a.kind != K.DEFAULT_STMT and a.kind != K.LABEL_STMT:
                    path.append(a.kind)
            # path ends with the switch body compound; anything else = nested
            nested = [p for p in path[:-1]] if path else []
            if nested:
                cases.append((func, c, [p.name for p in reversed(nested)]))
    nanc = anc + [c] if (func and k in STMT) else anc
    for ch in c.get_children():
        walk(ch, func, nanc)

walk(tu.cursor, None, [])

def key(c): return (c.extent.start.offset, c.extent.end.offset, c.kind)

rows = []
for func, g, tgt, ganc in gotos:
    if (func, tgt) not in labels:
        rows.append((func, g, tgt, "?", "?", [], [])); continue
    lab, lanc = labels[(func, tgt)]
    gk = [key(a) for a in ganc]; lk = [key(a) for a in lanc]
    i = 0
    while i < min(len(gk), len(lk)) and gk[i] == lk[i]: i += 1
    into = [a.kind.name for a in lanc[i:] if a.kind not in (K.LABEL_STMT, K.CASE_STMT, K.DEFAULT_STMT)]
    outof = [a.kind.name for a in ganc[i:] if a.kind in LOOPS or a.kind == K.SWITCH_STMT]
    d = "fwd" if lab.location.offset > g.location.offset else "back"
    rows.append((func, g, tgt, d, "INTO" if into else "-", into, outof))

def loc(c): return f"{os.path.basename(c.location.file.name)}:{c.location.line}"

by_file = collections.Counter(os.path.basename(g.location.file.name) for _, g, *_ in rows)
print(f"gotos: {len(rows)}  labels: {len(labels)}  case-in-nested-block: {len(cases)}")
print("per file:", dict(by_file))
cnt = collections.Counter((r[3], r[4]) for r in rows)
print("by (direction, into):", dict(cnt))
print("\n== gotos INTO a block ==")
for func, g, tgt, d, i, into, outof in rows:
    if i == "INTO":
        print(f"  {loc(g):22s} {func:28s} goto {tgt:16s} {d:4s} into={'>'.join(into)} out={'>'.join(outof) or '-'}")
print("\n== case/default nested below switch body ==")
for func, c, path in cases:
    print(f"  {loc(c):22s} {func:28s} {c.kind.name:12s} inside {'>'.join(path)}")
print("\n== backward gotos (loops) ==")
for func, g, tgt, d, i, into, outof in rows:
    if d == "back":
        print(f"  {loc(g):22s} {func:28s} goto {tgt:16s} {i} out={'>'.join(outof) or '-'}")

print("\n== INTO targets: label body head ==")
seen = set()
import linecache
for func, g, tgt, d, i, into, outof in rows:
    if i != "INTO" or (func, tgt) in seen: continue
    seen.add((func, tgt))
    lab, _ = labels[(func, tgt)]
    f = lab.location.file.name; ln = lab.location.line
    n = sum(1 for r in rows if r[0] == func and r[2] == tgt)
    body = " | ".join(linecache.getline(f, ln + k).strip() for k in range(0, 3))
    print(f"  {os.path.basename(f)}:{ln:<5} {func:24s} {tgt:18s} x{n:<2} {body[:110]}")

# ASTIR's own rule (astir-gen.c): any goto target label nested in if/while/for/switch
# (depth > 0) is rejected, even when the goto is inside the same block.
nested = {}
for (func, name), (lab, lanc) in labels.items():
    inner = [a for a in lanc if a.kind not in (K.COMPOUND_STMT, K.LABEL_STMT, K.CASE_STMT, K.DEFAULT_STMT)]
    if inner:
        n = sum(1 for r in rows if r[0] == func and r[2] == name)
        if n: nested[(func, name)] = (lab, n, [a.kind.name for a in inner])
print(f"\n== labels nested in if/loop/switch with gotos (ASTIR depth>0 rule): {len(nested)} labels, {sum(v[1] for v in nested.values())} gotos ==")
bf = collections.Counter(os.path.basename(v[0].location.file.name) for v in nested.values())
print("per file:", dict(bf))
