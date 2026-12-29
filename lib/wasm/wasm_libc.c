
/* A small C library for wasm programs built by wasmmat.
   Everything here runs inside wasm: memory and string functions, malloc, printf.
   Only OS calls (open/read/write/close/lseek) cross to the host. */

typedef unsigned long size_t;
typedef long ssize_t;
typedef long off_t;
typedef unsigned long long u64;
typedef long long i64;
typedef unsigned int u32;
typedef int i32;
typedef unsigned short u16;
typedef unsigned char u8;

int *__errno_location(void);

typedef __builtin_va_list va_list;
#define va_start(ap, last) __builtin_va_start((ap), last)
#define va_arg(ap, type) __builtin_va_arg((ap), type)
#define va_end(ap) __builtin_va_end((ap))
#define va_copy(d, s) __builtin_va_copy((d), (s))

/* ---------------------------------------------------------------- memory */
__attribute__((weak)) void *memcpy(void *d, const void *s, size_t n)
{
    unsigned char *dd = (unsigned char *)d;
    const unsigned char *ss = (const unsigned char *)s;
    while (n >= 8) {
        *(u64 *)dd = *(const u64 *)ss;
        dd += 8; ss += 8; n -= 8;
    }
    while (n--) *dd++ = *ss++;
    return d;
}

__attribute__((weak)) void *memmove(void *d, const void *s, size_t n)
{
    unsigned char *dd = (unsigned char *)d;
    const unsigned char *ss = (const unsigned char *)s;
    if (dd <= ss) {
        while (n--) *dd++ = *ss++;
    } else {
        dd += n; ss += n;
        while (n--) *--dd = *--ss;
    }
    return d;
}

__attribute__((weak)) void *memset(void *d, int c, size_t n)
{
    unsigned char *dd = (unsigned char *)d;
    unsigned char b = (unsigned char)c;
    u64 w;
    if (n >= 8) {
        w = b;
        w |= w << 8; w |= w << 16; w |= w << 32;
        while (n >= 8) { *(u64 *)dd = w; dd += 8; n -= 8; }
    }
    while (n--) *dd++ = b;
    return d;
}

__attribute__((weak)) int memcmp(const void *a, const void *b, size_t n)
{
    const unsigned char *x = (const unsigned char *)a, *y = (const unsigned char *)b;
    while (n--) {
        if (*x != *y) return (int)*x - (int)*y;
        x++; y++;
    }
    return 0;
}

__attribute__((weak)) void *memchr(const void *s, int c, size_t n)
{
    const unsigned char *p = (const unsigned char *)s;
    unsigned char b = (unsigned char)c;
    while (n--) { if (*p == b) return (void *)p; p++; }
    return 0;
}

/* ---------------------------------------------------------------- strings */
__attribute__((weak)) size_t strlen(const char *s)
{
    const char *p = s;
    while (*p) p++;
    return (size_t)(p - s);
}

__attribute__((weak)) char *strcpy(char *d, const char *s)
{
    char *r = d;
    while ((*d++ = *s++) != 0) ;
    return r;
}

__attribute__((weak)) char *strncpy(char *d, const char *s, size_t n)
{
    size_t i = 0;
    while (i < n && s[i]) { d[i] = s[i]; i++; }
    while (i < n) d[i++] = 0;
    return d;
}

__attribute__((weak)) char *strcat(char *d, const char *s)
{
    char *r = d;
    while (*d) d++;
    while ((*d++ = *s++) != 0) ;
    return r;
}

__attribute__((weak)) char *strncat(char *d, const char *s, size_t n)
{
    char *r = d;
    while (*d) d++;
    while (n-- && *s) *d++ = *s++;
    *d = 0;
    return r;
}

__attribute__((weak)) int strcmp(const char *a, const char *b)
{
    while (*a && *a == *b) { a++; b++; }
    return (int)(unsigned char)*a - (int)(unsigned char)*b;
}

__attribute__((weak)) int strncmp(const char *a, const char *b, size_t n)
{
    while (n && *a && *a == *b) { a++; b++; n--; }
    if (!n) return 0;
    return (int)(unsigned char)*a - (int)(unsigned char)*b;
}

__attribute__((weak)) char *strchr(const char *s, int c)
{
    char ch = (char)c;
    for (;; s++) {
        if (*s == ch) return (char *)s;
        if (!*s) return 0;
    }
}

__attribute__((weak)) char *strrchr(const char *s, int c)
{
    const char *last = 0;
    char ch = (char)c;
    for (;; s++) {
        if (*s == ch) last = s;
        if (!*s) return (char *)last;
    }
}

__attribute__((weak)) char *strstr(const char *h, const char *n)
{
    size_t nl = strlen(n);
    if (!nl) return (char *)h;
    while (*h) {
        if (*h == *n && strncmp(h, n, nl) == 0) return (char *)h;
        h++;
    }
    return 0;
}

__attribute__((weak)) size_t strspn(const char *s, const char *a)
{
    size_t n = 0;
    while (s[n] && strchr(a, s[n])) n++;
    return n;
}

__attribute__((weak)) size_t strcspn(const char *s, const char *a)
{
    size_t n = 0;
    while (s[n] && !strchr(a, s[n])) n++;
    return n;
}

__attribute__((weak)) char *strpbrk(const char *s, const char *a)
{
    while (*s) { if (strchr(a, *s)) return (char *)s; s++; }
    return 0;
}

__attribute__((weak)) char *strtok_r(char *s, const char *delim, char **save)
{
    char *tok;
    if (!s) s = *save;
    if (!s) return 0;
    s += strspn(s, delim);
    if (!*s) { *save = s; return 0; }
    tok = s;
    s += strcspn(s, delim);
    if (*s) { *s = 0; s++; }
    *save = s;
    return tok;
}

static char *strtok_save;
__attribute__((weak)) char *strtok(char *s, const char *delim)
{
    return strtok_r(s, delim, &strtok_save);
}

