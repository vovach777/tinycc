/* Test bench for C goto patterns (forward cleanup, backward retry, nested break-out, multi-label) */

/* 1. Forward goto cleanup from nested if/loop */
int test_cleanup(int x) {
    int res = 0;
    int i;
    if (x < 0) {
        res = -1;
        goto cleanup;
    }
    for (i = 1; i <= x; i++) {
        res = res + i;
        if (res > 20) {
            res = res + 100;
            goto cleanup;
        }
    }
    res = res + 10;
cleanup:
    return res + 1;
}

/* 2. Backward goto (retry loop) */
int test_retry(int n) {
    int acc = 0;
    int k = 1;
retry:
    acc = acc + k;
    k = k + 1;
    if (k <= n)
        goto retry;
    return acc;
}

/* 3. Nested double-loop break-out via forward goto */
int test_breakout(int n, int limit) {
    int i, j;
    int found = -1;
    for (i = 0; i < n; i++) {
        for (j = 0; j < n; j++) {
            if (i * n + j == limit) {
                found = i * 10 + j;
                goto done;
            }
        }
    }
done:
    return found;
}

/* 4. Multi-label forward dispatch (err / ok / exit) */
int test_dispatch(int code) {
    int v = 0;
    if (code == 1)
        goto case_one;
    if (code == 2)
        goto case_two;
    v = 5;
    goto finish;
case_one:
    v = 11;
    goto finish;
case_two:
    v = 22;
finish:
    return v * 2;
}

int main(void) {
    int r1 = test_cleanup(-5);       /* -1 + 1 = 0 */
    int r2 = test_cleanup(4);        /* (1+2+3+4+10) + 1 = 21 */
    int r3 = test_cleanup(10);       /* (1+2+3+4+5+6=21 >20 -> 121) + 1 = 122 */
    int r4 = test_retry(5);          /* 1+2+3+4+5 = 15 */
    int r5 = test_breakout(5, 13);   /* i=2, j=3 -> 23 */
    int r6 = test_dispatch(1) + test_dispatch(2) + test_dispatch(9); /* 22 + 44 + 10 = 76 */
    /* Total = 0 + 21 + 122 + 15 + 23 + 76 = 257 -> 257 & 0xff = 1; let's mix mod 251 -> unique checksum */
    int total = (r1 + r2 + r3 + r4 + r5 + r6) % 251;
    return total;
}
