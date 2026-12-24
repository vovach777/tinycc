"""volatile.c: the volatile accesses in the IR are the expected ones, and each read of the IR
is one read in the module (functions that read only volatile memory)."""
import ast
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../tools"))
import pymat  # noqa: E402

source, elf_path, *modules = sys.argv[1:]
elf_bytes = open(elf_path, "rb").read()
want = {m[1]: m[2].split() for m in re.finditer(r"^ =: (\w+)(.*)$", open(source).read(), re.M)}
bad, reads = 0, {}
for s in pymat.read_elf(elf_bytes)["sections"]:
    if s["flags"] & pymat.SHF_EXECINSTR and s["type"] == 1:
        for f in pymat.parse_ir(elf_bytes[s["off"]:s["off"] + s["size"]], s["addr"]):
            got = [f"{i.op}.{i.ty}" if i.ty else i.op for i in f.body if i.volatile]
            if f.name in want and got != want.pop(f.name):
                bad += 1
                print(f"{f.name}: IR has {' '.join(got)}")
            memory = [i for i in f.body if i.op == "ld" and not i.args[1].startswith("[L")]
            if memory and all(i.volatile for i in memory):
                reads[f.name] = len(memory)
if want:
    bad += 1
    print("not in the IR:", *want)
for path in modules:
    for d in ast.parse(open(path).read()).body:
        if isinstance(d, ast.FunctionDef) and d.name in reads:
            n = sum(isinstance(x, ast.Subscript) and isinstance(x.ctx, ast.Load) for x in ast.walk(d))
            if n != reads[d.name]:
                bad += 1
                print(f"{path}: {d.name}: {n} reads, IR has {reads[d.name]}")
print(f"{'FAIL' if bad else 'PASS'} volatile: {len(reads)} functions, {len(modules)} modules")
sys.exit(bad > 0)
