"""Status codes returned by the constrained nonlinear solver."""

CONVERGED = 0
AT_LIMIT = 1
NOT_CONVERGED = 2

STATUS_MESSAGES = {
    CONVERGED: 'converged within tolerance',
    AT_LIMIT: 'stationary at a material temperature bound (KKT satisfied)',
    NOT_CONVERGED: 'iteration budget exhausted before convergence',
}
