# goto внутрь цикла, собранный прямо в байткоде CPython.
#   C:  if (x == 1) goto A;  B: x += 10;  A: x += 1;  if (x < 5) goto B;  return x;
import dis, sys

def f(x):
    if x != 1:          # этот условный прыжок перенаправим на метку A
        x = x
    while True:
        x += 10         # B
        x += 1          # A
        if x < 5:
            continue
        break
    return x

ins = list(dis.get_instructions(f))
jump = next(i for i in ins if i.opname == "POP_JUMP_IF_FALSE")       # "если x == 1 — прыгай"
A = next(i for i in ins if i.positions.lineno == f.__code__.co_firstlineno + 5)  # строка "x += 1"
code = bytearray(f.__code__.co_code)
code[jump.offset + 1] = jump.arg + (A.offset - jump.argval) // 2     # новая цель: середина цикла
f.__code__ = f.__code__.replace(co_code=bytes(code))
dis.dis(f, show_caches=False) if "-d" in sys.argv else None
print(sys.version.split()[0], "| f(1) =", f(1), "(gcc 13) | f(0) =", f(0), "(gcc 11)")
