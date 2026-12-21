/* packed on a non-struct typedef: tcc extension (alignment 1 in the type),
   or ignored like gcc/clang with -fno-packed-scalar-typedef (see Makefile) */
int printf(const char *, ...);   /* no <stdio.h>: glibc erases __attribute__ without __GNUC__ */

typedef int int_p __attribute__((packed));
typedef int *ptr_p __attribute__((packed));
typedef int arr_p[2] __attribute__((packed));
typedef short sh_p __attribute__((packed, aligned(2)));
struct P1 { char c; int_p x; };
struct P2 { char c; ptr_p p; };
struct P3 { char c; arr_p a; };

int main(void)
{
    printf("int: %d P1=%d/%d/%d\n", (int)_Alignof(int_p),
        (int)sizeof(struct P1), (int)_Alignof(struct P1), (int)__builtin_offsetof(struct P1, x));
    printf("ptr: %d P2=%d/%d/%d\n", (int)_Alignof(ptr_p),
        (int)sizeof(struct P2), (int)_Alignof(struct P2), (int)__builtin_offsetof(struct P2, p));
    printf("arr: %d P3=%d/%d/%d\n", (int)_Alignof(arr_p),
        (int)sizeof(struct P3), (int)_Alignof(struct P3), (int)__builtin_offsetof(struct P3, a));
    printf("sh: %d\n", (int)_Alignof(sh_p));
    return 0;
}
