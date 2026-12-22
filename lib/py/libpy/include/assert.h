#undef assert
void __libpy_assert_fail(const char *file, int line, const char *expr);
#ifdef NDEBUG
#define assert(ignore) ((void)0)
#else
#define assert(e) ((e) ? (void)0 : __libpy_assert_fail(__FILE__, __LINE__, #e))
#endif