/* ---------------------------------------------------------------- ctype */
__attribute__((weak)) int isdigit(int c) { return c >= '0' && c <= '9'; }
__attribute__((weak)) int isalpha(int c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); }
__attribute__((weak)) int isalnum(int c) { return isalpha(c) || isdigit(c); }
__attribute__((weak)) int isspace(int c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v'; }
__attribute__((weak)) int isupper(int c) { return c >= 'A' && c <= 'Z'; }
__attribute__((weak)) int islower(int c) { return c >= 'a' && c <= 'z'; }
__attribute__((weak)) int isprint(int c) { return c >= 32 && c <= 126; }
__attribute__((weak)) int isgraph(int c) { return c > 32 && c < 127; }
__attribute__((weak)) int ispunct(int c) { return isgraph(c) && !isalnum(c); }
__attribute__((weak)) int iscntrl(int c) { return (c >= 0 && c < 32) || c == 127; }
__attribute__((weak)) int isxdigit(int c) { return isdigit(c) || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'); }
__attribute__((weak)) int tolower(int c) { return (c >= 'A' && c <= 'Z') ? c + 32 : c; }
__attribute__((weak)) int toupper(int c) { return (c >= 'a' && c <= 'z') ? c - 32 : c; }
__attribute__((weak)) int abs(int x) { return x < 0 ? -x : x; }
__attribute__((weak)) long labs(long x) { return x < 0 ? -x : x; }
__attribute__((weak)) long long llabs(long long x) { return x < 0 ? -x : x; }

/* ---------------------------------------------------------------- malloc */
#define HEAP_SIZE (64UL * 1024UL * 1024UL)
/* malloc must return pointers aligned for any type; wasm's default alignment
   of a byte array is 1, and Hdr is 48 bytes, so align the arena itself. */
static unsigned char wasm_heap[HEAP_SIZE] __attribute__((aligned(16)));

typedef struct Hdr {
    size_t size;          /* payload bytes */
    struct Hdr *next;     /* next block in heap order */
    struct Hdr *prev;     /* previous block in heap order */
    struct Hdr *fnext;    /* next free block */
    struct Hdr *fprev;    /* previous free block */
    int free;
    int pad;
} Hdr;

static Hdr *heap_head;
static Hdr *free_head;
static int heap_ready;
/* One bit per 64 KiB page of wasm_heap that the allocator ever wrote to.
   A forked child copies only these pages (plus the stack and static data),
   not the whole 64 MiB arena. */
#define HEAP_PAGES (HEAP_SIZE / 65536UL)
static unsigned char heap_page_mask[HEAP_PAGES];
static void heap_mark(void *q, size_t n)
{
    unsigned char *a = (unsigned char *)q;
    size_t off, end, i, last;
    if (a < wasm_heap || a >= wasm_heap + HEAP_SIZE) return;
    off = (size_t)(a - wasm_heap);
    end = off + n;
    if (end > HEAP_SIZE) end = HEAP_SIZE;
    if (end <= off) return;
    last = (end - 1) >> 16;
    for (i = off >> 16; i <= last; i++) heap_page_mask[i] = 1;
}

#ifdef WASM_LIBC_DEBUG
/* Debug build: report a bad free immediately instead of corrupting the heap. */
extern ssize_t write(int fd, void *buf, size_t n);
extern void _exit(int status);
static void heap_debug(const char *msg)
{
    size_t n = 0;
    while (msg[n]) n++;
    write(2, (void *)msg, n);
    _exit(134);
}
static void heap_check_ptr(void *p)
{
    Hdr *q;
    if ((unsigned char *)p < wasm_heap + sizeof(Hdr) ||
        (unsigned char *)p >= wasm_heap + HEAP_SIZE)
        heap_debug("free: pointer is not in the malloc heap\n");
    for (q = heap_head; q; q = q->next) {
        if ((void *)(q + 1) == p) {
            if (q->free) heap_debug("free: double free\n");
            return;
        }
    }
    heap_debug("free: pointer is not a malloc block\n");
}
#endif

static void free_insert(Hdr *h)
{
    h->fprev = 0;
    h->fnext = free_head;
    if (free_head) free_head->fprev = h;
    free_head = h;
}

static void free_remove(Hdr *h)
{
    if (h->fprev) h->fprev->fnext = h->fnext;
    else free_head = h->fnext;
    if (h->fnext) h->fnext->fprev = h->fprev;
    h->fnext = h->fprev = 0;
}

static void heap_init(void)
{
    heap_head = (Hdr *)wasm_heap;
    heap_head->size = HEAP_SIZE - sizeof(Hdr);
    heap_head->next = 0;
    heap_head->prev = 0;
    heap_head->fnext = 0;
    heap_head->fprev = 0;
    heap_head->free = 1;
    heap_head->pad = 0;
    free_head = heap_head;
    heap_ready = 1;
    heap_mark(wasm_heap, sizeof(Hdr));
}

static void trim_tail(Hdr *h, size_t rn)
{
    /* keep h of payload size rn; return the tail to the free list and
       coalesce it with the following free block when possible */
    if (h->size >= rn + sizeof(Hdr) + 16) {
        Hdr *nh = (Hdr *)((unsigned char *)(h + 1) + rn);
        nh->size = h->size - rn - sizeof(Hdr);
        nh->next = h->next;
        nh->prev = h;
        if (nh->next) nh->next->prev = nh;
        nh->free = 1;
        nh->pad = 0;
        nh->fnext = nh->fprev = 0;
        if (nh->next && nh->next->free) {
            Hdr *nx = nh->next;
            free_remove(nx);
            nh->size += sizeof(Hdr) + nx->size;
            nh->next = nx->next;
            if (nh->next) nh->next->prev = nh;
        }
        h->next = nh;
        h->size = rn;
        free_insert(nh);
    }
}

static void *malloc_impl(size_t n, int high)
{
    Hdr *h, *best = 0;
    if (!heap_ready) heap_init();
    n = (n + 15UL) & ~15UL;
    if (n == 0) n = 16;
    /* search only free blocks, not every allocated line in the heap */
    for (h = free_head; h; h = h->fnext)
        if (h->size >= n) { best = h; break; }
    if (!best) return 0;
    free_remove(best);
    if (high && best->size >= n + sizeof(Hdr) + 16) {
        /* take the block from the high end of the free chunk, leaving the
           free remainder before it (a growing realloc buffer then sits at
           the top of the heap and does not strand ever-larger free pieces) */
        size_t rem = best->size - n - sizeof(Hdr);
        Hdr *nh = (Hdr *)((unsigned char *)(best + 1) + rem);
        nh->size = n;
        nh->next = best->next;
        nh->prev = best;
        if (nh->next) nh->next->prev = nh;
        nh->free = 0;
        nh->pad = 0;
        nh->fnext = nh->fprev = 0;
        best->size = rem;
        best->next = nh;
        free_insert(best);
        heap_mark(nh + 1, n);
        return (void *)(nh + 1);
    }
    if (best->size >= n + sizeof(Hdr) + 16) {
        Hdr *nh = (Hdr *)((unsigned char *)(best + 1) + n);
        nh->size = best->size - n - sizeof(Hdr);
        nh->next = best->next;
        nh->prev = best;
        if (nh->next) nh->next->prev = nh;
        nh->free = 1;
        nh->pad = 0;
        nh->fnext = nh->fprev = 0;
        best->next = nh;
        best->size = n;
        free_insert(nh);
        heap_mark(best + 1, n + sizeof(Hdr));
    } else {
        heap_mark(best + 1, best->size);
    }
    best->free = 0;
    return (void *)(best + 1);
}

/* Used by the JS host when it forks: only touched pages of the arena need
   to be copied. */
__attribute__((weak)) unsigned long wasmgen_heap_base(void) { return (unsigned long)wasm_heap; }
__attribute__((weak)) unsigned long wasmgen_heap_size(void) { return HEAP_SIZE; }
__attribute__((weak)) unsigned long wasmgen_heap_mask(void) { return (unsigned long)heap_page_mask; }
__attribute__((weak)) unsigned long wasmgen_heap_mask_len(void) { return HEAP_PAGES; }

__attribute__((weak)) void *malloc(size_t n)
{
    return malloc_impl(n, 0);
}

__attribute__((weak)) void free(void *p)
{
    Hdr *h;
    if (!p) return;
#ifdef WASM_LIBC_DEBUG
    heap_check_ptr(p);
#endif
    h = ((Hdr *)p) - 1;
    if (h->free) return;
    if (h->next && h->next->free) {
        Hdr *nh = h->next;
        free_remove(nh);
        h->size += sizeof(Hdr) + nh->size;
        h->next = nh->next;
        if (h->next) h->next->prev = h;
    }
    if (h->prev && h->prev->free) {
        Hdr *ph = h->prev;
        free_remove(ph);
        ph->size += sizeof(Hdr) + h->size;
        ph->next = h->next;
        if (h->next) h->next->prev = ph;
        h = ph;
    }
    h->free = 1;
    free_insert(h);
}

__attribute__((weak)) void *calloc(size_t n, size_t m)
{
    size_t total = n * m;
    void *p = malloc(total);
    if (p) memset(p, 0, total);
    return p;
}

__attribute__((weak)) void *realloc(void *p, size_t n)
{
    Hdr *h;
    void *q;
    size_t rn;
    if (!p) return malloc(n);
    if (!n) { free(p); return 0; }
    h = ((Hdr *)p) - 1;
    rn = (n + 15UL) & ~15UL;
    if (rn == 0) rn = 16;
    if (h->size >= rn) {
        /* Shrink in place only when the request is much smaller than the
           capacity.  A small shrink (realloc growing below the doubled
           capacity) keeps the slack so that linear array growth stays
           amortised; a temporary 256-byte line buffer still returns its
           tail to the heap. */
        if (rn <= h->size / 2)
            trim_tail(h, rn);
        return p;
    }
    /* grow inside the next free block when there is one */
    if (h->next && h->next->free &&
        h->size + sizeof(Hdr) + h->next->size >= rn) {
        Hdr *nx = h->next;
        free_remove(nx);
        h->size += sizeof(Hdr) + nx->size;
        h->next = nx->next;
        if (h->next) h->next->prev = h;
        trim_tail(h, rn);
        return p;
    }
    {
        size_t cap = h->size;
        if (cap <= ((size_t)-1) / 2) cap *= 2;
        if (cap < rn) cap = rn;
        if (cap == 0) cap = 16;
        q = malloc_impl(cap, 1);
        if (!q) q = malloc_impl(rn, 1);
        if (!q) return 0;
    }
    memcpy(q, p, h->size);
    free(p);
    return q;
}

__attribute__((weak)) void *aligned_alloc(size_t align, size_t n)
{
    unsigned char *p, *a;
    if (align < sizeof(void *)) align = sizeof(void *);
    p = (unsigned char *)malloc(n + align + sizeof(void *));
    if (!p) return 0;
    a = (unsigned char *)(((unsigned long)(p + sizeof(void *)) + align - 1) & ~(align - 1));
    ((void **)a)[-1] = p;
    return a;
}

__attribute__((weak)) void *memalign(size_t align, size_t n) { return aligned_alloc(align, n); }

__attribute__((weak)) int posix_memalign(void **out, size_t align, size_t n)
{
    void *p = aligned_alloc(align, n);
    if (!p) return 12;
    *out = p;
    return 0;
}

__attribute__((weak)) void aligned_free(void *p) { if (p) free(((void **)p)[-1]); }

__attribute__((weak)) char *strdup(const char *s)
{
    size_t n = strlen(s) + 1;
    char *p = (char *)malloc(n);
    if (p) memcpy(p, s, n);
    return p;
}

__attribute__((weak)) char *strndup(const char *s, size_t n)
{
    size_t l = 0;
    char *p;
    while (l < n && s[l]) l++;
    p = (char *)malloc(l + 1);
    if (p) { memcpy(p, s, l); p[l] = 0; }
    return p;
}

/* ---------------------------------------------------------------- numbers */
static int digit_val(int c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'z') return c - 'a' + 10;
    if (c >= 'A' && c <= 'Z') return c - 'A' + 10;
    return 99;
}

/* strtol family with the C/glibc overflow and end-pointer behaviour */
static u64 parse_int_mag(const char *s, char **end, int base, int *negp, int *ovfp)
{
    const char *p = s;
    int neg = 0, any = 0, d;
    u64 v = 0;
    int ov = 0;
    if (base != 0 && (base < 2 || base > 36)) {
        *__errno_location() = 22; /* EINVAL */
        *negp = 0;
        *ovfp = 0;
        return 0;
    }
    while (isspace((unsigned char)*p)) p++;
    if (*p == '+' || *p == '-') { neg = (*p == '-'); p++; }
    if (base == 0) {
        if (p[0] == '0' && (p[1] == 'x' || p[1] == 'X') && digit_val((unsigned char)p[2]) < 16) {
            p += 2; base = 16;
        } else if (p[0] == '0') {
            base = 8;
        } else {
            base = 10;
        }
    } else if (base == 16) {
        if (p[0] == '0' && (p[1] == 'x' || p[1] == 'X') && digit_val((unsigned char)p[2]) < 16)
            p += 2;
    }
    for (;;) {
        d = digit_val((unsigned char)*p);
        if (d >= base) break;
        any = 1;
        if (!ov) {
            if (v > (0xffffffffffffffffULL - (u64)d) / (u64)base) ov = 1;
            else v = v * (u64)base + (u64)d;
        }
        p++;
    }
    if (!any) {
        if (end) *end = (char *)s;
        *negp = 0;
        *ovfp = 0;
        return 0;
    }
    if (end) *end = (char *)p;
    *negp = neg;
    *ovfp = ov;
    return v;
}

__attribute__((weak)) unsigned long long strtoull(const char *s, char **end, int base)
{
    int neg = 0, ov = 0;
    u64 v = parse_int_mag(s, end, base, &neg, &ov);
    if (ov) {
        *__errno_location() = 34; /* ERANGE */
        return 0xffffffffffffffffULL;
    }
    return neg ? (u64)(0ULL - v) : v;
}

static long long strto_signed(const char *s, char **end, int base, u64 maxpos, u64 maxneg)
{
    int neg = 0, ov = 0;
    u64 v = parse_int_mag(s, end, base, &neg, &ov);
    if (ov || v > (neg ? maxneg : maxpos)) {
        *__errno_location() = 34; /* ERANGE */
        return neg ? (long long)(0ULL - maxneg) : (long long)maxpos;
    }
    return neg ? (long long)(0ULL - v) : (long long)v;
}

__attribute__((weak)) long long strtoll(const char *s, char **end, int base)
{
    return strto_signed(s, end, base, 9223372036854775807ULL, 9223372036854775808ULL);
}

__attribute__((weak)) unsigned long strtoul(const char *s, char **end, int base)
{
    return (unsigned long)strtoull(s, end, base);
}

__attribute__((weak)) long strtol(const char *s, char **end, int base)
{
    u64 lmax = (u64)((unsigned long)~0UL >> 1);
    return (long)strto_signed(s, end, base, lmax, lmax + 1);
}

__attribute__((weak)) int atoi(const char *s) { return (int)strtoll(s, 0, 10); }
__attribute__((weak)) long atol(const char *s) { return (long)strtoll(s, 0, 10); }
__attribute__((weak)) long long atoll(const char *s) { return strtoll(s, 0, 10); }

/* atof: fast path for plain decimal integers (busybox sort calls this for
   every comparison); anything else is handed to strtod so that decimal
   rounding stays the same as before.  Up to 15 digits always fit in a
   64-bit unsigned integer, so the digit loop has no overflow check. */
extern double strtod(const char *s, char **endp);
__attribute__((weak)) double atof(const char *s)
{
    const char *p = s;
    int neg = 0, digits = 0;
    unsigned long long v = 0;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r' || *p == '\f' || *p == '\v') p++;
    if (*p == '+' || *p == '-') { neg = (*p == '-'); p++; }
    while (digits < 15) {
        unsigned int d = (unsigned int)(unsigned char)*p - '0';
        if (d > 9) break;
        v = v * 10ULL + d;
        p++;
        digits++;
    }
    if (!digits) return 0.0;
    /* More than 15 digits or non-space trailing text: strtod.  Trailing
       whitespace (e.g. a line ending) still means a plain integer. */
    if (*p != '\0') {
        const char *q = p;
        while (*q == ' ' || *q == '\t' || *q == '\n' || *q == '\r' || *q == '\f' || *q == '\v') q++;
        if (*q != '\0') return strtod(s, 0);
    }
    return neg ? -(double)v : (double)v;
}

/* qsort: introsort with Hoare partitioning, the pivot is the middle element
   (median-of-three with swap-on-sorted data used to fall into the classic
   killer pattern after the first partition: each next pivot peeled off one
   element, 2.5M comparisons on 50k descending vs 0.7M here), insertion sort
   for small runs, heapsort when recursion gets too deep so the worst case
   stays O(n log n). */
static void qs_swap(unsigned char *a, unsigned char *b, size_t sz)
{
    unsigned char t;
    while (sz--) { t = *a; *a++ = *b; *b++ = t; }
}

static void qs_siftdown(unsigned char *a, size_t root, size_t n, size_t sz,
                         int (*cmp)(const void *, const void *))
{
    for (;;) {
        size_t child = 2 * root + 1;
        if (child >= n) break;
        if (child + 1 < n && cmp(a + child * sz, a + (child + 1) * sz) < 0)
            child++;
        if (cmp(a + root * sz, a + child * sz) >= 0) break;
        qs_swap(a + root * sz, a + child * sz, sz);
        root = child;
    }
}

static void qs_heap(unsigned char *a, size_t n, size_t sz,
                     int (*cmp)(const void *, const void *))
{
    size_t start = n / 2;
    while (start > 0) {
        start--;
        qs_siftdown(a, start, n, sz, cmp);
    }
    for (size_t j = n; j-- > 1; ) {
        qs_swap(a, a + j * sz, sz);
        qs_siftdown(a, 0, j, sz, cmp);
    }
}

static void qs_insertion(unsigned char *a, size_t n, size_t sz,
                          int (*cmp)(const void *, const void *))
{
    for (size_t i = 1; i < n; i++) {
        size_t j = i;
        while (j > 0 && cmp(a + (j - 1) * sz, a + j * sz) > 0) {
            qs_swap(a + (j - 1) * sz, a + j * sz, sz);
            j--;
        }
    }
}

static void qs_intro(unsigned char *a, size_t n, size_t sz,
                      int (*cmp)(const void *, const void *),
                      int depth, unsigned char *pivot)
{
    while (n > 16) {
        if (depth <= 0) { qs_heap(a, n, sz, cmp); return; }
        depth--;
        memcpy(pivot, a + (n / 2) * sz, sz);
        size_t i = 0, j = n;
        for (;;) {
            while (i < n && cmp(a + i * sz, pivot) < 0) i++;
            while (j > 0 && cmp(a + (j - 1) * sz, pivot) > 0) j--;
            if (i >= j) break;
            qs_swap(a + i * sz, a + (j - 1) * sz, sz);
            i++; j--;
        }
        if (i == 0 || i == n) break;
        /* Recurse into the smaller side, loop on the larger one. */
        if (i < n - i) {
            qs_intro(a, i, sz, cmp, depth, pivot);
            a += i * sz;
            n -= i;
        } else {
            qs_intro(a + i * sz, n - i, sz, cmp, depth, pivot);
            n = i;
        }
    }
    if (n > 1) qs_insertion(a, n, sz, cmp);
}

__attribute__((weak)) void qsort(void *base, size_t n, size_t sz, int (*cmp)(const void *, const void *))
{
    if (n < 2 || sz == 0) return;
    unsigned char *pivot = (unsigned char *)malloc(sz);
    if (!pivot) { qs_heap((unsigned char *)base, n, sz, cmp); return; }
    size_t t = n;
    int depth = 0;
    while (t > 1) { t >>= 1; depth++; }
    qs_intro((unsigned char *)base, n, sz, cmp, 2 * depth, pivot);
    free(pivot);
}

__attribute__((weak)) void *bsearch(const void *key, const void *base, size_t n, size_t sz,
               int (*cmp)(const void *, const void *))
{
    const unsigned char *a = (const unsigned char *)base;
    size_t lo = 0, hi = n;
    while (lo < hi) {
        size_t mid = (lo + hi) / 2;
        int c = cmp(key, a + mid * sz);
        if (c == 0) return (void *)(a + mid * sz);
        if (c < 0) hi = mid; else lo = mid + 1;
    }
    return 0;
}

/* ---------------------------------------------------------------- host OS calls */
extern ssize_t read(int fd, void *buf, size_t n);
extern ssize_t write(int fd, void *buf, size_t n);
extern int open(const char *path, int flags, ...);
extern int close(int fd);
extern off_t lseek(int fd, off_t off, int whence);
extern int fsync(int fd);

static int write_all(int fd, const char *p, size_t n)
{
    while (n) {
        ssize_t w = write(fd, (void *)p, n);
        if (w <= 0) return -1;
        p += w; n -= (size_t)w;
    }
    return 0;
}

/* ---------------------------------------------------------------- printf */
typedef struct {
    char *buf;
    size_t cap;
    size_t len;
} Out;

static void out_ch(Out *o, char c)
{
    if (o->len + 1 < o->cap) o->buf[o->len] = c;
    o->len++;
}

static void out_mem(Out *o, const char *s, size_t n)
{
    size_t i;
    for (i = 0; i < n; i++) out_ch(o, s[i]);
}

static void out_pad(Out *o, char c, int n)
{
    while (n-- > 0) out_ch(o, c);
}

static int to_dec(unsigned long long v, char *tmp)
{
    int n = 0;
    if (!v) { tmp[0] = '0'; return 1; }
    while (v) { tmp[n++] = (char)('0' + v % 10); v /= 10; }
    return n;
}

static int to_base(unsigned long long v, char *tmp, int base, int upper)
{
    int n = 0;
    const char *dig = upper ? "0123456789ABCDEF" : "0123456789abcdef";
    if (!v) { tmp[0] = '0'; return 1; }
    while (v) { tmp[n++] = dig[v % (unsigned)base]; v /= (unsigned)base; }
    return n;
}

static void emit_num(Out *o, char *digits, int nd, int sign, int flags, int width, int prec, int hasprec, int iszero, int base, int upper)
{
    /* flags: 1 -, 2 +, 4 space, 8 #, 16 0 */
    int zeros = 0, i;
    char prefix[4]; int np = 0;
    int total;
    if (sign > 0) prefix[np++] = '+';
    else if (sign < 0) prefix[np++] = '-';
    else if (flags & 2) prefix[np++] = '+';
    else if (flags & 4) prefix[np++] = ' ';
    if ((flags & 8) && base == 16 && !iszero) { prefix[np++] = '0'; prefix[np++] = upper ? 'X' : 'x'; }
    if ((flags & 8) && base == 8 && (nd == 0 || digits[nd-1] != '0')) zeros++;
    if (hasprec && prec > nd) zeros = prec - nd;
    if (hasprec) { flags &= ~16; }
    total = np + zeros + nd;
    if (!(flags & 1) && !(flags & 16)) out_pad(o, ' ', width - total);
    for (i = 0; i < np; i++) out_ch(o, prefix[i]);
    if (!(flags & 1) && (flags & 16)) out_pad(o, '0', width - total);
    out_pad(o, '0', zeros);
    for (i = nd - 1; i >= 0; i--) out_ch(o, digits[i]);
    if (flags & 1) out_pad(o, ' ', width - total);
}

/* Exact decimal digits of a positive double: value = D * 10^(-scale). */
#define BIG_LIMBS 128
#define FMT_DIGITS 4096

typedef struct { u32 d[BIG_LIMBS]; int n; } Big;

static void big_init_u64(Big *b, u64 v)
{
    b->n = 0;
    while (v) { b->d[b->n++] = (u32)(v % 1000000000ULL); v /= 1000000000ULL; }
}

static void big_mul_u32(Big *b, u32 m)
{
    u64 carry = 0;
    int i;
    for (i = 0; i < b->n; i++) {
        u64 cur = (u64)b->d[i] * (u64)m + carry;
        b->d[i] = (u32)(cur % 1000000000ULL);
        carry = cur / 1000000000ULL;
    }
    while (carry) {
        if (b->n < BIG_LIMBS) b->d[b->n++] = (u32)(carry % 1000000000ULL);
        carry /= 1000000000ULL;
    }
}

static int big_to_digits(Big *b, char *out)
{
    int i, pos = 0, k;
    char tmp[12];
    if (b->n == 0) { out[0] = '0'; return 1; }
    for (i = b->n - 1; i >= 0; i--) {
        u32 v = b->d[i];
        if (i == b->n - 1) {
            k = 0;
            do { tmp[k++] = (char)('0' + v % 10); v /= 10; } while (v);
            while (k) out[pos++] = tmp[--k];
        } else {
            for (k = 0; k < 9; k++) { tmp[k] = (char)('0' + v % 10); v /= 10; }
            while (k) out[pos++] = tmp[--k];
        }
    }
    return pos;
}

static int double_digits(double x, char *D, int *scale)
{
    u64 bits, frac, M;
    int exp, E;
    Big b;
    memcpy(&bits, &x, 8);
    exp = (int)((bits >> 52) & 0x7ffULL);
    frac = bits & ((1ULL << 52) - 1);
    if (exp == 0) { M = frac; E = -1074; }
    else { M = (1ULL << 52) | frac; E = exp - 1075; }
    if (M == 0) { D[0] = '0'; *scale = 0; return 1; }
    big_init_u64(&b, M);
    if (E >= 0) {
        int k = E;
        while (k >= 30) { big_mul_u32(&b, 1u << 30); k -= 30; }
        if (k) big_mul_u32(&b, (u32)1u << k);
        *scale = 0;
    } else {
        int k = -E;
        *scale = k;
        while (k >= 13) { big_mul_u32(&b, 1220703125u); k -= 13; }
        while (k > 0) { big_mul_u32(&b, 5u); k--; }
    }
    return big_to_digits(&b, D);
}

/* Round digit string D[0..L) to keep digits (nearest, ties to even).
   Returns keep, or keep+1 when rounding carried into a new leading 1. */
static int round_digits(const char *D, int L, int keep, char *out)
{
    int i;
    if (keep < 0) keep = 0;
    if (keep >= L) {
        for (i = 0; i < L; i++) out[i] = D[i];
        return L;
    }
    for (i = 0; i < keep; i++) out[i] = D[i];
    {
        int up = 0;
        if (D[keep] > '5') up = 1;
        else if (D[keep] == '5') {
            int any = 0;
            for (i = keep + 1; i < L; i++) if (D[i] != '0') { any = 1; break; }
            if (any || (keep > 0 && ((out[keep - 1] - '0') & 1))) up = 1;
        }
        if (up) {
            i = keep - 1;
            while (i >= 0 && out[i] == '9') { out[i] = '0'; i--; }
            if (i >= 0) out[i]++;
            else {
                for (i = keep; i > 0; i--) out[i] = out[i - 1];
                out[0] = '1';
                return keep + 1;
            }
        }
    }
    return keep;
}

/* Round to keep significant digits; updates *exp10 on carry; pads left with
   zeros when the exact value has fewer significant digits than keep. */
static int sig_round(const char *D, int L, int keep, char *R, int *exp10)
{
    int r, i;
    if (keep < 1) keep = 1;
    if (L < keep) {
        for (i = 0; i < L; i++) R[i] = D[i];
        for (; i < keep; i++) R[i] = '0';
        return keep;
    }
    r = round_digits(D, L, keep, R);
    if (r > keep) {
        R[0] = '1';
        for (i = 1; i < keep; i++) R[i] = '0';
        (*exp10)++;
        return keep;
    }
    return r;
}

static void emit_field(Out *o, int neg, const char *prefix, int plen,
                        const char *body, int blen, int flags, int width)
{
    char signch = 0;
    int slen = 0, total, pad;
    if (neg) { signch = '-'; slen = 1; }
    else if (flags & 2) { signch = '+'; slen = 1; }
    else if (flags & 4) { signch = ' '; slen = 1; }
    total = slen + plen + blen;
    pad = width > total ? width - total : 0;
    if (!(flags & 1) && !(flags & 16)) out_pad(o, ' ', pad);
    if (signch) out_ch(o, signch);
    if (plen) out_mem(o, prefix, (size_t)plen);
    if (!(flags & 1) && (flags & 16)) out_pad(o, '0', pad);
    out_mem(o, body, (size_t)blen);
    if (flags & 1) out_pad(o, ' ', pad);
}

static int format_fixed_body(const char *D, int L, int scale, int p, int alt, char *body)
{
    int intlen = L - scale;
    int keep = intlen + p;
    int pos = 0, i;
    if (keep < 0) {
        body[pos++] = '0';
        if (p > 0 || alt) {
            body[pos++] = '.';
            for (i = 0; i < p; i++) body[pos++] = '0';
        }
        return pos;
    }
    if (keep == 0) {
        int up = 0;
        if (D[0] > '5') up = 1;
        else if (D[0] == '5') {
            for (i = 1; i < L; i++) if (D[i] != '0') { up = 1; break; }
        }
        if (!up) {
            body[pos++] = '0';
            if (p > 0 || alt) {
                body[pos++] = '.';
                for (i = 0; i < p; i++) body[pos++] = '0';
            }
            return pos;
        }
        if (p == 0) {
            body[pos++] = '1';
            if (alt) body[pos++] = '.';
            return pos;
        }
        body[pos++] = '0';
        body[pos++] = '.';
        for (i = 0; i < p - 1; i++) body[pos++] = '0';
        body[pos++] = '1';
        return pos;
    }
    {
        char R[FMT_DIGITS];
        int r = round_digits(D, L, keep, R);
        int intlen_r = intlen;
        if (r > keep) intlen_r++;
        if (intlen_r > 0) {
            for (i = 0; i < intlen_r; i++)
                body[pos++] = i < r ? R[i] : '0';
        } else {
            body[pos++] = '0';
        }
        if (p > 0 || alt) {
            body[pos++] = '.';
            if (intlen_r > 0) {
                int have = 0;
                for (i = intlen_r; i < r && have < p; i++) { body[pos++] = R[i]; have++; }
                while (have < p) { body[pos++] = '0'; have++; }
            } else {
                int have = 0;
                for (i = 0; i < -intlen_r && have < p; i++) { body[pos++] = '0'; have++; }
                for (i = 0; i < r && have < p; i++) { body[pos++] = R[i]; have++; }
                while (have < p) { body[pos++] = '0'; have++; }
            }
        }
        return pos;
    }
}

static int format_exp_body(const char *D, int L, int exp10, int p,
                            int upper, int alt, int strip, char *body)
{
    char R[FMT_DIGITS];
    int e = exp10;
    int i, pos = 0, frac = p;
    sig_round(D, L, p + 1, R, &e);
    if (strip) {
        while (frac > 0 && R[frac] == '0') frac--;
    }
    body[pos++] = R[0];
    if (frac > 0 || alt) {
        body[pos++] = '.';
        for (i = 1; i <= frac; i++) body[pos++] = R[i];
    }
    body[pos++] = upper ? 'E' : 'e';
    body[pos++] = e < 0 ? '-' : '+';
    {
        int ae = e < 0 ? -e : e;
        char et[16];
        int en = to_dec((unsigned long long)ae, et);
        if (en < 2) body[pos++] = '0';
        for (i = en - 1; i >= 0; i--) body[pos++] = et[i];
    }
    return pos;
}

static int hex_digit_val(int c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return c - 'A' + 10;
}

static int fmt_hex_body(double ax, int upper, int hasprec, int p, int alt, char *body)
{
    const char *H = upper ? "0123456789ABCDEF" : "0123456789abcdef";
    u64 bits, frac;
    int exp, e2, lead, i, pos = 0, ndig = 13;
    char hd[16];
    memcpy(&bits, &ax, 8);
    exp = (int)((bits >> 52) & 0x7ffULL);
    frac = bits & ((1ULL << 52) - 1);
    if ((bits & 0x7fffffffffffffffULL) == 0) { e2 = 0; lead = 0; }
    else if (exp == 0) { e2 = -1022; lead = 0; }
    else { e2 = exp - 1023; lead = 1; }
    for (i = 0; i < 13; i++) hd[i] = H[(frac >> (48 - 4 * i)) & 15];
    if (!hasprec) {
        while (ndig > 0 && hd[ndig - 1] == '0') ndig--;
    } else if (p < 13) {
        int up = 0;
        int first = hex_digit_val((unsigned char)hd[p]);
        if (first > 8) up = 1;
        else if (first == 8) {
            int any = 0;
            for (i = p + 1; i < 13; i++) if (hd[i] != '0') { any = 1; break; }
            {
                int last = p > 0 ? hex_digit_val((unsigned char)hd[p - 1]) : lead;
                if (any || (last & 1)) up = 1;
            }
        }
        if (up) {
            int k = p - 1;
            int carry = 1;
            while (k >= 0 && carry) {
                int d = hex_digit_val((unsigned char)hd[k]) + 1;
                if (d == 16) { hd[k] = '0'; k--; }
                else { hd[k] = H[d]; carry = 0; }
            }
            if (carry) lead++;
        }
        ndig = p < 13 ? p : 13;
    }
    body[pos++] = H[lead];
    if (hasprec) {
        if (p > 0 || alt) {
            body[pos++] = '.';
            for (i = 0; i < p; i++) body[pos++] = i < ndig ? hd[i] : '0';
        }
    } else if (ndig > 0 || alt) {
        body[pos++] = '.';
        for (i = 0; i < ndig; i++) body[pos++] = hd[i];
    }
    body[pos++] = upper ? 'P' : 'p';
    body[pos++] = e2 < 0 ? '-' : '+';
    {
        int ae = e2 < 0 ? -e2 : e2;
        char et[16];
        int en = to_dec((unsigned long long)ae, et);
        for (i = en - 1; i >= 0; i--) body[pos++] = et[i];
    }
    return pos;
}

static int fmt_double(Out *o, double x, char spec, int flags, int width, int prec, int hasprec)
{
    int upper = (spec == 'F' || spec == 'E' || spec == 'G' || spec == 'A');
    int neg = 0;
    double ax;
    char D[FMT_DIGITS];
    char body[FMT_DIGITS];
    int blen = 0, L, scale;
    if (x != x) {
        neg = (1.0 / x < 0);
        emit_field(o, neg, "", 0, upper ? "NAN" : "nan", 3, flags & ~16, width);
        return 0;
    }
    if (x > 1.7976931348623157e308 || x < -1.7976931348623157e308) {
        neg = x < 0;
        emit_field(o, neg, "", 0, upper ? "INF" : "inf", 3, flags & ~16, width);
        return 0;
    }
    if (x < 0 || (x == 0 && 1.0 / x < 0)) neg = 1;
    ax = neg ? -x : x;
    if (spec == 'f' || spec == 'F') {
        int p = hasprec ? prec : 6;
        if (p > 3000) p = 3000;
        /* Fast path for exact integers printed with %.0f (busybox seq and
           many others): avoid the big-decimal conversion of double_digits. */
        if (p == 0 && ax < 9007199254740992.0) {
            unsigned long long iv = (unsigned long long)ax;
            if ((double)iv == ax) {
                char tmp[24];
                int n = 0;
                if (iv == 0) tmp[n++] = '0';
                else {
                    while (iv) { tmp[n++] = (char)('0' + (iv % 10ULL)); iv /= 10ULL; }
                    for (int a = 0, b = n - 1; a < b; a++, b--) {
                        char t = tmp[a]; tmp[a] = tmp[b]; tmp[b] = t;
                    }
                }
                if (flags & 8) tmp[n++] = '.';
                emit_field(o, neg, "", 0, tmp, n, flags, width);
                return 0;
            }
        }
        L = double_digits(ax, D, &scale);
        blen = format_fixed_body(D, L, scale, p, (flags & 8) ? 1 : 0, body);
    } else if (spec == 'e' || spec == 'E') {
        int p = hasprec ? prec : 6;
        if (p > 3000) p = 3000;
        L = double_digits(ax, D, &scale);
        blen = format_exp_body(D, L, L - 1 - scale, p, spec == 'E',
                                (flags & 8) ? 1 : 0, 0, body);
    } else if (spec == 'g' || spec == 'G') {
        int P = hasprec ? (prec == 0 ? 1 : prec) : 6;
        int alt = (flags & 8) ? 1 : 0;
        if (P > 3000) P = 3000;
        L = double_digits(ax, D, &scale);
        {
            int e = L - 1 - scale;
            char R[FMT_DIGITS];
            sig_round(D, L, P, R, &e);
            if (e < -4 || e >= P) {
                blen = format_exp_body(D, L, L - 1 - scale, P - 1,
                                        spec == 'G', alt, !alt, body);
            } else {
                int p = P - 1 - e;
                if (p < 0) p = 0;
                blen = format_fixed_body(R, P, p, p, alt, body);
                if (!alt) {
                    int dot = -1, i;
                    for (i = 0; i < blen; i++) if (body[i] == '.') { dot = i; break; }
                    if (dot >= 0) {
                        while (blen > dot + 1 && body[blen - 1] == '0') blen--;
                        if (blen == dot + 1) blen--;
                    }
                }
            }
        }
    } else if (spec == 'a' || spec == 'A') {
        int p = hasprec ? prec : 0;
        if (p > 3000) p = 3000;
        blen = fmt_hex_body(ax, spec == 'A', hasprec, p, (flags & 8) ? 1 : 0, body);
        emit_field(o, neg, upper ? "0X" : "0x", 2, body, blen, flags, width);
        return 0;
    }
    emit_field(o, neg, "", 0, body, blen, flags, width);
    return 0;
}

__attribute__((weak)) int vsnprintf(char *buf, size_t cap, const char *fmt, va_list ap)
{
    Out o;
    const char *p = fmt;
    o.buf = buf;
    o.cap = cap;
    o.len = 0;
    if (!cap) buf = 0;
    while (*p) {
        int flags = 0, width = 0, prec = 0, hasprec = 0, i;
        int lng = 0; /* 0 int, 1 long, 2 long long, -1 hh, -2 h */
        char c;
        if (*p != '%') { out_ch(&o, *p++); continue; }
        p++;
        if (*p == '%') { out_ch(&o, '%'); p++; continue; }
        for (;;) {
            if (*p == '-') flags |= 1;
            else if (*p == '+') flags |= 2;
            else if (*p == ' ') flags |= 4;
            else if (*p == '#') flags |= 8;
            else if (*p == '0') flags |= 16;
            else if (*p == '\'') ;
            else break;
            p++;
        }
        if (*p == '*') { width = va_arg(ap, int); if (width < 0) { flags |= 1; width = -width; } p++; }
        else while (*p >= '0' && *p <= '9') { width = width * 10 + (*p - '0'); p++; }
        if (*p == '.') {
            p++; hasprec = 1;
            if (*p == '*') { prec = va_arg(ap, int); p++; }
            else while (*p >= '0' && *p <= '9') { prec = prec * 10 + (*p - '0'); p++; }
            if (prec < 0) { hasprec = 0; prec = 0; }
        }
        if (*p == 'h') { p++; if (*p == 'h') { p++; lng = -1; } else lng = -2; }
        else if (*p == 'l') { p++; if (*p == 'l') { p++; lng = 2; } else lng = 1; }
        else if (*p == 'z' || *p == 't' || *p == 'j') { p++; lng = 1; }
        else if (*p == 'L') { p++; lng = 3; }
        c = *p++;
        if (c == 'd' || c == 'i') {
            long long v;
            unsigned long long uv;
            int neg = 0;
            char dig[32]; int nd;
            if (lng == 2) v = va_arg(ap, long long);
            else if (lng == 1) v = va_arg(ap, long);
            else v = va_arg(ap, int);
            if (lng == -1) v = (signed char)v;
            else if (lng == -2) v = (short)v;
            if (v == (-9223372036854775807LL - 1)) { neg = 1; uv = 9223372036854775808ULL; }
            else if (v < 0) { neg = 1; uv = (unsigned long long)(-v); }
            else uv = (unsigned long long)v;
            nd = to_dec(uv, dig);
            if (hasprec && prec == 0 && uv == 0) nd = 0;
            emit_num(&o, dig, nd, neg ? -1 : 0, flags, width, prec, hasprec, uv == 0, 10, 0);
        } else if (c == 'u' || c == 'o' || c == 'x' || c == 'X') {
            unsigned long long v;
            char dig[32]; int nd; int base = c == 'o' ? 8 : (c == 'u' ? 10 : 16);
            if (lng == 2) v = va_arg(ap, unsigned long long);
            else if (lng == 1) v = va_arg(ap, unsigned long);
            else v = va_arg(ap, unsigned int);
            if (lng == -1) v = (unsigned char)v;
            else if (lng == -2) v = (unsigned short)v;
            nd = to_base(v, dig, base, c == 'X');
            if (hasprec && prec == 0 && v == 0) nd = 0;
            emit_num(&o, dig, nd, 0, flags, width, prec, hasprec, v == 0, base, c == 'X');
        } else if (c == 'c') {
            int v = va_arg(ap, int);
            if (!(flags & 1) && width > 1) out_pad(&o, ' ', width - 1);
            out_ch(&o, (char)v);
            if ((flags & 1) && width > 1) out_pad(&o, ' ', width - 1);
        } else if (c == 's') {
            const char *s = va_arg(ap, const char *);
            size_t n;
            if (!s) s = "(null)";
            if (hasprec) {
                /* at most prec bytes are used; do not read past them (a char
                   array at the very end of wasm memory has no byte after) */
                n = 0;
                while (n < (size_t)prec && s[n]) n++;
            } else {
                n = strlen(s);
            }
            if (!(flags & 1) && width > (int)n) out_pad(&o, ' ', width - (int)n);
            out_mem(&o, s, n);
            if ((flags & 1) && width > (int)n) out_pad(&o, ' ', width - (int)n);
        } else if (c == 'p') {
            unsigned long long v = (unsigned long long)(unsigned long)va_arg(ap, void *);
            char dig[32]; int nd;
            if (!v) {
                const char *s = "(nil)";
                size_t n = 5;
                if (!(flags & 1) && width > (int)n) out_pad(&o, ' ', width - (int)n);
                out_mem(&o, s, n);
                if ((flags & 1) && width > (int)n) out_pad(&o, ' ', width - (int)n);
            } else {
                nd = to_base(v, dig, 16, 0);
                emit_num(&o, dig, nd, 0, flags | 8, width, prec, hasprec, 0, 16, 0);
            }
        } else if (c == 'f' || c == 'F' || c == 'e' || c == 'E' || c == 'g' || c == 'G' || c == 'a' || c == 'A') {
            double v = va_arg(ap, double);
            fmt_double(&o, v, c, flags, width, prec, hasprec);
        } else if (c == 'n') {
            int *q = va_arg(ap, int *);
            if (q) *q = (int)o.len;
        } else {
            out_ch(&o, '%');
            out_ch(&o, c);
        }
    }
    if (cap) buf[o.len < cap ? o.len : cap - 1] = 0;
    return (int)o.len;
}

__attribute__((weak)) int snprintf(char *buf, size_t cap, const char *fmt, ...)
{
    int r;
    va_list ap;
    va_start(ap, fmt);
    r = vsnprintf(buf, cap, fmt, ap);
    va_end(ap);
    return r;
}

__attribute__((weak)) int vsprintf(char *buf, const char *fmt, va_list ap)
{
    return vsnprintf(buf, 0x7fffffffUL, fmt, ap);
}

__attribute__((weak)) int sprintf(char *buf, const char *fmt, ...)
{
    int r;
    va_list ap;
    va_start(ap, fmt);
    r = vsnprintf(buf, 0x7fffffffUL, fmt, ap);
    va_end(ap);
    return r;
}

/* ---------------------------------------------------------------- FILE table */
#define NFILE 64
#define FBUF 4096
typedef struct {
    int fd;
    int eof;
    int err;
    int ungot;
    unsigned long rpos, rlen;
    unsigned char rbuf[FBUF];
    unsigned long wlen;
    unsigned char wbuf[FBUF];
} WFile;
static WFile wfiles[NFILE];
static WFile wstdin;
static int wstdin_ready;
static WFile wstdout;

static WFile *get_file(int f, int *fd)
{
    if (f == 2) { *fd = 1; return &wstdout; }
    if (f == 3) { *fd = 2; return 0; }
    if (f == 1) {
        if (!wstdin_ready) { wstdin.fd = 0; wstdin.ungot = -1; wstdin_ready = 1; }
        *fd = 0; return &wstdin;
    }
    if (f < 4 || f >= 4 + NFILE) { *fd = -1; return 0; }
    if (wfiles[f - 4].fd < 0) { *fd = -1; return 0; }
    *fd = wfiles[f - 4].fd;
    return &wfiles[f - 4];
}

__attribute__((weak)) int fileno(void *f)
{
    int fd; get_file((int)(long)f, &fd); return fd;
}

__attribute__((weak)) void *fopen(const char *path, const char *mode)
{
    int flags = 0, i;
    const char *m = mode;
    if (strchr(m, '+')) flags = 2;
    else if (strchr(m, 'w') || strchr(m, 'a')) flags = 1;
    if (strchr(m, 'w')) flags |= 64 | 512;
    else if (strchr(m, 'a')) flags |= 64 | 1024;
    else if (strchr(m, 'r')) ;
    if (strchr(m, 'x')) flags |= 128;
    for (i = 0; i < NFILE; i++) if (wfiles[i].fd == 0) break;
    if (i == NFILE) return 0;
    {
        int fd = open(path, flags, 0666);
        if (fd < 0) return 0;
        wfiles[i].fd = fd;
        wfiles[i].eof = 0;
        wfiles[i].err = 0;
        wfiles[i].ungot = -1;
        wfiles[i].rpos = 0;
        wfiles[i].rlen = 0;
        wfiles[i].wlen = 0;
        return (void *)(long)(i + 4);
    }
}

__attribute__((weak)) void *fdopen(int fd, const char *mode)
{
    int i;
    for (i = 0; i < NFILE; i++) if (wfiles[i].fd == 0) break;
    if (i == NFILE) return 0;
    wfiles[i].fd = fd;
    wfiles[i].eof = 0;
    wfiles[i].err = 0;
    wfiles[i].ungot = -1;
    wfiles[i].rpos = 0;
    wfiles[i].rlen = 0;
    wfiles[i].wlen = 0;
    return (void *)(long)(i + 4);
}

static int wfile_flush(int fd, WFile *wf)
{
    if (wf && wf->wlen) {
        unsigned long n = wf->wlen;
        wf->wlen = 0;
        if (write_all(fd, (const char *)wf->wbuf, (size_t)n) < 0) {
            wf->err = 1;
            return -1;
        }
    }
    return 0;
}

static int wfile_write(int fd, WFile *wf, const char *p, size_t n)
{
    if (!wf) {
        if (write_all(fd, p, n) < 0) return -1;
        return 0;
    }
    if (wf->wlen + n > FBUF) {
        if (wfile_flush(fd, wf) < 0) return -1;
        if (n >= FBUF) {
            if (write_all(fd, p, n) < 0) { wf->err = 1; return -1; }
            return 0;
        }
    }
    memcpy(wf->wbuf + wf->wlen, p, n);
    wf->wlen += n;
    return 0;
}

__attribute__((weak)) int fclose(void *f)
{
    int fd, r; WFile *wf = get_file((int)(long)f, &fd);
    if (fd < 0) return -1;
    r = wfile_flush(fd, wf);
    if (wf) wf->fd = 0;
    if (close(fd) < 0) return -1;
    return r;
}

__attribute__((weak)) int fflush(void *f)
{
    int i, r = 0;
    if (!f) {
        if (wfile_flush(1, &wstdout) < 0) r = -1;
        for (i = 0; i < NFILE; i++)
            if (wfiles[i].fd > 0 && wfile_flush(wfiles[i].fd, &wfiles[i]) < 0) r = -1;
        return r;
    }
    {
        int fd; WFile *wf = get_file((int)(long)f, &fd);
        if (fd < 0) return -1;
        if (!wf) return 0;
        return wfile_flush(fd, wf);
    }
}

/* called by the wasmmat entry wrapper after main returns */
__attribute__((weak)) void __wasmgen_atexit(void)
{
    fflush(0);
}

__attribute__((weak)) int ferror(void *f) { int fd; WFile *wf = get_file((int)(long)f, &fd); return wf ? wf->err : 0; }
__attribute__((weak)) int feof(void *f) { int fd; WFile *wf = get_file((int)(long)f, &fd); return wf ? wf->eof : 0; }
__attribute__((weak)) void clearerr(void *f) { int fd; WFile *wf = get_file((int)(long)f, &fd); if (wf) { wf->err = 0; wf->eof = 0; } }
__attribute__((weak)) void rewind(void *f) { int fd; get_file((int)(long)f, &fd); lseek(fd, 0, 0); }
__attribute__((weak)) int fseek(void *f, long off, int whence) { int fd; WFile *wf = get_file((int)(long)f, &fd); if (fd < 0) return -1; if (wf) { wf->rpos = wf->rlen = 0; wf->ungot = -1; wf->eof = 0; } return lseek(fd, off, whence) < 0 ? -1 : 0; }
__attribute__((weak)) long ftell(void *f) { int fd; WFile *wf = get_file((int)(long)f, &fd); if (fd < 0) return -1; return lseek(fd, 0, 1) - (wf ? (long)(wf->rlen - wf->rpos) : 0); }

__attribute__((weak)) size_t fread(void *ptr, size_t sz, size_t n, void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    size_t want = sz * n, got = 0;
    unsigned char *p = (unsigned char *)ptr;
    if (fd < 0 || !sz || !n) return 0;
    if (wf) {
        while (got < want && wf->rpos < wf->rlen) p[got++] = wf->rbuf[wf->rpos++];
        while (got < want) {
            ssize_t r = read(fd, wf->rbuf, FBUF);
            if (r <= 0) { if (r == 0) wf->eof = 1; else wf->err = 1; break; }
            wf->rpos = 0; wf->rlen = (unsigned long)r;
            while (got < want && wf->rpos < wf->rlen) p[got++] = wf->rbuf[wf->rpos++];
        }
    } else {
        while (got < want) {
            ssize_t r = read(fd, p + got, want - got);
            if (r <= 0) break;
            got += (size_t)r;
        }
    }
    return got / sz;
}

__attribute__((weak)) size_t fwrite(const void *ptr, size_t sz, size_t n, void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    size_t want = sz * n;
    if (fd < 0) return 0;
    if (wfile_write(fd, wf, (const char *)ptr, want) < 0) return 0;
    return n;
}

__attribute__((weak)) int fgetc(void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    if (fd < 0) return -1;
    if (wf) {
        if (wf->ungot >= 0) { int r = wf->ungot; wf->ungot = -1; return r; }
        if (wf->rpos < wf->rlen) return wf->rbuf[wf->rpos++];
    }
    {
        unsigned char c;
        if (fread(&c, 1, 1, f) != 1) return -1;
        return c;
    }
}

__attribute__((weak)) int getc(void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    if (fd < 0) return -1;
    if (wf) {
        if (wf->ungot >= 0) { int r = wf->ungot; wf->ungot = -1; return r; }
        if (wf->rpos < wf->rlen) return wf->rbuf[wf->rpos++];
    }
    {
        unsigned char c;
        if (fread(&c, 1, 1, f) != 1) return -1;
        return c;
    }
}
__attribute__((weak)) int getchar(void) { return fgetc((void *)1); }

__attribute__((weak)) int ungetc(int c, void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    if (c < 0 || !wf) return -1;
    wf->ungot = (unsigned char)c;
    return (unsigned char)c;
}

__attribute__((weak)) char *fgets(char *s, int n, void *f)
{
    int i = 0, c;
    if (n <= 0) return 0;
    while (i < n - 1) {
        c = fgetc(f);
        if (c < 0) break;
        s[i++] = (char)c;
        if (c == '\n') break;
    }
    s[i] = 0;
    return i ? s : 0;
}

__attribute__((weak)) int fputc(int c, void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    unsigned char b = (unsigned char)c;
    if (fd < 0) return -1;
    if (wfile_write(fd, wf, (const char *)&b, 1) < 0) return -1;
    return b;
}

__attribute__((weak)) int putc(int c, void *f) { return fputc(c, f); }
__attribute__((weak)) int putchar(int c) { return fputc(c, (void *)2); }

__attribute__((weak)) int fputs(const char *s, void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    if (fd < 0) return -1;
    if (wfile_write(fd, wf, s, strlen(s)) < 0) return -1;
    return 0;
}

__attribute__((weak)) int puts(const char *s)
{
    if (fputs(s, (void *)2) < 0) return -1;
    if (fputc('\n', (void *)2) < 0) return -1;
    return 0;
}

__attribute__((weak)) int vfprintf(void *f, const char *fmt, va_list ap)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    char sbuf[2048];
    int n;
    va_list ap2;
    if (fd < 0) return -1;
    va_copy(ap2, ap);
    n = vsnprintf(sbuf, sizeof(sbuf), fmt, ap);
    if (n < (int)sizeof(sbuf)) {
        va_end(ap2);
        if (wfile_write(fd, wf, sbuf, (size_t)n) < 0) return -1;
        return n;
    }
    {
        char *big = (char *)malloc((size_t)n + 1);
        if (!big) { va_end(ap2); return -1; }
        vsnprintf(big, (size_t)n + 1, fmt, ap2);
        va_end(ap2);
        if (wfile_write(fd, wf, big, (size_t)n) < 0) { free(big); return -1; }
        free(big);
        return n;
    }
}

