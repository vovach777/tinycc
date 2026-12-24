/* volatile from the source to the IR and to the module: volatile_check.py.  Every line
   `=: name accesses` is what the function does with volatile objects, in this order;
   the IR is a contract for any materializer, not only for pymat. */
typedef volatile int vint;
struct S { int a; volatile int b; unsigned c : 5, d : 9; volatile unsigned e : 7; char t[4]; };
volatile int g; vint tg; volatile int ga[4]; volatile struct S vs; struct S s; volatile long long gl; volatile float gf; volatile double gd; volatile char gc; volatile _Bool gb; int plain;
volatile int *vp; int *volatile pv; const volatile int gcv;
void use(int a) { plain = a; } void usel(long a) { plain = a; } void used(double a) { plain = a; }
void usev(int a, ...) { plain = a; }
int r1(void) { return g; }                                
int r2(void) { return (char)g; }
long r3(void) { return g; }
int r4(void) { return tg + ga[2] + vs.a + s.b; }
int r5(int i) { return ga[i] + vp[i] + *vp; }
int r6(void) { return (int)gl + (int)gf + (int)gd; }
int r7(void) { return gc + gb + gcv; }
int r8(void) { return vs.c + vs.d + s.e; }
int *r9(void) { return pv; }
int ra(int a) { return a ? g : tg; }
int rb(void) { return g && tg || !gb; }
int rc(void) { if (g) return 1; while (tg) ; switch (g) { case 1: return 2; } return g == 3; }
void rd(void) { g; *vp; vs.a; (void)g; g, tg; }
void re(void) { use(g); usel(g); used(gf); usev(1, g, gf, gc); }
int rf(void) { return (0, g) + (g, 1); }
int rg(void) { int x = g, y; y = tg; return x + y; }
void w1(int v) { g = v; tg = v; ga[1] = v; ga[v] = v; vs.a = v; s.b = v; *vp = v; gc = v; gl = v; gf = v; gb = v; }
void w2(void) { g++; --g; g += 3; vs.c = 3; s.e = 5; vs.d++; g = tg = 1; pv = 0; }
void w3(void) { s = vs; vs = s; }
int l1(void) { volatile int x = 1; int *p = (int *)&x; x = 2; return x; }
int l2(void) { volatile int x = 1; return x + x; }
int n1(void) { return plain + plain; }
unsigned long sz(void) { return sizeof g + sizeof(vs.a); }
static int pick(int a, int b, int c) { return a * 25 + b * 5 + c; }
int rh(void) { ga[1] = 1; ga[2] = 2; ga[3] = 3; return pick(ga[1], ga[2], ga[3]) == 38; }
static int pickv(int n, ...)       /* arguments of `...` all pass through one register */
{
    int r = 0; __builtin_va_list ap; __builtin_va_start(ap, n);
    while (n--) r = r * 5 + __builtin_va_arg(ap, int);
    __builtin_va_end(ap); return r;
}
int ri(void) { ga[1] = 1; ga[2] = 2; ga[3] = 3; return pickv(3, ga[1], ga[2], ga[3]) == 38; }
int main(void)
{
    vp = &ga[3]; ga[2] = 5;
    w1(3); w2(); w3(); rd(); re();
    return r1() + r2() + r3() + r4() + r5(1) + r6() + r7() + r8() + (r9() != 0) + ra(plain & 1) + rb() + rc()
           + rf() + rg() + l1() + l2() + n1() + sz() + rh() * 8 + ri() * 16 & 127;
}
/*
 =: r1 ld.i32
 =: r2 ld.i32
 =: r3 ld.i32
 =: r4 ld.i32 ld.i32 ld.i32 ld.i32
 =: r5 ld.i32 ld.i32 ld.i32
 =: r6 ld.i64 ld.f32 ld.f64
 =: r7 ld.i8 ld.u8 ld.i32
 =: r8 ld.u32 ld.u32 ld.u32
 =: r9 ld.u64
 =: ra ld.i32 ld.i32
 =: rb ld.i32 ld.i32 ld.u8
 =: rc ld.i32 ld.i32 ld.i32 ld.i32
 =: rd ld.i32 ld.i32 ld.i32 ld.i32 ld.i32 ld.i32
 =: re ld.i32 ld.i32 ld.f32 ld.f32 ld.i8 ld.i32
 =: rf ld.i32 ld.i32
 =: rg ld.i32 ld.i32
 =: rh st.i32 st.i32 st.i32 ld.i32 ld.i32 ld.i32
 =: ri st.i32 st.i32 st.i32 ld.i32 ld.i32 ld.i32
 =: w1 st.i32 st.i32 st.i32 st.i32 st.i32 st.i32 st.i32 st.i8 st.i64 st.f32 st.u8
 =: w2 ld.i32 st.i32 ld.i32 st.i32 ld.i32 st.i32 ld.u32 st.u32 ld.u32 st.u32 ld.u32 ld.u32 st.u32 st.i32 st.i32 st.u64
 =: w3 copy copy
 =: l1 st.i32 st.i32 ld.i32
 =: l2 st.i32 ld.i32 ld.i32
 =: n1
 =: sz
*/
