/* nothing refers to this member: the linker must not take it from the library */
int missing_symbol(void);
int never_used(void) { return missing_symbol(); }
