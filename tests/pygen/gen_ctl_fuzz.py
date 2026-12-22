#!/usr/bin/env python3
"""Random structured control flow (nested loops and switches, `work; break;`, continue,
return) in the form of ctl.c, for the structurer of pymat.
usage: gen_ctl_fuzz.py <seed> <functions> <out.c>"""
import random
import sys

seed, count, out = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
R = random.Random(seed)


def cond():
    return R.choice(["(x & %d) == %d" % (m, R.randrange(m + 1)) for m in (1, 3, 7)]
                    + ["x > y", "(x ^ y) & 4", "r & 2", "y < %d" % R.randrange(-9, 40),
                       "x > 3 && y & 1", "r & 1 || x == y"])


def work():
    return R.choice(["r += %d;" % R.randrange(1, 90), "x += y | 1;", "y ^= r;", "r ^= x;",
                     "x = x * 5 + 3;", "y = y * 3 - x;"])


def block(d, loop, sw):
    return " ".join(stmt(d, loop, sw) for _ in range(R.randrange(1, 4)))


def leave(loop, sw):
    ways = ["return r + %d;" % R.randrange(99), work()]
    if loop or sw:
        ways += [work() + " break;"] * 3 + ["break;"]
    if loop:
        ways += [work() + " continue;", "continue;"]
    return R.choice(ways)


def stmt(d, loop, sw):
    k = R.randrange(10) if d else R.randrange(3)
    if k < 2:
        return work()
    if k == 2:
        return "if (%s) { %s }" % (cond(), leave(loop, sw))
    if k == 3:
        return "if (%s) { %s } else { %s }" % (cond(), block(d - 1, loop, sw), block(d - 1, loop, sw))
    if k == 4:
        return "if (%s) { %s %s }" % (cond(), block(d - 1, loop, sw), leave(loop, sw))
    fuel = "if (--n < 0) return r;"
    if k == 5:
        return "for (;;) { %s %s if (%s) { %s break; } }" % (fuel, block(d - 1, 1, 0), cond(), work())
    if k == 6:
        return "while (%s) { %s %s }" % (cond(), fuel, block(d - 1, 1, 0))
    if k == 7:
        return "do { %s %s } while (%s);" % (fuel, block(d - 1, 1, 0), cond())
    cases = R.sample(range(8), R.randrange(2, 6))
    body = "".join("case %d: %s %s " % (c, block(d - 1, loop, 1), R.choice(["break;", "", leave(loop, 1)]))
                   for c in cases)
    if R.random() < .7:
        body += "default: %s %s " % (block(d - 1, loop, 1), R.choice(["break;", ""]) or ";")
    s = "switch (x & 7) { %s}" % body
    return "while (1) { %s %s break; }" % (fuel, s) if k == 8 else s


with open(out, "w") as fp:
    for i in range(count):
        fp.write("int c_fuzz%d(int a, int b)\n{ unsigned x = a, r = 0; int y = b, n = 60; %s return r ^ x; }\n"
                 % (i, block(4, 0, 0)))
    fp.write("int main(void)\n{\n    return 0;\n}\n")
