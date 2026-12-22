int counter;
const char *name = "libdemo";
static int help(int x) { counter++; return x * 10; }
int add(int x) { return help(x) + 1; }
