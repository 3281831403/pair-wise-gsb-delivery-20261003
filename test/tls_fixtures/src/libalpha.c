/*
 * First shared library participating in the TLS sampling scenario.
 *
 * Both libalpha and libbeta define a TLS variable named `shared_tls`, which
 * is legal because TLS symbol names are scoped per module.  `shared_tls`
 * starts from a non-zero template value so that "initial image" and "thread
 * wrote zero" can never be confused.
 */

__thread int shared_tls = 11;
__thread int alpha_only = 101;

/* Distinct, non-inlined marker functions give GDB stable breakpoint anchors
 * before and after the first TLS access in each worker. */
void alpha_before_access(void) {
}

void alpha_touch(int value) {
    shared_tls = value;
    alpha_only = value + 1000;
}

int alpha_read(void) {
    return shared_tls;
}
