#!/usr/bin/env python3
"""libpy C layer (tools/libpy_cabi.py): @cfunc exports and C behaviour, shared & static."""
import ast
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import py2o  # noqa: E402

SRC = os.path.join(ROOT, "tools", "libpy_cabi.py")


def main() -> None:
    src = open(SRC, encoding="utf-8").read()
    tree = ast.parse(src)
    decorated = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and py2o._is_cfunc(n)]
    exports = py2o.extract_exports(src)
    assert exports == decorated, "py2o must export exactly the @cfunc functions"
    assert not [e for e in exports if e.startswith("_libpy_")], "private helpers leaked"
    assert "__elf_fini__" not in exports
    print(f"PASS py2o exports exactly {len(exports)} @cfunc functions, no private helpers")

    prog = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static int cmp(const void *a, const void *b) { return *(const int *)a - *(const int *)b; }
int main(void) {
    int v[5] = {5, 3, 9, 1, 4}; char b[32];
    qsort(v, 5, sizeof v[0], cmp);
    snprintf(b, sizeof b, "%d%d%d%d%d", v[0], v[1], v[2], v[3], v[4]);
    if (strcmp(b, "13459") || strlen(b) != 5) return 1;
    if (atoi("  42xyz") != 42 || atoi("abc") != 0 || atoi("-7") != -7) return 2;
    if (strstr("hello world", "wor") == 0 || strchr("abc", 'z') != 0) return 3;
    if (strncmp("abcd", "abcx", 3) != 0 || memchr("abc", 'c', 3) == 0) return 4;
    printf("ok\n");
    return 42;
}
'''
    with tempfile.TemporaryDirectory(prefix="libpy_cabi_") as d:
        c = os.path.join(d, "t.c")
        open(c, "w").write(prog)
        inc = ["-nostdinc", "-I" + os.path.join(os.environ.get("LIBPY_ROOT", os.path.join(ROOT, "..", "libpy_repo")), "libpy", "include")]
        for mode, extra in (("shared", []), ("static", ["-static"])):
            elf = os.path.join(d, f"t_{mode}.elf")
            subprocess.check_call([os.path.join(ROOT, "astir-tcc"), "-B" + ROOT, *inc, *extra, c, "-o", elf])
            r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "elf_run.py"), elf],
                               capture_output=True, text=True)
            assert r.returncode == 42 and r.stdout == "ok\n", f"{mode}: rc={r.returncode} out={r.stdout!r} err={r.stderr[-400:]!r}"
            print(f"PASS libpy {mode}: qsort/snprintf/strcmp/atoi/strstr/strchr/strncmp/memchr rc=42")

        # LibPy inline intrinsics: substituted at link from libpy's .pyabi, stamped with its
        # hash; a runtime with other intrinsics must refuse the program.
        raw = open(elf, "rb").read()
        i = raw.find(b"__pyabi__ = '")
        assert i >= 0 and b"M.i32[" in raw, "expected inlined LibPy intrinsics and a __pyabi__ stamp"
        j = raw.index(b"'", i + 13)
        bad = raw[:i + 13] + b"0" * (j - i - 13) + raw[j:]
        badelf = os.path.join(d, "t_badabi.elf")
        open(badelf, "wb").write(bad)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "elf_run.py"), badelf],
                           capture_output=True, text=True)
        assert r.returncode != 0 and "relink" in r.stderr, f"ABI mismatch not detected: {r.stderr[-300:]!r}"
        print("PASS .pyabi stamp: program linked against other LibPy intrinsics is refused")


if __name__ == "__main__":
    main()
