extern int counter;
static int help(int x) { counter += 100; return x * x; }
int mul(int x) { return help(x); }
int (*op)(int) = help;
