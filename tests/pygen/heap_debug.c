/* free() of a foreign or already free pointer must be reported at once in a
   WASM_LIBC_DEBUG build (wasm_libc.c), and accepted silently in a normal one. */
#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv)
{
    char mode = argc > 1 ? argv[1][0] : '0';
    void *p = malloc(16), *q = malloc(16);
    if (mode == '2') { free(p); free(p); }
    else if (mode == '3') { int x; free(&x); }
    else if (mode == '4') { free(q); free(p); free(q); }
    else if (mode == '5') { free((char *)p + 8); }
    else { free(p); free(q); }
    puts("ok");
    return 0;
}
