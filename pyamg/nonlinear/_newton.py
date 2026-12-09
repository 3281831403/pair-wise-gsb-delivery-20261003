"""Box-constrained semismooth Newton for the nonlinear plate equations.

The interior equations are ``r(u) = 0`` with material bounds
``lo <= u <= hi``.  Introducing non-negative multipliers ``lam_lo`` and
``lam_hi`` gives the KKT system

    r(u) - lam_lo + lam_hi = 0,
    lam_lo >= 0, u - lo >= 0,  lam_lo * (u - lo) = 0,
    lam_hi >= 0, hi - u >= 0,  lam_hi * (hi - u) = 0.

The complementarity conditions are written with the Fischer-Burmeister
function ``fb(a, b) = a + b - sqrt(a**2 + b**2)`` and solved with a damped
semismooth Newton.  A step is only accepted when the merit norm decreases, so
a failed trial never overwrites the last accepted feasible state.
"""

import numpy as np
import scipy.sparse as sp

from ._status import AT_LIMIT, CONVERGED, NOT_CONVERGED

__all__ = ['semismooth_newton']


def _fischer_burmeister(a, b):
    return a + b - np.sqrt(a * a + b * b)


def _fb_derivatives(a, b, eps):
    scale = np.sqrt(a * a + b * b) + eps
    return 1.0 - a / scale, 1.0 - b / scale


def _merit(problem, u, lam_lo, lam_hi, interior, eps):
    """Infinity norm of the stacked KKT residual on the interior nodes."""
    r = problem.residual(u) - lam_lo + lam_hi
    f_lo = _fischer_burmeister(u - problem.bounds()[0], lam_lo)
    f_hi = _fischer_burmeister(problem.bounds()[1] - u, lam_hi)
    stacked = np.concatenate([r[interior], f_lo[interior], f_hi[interior]])
    return float(np.linalg.norm(stacked, np.inf))


def semismooth_newton(problem, u0, tol=1e-10, max_iter=50, max_line_search=60,
                      kkt_tol=1e-8, eps=1e-12):
    """Solve the box-constrained plate equations.

    Parameters
    ----------
    problem : BimaterialPlate1D
        Discrete plate problem.
    u0 : ndarray
        Starting temperature; it is projected into the admissible box.
    tol : float, optional
        Infinity-norm convergence tolerance on the interior KKT residual.
    max_iter : int, optional
        Maximum number of accepted (or attempted) Newton corrections.
    max_line_search : int, optional
        Maximum backtracking halvings per correction.
    kkt_tol : float, optional
        Tolerance used to confirm the bound KKT signs when classifying an
        unfinished iteration.
    eps : float, optional
        Regularization keeping the Fischer-Burmeister derivative finite.

    Returns
    -------
    result : dict
        Keys include ``u`` (last accepted feasible state), ``status`` (one of
        ``CONVERGED``, ``AT_LIMIT``, ``NOT_CONVERGED``), ``accepted`` (number
        of accepted corrections), ``residual`` (true residual norm of the
        returned state), ``history`` (merit after each accepted correction),
        ``active_lower`` and ``active_upper`` boolean arrays, and the
        multiplier estimates ``lam_lower`` and ``lam_upper``.
    """
    lo, hi = problem.bounds()
    n = problem.n + 1
    interior = np.arange(1, n - 1)
    m = interior.size

    u = np.clip(np.asarray(u0, dtype=float), lo, hi)
    u[0], u[-1] = problem.dirichlet
    residual = problem.residual(u)
    lam_lo = np.maximum(residual, 0.0)
    lam_hi = np.maximum(-residual, 0.0)
    lam_lo[0] = lam_lo[-1] = 0.0
    lam_hi[0] = lam_hi[-1] = 0.0

    history = []
    accepted = 0
    status = NOT_CONVERGED
    eye_m = sp.eye(m, format='csr')

    for _ in range(max_iter):
        merit = _merit(problem, u, lam_lo, lam_hi, interior, eps)
        if merit <= tol:
            status = _classify(problem, u, residual, lo, hi, tol, kkt_tol)
            break

        step = _newton_step(problem, u, lam_lo, lam_hi, lo, hi,
                            interior, m, eye_m, eps)
        if step is None:
            break
        du, dl_lo, dl_hi = step

        trial = _backtracking(problem, u, lam_lo, lam_hi, du, dl_lo, dl_hi,
                              lo, hi, interior, merit, max_line_search, eps)
        if trial is None:
            break
        u, lam_lo, lam_hi, new_merit = trial
        residual = problem.residual(u)
        history.append(new_merit)
        accepted += 1

        if new_merit <= tol:
            status = _classify(problem, u, residual, lo, hi, tol, kkt_tol)
            break
    else:
        residual = problem.residual(u)
        status = _classify(problem, u, residual, lo, hi, tol, kkt_tol,
                           check_convergence=True)

    active_lower, active_upper = _active_sets(u, lo, hi)
    true_residual = float(np.linalg.norm(residual[interior], np.inf))
    return {
        'u': u,
        'status': status,
        'accepted': accepted,
        'residual': true_residual,
        'history': history,
        'active_lower': active_lower,
        'active_upper': active_upper,
        'lam_lower': lam_lo,
        'lam_upper': lam_hi,
    }


