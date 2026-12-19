# ALU-матрица: все целые типы × операции × граничные значения, рантайм (не константы).
# UB исключён: деление на 0, MIN/-1, сдвиги >= ширины/отрицательные, сдвиг отрицательного влево.
# Знаковое переполнение +,-,* : эталон gcc -fwrapv (наши бэкенды заворачивают).
import sys
T = [("signed char",8,1),("unsigned char",8,0),("short",16,1),("unsigned short",16,0),
     ("int",32,1),("unsigned",32,0),("long long",64,1),("unsigned long long",64,0)]
def vals(bits, s):
    if s: mn, mx = -(1<<(bits-1)), (1<<(bits-1))-1; v=[0,1,-1,2,-2,3,7,-7,mx,mn,mx-1,mn+1]
    else: mx=(1<<bits)-1; v=[0,1,2,3,7,mx,mx-1,1<<(bits-1),(1<<(bits-1))-1]
    return v
def lit(x, t, bits):
    if x == -(1<<63): return "(-9223372036854775807LL-1)"
    suf = "ULL" if bits == 64 and "unsigned" in t else ("LL" if bits == 64 else "")
    return f"(({t}){x}{suf})"
out = ['int printf(const char*,...);', 'static unsigned long long H = 1469598103934665603ULL;',
       'static void mix(unsigned long long x){ H = (H ^ x) * 1099511628211ULL; }', 'static int n;']
fns = []
for idx,(t,bits,s) in enumerate(T):
    v = vals(bits, s); N = len(v)
    f = f"t{idx}"; fns.append(f)
    out.append(f"static void {f}(void) {{")
    out.append(f"  static {t} v{idx}[{N}] = {{{', '.join(lit(x,t,bits) for x in v)}}};")
    out.append("  int i, j;")
    out.append(f"  for (i = 0; i < {N}; i++) for (j = 0; j < {N}; j++) {{ {t} a = v{idx}[i], b = v{idx}[j]; volatile {t} r;")
    for op in ["+","-","*","&","|","^"]:
        out.append(f"    r = a {op} b; mix((unsigned long long)r); n++;")
    for op in ["==","!=","<","<=",">",">="]:
        out.append(f"    mix((unsigned long long)(a {op} b)); n++;")
    # деление/остаток без UB
    minv = "(b == -1 && a == (" + t + ")" + (lit(-(1<<(bits-1)),t,bits) if s else "0") + ")" if s else "0"
    out.append(f"    if (b != 0 && !{minv}) {{ r = a / b; mix((unsigned long long)r); r = a % b; mix((unsigned long long)r); n += 2; }}")
    # сдвиги: правый операнд 0..ширина продвинутого типа - 1
    W = max(bits, 32)
    out.append(f"    {{ int sh = (int)(j * 5) % {W};")
    out.append(f"      mix((unsigned long long)(a >> sh)); n++;")
    if s: out.append(f"      if (a >= 0 && (unsigned long long)a < (1ULL << ({W}-1-sh))) {{ mix((unsigned long long)(a << sh)); n++; }} }}")
    else: out.append(f"      mix((unsigned long long)(a << sh)); n++; }}")
    out.append(f"    mix((unsigned long long)(-a)); mix((unsigned long long)(~a)); mix((unsigned long long)(!a)); n += 3;")
    # составные присваивания (проверка усечения до типа)
    out.append(f"    {{ {t} c = a; c += b; mix((unsigned long long)c); c = a; c -= b; mix((unsigned long long)c); c = a; c *= b; mix((unsigned long long)c); c = a; c++; mix((unsigned long long)c); c = a; c--; mix((unsigned long long)c); n += 5; }}")
    # конверсии в другие типы
    for (t2,b2,s2) in T:
        out.append(f"    mix((unsigned long long)({t2})a); n++;")
    out.append(f"    {{ double d = (double)a; if (d > -9.2e18 && d < 9.2e18) {{ mix((unsigned long long)(long long)d); n++; }} }}")
    out.append("  }")
    out.append(f'  printf("{t:<20s} %016llx n=%d\\n", H, n);')
    out.append("}")
out.append("int main(void) { " + " ".join(f"{f}();" for f in fns) + " return 0; }")
open(sys.argv[1], "w").write("\n".join(out) + "\n")
