/* a cast refuted by the known address: buf + 2 is 2 mod 8, never 4-aligned */
static char buf[16] __attribute__((aligned(8)));
int main(void)
{
    return *(int *)(buf + 2);
}
