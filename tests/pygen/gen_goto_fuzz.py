#!/usr/bin/env python3
"""Random control flow with goto: into and out of loops, switches and ifs, forward, back,
common tails, with and without setjmp, for pygoto.
usage: gen_goto_fuzz.py <seed> <functions> <out.c>"""
import random
import sys

import gen_ctl_fuzz as G        # reads the same arguments

seed, count, out = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
R = G.R
plain_stmt = G.stmt
FUEL = "if (--n < 0) return r;"


def stmt(d, loop, sw):
    k = R.random()
    if k < P_LABEL:
        l = len(labels)
        labels.append(l)
        return "L%d: %s %s" % (l, FUEL, G.work())
    if k < P_LABEL + P_GOTO:
        return "if (%s) { %s goto @; }" % (G.cond(), R.choice(["", G.work()]))
    if k < P_LABEL + P_GOTO + .02:
        return G.work() + " goto @;"
    if SJ and k > .96:
        return ("if (d < 3) { jmp_buf *old = top, b; volatile int v = r; top = &b; "
                "if (setjmp(b)) { r = v + 7; } else { x += deep(x, y); } top = old; }")
    return plain_stmt(d, loop, sw)


G.stmt = stmt
src = ["#include <stdio.h>", "#include <setjmp.h>", "static jmp_buf *top; static int d;",
       "static int deep(int a, int b) { if ((a ^ b) & 1 && top) longjmp(*top, 1); return a & 3; }"]
for f in range(count):
    labels = []
    P_LABEL, P_GOTO = R.choice([(.05, .1), (.15, .2), (.3, .3), (.02, .3)])
    SJ = R.random() < .15
    body = " ".join(stmt(R.randrange(1, 5), 0, 0) for _ in range(R.randrange(2, 9)))
    if not labels:
        labels.append(0)
        body += " L0: %s ;" % FUEL
    while "@" in body:
        body = body.replace("@", "L%d" % R.choice(labels), 1)
    src.append("static int f%d(int x, int y) { %s r = 0, n = 60; %s return r ^ x ^ y; }"
               % (f, "volatile int" if SJ else "int", body))
src.append("static int (*const fs[])(int, int) = { %s };" % ", ".join("f%d" % f for f in range(count)))
src.append("""int main(void)
{
    for (int f = 0; f < %d; f++) {
        unsigned h = 0;
        for (int x = -3; x < 14; x++)
            for (int y = -2; y < 6; y++)
                h = h * 31 + (unsigned)fs[f](x, y);
        printf("%%d %%08x\\n", f, h);
    }
    return 0;
}""" % count)
open(out, "w").write("\n".join(src) + "\n")
