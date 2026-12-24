#include <threads.h>
_Static_assert(thrd_success == 0 && thrd_busy == 1 && thrd_error == 2 && thrd_nomem == 3 && thrd_timedout == 4, "thrd_*");
_Static_assert(mtx_plain == 0 && mtx_recursive == 1 && mtx_timed == 2, "mtx_*");
_Static_assert(sizeof(thrd_t) == 8 && sizeof(tss_t) == 4 && sizeof(once_flag) == 4, "types");
static once_flag flag = ONCE_FLAG_INIT;
void api_threads(void) {
    int (*p_thrd_create)(thrd_t *, thrd_start_t, void *) = thrd_create;
    int (*p_thrd_equal)(thrd_t, thrd_t) = thrd_equal;
    thrd_t (*p_thrd_current)(void) = thrd_current;
    int (*p_thrd_sleep)(const struct timespec *, struct timespec *) = thrd_sleep;
    void (*p_thrd_yield)(void) = thrd_yield;
    int (*p_thrd_detach)(thrd_t) = thrd_detach;
    int (*p_thrd_join)(thrd_t, int *) = thrd_join;
    int (*p_mtx_init)(mtx_t *, int) = mtx_init;
    int (*p_mtx_lock)(mtx_t *) = mtx_lock;
    int (*p_mtx_timedlock)(mtx_t *restrict, const struct timespec *restrict) = mtx_timedlock;
    int (*p_mtx_trylock)(mtx_t *) = mtx_trylock;
    int (*p_mtx_unlock)(mtx_t *) = mtx_unlock;
    void (*p_mtx_destroy)(mtx_t *) = mtx_destroy;
    int (*p_cnd_init)(cnd_t *) = cnd_init;
    int (*p_cnd_signal)(cnd_t *) = cnd_signal;
    int (*p_cnd_broadcast)(cnd_t *) = cnd_broadcast;
    int (*p_cnd_wait)(cnd_t *, mtx_t *) = cnd_wait;
    int (*p_cnd_timedwait)(cnd_t *restrict, mtx_t *restrict, const struct timespec *restrict) = cnd_timedwait;
    void (*p_cnd_destroy)(cnd_t *) = cnd_destroy;
    void (*p_call_once)(once_flag *, void (*)(void)) = call_once;
    int (*p_tss_create)(tss_t *, tss_dtor_t) = tss_create;
    void *(*p_tss_get)(tss_t) = tss_get;
    int (*p_tss_set)(tss_t, void *) = tss_set;
    void (*p_tss_delete)(tss_t) = tss_delete;
    void (*p_thrd_exit)(int) = thrd_exit;
    (void)p_thrd_exit; (void)flag; (void)p_thrd_create; (void)p_thrd_equal; (void)p_thrd_current; (void)p_thrd_sleep; (void)p_thrd_yield; (void)p_thrd_detach; (void)p_thrd_join; (void)p_mtx_init; (void)p_mtx_lock; (void)p_mtx_timedlock; (void)p_mtx_trylock; (void)p_mtx_unlock; (void)p_mtx_destroy; (void)p_cnd_init; (void)p_cnd_signal; (void)p_cnd_broadcast; (void)p_cnd_wait; (void)p_cnd_timedwait; (void)p_cnd_destroy; (void)p_call_once; (void)p_tss_create; (void)p_tss_get; (void)p_tss_set; (void)p_tss_delete;
}
