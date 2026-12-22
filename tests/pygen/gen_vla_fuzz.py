#!/usr/bin/env python3
"""Random programs with variable length arrays: nested scopes, loops, switch, continue,
break, goto out of and within scopes, sizes on both sides of the limit of the stack.  Every
array is filled when it is made and summed up while it is alive: one that is freed or
overlapped too early changes the sum.
usage: gen_vla_fuzz.py <seed> <functions> <out.c>"""
import random
import sys

R = random.Random(int(sys.argv[1]))
count, out = int(sys.argv[2]), sys.argv[3]
uid = 0


def new(p):
    global uid
    uid += 1
    return f"{p}{uid}"


def size():
    return R.choice([f"n + {R.randrange(1, 9)}", f"(i & 3) * 30 + {R.randrange(1, 90)}",
                     f"n * {R.randrange(20, 70)} + 1", f"{R.randrange(60, 68)} + (n & 1)",
                     f"(s & 127) + {R.randrange(1, 40)}"])


def check(live):
    return " ".join(f"s += sum({a}, sizeof {a} / sizeof *{a});" for a in live)


def cond():
    return R.choice(["s & 1", "s & 2", "(s + i) % 3 == 0", "i & 1", "n & 1", "s % 5 == 2"])


def block(d, live, loop, outs):
    """outs: labels that a goto may take from here"""
    live, body = list(live), []
    here = None
    if R.random() < .3 and d:
        here = new("L")
    for _ in range(R.randrange(2, 5)):
        k = R.randrange(12)
        if k < 4:
            a = new("a")
            t = R.choice(["int", "int", "char", "short", "double"])
            body.append(f"{t} {a}[{size()}]; fill({a}, sizeof {a} / sizeof *{a}, ++seed);")
            live.append(a)
        elif k == 4 and loop:
            body.append(f"if ({cond()}) {{ {check(live)} {R.choice(['continue', 'break'])}; }}")
        elif k == 5 and (outs or here):
            to = R.choice(outs + ([here] if here else []))
            body.append(f"if ({cond()} && ++jumps < 300) {{ {check(live)} goto {to}; }}")
        elif k == 6 and R.random() < .5:            # the value of an array that ends here
            e = [f"({{ int {v}[{size()}]; fill({v}, sizeof {v} / 4, ++seed); {v}[0]; }})"
                 for v in (new("e"), new("e"))]
            body.append(f"i = {e[0]}; s += i + 3 * {e[1]};" if R.random() < .5 else
                        f"s ^= {e[0]}; s += (n & 1) + {e[1]};")
        elif k == 6:
            body.append(f"if ({cond()}) return s;" if R.random() < .3 else check(live))
        elif k < 9 and d:
            v = new("k")
            body.append(f"for (int {v} = 0; {v} < {R.randrange(1, 5)}; {v}++) "
                        f"{{ i = {v} + 1; {block(d - 1, live, 1, outs)} }}")
        elif k == 9 and d:
            body.append(f"switch (s & 3) {{ case 0: {{ {block(d - 1, live, 0, outs)} }} "
                        f"case 1: s++; break; default: {{ {block(d - 1, live, 0, outs)} }} }}")
        elif d:
            body.append(f"{{ {block(d - 1, live, loop, outs)} }}")
        body.append(check(live[-2:]))
        if here and R.random() < .5 and f"{here}:" not in " ".join(body):
            body.append(f"{here}: ;")           # the arrays above it are in scope there
    text = " ".join(body)
    if here and f"{here}:" not in text:
        text += f" {here}: ;"
    return text + " " + check(live)


def func(i):
    """A goto must not enter the scope of an array: keep the ones gcc accepts."""
    top = new("O")
    return (f"int f{i}(int n)\n{{ int s = n, i = 1, jumps = 0; "
            f"{block(3, [], 0, [top])} {top}: return s; }}\n")


HEAD = """#include <stdio.h>
static int seed;
#define fill(a, n, v) do { for (int q_ = 0; q_ < (int)(n); q_++) (a)[q_] = (char)((v) + q_ * 7); } while (0)
#define sum(a, n) ({ int r_ = 0; for (int q_ = 0; q_ < (int)(n); q_++) r_ = r_ * 3 + (int)(a)[q_]; r_ & 0xffff; })
"""
if __name__ == "__main__":
    import subprocess
    good = []
    while len(good) < count:
        f = func(len(good))
        r = subprocess.run(["gcc", "-w", "-fsyntax-only", "-x", "c", "-"], input=HEAD + f,
                           capture_output=True, text=True)
        if not r.returncode:
            good.append(f)
    with open(out, "w") as fp:
        fp.write(HEAD + "".join(good) + "int main(void)\n{\n")
        for i in range(count):
            fp.write(f'    for (int n = 1; n < 7; n++) printf("%d ", f{i}(n));\n    puts("");\n')
        fp.write("    return 0;\n}\n")