__attribute__((weak)) int fprintf(void *f, const char *fmt, ...)
{
    int r; va_list ap;
    va_start(ap, fmt);
    r = vfprintf(f, fmt, ap);
    va_end(ap);
    return r;
}

__attribute__((weak)) int vprintf(const char *fmt, va_list ap)
{
    return vfprintf((void *)2, fmt, ap);
}

__attribute__((weak)) int printf(const char *fmt, ...)
{
    int r; va_list ap;
    va_start(ap, fmt);
    r = vfprintf((void *)2, fmt, ap);
    va_end(ap);
    return r;
}

/* ------------------------------------------------------------ scanf family */
void exit(int);

typedef struct {
    int kind;          /* 0: FILE, 1: string */
    void *f;
    const char *s;
    long pos;
} ScanSrc;

typedef struct {
    ScanSrc *src;
    long consumed;
    int peek;          /* -2: none */
} ScanState;

static int scan_getc(ScanSrc *sc)
{
    if (sc->kind) {
        int c = (unsigned char)sc->s[sc->pos];
        if (!c) return -1;
        sc->pos++;
        return c;
    }
    return fgetc(sc->f);
}

static void scan_ungetc(ScanSrc *sc, int c)
{
    if (c < 0) return;
    if (sc->kind) { if (sc->pos > 0) sc->pos--; }
    else ungetc(c, sc->f);
}

