/* C functions named like what the generated Python uses: builtins, keywords, M, slots */
#include <stdio.h>
#include <stdarg.h>
static int abs(int x) { return 1000 + x; }
static int len(int x) { return 2000 + x; }
static double float_(double x) { return x; }
static int sum(int n) { return 3000 + n; }
static int isinstance(int a, int b) { return 7; }
static int bytes(int n) { return n; }
static int sys(int n) { return n; }
static int def(int n) { return n + 10; }
static int lambda(int n) { return n + 11; }
static int None(int n) { return n + 12; }
static int v8(int n) { return n + 13; }
static int v16(int n, int k) { return n ? v16(n - 1, k + 1) + v8(k) : k; }
static int _sp(int n) { return n + 14; }
static int (*print)(int) = def;
static int M(int n) { return n + 1; }
struct S { long a, b, c; };
static int va(int n, ...) { va_list ap; int s = 0; struct S t; va_start(ap, n); s = va_arg(ap, int); t = va_arg(ap, struct S); va_end(ap); return s + t.c; }
int main(void) {
    volatile int a = -7, b = 2; volatile double d = 2.9;
    struct S t = {1, 2, 3};
    printf("%d %d %d %d ", a / b, a % b, (int)d, abs(1));
    printf("%d %d %d ", len(1), sum(1), isinstance(1, 2));
    printf("%d %d %d %d\n", va(1, 5, t), bytes(3), sys(4), M(5));
    printf("%d %d %d %d %d %d %d\n", def(1), lambda(1), None(1), v8(1), v16(3, 1), _sp(1), print(5));
    return 0;
}
