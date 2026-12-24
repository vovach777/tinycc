#include <sched.h>
void api_sched(void) {
    int (*p_sched_yield)(void) = sched_yield;
    (void)p_sched_yield;
}
