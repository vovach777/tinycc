"""The lines `@ function place bytes` of frames.c against the prologues of the module."""
import re
import sys

src, mod = open(sys.argv[1]).read(), open(sys.argv[2]).read()
bad = []
want = re.findall(r"@ (\w+) (stack|heap)(?: (\d+))?", src)
for fn, place, most in want:
    body = re.search(rf"^def {fn}\(.*?(?=^\S|\Z)", mod, re.M | re.S)
    if not body:
        bad.append(f"{fn}: no such function")
        continue
    on = re.search(r"^    _sp = _fb - (\d+)$", body[0], re.M)
    big = re.search(r"^    _hb = _big\((\d+),", body[0], re.M)
    got = f"stack {on[1]}" if on else f"heap {big[1]}" if big else "no frame"
    if not got.startswith(place) or on and int(on[1]) > int(most):
        bad.append(f"{fn}: wanted {place} {most}, got {got}")
print("\n".join(bad) if bad else f"frames: {len(want)} functions")
sys.exit(bool(bad))