static int scan_isspace(int c)
{
    return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v';
}

static int scan_isdigit(int c)
{
    return c >= '0' && c <= '9';
}

static int scan_digit_val(int c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return 99;
}

static int scan_get(ScanState *st)
{
    int c;
    if (st->peek != -2) { c = st->peek; st->peek = -2; }
    else c = scan_getc(st->src);
    if (c >= 0) st->consumed++;
    return c;
}

static void scan_unget(ScanState *st, int c)
{
    if (c >= 0) { st->peek = c; st->consumed--; }
}

static int scan_skip_ws(ScanState *st)
{
    int c = scan_get(st);
    while (c >= 0 && scan_isspace(c)) c = scan_get(st);
    scan_unget(st, c);
    return c;
}

static int scan_done(ScanState *st, int failed_input, int convs, int assigned)
{
    if (st->peek != -2) {
        int c = st->peek;
        st->peek = -2;
        scan_ungetc(st->src, c);
    }
    if (failed_input && convs == 0) return -1;
    return assigned;
}

static void *scan_dst(va_list *app)
{
    void *p = va_arg(*app, void *);
    if (!p) {
        fprintf((void *)3, "scanf: the format wants more pointers than there are (UB, C11 7.21.6.2p2)\n");
        exit(1);
    }
    return p;
}

static void scan_store_int(void *p, u64 v, int lkind)
{
    int size = 4;
    if (lkind == 1) size = 1;
    else if (lkind == 2) size = 2;
    else if (lkind >= 3) size = 8;
    if (size == 1) *(unsigned char *)p = (unsigned char)v;
    else if (size == 2) *(unsigned short *)p = (unsigned short)v;
    else if (size == 4) *(unsigned int *)p = (unsigned int)v;
    else *(u64 *)p = v;
}

static void scan_store_double(void *p, double v, int lkind)
{
    if (lkind >= 3) *(double *)p = v;
    else *(float *)p = (float)v;
}

static double scan_make_inf(int neg)
{
    u64 b = neg ? 0xfff0000000000000ULL : 0x7ff0000000000000ULL;
    double d;
    memcpy(&d, &b, 8);
    return d;
}

static double scan_make_nan(int neg)
{
    u64 b = neg ? 0xfff8000000000000ULL : 0x7ff8000000000000ULL;
    double d;
    memcpy(&d, &b, 8);
    return d;
}

static double scan_parse_double(const char *s, int *ok)
{
    int i = 0, neg = 0, any = 0;
    long exp10 = 0;
    double v = 0.0;
    *ok = 0;
    if (s[i] == '+' || s[i] == '-') { neg = (s[i] == '-'); i++; }
    if ((s[i] == 'i' || s[i] == 'I') &&
        (s[i+1] == 'n' || s[i+1] == 'N') &&
        (s[i+2] == 'f' || s[i+2] == 'F')) {
        *ok = 1;
        return scan_make_inf(neg);
    }
    if ((s[i] == 'n' || s[i] == 'N') &&
        (s[i+1] == 'a' || s[i+1] == 'A') &&
        (s[i+2] == 'n' || s[i+2] == 'N')) {
        *ok = 1;
        return scan_make_nan(neg);
    }
    while (scan_isdigit((unsigned char)s[i])) {
        any = 1;
        v = v * 10.0 + (double)(s[i] - '0');
        i++;
    }
    if (s[i] == '.') {
        i++;
        while (scan_isdigit((unsigned char)s[i])) {
            any = 1;
            v = v * 10.0 + (double)(s[i] - '0');
            exp10--;
            i++;
        }
    }
    if (!any) return 0.0;
    if (s[i] == 'e' || s[i] == 'E') {
        int esign = 1, e = 0, ed = 0;
        i++;
        if (s[i] == '+' || s[i] == '-') { esign = (s[i] == '-') ? -1 : 1; i++; }
        while (scan_isdigit((unsigned char)s[i])) {
            ed = 1;
            if (e < 100000) e = e * 10 + (s[i] - '0');
            i++;
        }
        if (ed) exp10 += (long)esign * (long)e;
    }
    while (exp10 > 0) {
        if (exp10 >= 22) { v *= 1e22; exp10 -= 22; }
        else { v *= 10.0; exp10--; }
    }
    while (exp10 < 0) {
        if (exp10 <= -22) { v /= 1e22; exp10 += 22; }
        else { v /= 10.0; exp10++; }
    }
    *ok = 1;
    return neg ? -v : v;
}

