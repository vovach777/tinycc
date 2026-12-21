/* \x escapes are plain chars in narrow strings, \u is UTF-8 (nogoto regression) */
int printf(const char *, ...);
int main(void)
{
    unsigned char a[] = "pygen\x01\x80\xff\x41\u00e9";
    int i;
    for (i = 0; i < (int)sizeof a; i++)
        printf("%02x ", a[i]);
    printf("| %x %x\n", ((const int *)L"\x80\u00e9")[0], ((const int *)L"\x80\u00e9")[1]);
    return 0;
}
