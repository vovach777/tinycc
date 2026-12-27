/* a program with a getopt and an optarg of its own: they are the ones it uses */
#include <stdio.h>
char *optarg = "mine";
int optind = 5;
int getopt(int c, char **v, char *s) { return optind++ < 7 ? 'm' : -1; }
int main(int c, char **v)
{
    while (getopt(c, v, "") != -1) printf("%s %d\n", optarg, optind);
    return 0;
}