static int scan_core(ScanSrc *src, const char *fmt, va_list ap)
{
    ScanState st;
    int fi = 0, nf = (int)strlen(fmt);
    int assigned = 0, convs = 0;
    st.src = src;
    st.consumed = 0;
    st.peek = -2;
    while (fi < nf) {
        int ch = (unsigned char)fmt[fi];
        int suppress = 0, width = 0, lkind = 0;
        int c, conv;
        long lim;
        if (scan_isspace(ch)) {
            while (fi < nf && scan_isspace((unsigned char)fmt[fi])) fi++;
            scan_skip_ws(&st);
            continue;
        }
        if (ch != '%') {
            c = scan_get(&st);
            if (c < 0) return scan_done(&st, 1, convs, assigned);
            if (c != ch) {
                scan_unget(&st, c);
                return scan_done(&st, 0, convs, assigned);
            }
            fi++;
            continue;
        }
        fi++;
        if (fi < nf && fmt[fi] == '%') {
            c = scan_skip_ws(&st);
            c = scan_get(&st);
            if (c != '%') {
                scan_unget(&st, c);
                return scan_done(&st, c < 0, convs, assigned);
            }
            fi++;
            continue;
        }
        if (fi < nf && fmt[fi] == '*') { suppress = 1; fi++; }
        while (fi < nf && scan_isdigit((unsigned char)fmt[fi])) {
            width = width * 10 + (fmt[fi] - '0');
            fi++;
        }
        if (fi < nf && fmt[fi] == 'h') {
            fi++;
            if (fi < nf && fmt[fi] == 'h') { fi++; lkind = 1; }
            else lkind = 2;
        } else if (fi < nf && fmt[fi] == 'l') {
            fi++;
            if (fi < nf && fmt[fi] == 'l') { fi++; lkind = 4; }
            else lkind = 3;
        } else if (fi < nf && fmt[fi] == 'L') {
            fi++; lkind = 5;
        } else if (fi < nf && (fmt[fi] == 'z' || fmt[fi] == 't' || fmt[fi] == 'j')) {
            fi++; lkind = 6;
        }
        if (fi >= nf) return scan_done(&st, 0, convs, assigned);
        conv = (unsigned char)fmt[fi++];
        lim = width ? (long)width : 0x3fffffffL;

        if (conv == 'n') {
            if (!suppress)
                scan_store_int(scan_dst(&ap), (u64)st.consumed, lkind);
            continue;
        }
        if (conv == 'd' || conv == 'i' || conv == 'u' || conv == 'o' ||
            conv == 'x' || conv == 'X' || conv == 'p') {
            char tok[160];
            int tn = 0, base, valid, hasdig = 0;
            c = scan_skip_ws(&st);
            if (c < 0) return scan_done(&st, 1, convs, assigned);
            if (conv == 'd' || conv == 'u') base = 10;
            else if (conv == 'o') base = 8;
            else if (conv == 'i') base = 0;
            else base = 16;
            c = scan_get(&st);
            if ((c == '+' || c == '-') && tn < lim) {
                if (tn < 159) tok[tn++] = (char)c;
                c = scan_get(&st);
            }
            if ((base == 0 || base == 16) && c == '0' && tn < lim) {
                if (tn < 159) tok[tn++] = (char)c;
                c = scan_get(&st);
                if ((c == 'x' || c == 'X') && tn < lim) {
                    if (tn < 159) tok[tn++] = (char)c;
                    c = scan_get(&st);
                    base = 16;
                } else if (base == 0) {
                    base = 8;
                }
            }
            if (base == 0) base = 10;
            while (c >= 0 && scan_digit_val(c) < base && tn < lim) {
                if (tn < 159) tok[tn++] = (char)c;
                hasdig = 1;
                c = scan_get(&st);
            }
            scan_unget(&st, c);
            tok[tn] = 0;
            {
                char *bp = tok;
                if (*bp == '+' || *bp == '-') bp++;
                valid = hasdig || (*bp == '0' && bp[1] != 'x' && bp[1] != 'X');
                if (!valid) return scan_done(&st, 0, convs, assigned);
                convs++;
                if (!suppress) {
                    u64 v = strtoull(tok, 0, base);
                    void *p = scan_dst(&ap);
                    if (conv == 'p') scan_store_int(p, v, 4);
                    else scan_store_int(p, v, lkind);
                    assigned++;
                }
            }
            continue;
        }
        if (conv == 'e' || conv == 'E' || conv == 'f' || conv == 'F' ||
            conv == 'g' || conv == 'G' || conv == 'a' || conv == 'A') {
            char tok[160];
            int tn = 0, wn = 0, seen = 0, ok = 0;
            char word[10];
            double v;
            c = scan_skip_ws(&st);
            if (c < 0) return scan_done(&st, 1, convs, assigned);
            c = scan_get(&st);
            if (c == '+' || c == '-') {
                if (tn < 159) tok[tn++] = (char)c;
                c = scan_get(&st);
            }
            while (c >= 0 && ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z')) &&
                   wn < 8) {
                if (wn == 0 && (c == 'e' || c == 'E')) break;
                word[wn++] = (char)c;
                c = scan_get(&st);
            }
            if (wn > 0) {
                int lc0 = word[0] | 32;
                int lc1 = wn > 1 ? (word[1] | 32) : 0;
                int lc2 = wn > 2 ? (word[2] | 32) : 0;
                if ((lc0 == 'i' && lc1 == 'n' && lc2 == 'f') ||
                    (lc0 == 'n' && lc1 == 'a' && lc2 == 'n')) {
                    scan_unget(&st, c);
                    if (tn < 159) tok[tn++] = (char)lc0;
                    if (tn < 159) tok[tn++] = (char)lc1;
                    if (tn < 159) tok[tn++] = (char)lc2;
                    tok[tn] = 0;
                    v = scan_parse_double(tok, &ok);
                } else {
                    scan_unget(&st, c);
                    return scan_done(&st, 0, convs, assigned);
                }
            } else {
                while (c >= 0 && scan_isdigit(c) && tn < lim) {
                    if (tn < 159) tok[tn++] = (char)c;
                    seen = 1;
                    c = scan_get(&st);
                }
                if (c == '.' && tn < lim) {
                    if (tn < 159) tok[tn++] = (char)c;
                    c = scan_get(&st);
                    while (c >= 0 && scan_isdigit(c) && tn < lim) {
                        if (tn < 159) tok[tn++] = (char)c;
                        seen = 1;
                        c = scan_get(&st);
                    }
                }
                if (seen && (c == 'e' || c == 'E') && tn < lim) {
                    if (tn < 159) tok[tn++] = (char)c;
                    c = scan_get(&st);
                    if (c == '+' || c == '-') {
                        if (tn < 159) tok[tn++] = (char)c;
                        c = scan_get(&st);
                    }
                    while (c >= 0 && scan_isdigit(c) && tn < lim) {
                        if (tn < 159) tok[tn++] = (char)c;
                        c = scan_get(&st);
                    }
                }
                scan_unget(&st, c);
                if (!seen) return scan_done(&st, 0, convs, assigned);
                while (tn > 1 && (tok[tn-1] == 'e' || tok[tn-1] == 'E' ||
                                   tok[tn-1] == '+' || tok[tn-1] == '-')) tn--;
                tok[tn] = 0;
                v = scan_parse_double(tok, &ok);
            }
            if (!ok) return scan_done(&st, 0, convs, assigned);
            convs++;
            if (!suppress) {
                scan_store_double(scan_dst(&ap), v, lkind);
                assigned++;
            }
            continue;
        }
        if (conv == 's') {
            char *dst = 0;
            int n = 0;
            c = scan_skip_ws(&st);
            if (c < 0) return scan_done(&st, 1, convs, assigned);
            if (!suppress) dst = (char *)scan_dst(&ap);
            c = scan_get(&st);
            while (c >= 0 && !scan_isspace(c) && n < lim) {
                if (dst) dst[n] = (char)c;
                n++;
                c = scan_get(&st);
            }
            scan_unget(&st, c);
            if (dst) dst[n] = 0;
            convs++;
            if (!suppress) assigned++;
            continue;
        }
        if (conv == 'c') {
            char *dst = 0;
            int n = width ? width : 1, k = 0;
            if (!suppress) dst = (char *)scan_dst(&ap);
            while (k < n) {
                c = scan_get(&st);
                if (c < 0) break;
                if (dst) dst[k] = (char)c;
                k++;
            }
            if (k == 0) return scan_done(&st, 1, convs, assigned);
            convs++;
            if (!suppress) assigned++;
            continue;
        }
        if (conv == '[') {
            unsigned char tbl[256];
            int neg = 0, first = 1, i2;
            char *dst = 0;
            int n = 0;
            for (i2 = 0; i2 < 256; i2++) tbl[i2] = 0;
            if (fi < nf && fmt[fi] == '^') { neg = 1; fi++; }
            while (fi < nf && (first || fmt[fi] != ']')) {
                int a = (unsigned char)fmt[fi];
                if (fi + 2 < nf && fmt[fi+1] == '-' && fmt[fi+2] != ']') {
                    int b = (unsigned char)fmt[fi+2];
                    int x;
                    for (x = a; x <= b; x++) tbl[x & 255] = 1;
                    fi += 3;
                } else {
                    tbl[a] = 1;
                    fi++;
                }
                first = 0;
            }
            if (fi < nf && fmt[fi] == ']') fi++;
            if (!suppress) dst = (char *)scan_dst(&ap);
            c = scan_get(&st);
            while (c >= 0 && n < lim && ((tbl[c] != 0) != neg)) {
                if (dst) dst[n] = (char)c;
                n++;
                c = scan_get(&st);
            }
            scan_unget(&st, c);
            if (n == 0) return scan_done(&st, c < 0, convs, assigned);
            if (dst) dst[n] = 0;
            convs++;
            if (!suppress) assigned++;
            continue;
        }
        return scan_done(&st, 0, convs, assigned);
    }
    return scan_done(&st, 0, convs, assigned);
}

__attribute__((weak)) int vsscanf(const char *s, const char *fmt, va_list ap)
{
    ScanSrc sc;
    sc.kind = 1;
    sc.f = 0;
    sc.s = s;
    sc.pos = 0;
    return scan_core(&sc, fmt, ap);
}

__attribute__((weak)) int vfscanf(void *f, const char *fmt, va_list ap)
{
    ScanSrc sc;
    sc.kind = 0;
    sc.f = f;
    sc.s = 0;
    sc.pos = 0;
    return scan_core(&sc, fmt, ap);
}

__attribute__((weak)) int vscanf(const char *fmt, va_list ap)
{
    return vfscanf((void *)1, fmt, ap);
}

__attribute__((weak)) int sscanf(const char *s, const char *fmt, ...)
{
    int r;
    va_list ap;
    va_start(ap, fmt);
    r = vsscanf(s, fmt, ap);
    va_end(ap);
    return r;
}

__attribute__((weak)) int fscanf(void *f, const char *fmt, ...)
{
    int r;
    va_list ap;
    va_start(ap, fmt);
    r = vfscanf(f, fmt, ap);
    va_end(ap);
    return r;
}

__attribute__((weak)) int scanf(const char *fmt, ...)
{
    int r;
    va_list ap;
    va_start(ap, fmt);
    r = vscanf(fmt, ap);
    va_end(ap);
    return r;
}

__attribute__((weak)) int dprintf(int fd, const char *fmt, ...)
{
    char sbuf[2048];
    int n; va_list ap;
    va_start(ap, fmt);
    n = vsnprintf(sbuf, sizeof(sbuf), fmt, ap);
    va_end(ap);
    if (n < (int)sizeof(sbuf)) { write_all(fd, sbuf, (size_t)n); return n; }
    return -1;
}

/* stubs for lookup helpers often used by programs */


/* ---------------------------------------------------------------- getopt / getopt_long */
struct wasm_option {
    const char *name;
    int has_arg;
    int *flag;
    int val;
};

__attribute__((weak)) char *optarg = 0;
__attribute__((weak)) int optind = 1;
__attribute__((weak)) int opterr = 1;
__attribute__((weak)) int optopt = 63;

extern char *getenv(const char *name);

static struct {
    int started;
    const char *rest;
    int first, last;
    int wrong;
} opt_state;

static void opt_wr(const char *s)
{
    write_all(2, s, strlen(s));
}

static void opt_behind(char **argv, int i)
{
    int a = opt_state.first, b = opt_state.last;
    int nb;
    char **tmp;
    if (a == b) {
        opt_state.first = i;
    } else if (b != i) {
        nb = i - b;
        tmp = (char **)malloc((size_t)nb * sizeof(char *));
        if (tmp) {
            memcpy(tmp, argv + b, (size_t)nb * sizeof(char *));
            memmove(argv + a + nb, argv + a, (size_t)(b - a) * sizeof(char *));
            memcpy(argv + a, tmp, (size_t)nb * sizeof(char *));
            free(tmp);
        }
        opt_state.first = a + i - b;
    }
    opt_state.last = i;
}

static int opt_leave(int r, int i)
{
    optind = i;
    optopt = opt_state.wrong;
    return r;
}

static int opt_long(const char *prog, int argc, char **argv, int i, const char *spec,
                     const struct wasm_option *longs, int *index, int only, int say)
{
    const char *s = argv[i];
    const char *dash = (s[1] == '-') ? "--" : "-";
    int dl = (s[1] == '-') ? 2 : 1;
    const char *given = s + dl;
    const char *eq = strchr(given, '=');
    size_t wlen = eq ? (size_t)(eq - given) : strlen(given);
    int found[256];
    int nf = 0, k, m;
    const char *name;
    int has, val;
    if (longs) {
        for (k = 0; longs[k].name; k++) {
            size_t nl = strlen(longs[k].name);
            if (nl == wlen && strncmp(longs[k].name, given, wlen) == 0) {
                found[0] = k;
                nf = 1;
                break;
            }
        }
        if (!nf) {
            for (k = 0; longs[k].name; k++) {
                if (strncmp(longs[k].name, given, wlen) == 0 && nf < 256)
                    found[nf++] = k;
            }
            if (nf > 1 && !only) {
                int keep = 1;
                for (m = 1; m < nf; m++) {
                    if (longs[found[m]].has_arg != longs[found[0]].has_arg ||
                        longs[found[m]].flag != longs[found[0]].flag ||
                        longs[found[m]].val != longs[found[0]].val)
                        found[keep++] = found[m];
                }
                nf = keep;
            }
        }
    }
    if (nf > 1) {
        if (say) {
            opt_wr(prog);
            opt_wr(": option '");
            opt_wr(dash);
            opt_wr(given);
            opt_wr("' is ambiguous; possibilities:");
            for (m = 0; m < nf; m++) {
                opt_wr(" '");
                opt_wr(dash);
                opt_wr(longs[found[m]].name);
                opt_wr("'");
            }
            opt_wr("\n");
        }
        opt_state.wrong = 0;
        return opt_leave(63, i + 1);
    }
    if (!nf) {
        if (only && dash[1] == 0 && strchr(spec, given[0])) return -2;
        if (say) {
            opt_wr(prog);
            opt_wr(": unrecognized option '");
            opt_wr(dash);
            opt_wr(given);
            opt_wr("'\n");
        }
        opt_state.wrong = 0;
        return opt_leave(63, i + 1);
    }
    k = found[0];
    name = longs[k].name;
    has = longs[k].has_arg;
    val = longs[k].val;
    i++;
    if (eq) {
        if (!has) {
            if (say) {
                opt_wr(prog);
                opt_wr(": option '");
                opt_wr(dash);
                opt_wr(name);
                opt_wr("' doesn't allow an argument\n");
            }
            opt_state.wrong = val;
            return opt_leave(63, i);
        }
        optarg = (char *)(eq + 1);
    } else if (has == 1) {
        if (i >= argc) {
            if (say) {
                opt_wr(prog);
                opt_wr(": option '");
                opt_wr(dash);
                opt_wr(name);
                opt_wr("' requires an argument\n");
            }
            opt_state.wrong = val;
            return opt_leave(spec[0] == ':' ? 58 : 63, i);
        }
        optarg = argv[i];
        i++;
    }
    if (index) *index = k;
    if (longs[k].flag) {
        *longs[k].flag = val;
        val = 0;
    }
    return opt_leave(val, i);
}

static int opt_next(const char *prog, int argc, char **argv, const char *spec0,
                     const struct wasm_option *longs, int *index, int only)
{
    int i = optind;
    char order = spec0[0];
    const char *spec = spec0;
    int say;
    if (argc < 1) return -1;
    optarg = 0;
    if (i == 0 || !opt_state.started) {
        if (!i) i = 1;
        opt_state.started = 1;
        opt_state.rest = 0;
        opt_state.first = i;
        opt_state.last = i;
    }
    if (order == '+' || order == '-') spec = spec0 + 1;
    else if (getenv("POSIXLY_CORRECT")) order = '+';
    say = opterr && spec[0] != ':';
    if (!opt_state.rest) {
        if (opt_state.first > i) opt_state.first = i;
        if (opt_state.last > i) opt_state.last = i;
        if (order != '+' && order != '-') {
            opt_behind(argv, i);
            while (i < argc && (argv[i][0] != '-' || argv[i][1] == 0)) i++;
            opt_state.last = i;
        }
        if (i < argc && argv[i][0] == '-' && argv[i][1] == '-' && argv[i][2] == 0) {
            opt_behind(argv, i + 1);
            opt_state.last = i = argc;
        }
        if (i >= argc)
            return opt_leave(-1, opt_state.first != opt_state.last ? opt_state.first : i);
        if (argv[i][0] != '-' || argv[i][1] == 0) {
            if (order == '+') return opt_leave(-1, i);
            optarg = argv[i];
            return opt_leave(1, i + 1);
        }
        if (longs && (argv[i][1] == '-' ||
                       (only && ((argv[i][1] && argv[i][2]) || !strchr(spec, argv[i][1]))))) {
            int r = opt_long(prog, argc, argv, i, spec, longs, index, only, say);
            if (r != -2) return r;
        }
        opt_state.rest = argv[i] + 1;
    }
    {
        unsigned char uc = (unsigned char)*opt_state.rest;
        int ch = uc > 127 ? (int)uc - 256 : (int)uc;
        int k = -1;
        opt_state.rest++;
        if (uc && uc != ':' && uc != ';') {
            const char *p = strchr(spec, uc);
            if (p) k = (int)(p - spec);
        }
        if (!*opt_state.rest) {
            opt_state.rest = 0;
            i++;
        }
        if (k < 0) {
            if (say) {
                opt_wr(prog);
                opt_wr(": invalid option -- '");
                write_all(2, (const char *)&uc, 1);
                opt_wr("'\n");
            }
            opt_state.wrong = ch;
            return opt_leave(63, i);
        }
        if (spec[k + 1] == ':') {
            const char *rest = opt_state.rest;
            opt_state.rest = 0;
            if (rest) {
                optarg = (char *)rest;
                i++;
            } else if (spec[k + 2] != ':') {
                if (i >= argc) {
                    if (say) {
                        opt_wr(prog);
                        opt_wr(": option requires an argument -- '");
                        write_all(2, (const char *)&uc, 1);
                        opt_wr("'\n");
                    }
                    opt_state.wrong = ch;
                    return opt_leave(spec[0] == ':' ? 58 : 63, i);
                }
                optarg = argv[i];
                i++;
            }
        }
        return opt_leave(ch, i);
    }
}

