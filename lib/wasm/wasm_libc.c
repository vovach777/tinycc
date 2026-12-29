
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

typedef __builtin_va_list va_list;
#define va_start(ap, last) __builtin_va_start((ap), last)
#define va_arg(ap, type) __builtin_va_arg((ap), type)
#define va_end(ap) __builtin_va_end((ap))
#define va_copy(d, s) __builtin_va_copy((d), (s))

/* ---------------------------------------------------------------- memory */
void *memcpy(void *d, const void *s, size_t n)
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

void *memmove(void *d, const void *s, size_t n)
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

void *memset(void *d, int c, size_t n)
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

int memcmp(const void *a, const void *b, size_t n)
{
    const unsigned char *x = (const unsigned char *)a, *y = (const unsigned char *)b;
    while (n--) {
        if (*x != *y) return (int)*x - (int)*y;
        x++; y++;
    }
    return 0;
}

void *memchr(const void *s, int c, size_t n)
{
    const unsigned char *p = (const unsigned char *)s;
    unsigned char b = (unsigned char)c;
    while (n--) { if (*p == b) return (void *)p; p++; }
    return 0;
}

/* ---------------------------------------------------------------- strings */
size_t strlen(const char *s)
{
    const char *p = s;
    while (*p) p++;
    return (size_t)(p - s);
}

char *strcpy(char *d, const char *s)
{
    char *r = d;
    while ((*d++ = *s++) != 0) ;
    return r;
}

char *strncpy(char *d, const char *s, size_t n)
{
    size_t i = 0;
    while (i < n && s[i]) { d[i] = s[i]; i++; }
    while (i < n) d[i++] = 0;
    return d;
}

char *strcat(char *d, const char *s)
{
    char *r = d;
    while (*d) d++;
    while ((*d++ = *s++) != 0) ;
    return r;
}

char *strncat(char *d, const char *s, size_t n)
{
    char *r = d;
    while (*d) d++;
    while (n-- && *s) *d++ = *s++;
    *d = 0;
    return r;
}

int strcmp(const char *a, const char *b)
{
    while (*a && *a == *b) { a++; b++; }
    return (int)(unsigned char)*a - (int)(unsigned char)*b;
}

int strncmp(const char *a, const char *b, size_t n)
{
    while (n && *a && *a == *b) { a++; b++; n--; }
    if (!n) return 0;
    return (int)(unsigned char)*a - (int)(unsigned char)*b;
}

char *strchr(const char *s, int c)
{
    char ch = (char)c;
    for (;; s++) {
        if (*s == ch) return (char *)s;
        if (!*s) return 0;
    }
}

char *strrchr(const char *s, int c)
{
    const char *last = 0;
    char ch = (char)c;
    for (;; s++) {
        if (*s == ch) last = s;
        if (!*s) return (char *)last;
    }
}

char *strstr(const char *h, const char *n)
{
    size_t nl = strlen(n);
    if (!nl) return (char *)h;
    while (*h) {
        if (*h == *n && strncmp(h, n, nl) == 0) return (char *)h;
        h++;
    }
    return 0;
}

size_t strspn(const char *s, const char *a)
{
    size_t n = 0;
    while (s[n] && strchr(a, s[n])) n++;
    return n;
}

size_t strcspn(const char *s, const char *a)
{
    size_t n = 0;
    while (s[n] && !strchr(a, s[n])) n++;
    return n;
}

char *strpbrk(const char *s, const char *a)
{
    while (*s) { if (strchr(a, *s)) return (char *)s; s++; }
    return 0;
}

char *strtok_r(char *s, const char *delim, char **save)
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
char *strtok(char *s, const char *delim)
{
    return strtok_r(s, delim, &strtok_save);
}

