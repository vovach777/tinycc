#include <sys/ioctl.h>
_Static_assert(sizeof(struct winsize) == 8 && TIOCGWINSZ == 0x5413, "winsize");
void api_sys_ioctl(void) {
    int (*p_ioctl)(int, unsigned long, ...) = ioctl;
    (void)p_ioctl;
}
