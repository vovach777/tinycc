/* typedef aligned(N): _Alignof, layout, elements, variables — reference is gcc */
int printf(const char *, ...); /* no <stdio.h>: glibc erases __attribute__ without __GNUC__ */

typedef unsigned long long __attribute__((aligned(4))) u64a4; /* lowering */
typedef int __attribute__((aligned(16))) i16; /* raising */
typedef short __attribute__((aligned(1))) s16a1; /* lowering to 1 */
typedef int int_p __attribute__((packed)); /* packed scalar typedef */

struct L1 { char c; u64a4 x; };
struct L2 { unsigned int n; u64a4 x[2]; };
struct L3 { char c; s16a1 s; };
struct R1 { char c; i16 x; };
struct P1 { char c; int_p x; };

u64a4 gl; i16 gr; s16a1 gs;

int main(void)
{
    struct L2 l2; struct R1 r1;
    printf("lower: alignof=%d L1=%d/%d/%d L2=%d/%d/%d elem=%d var=%d ptr_target=%d\n",
        (int)_Alignof(u64a4),
        (int)sizeof(struct L1), (int)_Alignof(struct L1), (int)__builtin_offsetof(struct L1, x),
        (int)sizeof(struct L2), (int)_Alignof(struct L2), (int)__builtin_offsetof(struct L2, x),
        (int)__alignof__(l2.x[0]), (int)__alignof__(gl), (int)__alignof__(*(u64a4 *)0));
    printf("lower1: alignof=%d L3=%d/%d/%d var=%d\n",
        (int)_Alignof(s16a1),
        (int)sizeof(struct L3), (int)_Alignof(struct L3), (int)__builtin_offsetof(struct L3, s),
        (int)__alignof__(gs));
    printf("raise: alignof=%d R1=%d/%d/%d field=%d var=%d\n",
        (int)_Alignof(i16),
        (int)sizeof(struct R1), (int)_Alignof(struct R1), (int)__builtin_offsetof(struct R1, x),
        (int)__alignof__(r1.x), (int)__alignof__(gr));
    printf("packed: alignof=%d P1=%d/%d/%d\n",
        (int)_Alignof(int_p),
        (int)sizeof(struct P1), (int)_Alignof(struct P1), (int)__builtin_offsetof(struct P1, x));
    printf("compat: %d %d\n",
        __builtin_types_compatible_p(u64a4, unsigned long long),
        __builtin_types_compatible_p(i16, int));
    return 0;
}
