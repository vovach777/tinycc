/* Shared compact binary IR encoder (LEB128 + string table + framed ELF chunk) */
#ifndef IR_BIN_H
#define IR_BIN_H

typedef struct {
    unsigned char *data;
    int len;
    int cap;
} BinBuf;

static void bb_grow(BinBuf *b, int add)
{
    if (b->len + add > b->cap) {
        int ncap = b->cap ? b->cap * 2 : 512;
        while (ncap < b->len + add)
            ncap *= 2;
        b->data = tcc_realloc(b->data, ncap);
        b->cap = ncap;
    }
}

static void bb_u8(BinBuf *b, unsigned int v)
{
    bb_grow(b, 1);
    b->data[b->len++] = (unsigned char)(v & 0xff);
}

static void bb_bytes(BinBuf *b, const void *src, int n)
{
    if (n <= 0)
        return;
    bb_grow(b, n);
    memcpy(b->data + b->len, src, n);
    b->len += n;
}

static void bb_uleb(BinBuf *b, unsigned long long v)
{
    do {
        unsigned char byte = (unsigned char)(v & 0x7f);
        v >>= 7;
        if (v)
            byte |= 0x80;
        bb_u8(b, byte);
    } while (v);
}

static void bb_sleb(BinBuf *b, long long v)
{
    int more = 1;
    while (more) {
        unsigned char byte = (unsigned char)(v & 0x7f);
        v >>= 7;
        if ((v == 0 && !(byte & 0x40)) || (v == -1 && (byte & 0x40)))
            more = 0;
        else
            byte |= 0x80;
        bb_u8(b, byte);
    }
}

/* Parse signed decimal integer from *pp, advancing *pp; returns 1 on success */
static int ir_parse_ll(const char **pp, long long *out)
{
    const char *p = *pp;
    int neg = 0;
    unsigned long long acc = 0;
    int digits = 0;
    while (*p == ' ')
        p++;
    if (*p == '-') {
        neg = 1;
        p++;
    } else if (*p == '+') {
        p++;
    }
    while (*p >= '0' && *p <= '9') {
        acc = acc * 10 + (unsigned long long)(*p - '0');
        p++;
        digits = 1;
    }
    if (!digits)
        return 0;
    *pp = p;
    *out = neg ? -(long long)acc : (long long)acc;
    return 1;
}

/* Simple deduplicating string table (indices 1..count; 0 = empty/none) */
typedef struct {
    char **items;
    int count;
    int cap;
} BinStrTab;

static int bst_intern(BinStrTab *st, const char *s)
{
    int i;
    if (!s || !s[0])
        return 0;
    for (i = 0; i < st->count; i++) {
        if (strcmp(st->items[i], s) == 0)
            return i + 1;
    }
    if (st->count >= st->cap) {
        int ncap = st->cap ? st->cap * 2 : 128;
        st->items = tcc_realloc(st->items, ncap * sizeof(char *));
        st->cap = ncap;
    }
    st->items[st->count] = tcc_strdup(s);
    return ++st->count;
}

static int bst_intern_n(BinStrTab *st, const char *s, int n)
{
    char tmp[512];
    char *buf;
    int id;
    if (!s || n <= 0)
        return 0;
    if (n < (int)sizeof(tmp)) {
        memcpy(tmp, s, n);
        tmp[n] = 0;
        return bst_intern(st, tmp);
    }
    buf = tcc_malloc(n + 1);
    memcpy(buf, s, n);
    buf[n] = 0;
    id = bst_intern(st, buf);
    tcc_free(buf);
    return id;
}

static void bst_free(BinStrTab *st)
{
    int i;
    for (i = 0; i < st->count; i++)
        tcc_free(st->items[i]);
    tcc_free(st->items);
    st->items = NULL;
    st->count = st->cap = 0;
}

/* Write a self-contained framed chunk [magic4][u32 payload_len][strtab][records]
 * directly into a standard ELF section managed by tccelf.c! */
static void ir_write_elf_chunk(TCCState *s1, const char *sec_name, const char magic[4],
                               BinStrTab *st, BinBuf *records)
{
    BinBuf payload;
    int i;
    Section *sec;
    unsigned char *dst;

    memset(&payload, 0, sizeof(payload));
    bb_uleb(&payload, (unsigned long long)st->count);
    for (i = 0; i < st->count; i++) {
        int slen = (int)strlen(st->items[i]);
        bb_uleb(&payload, (unsigned long long)slen);
        bb_bytes(&payload, st->items[i], slen);
    }
    bb_bytes(&payload, records->data, records->len);

    {
        TCCState *saved_st = tcc_state;
        int si;
        tcc_state = s1;
        for (si = 1; si < s1->nb_sections; si++) {
            Section *ss = s1->sections[si];
            if (ss->sh_type != SHT_NOBITS && ss->data_offset > 0 && !ss->data)
                section_realloc(ss, ss->data_offset);
        }
        tcc_state = saved_st;
    }

    sec = find_section(s1, sec_name);
    sec->sh_type = SHT_PROGBITS;
    sec->sh_flags = SHF_ALLOC;
    sec->sh_addralign = 1;

    dst = section_ptr_add(sec, 8 + payload.len);
    memcpy(dst, magic, 4);
    dst[4] = (unsigned char)(payload.len & 0xff);
    dst[5] = (unsigned char)((payload.len >> 8) & 0xff);
    dst[6] = (unsigned char)((payload.len >> 16) & 0xff);
    dst[7] = (unsigned char)((payload.len >> 24) & 0xff);
    memcpy(dst + 8, payload.data, payload.len);

    tcc_free(payload.data);
}

#endif /* IR_BIN_H */