def _active_sets(u, lo, hi, tight=1e-10):
    """Boolean active-set masks, excluding the prescribed end nodes."""
    active_lower = u <= lo + tight
    active_upper = u >= hi - tight
    active_lower[0] = active_lower[-1] = False
    active_upper[0] = active_upper[-1] = False
    return active_lower, active_upper


def _classify(problem, u, residual, lo, hi, tol, kkt_tol,
              check_convergence=False):
    """Distinguish an interior root from a legitimate bound-stuck state.

    When ``check_convergence`` is True the free-equation residual must itself
    meet the tolerance; otherwise an unfinished iteration stays
    ``NOT_CONVERGED`` even if no node happens to touch a bound.
    """
    active_lower, active_upper = _active_sets(u, lo, hi)
    active = active_lower | active_upper
    if not np.any(active):
        if check_convergence:
            interior = np.arange(1, u.size - 1)
            if np.linalg.norm(residual[interior], np.inf) > tol:
                return NOT_CONVERGED
        return CONVERGED
    free = ~active
    free[0] = free[-1] = False
    free_residual = np.linalg.norm(residual[free], np.inf) \
        if np.any(free) else 0.0
    kkt = True
    if np.any(active_lower):
        kkt &= np.all(residual[active_lower] >= -kkt_tol)
    if np.any(active_upper):
        kkt &= np.all(residual[active_upper] <= kkt_tol)
    if kkt and free_residual <= max(tol * 100.0, kkt_tol):
        return AT_LIMIT
    return NOT_CONVERGED


def _newton_step(problem, u, lam_lo, lam_hi, lo, hi, interior, m, eye_m,
                 eps):
    """Assemble and solve one sparse block KKT Newton system."""
    residual = problem.residual(u) - lam_lo + lam_hi
    a_lo, b_lo = u - lo, lam_lo
    a_hi, b_hi = hi - u, lam_hi
    f_lo = _fischer_burmeister(a_lo, b_lo)
    f_hi = _fischer_burmeister(a_hi, b_hi)

    dlo_a, dlo_b = _fb_derivatives(a_lo[interior], b_lo[interior], eps)
    dhi_a, dhi_b = _fb_derivatives(a_hi[interior], b_hi[interior], eps)
    jac = problem.jacobian(u)[interior, :][:, interior]

    kkt = sp.bmat([
        [jac, -eye_m, eye_m],
        [sp.diags(dlo_a), sp.diags(dlo_b), None],
        [sp.diags(-dhi_a), None, sp.diags(dhi_b)],
    ], format='csr')
    rhs = -np.concatenate([
        residual[interior], f_lo[interior], f_hi[interior]])

    try:
        delta = sp.linalg.spsolve(kkt, rhs)
    except RuntimeError:
        return None
    if not np.all(np.isfinite(delta)):
        return None

    du = np.zeros_like(u)
    dl_lo = np.zeros_like(u)
    dl_hi = np.zeros_like(u)
    du[interior] = delta[:m]
    dl_lo[interior] = delta[m:2 * m]
    dl_hi[interior] = delta[2 * m:]
    return du, dl_lo, dl_hi


def _backtracking(problem, u, lam_lo, lam_hi, du, dl_lo, dl_hi, lo, hi,
                  interior, merit, max_line_search, eps):
    """Accept the first damped step that reduces the merit.

    Temperatures are projected into the box and multipliers are clipped to be
    non-negative.  The previous state is returned untouched if every trial is
    rejected.
    """
    beta = 1.0
    for _ in range(max_line_search):
        u_trial = np.clip(u + beta * du, lo, hi)
        u_trial[0], u_trial[-1] = problem.dirichlet
        lo_trial = np.maximum(lam_lo + beta * dl_lo, 0.0)
        hi_trial = np.maximum(lam_hi + beta * dl_hi, 0.0)
        lo_trial[0] = lo_trial[-1] = 0.0
        hi_trial[0] = hi_trial[-1] = 0.0
        trial_merit = _merit(problem, u_trial, lo_trial, hi_trial,
                             interior, eps)
        if np.isfinite(trial_merit) and \
                trial_merit <= merit * (1.0 - 1e-4 * beta) + 1e-15:
            return u_trial, lo_trial, hi_trial, trial_merit
        beta *= 0.5
    return None
