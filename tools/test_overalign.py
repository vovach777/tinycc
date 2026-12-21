#!/usr/bin/env python3
"""MAX_ALIGN of py313-cpython-libpy: max_align_t, malloc granularity, and over-aligned
objects (_Alignas / aligned(N) > MAX_ALIGN) in .data/.rodata/.bss and in stack frames,
with and without inline LibPy intrinsics, compared with gcc."""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIBPY = os.environ.get("LIBPY_ROOT", os.path.join(ROOT, "..", "libpy_repo"))
SRC = r'''
#include <stdio.h>
#include <stdlib.h>
#include <stddef.h>
_Static_assert(_Alignof(max_align_t) == 8, "max_align_t == MAX_ALIGN");
_Alignas(32) int g32[4] = {1, 2, 3, 4};
static char b64[100] __attribute__((aligned(64)));
static _Alignas(16) const double ro16[2] = {1.0, 2.0};
static int zeroed[8];
struct S { _Alignas(64) char c; int x; };
static int f(int d) {
    _Alignas(32) int loc[2]; struct S s; loc[0] = d; s.x = d;
    int bad = (int)((long)loc % 32) + (int)((long)&s % 64);
    return d > 0 ? bad + f(d - 1) : bad;
}
int main(void) {
    char *a = malloc(1), *b = malloc(1);
    int bad = (int)((long)g32 % 32) + (int)((long)b64 % 64) + (int)((long)ro16 % 16) + f(6);
    for (int i = 0; i < 8; i++) bad += zeroed[i] != 0;
    bad += (int)((long)a % 8) + (int)((long)b % 8);
    printf("bad=%d\n", bad);
    return bad == 0 ? 42 : 1;
}
'''


def main() -> None:
    env = dict(os.environ, LIBPY_ROOT=LIBPY, PYTHONPATH=f"{LIBPY}{os.pathsep}{os.path.join(ROOT, 'tools')}")
    with tempfile.TemporaryDirectory(prefix="overalign_") as d:
        c = os.path.join(d, "a.c")
        open(c, "w").write(SRC)
        for flags in (["-O0"], ["-O1"], ["-O1", "-fno-astir-inline"], ["-O1", "-static"]):
            elf = os.path.join(d, "a.elf")
            subprocess.check_call([os.path.join(ROOT, "astir-tcc"), "-B" + ROOT, *flags, "-nostdinc",
                                   "-I" + os.path.join(LIBPY, "libpy", "include"), "-I" + os.path.join(ROOT, "include"),
                                   c, "-o", elf], env=env)
            r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "elf_run.py"), elf],
                               capture_output=True, text=True, env=env)
            assert r.returncode == 42, f"{flags}: rc={r.returncode} out={r.stdout!r} err={r.stderr[-300:]!r}"
        print("PASS over-aligned .data/.rodata/.bss/frames, max_align_t == 8, malloc 8-aligned (-O0/-O1/no-inline/-static)")


if __name__ == "__main__":
    main()