__attribute__((weak)) int getopt(int argc, char **argv, const char *spec)
{
    return opt_next(argv && argc > 0 ? argv[0] : "", argc, argv, spec, 0, 0, 0);
}

__attribute__((weak)) int getopt_long(int argc, char **argv, const char *spec,
                                      const struct wasm_option *longs, int *index)
{
    return opt_next(argv && argc > 0 ? argv[0] : "", argc, argv, spec, longs, index, 0);
}

__attribute__((weak)) int getopt_long_only(int argc, char **argv, const char *spec,
                                           const struct wasm_option *longs, int *index)
{
    return opt_next(argv && argc > 0 ? argv[0] : "", argc, argv, spec, longs, index, 1);
}

extern void _exit(int);
__attribute__((weak)) void exit(int status)
{
    __wasmgen_atexit();
    _exit(status);
}

/* ---------------------------------------------------------------- <regex.h> */
/* POSIX regular expressions, ported from lib/py/libpy/regex.py. */

#define RX_EXTENDED 1
#define RX_ICASE 2
#define RX_NEWLINE 4
#define RX_NOSUB 8
#define RX_NOTBOL 1
#define RX_NOTEOL 2
#define RX_STARTEND 4

#define RX_NOMATCH 1
#define RX_BADPAT 2
#define RX_ECOLLATE 3
#define RX_ECTYPE 4
#define RX_EESCAPE 5
#define RX_ESUBREG 6
#define RX_EBRACK 7
#define RX_EPAREN 8
#define RX_EBRACE 9
#define RX_BADBR 10
#define RX_ERANGE 11
#define RX_ESPACE 12
#define RX_BADRPT 13
#define RX_EEND 14
#define RX_ESIZE 15
#define RX_ERPAREN 16

#define RX_DUP_MAX 0x7FFF
#define RX_STATES_MAX 200000

#define RX_N_SET 0
#define RX_N_SPLIT 1
#define RX_N_AT 2
#define RX_N_MARK 3
#define RX_N_BACK 4
#define RX_N_TURN 5
#define RX_N_END 6
#define RX_N_FIRST 7

#define RX_T_SET 0
#define RX_T_AT 1
#define RX_T_BACK 2
#define RX_T_CAT 3
#define RX_T_ALT 4
#define RX_T_GROUP 5
#define RX_T_REP 6

#define RX_TK_END 0
#define RX_TK_CHR 1
#define RX_TK_SET 2
#define RX_TK_AT 3
#define RX_TK_BACK 4
#define RX_TK_LBRACK 5
#define RX_TK_LPAREN 6
#define RX_TK_RPAREN 7
#define RX_TK_PIPE 8
#define RX_TK_STAR 9
#define RX_TK_PLUS 10
#define RX_TK_QMARK 11
#define RX_TK_LBRACE 12

typedef struct {
    int kind;
    int a, b, c;
    unsigned char bits[32];
} RxNode;

typedef struct {
    int kind, arg, high, child, nkids;
    int *kids;
    unsigned char bits[32];
} RxTree;

typedef struct {
    int flags, groups, back, context, slots, first, last, err;
    RxNode *nodes;
    int nnodes, cnodes;
} RxProg;

typedef struct {
    const unsigned char *src;
    int len, at, flags, ere, groups, back, head, err;
    unsigned int done;
    RxTree *tree;
    int ntree, ctree;
} RxParser;

typedef struct {
    int kind, value, size;
    unsigned char bits[32];
} RxTok;

typedef struct {
    int is_set, ch;
    unsigned char bits[32];
} RxElem;

typedef struct RxEntry {
    unsigned long id;
    RxProg *prog;
    struct RxEntry *next;
} RxEntry;

typedef struct {
    int n, i;
    int *slots;
} RxTask;

static const char *const rx_messages[] = {
    "Success", "No match", "Invalid regular expression", "Invalid collation character",
    "Invalid character class name", "Trailing backslash", "Invalid back reference",
    "Unmatched [, [^, [:, [., or [=", "Unmatched ( or \\(", "Unmatched \\{",
    "Invalid content of \\{\\}", "Invalid range end", "Memory exhausted",
    "Invalid preceding regular expression", "Premature end of regular expression",
    "Regular expression too big", "Unmatched ) or \\)"
};

static int rx_has(const unsigned char *b, int c)
{
    return (b[c >> 3] >> (c & 7)) & 1;
}

static void rx_set_bit(unsigned char *b, int c)
{
    b[c >> 3] |= (unsigned char)(1 << (c & 7));
}

static void rx_clear_bit(unsigned char *b, int c)
{
    b[c >> 3] &= (unsigned char)~(1 << (c & 7));
}

static int rx_isword(int c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_';
}

static int rx_upper(int c)
{
    return (c >= 'a' && c <= 'z') ? c - 32 : c;
}

static void rx_fill_all(unsigned char *bits)
{
    memset(bits, 0xff, 32);
}

static void rx_fill_word(unsigned char *bits)
{
    int c;
    memset(bits, 0, 32);
    for (c = 0; c < 256; c++) if (rx_isword(c)) rx_set_bit(bits, c);
}

static void rx_fill_space(unsigned char *bits)
{
    int c;
    memset(bits, 0, 32);
    for (c = 0; c < 256; c++)
        if (c == 32 || (c >= 9 && c <= 13)) rx_set_bit(bits, c);
}

static int rx_name_eq(const char *s, int n, const char *lit)
{
    int k = 0;
    while (lit[k]) k++;
    return k == n && memcmp(s, lit, (size_t)n) == 0;
}

static int rx_class_code(const char *s, int n)
{
    if (rx_name_eq(s, n, "alpha")) return 0;
    if (rx_name_eq(s, n, "digit")) return 1;
    if (rx_name_eq(s, n, "alnum")) return 2;
    if (rx_name_eq(s, n, "upper")) return 3;
    if (rx_name_eq(s, n, "lower")) return 4;
    if (rx_name_eq(s, n, "space")) return 5;
    if (rx_name_eq(s, n, "blank")) return 6;
    if (rx_name_eq(s, n, "punct")) return 7;
    if (rx_name_eq(s, n, "print")) return 8;
    if (rx_name_eq(s, n, "graph")) return 9;
    if (rx_name_eq(s, n, "cntrl")) return 10;
    if (rx_name_eq(s, n, "xdigit")) return 11;
    return -1;
}

static int rx_class_has(int code, int c)
{
    switch (code) {
    case 0: return (c >= 65 && c <= 90) || (c >= 97 && c <= 122);
    case 1: return c >= 48 && c <= 57;
    case 2: return (c >= 65 && c <= 90) || (c >= 97 && c <= 122) || (c >= 48 && c <= 57);
    case 3: return c >= 65 && c <= 90;
    case 4: return c >= 97 && c <= 122;
    case 5: return c == 32 || (c >= 9 && c <= 13);
    case 6: return c == 32 || c == 9;
    case 7: return (c >= 33 && c <= 47) || (c >= 58 && c <= 64) ||
                   (c >= 91 && c <= 96) || (c >= 123 && c <= 126);
    case 8: return c >= 32 && c <= 126;
    case 9: return c >= 33 && c <= 126;
    case 10: return c < 32 || c == 127;
    default: return (c >= 48 && c <= 57) || (c >= 65 && c <= 70) || (c >= 97 && c <= 102);
    }
}

/* ---- parser ---- */

static int rx_tree_new(RxParser *p)
{
    if (p->ntree >= p->ctree) {
        int cap = p->ctree ? p->ctree * 2 : 64;
        p->tree = (RxTree *)realloc(p->tree, (size_t)cap * sizeof(RxTree));
        p->ctree = cap;
    }
    memset(&p->tree[p->ntree], 0, sizeof(RxTree));
    return p->ntree++;
}

static int rx_tree_single(RxParser *p, int kind, int arg, int child)
{
    int id = rx_tree_new(p);
    p->tree[id].kind = kind;
    p->tree[id].arg = arg;
    p->tree[id].child = child;
    return id;
}

static int rx_tree_list(RxParser *p, int kind, int *kids, int n)
{
    int id = rx_tree_new(p), i;
    RxTree *t = &p->tree[id];
    t->kind = kind;
    t->nkids = n;
    if (n) {
        t->kids = (int *)malloc((size_t)n * sizeof(int));
        for (i = 0; i < n; i++) t->kids[i] = kids[i];
    }
    return id;
}

static int rx_char_kind(int c)
{
    if (c == '(') return RX_TK_LPAREN;
    if (c == ')') return RX_TK_RPAREN;
    if (c == '|') return RX_TK_PIPE;
    if (c == '+') return RX_TK_PLUS;
    if (c == '?') return RX_TK_QMARK;
    return RX_TK_LBRACE;
}

static int rx_token(RxParser *p, RxTok *t)
{
    const unsigned char *s = p->src;
    int i = p->at, n = p->len, ere = p->ere, c;
    memset(t, 0, sizeof(*t));
    if (i >= n) { t->kind = RX_TK_END; return 1; }
    c = s[i];
    if (c == '\\') {
        if (i + 1 >= n) { p->err = RX_EESCAPE; return 0; }
        c = s[i + 1];
        if (c == 'w' || c == 'W' || c == 's' || c == 'S') {
            memset(t->bits, 0, 32);
            if (c == 'w' || c == 'W') {
                int x;
                for (x = 0; x < 256; x++)
                    if (rx_isword(x) == (c == 'w')) rx_set_bit(t->bits, x);
            } else {
                int x;
                for (x = 0; x < 256; x++)
                    if ((x == 32 || (x >= 9 && x <= 13)) == (c == 's')) rx_set_bit(t->bits, x);
            }
            t->kind = RX_TK_SET;
            t->size = 2;
            return 1;
        }
        if (c == '<' || c == '>' || c == 'b' || c == 'B' || c == '`' || c == '\'') {
            t->kind = RX_TK_AT;
            t->value = c;
            t->size = 2;
            return 1;
        }
        if (c >= '1' && c <= '9') {
            t->kind = RX_TK_BACK;
            t->value = c - '0';
            t->size = 2;
            return 1;
        }
        if (!ere && (c == '(' || c == ')' || c == '{' || c == '|' || c == '+' || c == '?')) {
            t->kind = rx_char_kind(c);
            t->value = c;
            t->size = 2;
            return 1;
        }
        t->kind = RX_TK_CHR;
        t->value = c;
        t->size = 2;
        return 1;
    }
    if (c == '[') {
        t->kind = RX_TK_LBRACK;
        t->size = 1;
        return 1;
    }
    if (c == '.') {
        rx_fill_all(t->bits);
        if (p->flags & RX_NEWLINE) rx_clear_bit(t->bits, 10);
        t->kind = RX_TK_SET;
        t->size = 1;
        return 1;
    }
    if (c == '*' || (ere && (c == '(' || c == ')' || c == '{' || c == '|' || c == '+' || c == '?'))) {
        t->kind = c == '*' ? RX_TK_STAR : rx_char_kind(c);
        t->value = c;
        t->size = 1;
        return 1;
    }
    if (c == '^' && (ere || i == 0 || p->head)) {
        t->kind = RX_TK_AT;
        t->value = '^';
        t->size = 1;
        return 1;
    }
    if (c == '$' && (ere || i + 1 == n ||
                     (i + 3 <= n && s[i + 1] == '\\' && (s[i + 2] == ')' || s[i + 2] == '|')))) {
        t->kind = RX_TK_AT;
        t->value = '$';
        t->size = 1;
        return 1;
    }
    t->kind = RX_TK_CHR;
    t->value = c;
    t->size = 1;
    return 1;
}

static void rx_fold(RxParser *p, unsigned char *bits)
{
    unsigned char mark[256], tmp[32];
    int c;
    if (!(p->flags & RX_ICASE)) return;
    memset(mark, 0, sizeof mark);
    memset(tmp, 0, 32);
    for (c = 0; c < 256; c++) if (rx_has(bits, c)) mark[rx_upper(c)] = 1;
    for (c = 0; c < 256; c++) if (mark[rx_upper(c)]) rx_set_bit(tmp, c);
    memcpy(bits, tmp, 32);
}

static int rx_element(RxParser *p, RxElem *e)
{
    int c, kind;
    if (p->at >= p->len) { p->err = RX_EBRACK; return 0; }
    c = p->src[p->at];
    kind = (p->at + 1 < p->len) ? p->src[p->at + 1] : 0;
    if (c == '[' && kind && (kind == ':' || kind == '.' || kind == '=')) {
        int j, end = -1, start = p->at + 2, nlen;
        for (j = start; j + 1 < p->len; j++)
            if (p->src[j] == kind && p->src[j + 1] == ']') { end = j; break; }
        if (end < 0) { p->err = RX_EBRACK; return 0; }
        nlen = end - start;
        p->at = end + 2;
        if (kind == ':') {
            const char *name = (const char *)(p->src + start);
            int code, x;
            if (p->flags & RX_ICASE &&
                (rx_name_eq(name, nlen, "upper") || rx_name_eq(name, nlen, "lower"))) {
                name = "alpha";
                nlen = 5;
            }
            code = rx_class_code(name, nlen);
            if (code < 0) { p->err = RX_ECTYPE; return 0; }
            e->is_set = 1;
            memset(e->bits, 0, 32);
            for (x = 0; x < 256; x++)
                if (rx_class_has(code, x)) rx_set_bit(e->bits, x);
            return 1;
        }
        if (nlen != 1) { p->err = RX_ECOLLATE; return 0; }
        if (kind == '.') {
            e->is_set = 0;
            e->ch = p->src[start];
        } else {
            e->is_set = 1;
            memset(e->bits, 0, 32);
            rx_set_bit(e->bits, p->src[start]);
        }
        return 1;
    }
    e->is_set = 0;
    e->ch = c;
    p->at++;
    return 1;
}

static int rx_bracket(RxParser *p, unsigned char *out)
{
    int first = 1, inverse, c;
    RxElem a, b;
    memset(out, 0, 32);
    inverse = (p->at < p->len && p->src[p->at] == '^');
    p->at += inverse;
    if (p->at >= p->len) { p->err = RX_BADPAT; return 0; }
    while (first || p->at >= p->len || p->src[p->at] != ']') {
        first = 0;
        if (!rx_element(p, &a)) return 0;
        if (p->at < p->len && p->src[p->at] == '-' &&
            (p->at + 1 >= p->len || p->src[p->at + 1] != ']')) {
            p->at++;
            if (!rx_element(p, &b)) return 0;
            if (a.is_set || b.is_set) { p->err = RX_ERANGE; return 0; }
            if (p->flags & RX_ICASE) {
                a.ch = rx_upper(a.ch);
                b.ch = rx_upper(b.ch);
            }
            if (a.ch > b.ch) { p->err = RX_ERANGE; return 0; }
            for (c = a.ch; c <= b.ch; c++) rx_set_bit(out, c);
        } else if (a.is_set) {
            for (c = 0; c < 32; c++) out[c] |= a.bits[c];
        } else {
            rx_set_bit(out, a.ch);
        }
    }
    p->at++;
    rx_fold(p, out);
    if (inverse) {
        for (c = 0; c < 32; c++) out[c] = (unsigned char)~out[c];
        if (p->flags & RX_NEWLINE) rx_clear_bit(out, 10);
    }
    return 1;
}

