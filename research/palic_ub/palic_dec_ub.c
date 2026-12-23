/* PALIC decoder before fix-corrupt-input (palic main 823f804), dec_renorm / dec_bits /
   dec_histogram copied as C. Case 0: a normal stream. Case 1: zeroed rANS state on a short
   stream (the 16-byte evil.lrn): dec_renorm reads past the buffer. Case 2: a frequency above
   what is left (hist.lrn): left wraps, then (1u << 32) in dec_bits. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define kWindow 4096u
#define kNumSymbols 11
static const uint64_t L = (uint64_t)1 << 31;

static int bit_width(uint32_t v) { int n = 0; while (v) { ++n; v >>= 1; } return n; }

static const uint32_t* in;
static void dec_renorm(uint64_t* x) { if (*x < L) *x = (*x << 32) | *in++; }
static uint32_t dec_bits(uint64_t* x, int n) {
    uint32_t v = (uint32_t)*x & ((1u << n) - 1);
    *x >>= n;
    dec_renorm(x);
    return v;
}
static uint32_t freq[kNumSymbols];
static void dec_histogram(uint64_t* x) {
    uint32_t left = kWindow;
    for (int i = 0; i < kNumSymbols - 1; ++i) {
        uint32_t f = 0;
        if (left && !dec_bits(x, 1)) f = dec_bits(x, bit_width(left));
        freq[i] = f;
        left -= f;
    }
    freq[kNumSymbols - 1] = left;
}

int main(int argc, char** argv) {
    int c = argc > 1 ? atoi(argv[1]) : 0;
    size_t n = 2 + 8;                       /* states + the 8 spare zero words of the old code */
    uint32_t* buf = calloc(n, 4);
    uint32_t* next = malloc(64 * 4);        /* a neighbour block on the heap */
    for (int i = 0; i < 64; ++i) next[i] = 0xA5A50000u + i;
    uint64_t x;
    if (c == 0) {                           /* state: 1 bit "0", then f = 4096 (13 bits) */
        x = (uint64_t)1 << 62 | (uint64_t)4096 << 1;
    } else if (c == 1) {
        x = 0;                              /* zeroed state: every renorm pulls a word */
    } else {
        x = (uint64_t)1 << 62 | (uint64_t)0x1FFF << 1;   /* f = 8191 > left = 4096 */
    }
    in = buf;
    int windows = c == 1 ? 4 : 1;
    for (int w = 0; w < windows; ++w) dec_histogram(&x);
    printf("case %d: read %ld words of %ld, freq0 %u freq10 %u\n", c, (long)(in - buf), (long)n,
           freq[0], freq[kNumSymbols - 1]);
    free(next);
    free(buf);
    return 0;
}