/* ---------------------------------------------------------------- ctype */
int isdigit(int c) { return c >= '0' && c <= '9'; }
int isalpha(int c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); }
int isalnum(int c) { return isalpha(c) || isdigit(c); }
int isspace(int c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v'; }
int isupper(int c) { return c >= 'A' && c <= 'Z'; }
int islower(int c) { return c >= 'a' && c <= 'z'; }
int isprint(int c) { return c >= 32 && c <= 126; }
int isgraph(int c) { return c > 32 && c < 127; }
int ispunct(int c) { return isgraph(c) && !isalnum(c); }
int iscntrl(int c) { return (c >= 0 && c < 32) || c == 127; }
int isxdigit(int c) { return isdigit(c) || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'); }
int tolower(int c) { return (c >= 'A' && c <= 'Z') ? c + 32 : c; }
int toupper(int c) { return (c >= 'a' && c <= 'z') ? c - 32 : c; }
int abs(int x) { return x < 0 ? -x : x; }
long labs(long x) { return x < 0 ? -x : x; }
long long llabs(long long x) { return x < 0 ? -x : x; }

/* ---------------------------------------------------------------- malloc */
#define HEAP_SIZE (64UL * 1024UL * 1024UL)
static unsigned char wasm_heap[HEAP_SIZE];

typedef struct Hdr {
    size_t size;          /* payload bytes */
    struct Hdr *next;
    int free;
    int pad;
} Hdr;

static Hdr *heap_head;
static int heap_ready;

static void heap_init(void)
{
    heap_head = (Hdr *)wasm_heap;
    heap_head->size = HEAP_SIZE - sizeof(Hdr);
    heap_head->next = 0;
    heap_head->free = 1;
    heap_head->pad = 0;
    heap_ready = 1;
}

void *malloc(size_t n)
{
    Hdr *h, *best = 0;
    size_t need;
    if (!heap_ready) heap_init();
    n = (n + 15UL) & ~15UL;
    if (n == 0) n = 16;
    for (h = heap_head; h; h = h->next)
        if (h->free && h->size >= n) { best = h; break; }
    if (!best) return 0;
    need = n + sizeof(Hdr);
    if (best->size >= n + sizeof(Hdr) + 16) {
        Hdr *nh = (Hdr *)((unsigned char *)(best + 1) + n);
        nh->size = best->size - n - sizeof(Hdr);
        nh->next = best->next;
        nh->free = 1;
        nh->pad = 0;
        best->next = nh;
        best->size = n;
    }
    best->free = 0;
    return (void *)(best + 1);
}

void free(void *p)
{
    Hdr *h = ((Hdr *)p) - 1;
    Hdr *q;
    if (!p) return;
    h->free = 1;
    q = heap_head;
    while (q && q->next) {
        if (q->free && q->next->free &&
            (unsigned char *)(q + 1) + q->size == (unsigned char *)q->next) {
            q->size += sizeof(Hdr) + q->next->size;
            q->next = q->next->next;
        } else {
            q = q->next;
        }
    }
}

void *calloc(size_t n, size_t m)
{
    size_t total = n * m;
    void *p = malloc(total);
    if (p) memset(p, 0, total);
    return p;
}

void *realloc(void *p, size_t n)
{
    Hdr *h;
    void *q;
    if (!p) return malloc(n);
    if (!n) { free(p); return 0; }
    h = ((Hdr *)p) - 1;
    if (h->size >= n) return p;
    q = malloc(n);
    if (!q) return 0;
    memcpy(q, p, h->size);
    free(p);
    return q;
}

void *aligned_alloc(size_t align, size_t n)
{
    unsigned char *p, *a;
    if (align < sizeof(void *)) align = sizeof(void *);
    p = (unsigned char *)malloc(n + align + sizeof(void *));
    if (!p) return 0;
    a = (unsigned char *)(((unsigned long)(p + sizeof(void *)) + align - 1) & ~(align - 1));
    ((void **)a)[-1] = p;
    return a;
}

void *memalign(size_t align, size_t n) { return aligned_alloc(align, n); }

int posix_memalign(void **out, size_t align, size_t n)
{
    void *p = aligned_alloc(align, n);
    if (!p) return 12;
    *out = p;
    return 0;
}

void aligned_free(void *p) { if (p) free(((void **)p)[-1]); }

char *strdup(const char *s)
{
    size_t n = strlen(s) + 1;
    char *p = (char *)malloc(n);
    if (p) memcpy(p, s, n);
    return p;
}

char *strndup(const char *s, size_t n)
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

unsigned long long strtoull(const char *s, char **end, int base)
{
    const char *p = s, *start;
    unsigned long long v = 0;
    int neg = 0, any = 0, d;
    while (isspace((unsigned char)*p)) p++;
    if (*p == '+' || *p == '-') { neg = *p == '-'; p++; }
    if ((base == 0 || base == 16) && p[0] == '0' && (p[1] == 'x' || p[1] == 'X')) {
        p += 2; base = 16;
    } else if (base == 0 && p[0] == '0') {
        base = 8;
    } else if (base == 0) {
        base = 10;
    }
    start = p;
    for (;;) {
        d = digit_val((unsigned char)*p);
        if (d >= base) break;
        v = v * (unsigned long long)base + (unsigned long long)d;
        p++; any = 1;
    }
    if (end) *end = (char *)(any ? p : s);
    return neg ? -v : v;
}

long long strtoll(const char *s, char **end, int base)
{
    return (long long)strtoull(s, end, base);
}

unsigned long strtoul(const char *s, char **end, int base)
{
    return (unsigned long)strtoull(s, end, base);
}

long strtol(const char *s, char **end, int base)
{
    return (long)strtoull(s, end, base);
}

int atoi(const char *s) { return (int)strtoll(s, 0, 10); }
long atol(const char *s) { return (long)strtoll(s, 0, 10); }
long long atoll(const char *s) { return strtoll(s, 0, 10); }

/* simple qsort/bsearch */
void qsort(void *base, size_t n, size_t sz, int (*cmp)(const void *, const void *))
{
    unsigned char *a = (unsigned char *)base;
    size_t i, j;
    unsigned char *tmp = (unsigned char *)malloc(sz);
    if (!tmp) return;
    for (i = 1; i < n; i++) {
        memcpy(tmp, a + i * sz, sz);
        j = i;
        while (j > 0 && cmp(a + (j - 1) * sz, tmp) > 0) {
            memcpy(a + j * sz, a + (j - 1) * sz, sz);
            j--;
        }
        memcpy(a + j * sz, tmp, sz);
    }
    free(tmp);
}

void *bsearch(const void *key, const void *base, size_t n, size_t sz,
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

static void emit_num(Out *o, char *digits, int nd, int sign, int flags, int width, int prec, int hasprec, int iszero, int base)
{
    /* flags: 1 -, 2 +, 4 space, 8 #, 16 0 */
    int zeros = 0, i;
    char prefix[4]; int np = 0;
    int total;
    if (sign > 0) prefix[np++] = '+';
    else if (sign < 0) prefix[np++] = '-';
    else if (flags & 2) prefix[np++] = '+';
    else if (flags & 4) prefix[np++] = ' ';
    if ((flags & 8) && base == 16 && !iszero) { prefix[np++] = '0'; prefix[np++] = 'x'; }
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

static double abs_d(double x) { return x < 0 ? -x : x; }

/* format a non-negative double with %f, prec digits after the point,
   rounded to nearest (ties to even) like glibc */
static void fmt_fixed(Out *o, double x, int prec)
{
    unsigned long long ip;
    double frac;
    int i;
    char tmp[40];
    int n;
    char nb[1200];
    int nl = 0, last, dot = -1;
    if (prec > 1100) prec = 1100;
    if (x < 0) x = -x;
    ip = (unsigned long long)x;
    frac = x - (double)ip;
    n = to_dec(ip, tmp);
    for (i = n - 1; i >= 0; i--) nb[nl++] = tmp[i];
    if (prec > 0) {
        dot = nl;
        nb[nl++] = '.';
        for (i = 0; i < prec; i++) {
            int d;
            frac *= 10.0;
            d = (int)frac;
            if (d < 0) d = 0;
            if (d > 9) d = 9;
            nb[nl++] = (char)('0' + d);
            frac -= d;
        }
    }
    last = nl - 1;
    if (prec > 0 && (frac > 0.5 || (frac == 0.5 && ((nb[last] - '0') & 1)))) {
        int k = last;
        for (;;) {
            if (k == dot) { k--; continue; }
            if (k < 0) break;
            if (nb[k] == '9') { nb[k] = '0'; k--; }
            else { nb[k]++; break; }
        }
        if (k < 0) {
            for (i = nl; i > 0; i--) nb[i] = nb[i - 1];
            nb[0] = '1';
            nl++;
        }
    }
    out_mem(o, nb, (size_t)nl);
}

static int fmt_double(Out *o, double x, char spec, int flags, int width, int prec, int hasprec)
{
    int p = hasprec ? prec : 6;
    int upper = (spec == 'F' || spec == 'E' || spec == 'G');
    int sign = 0;
    int len;
    Out tmp;
    char *big;
    int isg = (spec == 'g' || spec == 'G');
    int ise = (spec == 'e' || spec == 'E');
    double ax;
    if (x != x) {
        if (1.0 / x < 0) sign = -1;
        len = 3;
        if (!(flags & 1) && len < width) out_pad(o, ' ', width - len);
        if (sign < 0) out_ch(o, '-');
        out_mem(o, upper ? "NAN" : "nan", 3);
        if ((flags & 1) && len < width) out_pad(o, ' ', width - len);
        return 0;
    }
    if (x > 1.7976931348623157e308 || x < -1.7976931348623157e308) {
        len = 3;
        if (!(flags & 1) && len < width) out_pad(o, ' ', width - len);
        if (x < 0) out_ch(o, '-');
        out_mem(o, upper ? "INF" : "inf", 3);
        if ((flags & 1) && len < width) out_pad(o, ' ', width - len);
        return 0;
    }
    ax = abs_d(x);
    if (x < 0 || (x == 0 && 1.0 / x < 0)) sign = -1;
    big = (char *)malloc(1024);
    if (!big) return 0;
    tmp.buf = big; tmp.cap = 1024; tmp.len = 0;
    if (ise || isg) {
        int exp = 0;
        double y = ax;
        if (y != 0) {
            while (y >= 10.0) { y /= 10.0; exp++; }
            while (y < 1.0) { y *= 10.0; exp--; }
        }
        if (isg) {
            int ep = p == 0 ? 1 : p;
            if (exp >= -4 && exp < ep) {
                int fp = ep - 1 - exp;
                if (fp < 0) fp = 0;
                if (sign < 0) out_ch(&tmp, '-');
                fmt_fixed(&tmp, ax, fp);
                if (!(flags & 8)) {
                    while (tmp.len > 0 && tmp.buf[tmp.len-1] == '0') tmp.len--;
                    if (tmp.len > 0 && tmp.buf[tmp.len-1] == '.') tmp.len--;
                }
                goto padnim;
            }
        }
        if (sign < 0) out_ch(&tmp, '-');
        fmt_fixed(&tmp, y, p);
        out_ch(&tmp, upper ? 'E' : 'e');
        out_ch(&tmp, exp < 0 ? '-' : '+');
        {
            int ae = exp < 0 ? -exp : exp;
            char et[20]; int en;
            if (ae < 10) out_ch(&tmp, '0');
            en = to_dec((unsigned long long)ae, et);
            int i; for (i = en - 1; i >= 0; i--) out_ch(&tmp, et[i]);
        }
    } else {
        if (sign < 0) out_ch(&tmp, '-');
        fmt_fixed(&tmp, ax, p);
    }
padnim:
    len = (int)tmp.len;
    if (!(flags & 1) && len < width) out_pad(o, ' ', width - len);
    out_mem(o, tmp.buf, tmp.len);
    if ((flags & 1) && len < width) out_pad(o, ' ', width - len);
    free(big);
    return 0;
}

int vsnprintf(char *buf, size_t cap, const char *fmt, va_list ap)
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
            if (v == (-9223372036854775807LL - 1)) uv = 9223372036854775808ULL;
            else if (v < 0) { neg = 1; uv = (unsigned long long)(-v); }
            else uv = (unsigned long long)v;
            nd = to_dec(uv, dig);
            if (hasprec && prec == 0 && uv == 0) nd = 0;
            emit_num(&o, dig, nd, neg ? -1 : 0, flags, width, prec, hasprec, uv == 0, 10);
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
            emit_num(&o, dig, nd, 0, flags, width, prec, hasprec, v == 0, base);
        } else if (c == 'c') {
            int v = va_arg(ap, int);
            if (!(flags & 1) && width > 1) out_pad(&o, ' ', width - 1);
            out_ch(&o, (char)v);
            if ((flags & 1) && width > 1) out_pad(&o, ' ', width - 1);
        } else if (c == 's') {
            const char *s = va_arg(ap, const char *);
            size_t n;
            if (!s) s = "(null)";
            n = strlen(s);
            if (hasprec && (size_t)prec < n) n = (size_t)prec;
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
                emit_num(&o, dig, nd, 0, flags | 8, width, prec, hasprec, 0, 16);
            }
        } else if (c == 'f' || c == 'F' || c == 'e' || c == 'E' || c == 'g' || c == 'G') {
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

int snprintf(char *buf, size_t cap, const char *fmt, ...)
{
    int r;
    va_list ap;
    va_start(ap, fmt);
    r = vsnprintf(buf, cap, fmt, ap);
    va_end(ap);
    return r;
}

int vsprintf(char *buf, const char *fmt, va_list ap)
{
    return vsnprintf(buf, 0x7fffffffUL, fmt, ap);
}

int sprintf(char *buf, const char *fmt, ...)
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

int fileno(void *f)
{
    int fd; get_file((int)(long)f, &fd); return fd;
}

void *fopen(const char *path, const char *mode)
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

void *fdopen(int fd, const char *mode)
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

int fclose(void *f)
{
    int fd, r; WFile *wf = get_file((int)(long)f, &fd);
    if (fd < 0) return -1;
    r = wfile_flush(fd, wf);
    if (wf) wf->fd = 0;
    if (close(fd) < 0) return -1;
    return r;
}

int fflush(void *f)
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
void __wasmgen_atexit(void)
{
    fflush(0);
}

int ferror(void *f) { int fd; WFile *wf = get_file((int)(long)f, &fd); return wf ? wf->err : 0; }
int feof(void *f) { int fd; WFile *wf = get_file((int)(long)f, &fd); return wf ? wf->eof : 0; }
void clearerr(void *f) { int fd; WFile *wf = get_file((int)(long)f, &fd); if (wf) { wf->err = 0; wf->eof = 0; } }
void rewind(void *f) { int fd; get_file((int)(long)f, &fd); lseek(fd, 0, 0); }
int fseek(void *f, long off, int whence) { int fd; WFile *wf = get_file((int)(long)f, &fd); if (fd < 0) return -1; if (wf) { wf->rpos = wf->rlen = 0; wf->ungot = -1; wf->eof = 0; } return lseek(fd, off, whence) < 0 ? -1 : 0; }
long ftell(void *f) { int fd; WFile *wf = get_file((int)(long)f, &fd); if (fd < 0) return -1; return lseek(fd, 0, 1) - (wf ? (long)(wf->rlen - wf->rpos) : 0); }

size_t fread(void *ptr, size_t sz, size_t n, void *f)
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

size_t fwrite(const void *ptr, size_t sz, size_t n, void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    size_t want = sz * n;
    if (fd < 0) return 0;
    if (wfile_write(fd, wf, (const char *)ptr, want) < 0) return 0;
    return n;
}

int fgetc(void *f)
{
    unsigned char c; int fd; WFile *wf = get_file((int)(long)f, &fd);
    if (fd < 0) return -1;
    if (wf && wf->ungot >= 0) { int r = wf->ungot; wf->ungot = -1; return r; }
    if (fread(&c, 1, 1, f) != 1) return -1;
    return c;
}

int getc(void *f) { return fgetc(f); }
int getchar(void) { return fgetc((void *)1); }

int ungetc(int c, void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    if (c < 0 || !wf) return -1;
    wf->ungot = (unsigned char)c;
    return (unsigned char)c;
}

char *fgets(char *s, int n, void *f)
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

int fputc(int c, void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    unsigned char b = (unsigned char)c;
    if (fd < 0) return -1;
    if (wfile_write(fd, wf, (const char *)&b, 1) < 0) return -1;
    return b;
}

int putc(int c, void *f) { return fputc(c, f); }
int putchar(int c) { return fputc(c, (void *)2); }

int fputs(const char *s, void *f)
{
    int fd; WFile *wf = get_file((int)(long)f, &fd);
    if (fd < 0) return -1;
    if (wfile_write(fd, wf, s, strlen(s)) < 0) return -1;
    return 0;
}

int puts(const char *s)
{
    if (fputs(s, (void *)2) < 0) return -1;
    if (fputc('\n', (void *)2) < 0) return -1;
    return 0;
}

int vfprintf(void *f, const char *fmt, va_list ap)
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

int fprintf(void *f, const char *fmt, ...)
{
    int r; va_list ap;
    va_start(ap, fmt);
    r = vfprintf(f, fmt, ap);
    va_end(ap);
    return r;
}

int vprintf(const char *fmt, va_list ap)
{
    return vfprintf((void *)2, fmt, ap);
}

int printf(const char *fmt, ...)
{
    int r; va_list ap;
    va_start(ap, fmt);
    r = vfprintf((void *)2, fmt, ap);
    va_end(ap);
    return r;
}

int dprintf(int fd, const char *fmt, ...)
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
int isatty(int fd) { (void)fd; return 0; }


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
void exit(int status)
{
    __wasmgen_atexit();
    _exit(status);
}
