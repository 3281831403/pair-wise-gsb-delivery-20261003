/* Second shared library; same TLS variable name, different template value. */

__thread int shared_tls = 22;
__thread int beta_only;

void beta_before_access(void) {
}

void beta_touch(int value) {
    shared_tls = value;
    beta_only = value + 2000;
}

int beta_read(void) {
    return shared_tls;
}
