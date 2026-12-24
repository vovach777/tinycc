#include <signal.h>
_Static_assert(SIGHUP == 1 && SIGINT == 2 && SIGABRT == 6 && SIGFPE == 8 && SIGSEGV == 11 && SIGPIPE == 13 && SIGTERM == 15, "SIG*");
void api_signal(void) {
    sig_atomic_t a = 0; void (*h[3])(int) = { SIG_DFL, SIG_IGN, SIG_ERR };
    (void)a; (void)h;
    void (*(*p_signal)(int, void (*)(int)))(int) = signal;
    (void)p_signal;
}
