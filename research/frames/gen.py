"""Random C programs about frames: sizes around every limit, recursion to fill the stack, alloca, arrays of
variable length, callbacks, longjmp.  Each function writes its objects, calls down, and checks them after."""
import random, sys
r = random.Random(int(sys.argv[1])); N = r.randint(4, 9)
SZ = [1, 3, 8, 15, 16, 17, 40, 100, 200, 240, 256, 257, 400, 1000, 2000, 2032, 2048, 2049, 2100, 4000, 6000, 8000, 12000, 16000, 16384, 16400, 20000]
o = ['#include <stdio.h>', '#include <stdlib.h>', '#include <string.h>', '#include <alloca.h>', '#include <setjmp.h>',
     'static unsigned H = 1; static int fuel; static jmp_buf jb; static int armed;',
     'static void mix(unsigned v) { H = H * 16777619u ^ v; }',
     'static void put(void *p, int n, int s) { unsigned char *c = p; for (int i = 0; i < n; i += 1 + n / 23) c[i] = s + i; c[n - 1] = s; }',
     'static void chk(const void *p, int n, int s) { const unsigned char *c = p; for (int i = 0; i < n - 1; i += 1 + n / 23) if (c[i] != (unsigned char)(s + i)) { printf("BROKEN %d %d\\n", n, i); exit(9); } mix(c[n - 1]); }',
     'static void rchk(const void *e, int n, int s) { const unsigned char *c = (const unsigned char *)e - n; for (int i = 0; i < n - 1; i += 1 + n / 23) if (c[i] != (unsigned char)(s + i)) { printf("BROKEN END %d %d\\n", n, i); exit(8); } mix(c[n - 1] + 1); }',
     'static void rput(void *e, int n, int s) { put((char *)e - n, n, s); }',
     'struct S { char c; int i[3]; double d; };']
for i in range(N): o.append(f'static int f{i}(int a, int d);')
o.append('static int cmp(const void *x, const void *y) { int b[%d]; put(b, sizeof b, *(int *)x); int v = *(int *)x - *(int *)y; %s { unsigned h = H; chk(b, sizeof b, *(int *)x); H = h; } return v; }' % (r.choice([1, 20, 300, 600]), 'static int in; if (!in) { in = 1; unsigned h = H; int fu = fuel, ar = armed; armed = 0; fuel = 4; f0(v, 2); H = h; fuel = fu; armed = ar; in = 0; }' if r.random() < .5 else ''))
for i in range(N):
    b, chks, leaf = [], [], r.random() < .35
    objs = r.randint(0, 4)
    for k in range(objs):
        t = r.random()
        if t < .5: n = r.choice(SZ); b.append(f'char a{k}[{n}];'); chks.append((f'a{k}', n))
        elif t < .65: b.append(f'struct S a{k}[{r.randint(1, 60)}];'); chks.append((f'a{k}', f'(int)sizeof a{k}'))
        elif t < .8: b.append(f'long a{k} = a; long x{k} = a * {k + 3}, y{k} = x{k} + d;'); chks.append((f'&a{k}', 8))
        elif t < .9: n = r.choice(SZ); b.append(f'char *a{k} = alloca({n} + (a & 7));'); chks.append((f'a{k}', n))
        else: n = r.choice(SZ); b.append(f'char a{k}[{n} + (a & 3)];'); chks.append((f'a{k}', n))
    r.shuffle(chks)
    end = lambda p: p + ' + 1' if p[0] == '&' else f'(char *){p} + sizeof {p}'
    can = lambda p, n: p[0] == '&' or f'char {p}[{n}]' in ' '.join(b)
    s = [f'rput({end(p)}, {n}, a + {j});' if can(p, n) and r.random() < .5 else f'put({p}, {n}, a + {j});' for j, (p, n) in enumerate(chks)]
    if not leaf:
        for _ in range(r.randint(1, 3)):
            t = r.random(); j = r.randrange(N); e = r.choice(['a + 1', 'a ^ 5', 'd'])
            if t < .5: s.append(f'if (d > 0 && fuel-- > 0) v += f{j}({e}, d - 1);')
            elif t < .65: s.append(f'if (d > 0 && fuel-- > 0) {{ static int (*const T[])(int, int) = {{ f{j}, f{r.randrange(N)} }}; v += T[a & 1]({e}, d - 1); }}')
            elif t < .8: s.append(f'if (d > 0 && fuel-- > 0) {{ int q[7]; for (int i = 0; i < 7; i++) q[i] = (a * 7 + i * 5) % 11; qsort(q, 7, sizeof(int), cmp); for (int i = 0; i < 7; i++) mix(q[i]); }}')
            elif t < .9: n = r.choice(SZ[:20]); s.append(f'for (int i = 0; i < 3; i++) {{ char w[{n} + i]; put(w, {n}, i); if (d > 0 && fuel-- > 0) v += f{j}(i, d - 1); chk(w, {n}, i); }}')
            else: s.append(f'if (armed && (a & 15) == 9) {{ armed = 0; mix(77); longjmp(jb, 1); }}')
    else: s.append(f'for (int i = 0; i < 3; i++) v = v * 3 + d;')
    s += [f'rchk({end(p)}, {n}, a + {j});' if can(p, n) and r.random() < .5 else f'chk({p}, {n}, a + {j});' for j, (p, n) in enumerate(chks)]
    o.append(f'static int f{i}(int a, int d) {{ int v = a; {" ".join(b)} {" ".join(s)} mix(v); return v & 1023; }}')
o.append('int main(void) {')
for k in range(6):
    o.append(f'  {{ char z[{r.choice(SZ[:20])}]; put(z, sizeof z, {k}); fuel = {r.choice([30, 100, 300])}; armed = 1; if (!setjmp(jb)) mix(f{r.randrange(N)}({r.randrange(50)}, {r.choice([3, 8, 40, 150])})); chk(z, sizeof z, {k}); printf("%u\\n", H); }}')
o.append('  return 0; }'); print("\n".join(o))
