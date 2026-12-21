/* -fsanitize=alignment: the fork traps on a misaligned address */
static char buf[16] __attribute__((aligned(8)));
static int rd(void *v) { int *p = v; return *p; }
int main(void)
{
    return rd(buf + 4) + rd(buf + 1);
}