static int rx_startswith(RxParser *p, const char *s)
{
    int n = (int)strlen(s);
    return p->at + n <= p->len && memcmp(p->src + p->at, s, (size_t)n) == 0;
}

static void rx_number(RxParser *p, const char *close, int *out)
{
    int start = p->at, len, i, val = 0;
    while (p->at < p->len && p->src[p->at] != ',' && !rx_startswith(p, close)) p->at++;
    len = p->at - start;
    if (len == 0) {
        *out = (p->at < p->len) ? -1 : -2;
        return;
    }
    if (p->at >= p->len) { *out = -2; return; }
    for (i = 0; i < len; i++) {
        int c = p->src[start + i];
        if (c < '0' || c > '9') { *out = -2; return; }
        if (val < 1000000000) val = val * 10 + (c - '0');
    }
    *out = val;
}

static int rx_interval(RxParser *p, int *lowp, int *highp)
{
    const char *close = p->ere ? "}" : "\\}";
    int low, high;
    rx_number(p, close, &low);
    high = low;
    if (p->at < p->len && p->src[p->at] == ',' && low != -2) {
        p->at++;
        if (low < 0) low = 0;
        rx_number(p, close, &high);
    } else if (low == -1) {
        low = -2;
    }
    if (low == -2 || high == -2) {
        p->err = (p->at >= p->len) ? RX_EBRACE : RX_BADBR;
        return 0;
    }
    if (!rx_startswith(p, close) || (high >= 0 && high < low)) {
        p->err = RX_BADBR;
        return 0;
    }
    p->at += (int)strlen(close);
    {
        int mx = low > high ? low : high;
        if (mx > RX_DUP_MAX) { p->err = RX_ESIZE; return 0; }
    }
    *lowp = low;
    *highp = high;
    return 1;
}

static int rx_piece(RxParser *p, RxTok *t, int depth);
static int rx_branch(RxParser *p, int depth);

static int rx_alternatives(RxParser *p, int depth)
{
    int *out = 0, nout = 0, cap = 0;
    unsigned int before = p->done, done = 0;
    for (;;) {
        RxTok t;
        int br;
        p->head = 1;
        p->done = before;
        br = rx_branch(p, depth);
        if (p->err) { if (out) free(out); return -1; }
        if (nout >= cap) {
            cap = cap ? cap * 2 : 4;
            out = (int *)realloc(out, (size_t)cap * sizeof(int));
        }
        out[nout++] = br;
        done |= p->done;
        if (!rx_token(p, &t)) { if (out) free(out); return -1; }
        if (t.kind != RX_TK_PIPE) {
            int res;
            p->done = done;
            res = (nout == 1) ? out[0] : rx_tree_list(p, RX_T_ALT, out, nout);
            free(out);
            return res;
        }
        p->at += t.size;
    }
}

static int rx_branch(RxParser *p, int depth)
{
    int *out = 0, nout = 0, cap = 0;
    for (;;) {
        RxTok t;
        int piece;
        if (!rx_token(p, &t)) { if (out) free(out); return -1; }
        if (t.kind == RX_TK_END || t.kind == RX_TK_PIPE ||
            (t.kind == RX_TK_RPAREN && depth)) break;
        piece = rx_piece(p, &t, depth);
        if (p->err) { if (out) free(out); return -1; }
        if (nout >= cap) {
            cap = cap ? cap * 2 : 4;
            out = (int *)realloc(out, (size_t)cap * sizeof(int));
        }
        out[nout++] = piece;
        p->head = 0;
    }
    {
        int res;
        if (nout == 1) res = out[0];
        else res = rx_tree_list(p, RX_T_CAT, out, nout);
        if (out) free(out);
        return res;
    }
}

static int rx_piece(RxParser *p, RxTok *t, int depth)
{
    int kind = t->kind, value = t->value, tree;
    if (kind == RX_TK_STAR || kind == RX_TK_PLUS || kind == RX_TK_QMARK || kind == RX_TK_LBRACE) {
        if (p->ere || kind == RX_TK_LBRACE) { p->err = RX_BADRPT; return -1; }
        kind = RX_TK_CHR;
    }
    if (kind == RX_TK_RPAREN) {
        if (!p->ere) { p->err = RX_EPAREN; return -1; }
        kind = RX_TK_CHR;
    }
    p->at += t->size;
    if (kind == RX_TK_AT) {
        return rx_tree_single(p, RX_T_AT, value, -1);
    } else if (kind == RX_TK_LPAREN) {
        RxTok t2;
        int n = ++p->groups;
        int inner = rx_alternatives(p, depth + 1);
        if (p->err) return -1;
        if (!rx_token(p, &t2)) return -1;
        if (t2.kind != RX_TK_RPAREN) { p->err = RX_EPAREN; return -1; }
        p->at += t2.size;
        if (n < 32) p->done |= (1u << n);
        tree = rx_tree_single(p, RX_T_GROUP, n, inner);
    } else if (kind == RX_TK_BACK) {
        if (value >= 32 || !(p->done & (1u << value))) { p->err = RX_ESUBREG; return -1; }
        p->back = 1;
        tree = rx_tree_single(p, RX_T_BACK, value, -1);
    } else if (kind == RX_TK_LBRACK) {
        unsigned char bits[32];
        if (!rx_bracket(p, bits)) return -1;
        tree = rx_tree_single(p, RX_T_SET, 0, -1);
        memcpy(p->tree[tree].bits, bits, 32);
    } else if (kind == RX_TK_SET) {
        tree = rx_tree_single(p, RX_T_SET, 0, -1);
        memcpy(p->tree[tree].bits, t->bits, 32);
    } else {
        unsigned char bits[32];
        memset(bits, 0, 32);
        rx_set_bit(bits, value);
        rx_fold(p, bits);
        tree = rx_tree_single(p, RX_T_SET, 0, -1);
        memcpy(p->tree[tree].bits, bits, 32);
    }
    p->head = 0;
    for (;;) {
        RxTok t3;
        int low = 0, high = -1;
        if (!rx_token(p, &t3)) return -1;
        if (!(t3.kind == RX_TK_STAR || t3.kind == RX_TK_PLUS ||
              t3.kind == RX_TK_QMARK || t3.kind == RX_TK_LBRACE)) break;
        p->at += t3.size;
        if (t3.kind == RX_TK_STAR) { low = 0; high = -1; }
        else if (t3.kind == RX_TK_PLUS) { low = 1; high = -1; }
        else if (t3.kind == RX_TK_QMARK) { low = 0; high = 1; }
        else if (!rx_interval(p, &low, &high)) return -1;
        tree = rx_tree_single(p, RX_T_REP, low, tree);
        p->tree[tree].high = high;
        if (!p->ere) {
            RxTok t4;
            if (!rx_token(p, &t4)) return -1;
            if (t4.kind == RX_TK_STAR || t4.kind == RX_TK_LBRACE) {
                p->err = RX_BADRPT;
                return -1;
            }
        }
    }
    return tree;
}

/* ---- automaton ---- */

static int rx_add_node(RxProg *prog, int kind, int a, int b, int c, const unsigned char *bits)
{
    RxNode *n;
    if (prog->nnodes >= RX_STATES_MAX) { prog->err = RX_ESPACE; return -1; }
    if (prog->nnodes >= prog->cnodes) {
        int cap = prog->cnodes ? prog->cnodes * 2 : 64;
        prog->nodes = (RxNode *)realloc(prog->nodes, (size_t)cap * sizeof(RxNode));
        prog->cnodes = cap;
    }
    n = &prog->nodes[prog->nnodes];
    memset(n, 0, sizeof(RxNode));
    n->kind = kind;
    n->a = a;
    n->b = b;
    n->c = c;
    if (bits) memcpy(n->bits, bits, 32);
    return prog->nnodes++;
}

static int rx_build_node(RxProg *prog, RxParser *p, int ti, int after, int back)
{
    RxTree *t = &p->tree[ti];
    int kind = t->kind;
    if (kind == RX_T_SET) {
        return rx_add_node(prog, RX_N_SET, after, 0, 0, t->bits);
    }
    if (kind == RX_T_AT) {
        prog->context = 1;
        return rx_add_node(prog, RX_N_AT, t->arg, after, 0, 0);
    }
    if (kind == RX_T_BACK) {
        return rx_add_node(prog, RX_N_BACK, t->arg, after, 0, 0);
    }
    if (kind == RX_T_CAT) {
        int k;
        if (back) {
            for (k = 0; k < t->nkids; k++) {
                after = rx_build_node(prog, p, t->kids[k], after, back);
                if (prog->err) return -1;
            }
        } else {
            for (k = t->nkids - 1; k >= 0; k--) {
                after = rx_build_node(prog, p, t->kids[k], after, back);
                if (prog->err) return -1;
            }
        }
        return after;
    }
    if (kind == RX_T_ALT) {
        int *ways, k, n;
        ways = (int *)malloc((size_t)t->nkids * sizeof(int));
        for (k = 0; k < t->nkids; k++) {
            ways[k] = rx_build_node(prog, p, t->kids[k], after, back);
            if (prog->err) { free(ways); return -1; }
        }
        n = ways[t->nkids - 1];
        for (k = t->nkids - 2; k >= 0; k--) {
            n = rx_add_node(prog, RX_N_SPLIT, ways[k], n, 0, 0);
            if (prog->err) { free(ways); return -1; }
        }
        free(ways);
        return n;
    }
    if (kind == RX_T_GROUP) {
        int mark_end = rx_add_node(prog, RX_N_MARK, 2 * t->arg + 1, after, 0, 0);
        int inner;
        if (prog->err) return -1;
        inner = rx_build_node(prog, p, t->child, mark_end, back);
        if (prog->err) return -1;
        return rx_add_node(prog, RX_N_MARK, 2 * t->arg, inner, 0, 0);
    }
    {
        int slot = prog->slots;
        int low = t->arg, high = t->high, k;
        prog->slots += 2;
        if (high < 0) {
            int again = rx_add_node(prog, RX_N_SPLIT, 0, after, 0, 0);
            int turn, inner, body;
            if (prog->err) return -1;
            turn = rx_add_node(prog, RX_N_TURN, slot, again, after, 0);
            if (prog->err) return -1;
            inner = rx_build_node(prog, p, t->child, turn, back);
            if (prog->err) return -1;
            body = rx_add_node(prog, RX_N_MARK, slot, inner, 0, 0);
            if (prog->err) return -1;
            prog->nodes[again].a = body;
            after = again;
        } else {
            int end = after;
            for (k = 0; k < high - low; k++) {
                int turn = rx_add_node(prog, RX_N_TURN, slot, after, end, 0);
                int inner, body;
                if (prog->err) return -1;
                inner = rx_build_node(prog, p, t->child, turn, back);
                if (prog->err) return -1;
                body = rx_add_node(prog, RX_N_MARK, slot, inner, 0, 0);
                if (prog->err) return -1;
                after = rx_add_node(prog, RX_N_SPLIT, body, end, 0, 0);
                if (prog->err) return -1;
            }
        }
        for (k = 0; k < low; k++) {
            int tail = after;
            if (k == 0) {
                tail = rx_add_node(prog, RX_N_FIRST, slot, 0, after, 0);
                if (prog->err) return -1;
            }
            after = rx_build_node(prog, p, t->child, tail, back);
            if (prog->err) return -1;
        }
        if (low == 0) {
            after = rx_add_node(prog, RX_N_FIRST, slot, -1, after, 0);
            if (prog->err) return -1;
        }
        return after;
    }
}

static void rx_free_parser(RxParser *p)
{
    int i;
    if (p->tree) {
        for (i = 0; i < p->ntree; i++)
            if (p->tree[i].kids) free(p->tree[i].kids);
        free(p->tree);
    }
    p->tree = 0;
    p->ntree = 0;
    p->ctree = 0;
}

static int rx_parse(const unsigned char *src, int len, int flags, RxProg *prog)
{
    RxParser p;
    int root, err;
    memset(&p, 0, sizeof p);
    p.src = src;
    p.len = len;
    p.flags = flags;
    p.ere = (flags & RX_EXTENDED) != 0;
    root = rx_alternatives(&p, 0);
    if (p.err) { err = p.err; rx_free_parser(&p); return err; }
    prog->flags = flags;
    prog->groups = p.groups;
    prog->back = p.back;
    prog->context = 0;
    prog->slots = 2 * p.groups + 2;
    prog->first = -1;
    prog->last = -1;
    prog->err = 0;
    if (rx_add_node(prog, RX_N_END, 0, 0, 0, 0) < 0) { rx_free_parser(&p); return prog->err; }
    prog->first = rx_build_node(prog, &p, root, 0, 0);
    err = prog->err;
    rx_free_parser(&p);
    return err;
}

/* ---- matching ---- */

static int rx_holds(RxProg *prog, int kind, int before, int after, int eflags)
{
    if (kind == '^') {
        if (before < 0) return !(eflags & RX_NOTBOL);
        return before == 10 && (prog->flags & RX_NEWLINE) != 0;
    }
    if (kind == '$') {
        if (after < 0) return !(eflags & RX_NOTEOL);
        return after == 10 && (prog->flags & RX_NEWLINE) != 0;
    }
    if (kind == '`') return before < 0;
    if (kind == '\'') return after < 0;
    {
        int a = before >= 0 && rx_isword(before);
        int b = after >= 0 && rx_isword(after);
        if (kind == '<') return b && !a;
        if (kind == '>') return a && !b;
        if (kind == 'b') return a != b;
        return a == b;
    }
}

static void rx_push(unsigned char *seen, int *todo, int *top, int x)
{
    if (!seen[x]) {
        seen[x] = 1;
        todo[(*top)++] = x;
    }
}

static void rx_step(RxProg *prog, const unsigned char *cur, int c, int side, int eflags,
                     unsigned char *out, int *ends, int back)
{
    int before, after, top = 0, k;
    unsigned char *seen = (unsigned char *)calloc((size_t)prog->nnodes, 1);
    int *todo = (int *)malloc((size_t)prog->nnodes * sizeof(int));
    memset(out, 0, (size_t)prog->nnodes);
    *ends = 0;
    if (prog->context) {
        if (side < 0) {
        } else if (rx_isword(side)) {
            side = 95;
        } else if (side == 10) {
            side = 10;
        } else {
            side = 32;
        }
    } else {
        side = 0;
        eflags = 0;
    }
    if (back) {
        before = c < 0 ? -1 : c;
        after = side;
    } else {
        before = side;
        after = c < 0 ? -1 : c;
    }
    for (k = 0; k < prog->nnodes; k++)
        if (cur[k]) rx_push(seen, todo, &top, k);
    while (top > 0) {
        RxNode *node = &prog->nodes[todo[--top]];
        switch (node->kind) {
        case RX_N_SET:
            if (c >= 0 && c < 256 && rx_has(node->bits, c))
                out[node->a] = 1;
            break;
        case RX_N_END:
            *ends = 1;
            break;
        case RX_N_AT:
            if (rx_holds(prog, node->a, before, after, eflags))
                rx_push(seen, todo, &top, node->b);
            break;
        case RX_N_SPLIT:
            rx_push(seen, todo, &top, node->a);
            rx_push(seen, todo, &top, node->b);
            break;
        case RX_N_TURN:
            rx_push(seen, todo, &top, node->b);
            rx_push(seen, todo, &top, node->c);
            break;
        case RX_N_FIRST:
            rx_push(seen, todo, &top, node->c);
            break;
        default:
            rx_push(seen, todo, &top, node->b);
            break;
        }
    }
    if (back) out[prog->last] = 1;
    free(seen);
    free(todo);
}

static int rx_longest(RxProg *prog, const unsigned char *text, int start, int stop,
                       int eflags, int *out_i)
{
    unsigned char *cur = (unsigned char *)calloc((size_t)prog->nnodes, 1);
    unsigned char *nxt = (unsigned char *)calloc((size_t)prog->nnodes, 1);
    int side = start > 0 ? text[start - 1] : -1;
    int i = start, end = -1, active = 1, ends, c, any, k;
    cur[prog->first] = 1;
    while (active) {
        c = i < stop ? text[i] : -1;
        rx_step(prog, cur, c, side, eflags, nxt, &ends, 0);
        if (ends) end = i;
        i++;
        any = 0;
        for (k = 0; k < prog->nnodes; k++) if (nxt[k]) { any = 1; break; }
        {
            unsigned char *tmp = cur;
            cur = nxt;
            nxt = tmp;
        }
        active = any;
        side = c < 0 ? -1 : c;
    }
    free(cur);
    free(nxt);
    *out_i = i;
    return end;
}

static int *rx_copy_slots(const int *src, int n)
{
    int *d = (int *)malloc((size_t)n * sizeof(int));
    if (n) memcpy(d, src, (size_t)n * sizeof(int));
    return d;
}

static int *rx_walk(RxProg *prog, const unsigned char *text, int stop,
                     int eflags, int start, int want)
{
    RxTask *stack;
    int cap = 16, top = 0;
    unsigned char *seen = 0;
    int *slots, *best = 0;
    int n, i;
    slots = (int *)malloc((size_t)prog->slots * sizeof(int));
    memset(slots, 0xff, (size_t)prog->slots * sizeof(int));
    stack = (RxTask *)malloc((size_t)cap * sizeof(RxTask));
    stack[top].n = prog->first;
    stack[top].i = start;
    stack[top].slots = slots;
    top++;
    if (!prog->back)
        seen = (unsigned char *)calloc((size_t)prog->nnodes * (size_t)(stop + 1), 1);
    while (top > 0) {
        RxTask task = stack[--top];
        n = task.n;
        i = task.i;
        slots = task.slots;
        for (;;) {
            RxNode *node = &prog->nodes[n];
            int kind = node->kind;
            if (kind == RX_N_SET) {
                if (i >= stop || !rx_has(node->bits, text[i])) break;
                n = node->a;
                i++;
                continue;
            }
            if (kind == RX_N_END) {
                if (want < 0) {
                    if (!best || i > best[1]) {
                        if (!best) best = (int *)malloc((size_t)prog->slots * sizeof(int));
                        memcpy(best, slots, (size_t)prog->slots * sizeof(int));
                        best[1] = i;
                        if (i == stop) {
                            int k;
                            free(slots);
                            for (k = 0; k < top; k++) free(stack[k].slots);
                            free(stack);
                            if (seen) free(seen);
                            return best;
                        }
                    }
                } else if (i == want) {
                    int k;
                    for (k = 0; k < top; k++) free(stack[k].slots);
                    free(stack);
                    if (seen) free(seen);
                    return slots;
                }
                break;
            }
            if (seen && kind == RX_N_SPLIT) {
                size_t idx = (size_t)n * (size_t)(stop + 1) + (size_t)i;
                if (seen[idx]) break;
                seen[idx] = 1;
            }
            if (kind == RX_N_SPLIT) {
                int *copy = rx_copy_slots(slots, prog->slots);
                if (top >= cap) {
                    cap *= 2;
                    stack = (RxTask *)realloc(stack, (size_t)cap * sizeof(RxTask));
                }
                stack[top].n = node->b;
                stack[top].i = i;
                stack[top].slots = copy;
                top++;
                n = node->a;
                continue;
            }
            if (kind == RX_N_MARK) {
                slots[node->a] = i;
                n = node->b;
                continue;
            }
            if (kind == RX_N_FIRST) {
                slots[node->a + 1] = node->b;
                n = node->c;
                continue;
            }
            if (kind == RX_N_TURN) {
                int s = node->a;
                if (slots[s] != i) {
                    slots[s + 1] = 0;
                    n = node->b;
                    continue;
                }
                if (slots[s + 1] < 0) {
                    n = node->c;
                    continue;
                }
                break;
            }
            if (kind == RX_N_AT) {
                int before = i > 0 ? text[i - 1] : -1;
                int after = i < stop ? text[i] : -1;
                if (!rx_holds(prog, node->a, before, after, eflags)) break;
                n = node->b;
                continue;
            }
            {
                int g = node->a;
                int a = slots[2 * g], b = slots[2 * g + 1];
                if (a < 0 || b < 0 || i + (b - a) > stop) break;
                if (memcmp(text + i, text + a, (size_t)(b - a)) != 0) break;
                i += b - a;
                n = node->b;
                continue;
            }
        }
        free(slots);
    }
    free(stack);
    if (seen) free(seen);
    if (best) return best;
    return 0;
}

static int rx_search(RxProg *prog, const unsigned char *text, int stop, int begin,
                      int eflags, int want_groups, int *pairs, int *npairs)
{
    int start, end, i, g;
    if (begin < 0) begin = 0;
    if (begin > stop) return RX_NOMATCH;
    for (start = begin; start <= stop; start++) {
        if (prog->back) {
            int *slots = rx_walk(prog, text, stop, eflags, start, -1);
            if (!slots) continue;
            end = slots[1];
            if (!want_groups || prog->groups == 0) {
                pairs[0] = start;
                pairs[1] = end;
                *npairs = 1;
                free(slots);
                return 0;
            }
            pairs[0] = start;
            pairs[1] = end;
            for (g = 1; g <= prog->groups; g++) {
                pairs[2 * g] = slots[2 * g];
                pairs[2 * g + 1] = slots[2 * g + 1];
            }
            *npairs = prog->groups + 1;
            free(slots);
            return 0;
        } else {
            int *slots;
            end = rx_longest(prog, text, start, stop, eflags, &i);
            if (end < 0) continue;
            if (!want_groups || prog->groups == 0) {
                pairs[0] = start;
                pairs[1] = end;
                *npairs = 1;
                return 0;
            }
            slots = rx_walk(prog, text, stop, eflags, start, end);
            if (!slots) continue;
            pairs[0] = start;
            pairs[1] = end;
            for (g = 1; g <= prog->groups; g++) {
                pairs[2 * g] = slots[2 * g];
                pairs[2 * g + 1] = slots[2 * g + 1];
            }
            *npairs = prog->groups + 1;
            free(slots);
            return 0;
        }
    }
    return RX_NOMATCH;
}

/* ---- the C interface ---- */

static RxEntry *rx_entries = 0;
static unsigned long rx_last_id = 0;

static RxProg *rx_find(unsigned long id)
{
    RxEntry *e;
    for (e = rx_entries; e; e = e->next)
        if (e->id == id) return e->prog;
    return 0;
}

__attribute__((weak)) int regcomp(void *preg, const char *pattern, int cflags)
{
    RxProg *prog;
    RxEntry *e;
    int err;
    unsigned long id, groups;
    prog = (RxProg *)calloc(1, sizeof(RxProg));
    err = rx_parse((const unsigned char *)pattern, (int)strlen(pattern), cflags, prog);
    if (err) {
        if (prog->nodes) free(prog->nodes);
        free(prog);
        return err;
    }
    id = ++rx_last_id;
    e = (RxEntry *)malloc(sizeof(RxEntry));
    e->id = id;
    e->prog = prog;
    e->next = rx_entries;
    rx_entries = e;
    memcpy(preg, &id, 8);
    groups = (unsigned long)prog->groups;
    memcpy((char *)preg + 48, &groups, 8);
    return 0;
}

__attribute__((weak)) void regfree(void *preg)
{
    unsigned long id;
    RxEntry **pp = &rx_entries;
    memcpy(&id, preg, 8);
    while (*pp) {
        if ((*pp)->id == id) {
            RxEntry *e = *pp;
            *pp = e->next;
            if (e->prog->nodes) free(e->prog->nodes);
            free(e->prog);
            free(e);
            break;
        }
        pp = &(*pp)->next;
    }
    id = 0;
    memcpy(preg, &id, 8);
}

typedef struct { int rm_so, rm_eo; } RxMatch;

__attribute__((weak)) int regexec(const void *preg, const char *str, unsigned long nmatch, void *pmatch, int eflags)
{
    RxProg *prog;
    RxMatch *pm = (RxMatch *)pmatch;
    unsigned long id;
    int stop, begin = 0, nfound = 0, rc;
    int *pairs;
    memcpy(&id, preg, 8);
    prog = rx_find(id);
    if (!prog) {
        fprintf((void *)3, "regexec: this regex_t has no expression: not compiled, or freed (UB)\n");
        exit(1);
    }
    if (prog->flags & RX_NOSUB) nmatch = 0;
    if (eflags & RX_STARTEND) {
        if (pmatch) {
            begin = pm[0].rm_so;
            stop = pm[0].rm_eo;
        } else {
            begin = 0;
            stop = (int)strlen(str);
        }
    } else {
        begin = 0;
        stop = (int)strlen(str);
    }
    pairs = (int *)malloc((size_t)(2 * (prog->groups + 1)) * sizeof(int));
    rc = rx_search(prog, (const unsigned char *)str, stop, begin, eflags,
                    nmatch > 1, pairs, &nfound);
    if (rc == 0 && nmatch) {
        unsigned long k;
        for (k = 0; k < nmatch; k++) {
            if (k < (unsigned long)nfound) {
                pm[k].rm_so = pairs[2 * k];
                pm[k].rm_eo = pairs[2 * k + 1];
            } else {
                pm[k].rm_so = -1;
                pm[k].rm_eo = -1;
            }
        }
    }
    free(pairs);
    return rc;
}

__attribute__((weak)) unsigned long regerror(int code, const void *preg, char *buf, unsigned long size)
{
    const char *msg = (code >= 0 && code <= 16) ? rx_messages[code] : "Unknown error";
    unsigned long n = (unsigned long)strlen(msg) + 1;
    (void)preg;
    if (size) {
        if (n <= size) memcpy(buf, msg, n);
        else {
            memcpy(buf, msg, size - 1);
            buf[size - 1] = 0;
        }
    }
    return n;
}

/* ---------------------------------------------------------------- more C/POSIX bits */

/* glibc text for every Linux errno; the table lives here, in the C library,
   so strerror does not need the host (and works in a browser without node). */
__attribute__((weak)) char *strerror(int errnum)
{
    static const char *const msgs[] = {
        "Success",
        "Operation not permitted",
        "No such file or directory",
        "No such process",
        "Interrupted system call",
        "Input/output error",
        "No such device or address",
        "Argument list too long",
        "Exec format error",
        "Bad file descriptor",
        "No child processes",
        "Resource temporarily unavailable",
        "Cannot allocate memory",
        "Permission denied",
        "Bad address",
        "Block device required",
        "Device or resource busy",
        "File exists",
        "Invalid cross-device link",
        "No such device",
        "Not a directory",
        "Is a directory",
        "Invalid argument",
        "Too many open files in system",
        "Too many open files",
        "Inappropriate ioctl for device",
        "Text file busy",
        "File too large",
        "No space left on device",
        "Illegal seek",
        "Read-only file system",
        "Too many links",
        "Broken pipe",
        "Numerical argument out of domain",
        "Numerical result out of range",
        "Resource deadlock avoided",
        "File name too long",
        "No locks available",
        "Function not implemented",
        "Directory not empty",
        "Too many levels of symbolic links",
        "Unknown error 41",
        "No message of desired type",
        "Identifier removed",
        "Channel number out of range",
        "Level 2 not synchronized",
        "Level 3 halted",
        "Level 3 reset",
        "Link number out of range",
        "Protocol driver not attached",
        "No CSI structure available",
        "Level 2 halted",
        "Invalid exchange",
        "Invalid request descriptor",
        "Exchange full",
        "No anode",
        "Invalid request code",
        "Invalid slot",
        "Unknown error 58",
        "Bad font file format",
        "Device not a stream",
        "No data available",
        "Timer expired",
        "Out of streams resources",
        "Machine is not on the network",
        "Package not installed",
        "Object is remote",
        "Link has been severed",
        "Advertise error",
        "Srmount error",
        "Communication error on send",
        "Protocol error",
        "Multihop attempted",
        "RFS specific error",
        "Bad message",
        "Value too large for defined data type",
        "Name not unique on network",
        "File descriptor in bad state",
        "Remote address changed",
        "Can not access a needed shared library",
        "Accessing a corrupted shared library",
        ".lib section in a.out corrupted",
        "Attempting to link in too many shared libraries",
        "Cannot exec a shared library directly",
        "Invalid or incomplete multibyte or wide character",
        "Interrupted system call should be restarted",
        "Streams pipe error",
        "Too many users",
        "Socket operation on non-socket",
        "Destination address required",
        "Message too long",
        "Protocol wrong type for socket",
        "Protocol not available",
        "Protocol not supported",
        "Socket type not supported",
        "Operation not supported",
        "Protocol family not supported",
        "Address family not supported by protocol",
        "Address already in use",
        "Cannot assign requested address",
        "Network is down",
        "Network is unreachable",
        "Network dropped connection on reset",
        "Software caused connection abort",
        "Connection reset by peer",
        "No buffer space available",
        "Transport endpoint is already connected",
        "Transport endpoint is not connected",
        "Cannot send after transport endpoint shutdown",
        "Too many references: cannot splice",
        "Connection timed out",
        "Connection refused",
        "Host is down",
        "No route to host",
        "Operation already in progress",
        "Operation now in progress",
        "Stale file handle",
        "Structure needs cleaning",
        "Not a XENIX named type file",
        "No XENIX semaphores available",
        "Is a named type file",
        "Remote I/O error",
        "Disk quota exceeded",
        "No medium found",
        "Wrong medium type",
        "Operation canceled",
        "Required key not available",
        "Key has expired",
        "Key has been revoked",
        "Key was rejected by service",
        "Owner died",
        "State not recoverable",
        "Operation not possible due to RF-kill",
        "Memory page has hardware error"
    };
    static char unknown[48];
    if (errnum >= 0 && errnum < (int)(sizeof(msgs) / sizeof(msgs[0])))
        return (char *)msgs[errnum];
    static const char pfx[] = "Unknown error ";
    int i = 0;
    while (pfx[i]) { unknown[i] = pfx[i]; i++; }
    unsigned v = errnum < 0 ? (unsigned)(-errnum) : (unsigned)errnum;
    if (errnum < 0) unknown[i++] = '-';
    char d[16]; int n = 0;
    do { d[n++] = (char)('0' + v % 10); v /= 10; } while (v);
    while (n && i < (int)sizeof(unknown) - 1) unknown[i++] = d[--n];
    unknown[i] = 0;
    return unknown;
}

/* Same names as glibc for the classic signals; the pointer is to static data
   and must not be freed, as in POSIX. */
__attribute__((weak)) char *strsignal(int sig)
{
    static const char *const names[] = {
        "Unknown signal 0", "Hangup", "Interrupt", "Quit", "Illegal instruction",
        "Trace/breakpoint trap", "Aborted", "Bus error", "Floating point exception",
        "Killed", "User defined signal 1", "Segmentation fault",
        "User defined signal 2", "Broken pipe", "Alarm clock", "Terminated",
        "Stack fault", "Child exited", "Continued", "Stopped (signal)", "Stopped",
        "Stopped (tty input)", "Stopped (tty output)", "Urgent I/O condition",
        "CPU time limit exceeded", "File size limit exceeded", "Virtual timer expired",
        "Profiling timer expired", "Window changed", "I/O possible", "Power failure",
        "Bad system call"
    };
    if (sig >= 0 && sig < (int)(sizeof(names) / sizeof(names[0])))
        return (char *)names[sig];
    return (char *)"Unknown signal";
}

__attribute__((weak)) void perror(const char *s)
{
    int e = *__errno_location();
    char *msg = strerror(e);
    if (s && *s) fprintf((void *)3, "%s: %s\n", s, msg);
    else fprintf((void *)3, "%s\n", msg);
}

static int lower_ascii(int c)
{
    return (c >= 'A' && c <= 'Z') ? c + ('a' - 'A') : c;
}

__attribute__((weak)) int strcasecmp(const char *a, const char *b)
{
    const unsigned char *x = (const unsigned char *)a, *y = (const unsigned char *)b;
    while (*x && lower_ascii(*x) == lower_ascii(*y)) { x++; y++; }
    return lower_ascii(*x) - lower_ascii(*y);
}

__attribute__((weak)) int strncasecmp(const char *a, const char *b, size_t n)
{
    const unsigned char *x = (const unsigned char *)a, *y = (const unsigned char *)b;
    while (n && *x && lower_ascii(*x) == lower_ascii(*y)) { x++; y++; n--; }
    if (!n) return 0;
    return lower_ascii(*x) - lower_ascii(*y);
}

int __wasmgen_popen(const char *cmd, const char *mode);
int __wasmgen_pclose(int fd);

__attribute__((weak)) void *popen(const char *cmd, const char *mode)
{
    int fd = __wasmgen_popen(cmd, mode);
    if (fd < 0) return 0;
    return fdopen(fd, mode);
}

__attribute__((weak)) int pclose(void *f)
{
    int fd;
    if (!f) return -1;
    fflush(f);
    fd = fileno(f);
    if (fd < 0) return -1;
    {
        int idx = (int)(long)f - 4;
        if (idx >= 0 && idx < NFILE) {
            wfiles[idx].fd = 0;
            wfiles[idx].wlen = 0;
            wfiles[idx].rpos = wfiles[idx].rlen = 0;
        }
    }
    return __wasmgen_pclose(fd);
}
