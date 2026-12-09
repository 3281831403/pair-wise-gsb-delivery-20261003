"""Interface-aware full-approximation multilevel driver.

The coarse hierarchy is built by repeated cell doubling.  A level is only
created when both the cell count and the interface index stay even, which
guarantees that the material joint remains an explicit coarse-grid node.
When the interface cannot be represented on a coarser grid the hierarchy
stops instead of smearing the narrow transition region over a global number.

The driver is stateless between calls: every solve builds its own level
workspace, and a rejected or unfinished solve leaves no coarse vector behind
for the next parameter set to read.
"""

import numpy as np

from ._bimaterial import BimaterialPlate1D
from ._newton import semismooth_newton

__all__ = ['ConstrainedNonlinearSolver', 'solve_bimaterial']


def _build_hierarchy(problem, min_cells=8):
    """Return the cell counts and interface indices of every aligned level.

    The finest level comes first.  Coarsening stops at the first level whose
    interface would land between coarse nodes.
    """
    levels = [(problem.n, problem.interface)]
    n_cells, iface = problem.n, problem.interface
    while n_cells >= 2 * min_cells and n_cells % 2 == 0 and iface % 2 == 0:
        n_cells //= 2
        iface //= 2
        levels.append((n_cells, iface))
    return levels


def _restrict(fine, n_fine_cells):
    """Full-weighting restriction from a fine grid to a coarse grid."""
    coarse_nodes = n_fine_cells // 2 + 1
    out = np.empty(coarse_nodes)
    out[0] = fine[0]
    out[-1] = fine[-1]
    out[1:-1] = 0.25 * (fine[1:-2:2] + 2.0 * fine[2:-1:2] + fine[3::2])
    return out


def _prolong(coarse, n_fine_cells):
    """Linear prolongation from a coarse grid to a fine grid."""
    coarse_cells = n_fine_cells // 2
    x_coarse = np.linspace(0.0, 1.0, coarse_cells + 1)
    x_fine = np.linspace(0.0, 1.0, n_fine_cells + 1)
    return np.interp(x_fine, x_coarse, coarse)


class _Level:
    """Lightweight container for one multigrid level's working vectors."""

    __slots__ = ('problem', 'n_cells', 'interface')

    def __init__(self, problem, n_cells, interface):
        self.problem = problem
        self.n_cells = n_cells
        self.interface = interface


class ConstrainedNonlinearSolver:
    """Multilevel projected semismooth-Newton solver for a bimaterial plate.

    Parameters
    ----------
    problem : BimaterialPlate1D
        Finest-level discrete problem.
    tol : float, optional
        Infinity-norm tolerance for the finest-level KKT residual.
    max_iter : int, optional
        Maximum accepted corrections on the finest level.
    coarse_iter : int, optional
        Correction budget used on each coarser level.
    min_cells : int, optional
        Smallest allowed coarse-grid cell count.
    use_multilevel : bool, optional
        When False, skip hierarchy construction and solve directly on the
        supplied grid.  Linear (weak-reaction and constant-coefficient)
        problems are always solved directly on one level.

    Notes
    -----
    The solver object never stores a converged field between calls.  Each
    :meth:`solve` allocates fresh level workspaces and returns an independent
    result dictionary, so changing parameters on a later problem cannot read
    stale coarse-level values.
    """

    def __init__(self, problem, tol=1e-10, max_iter=50, coarse_iter=30,
                 min_cells=8, use_multilevel=True):
        self.problem = problem
        self.tol = float(tol)
        self.max_iter = int(max_iter)
        self.coarse_iter = int(coarse_iter)
        self.min_cells = int(min_cells)
        self.use_multilevel = bool(use_multilevel)
        self.levels = self._make_levels()

    def _make_levels(self):
        if not self.use_multilevel:
            return [_Level(self.problem, self.problem.n,
                           self.problem.interface)]
        spec = _build_hierarchy(self.problem, self.min_cells)
        levels = []
        for n_cells, interface in spec:
            coarse_problem = BimaterialPlate1D(
                n=n_cells,
                x_interface=interface / n_cells,
                conductivity=self.problem.conductivity,
                forcing=self.problem.forcing,
                lower_bound=self.problem.lower_bound,
                upper_bound=self.problem.upper_bound,
                dirichlet=self.problem.dirichlet,
                source=self.problem._source,
                dsource=self.problem._dsource,
            )
            levels.append(_Level(coarse_problem, n_cells, interface))
        return levels

    # ------------------------------------------------------------------
    def solve(self, u0=None, strategy='linear'):
        """Run an FMG warm start followed by finest-level Newton.

        Returns
        -------
        result : dict
            Solver state plus diagnostics computed from the returned field.
        """
        finest = self.levels[0].problem
        if u0 is None:
            u = finest.initial_state(strategy)
        else:
            lo, hi = finest.bounds()
            u = np.clip(np.asarray(u0, dtype=float), lo, hi)
            u[0], u[-1] = finest.dirichlet

        if len(self.levels) > 1:
            u = self._full_multigrid_start(u)

        result = semismooth_newton(
            finest, u, tol=self.tol, max_iter=self.max_iter)
        return self._finalize(result)

    def _full_multigrid_start(self, u_fine):
        """Coarsen the guess, solve downward, then prolong back upward."""
        # descend: restrict the feasible starting field to the coarsest grid
        coarse_guess = u_fine
        guesses = [coarse_guess]
        for fine_level, coarse_level in zip(self.levels[:-1],
                                            self.levels[1:]):
            coarse_guess = _restrict(coarse_guess, fine_level.n_cells)
            lo, hi = coarse_level.problem.bounds()
            coarse_guess = np.clip(coarse_guess, lo, hi)
            coarse_guess[0], coarse_guess[-1] = \
                coarse_level.problem.dirichlet
            guesses.append(coarse_guess)

        # solve on the coarsest level
        coarsest = self.levels[-1].problem
        result = semismooth_newton(coarsest, guesses[-1], tol=self.tol,
                                   max_iter=self.coarse_iter)
        u = result['u']

        # ascend: prolong and polish one level at a time
        for level in reversed(self.levels[:-1]):
            u = _prolong(u, level.n_cells)
            lo, hi = level.problem.bounds()
            u = np.clip(u, lo, hi)
            u[0], u[-1] = level.problem.dirichlet
            result = semismooth_newton(level.problem, u, tol=self.tol,
                                       max_iter=self.coarse_iter)
            u = result['u']
        return u

    def _finalize(self, result):
        """Attach diagnostics all derived from the returned field."""
        problem = self.levels[0].problem
        u = result['u']
        residual = problem.residual(u)
        interior = np.arange(1, problem.n)
        q_left, q_right = problem.interface_flux(u)
        zone0, zone1 = problem.zone_heat(u)
        result.update({
            'problem': problem,
            'true_residual': float(np.linalg.norm(residual[interior],
                                                   np.inf)),
            'cell_balance': problem.cell_balance(u),
            'interface_flux_left': q_left,
            'interface_flux_right': q_right,
            'interface_balance': problem.interface_balance(u),
            'zone_heat': (zone0, zone1),
            'global_balance': problem.global_balance(u),
            'within_bounds': problem.within_bounds(u),
            'n_levels': len(self.levels),
        })
        return result


def _is_linear(problem):
    """Whether the reaction has zero strength (a constant-coefficient plate).

    The custom reaction is probed numerically so user-supplied sources are
    handled without assuming the exponential form.
    """
    lo, _ = problem.bounds()
    probe = lo + 0.5
    try:
        derivative = problem.reaction_jacobian(probe)
    except Exception:
        return False
    return bool(np.all(np.asarray(derivative, dtype=float) == 0.0))


def solve_bimaterial(problem, u0=None, tol=1e-10, max_iter=50,
                     use_multilevel=True, strategy='linear'):
    """Solve a bimaterial plate problem in one call.

    Parameters
    ----------
    problem : BimaterialPlate1D
        Discrete plate problem.
    u0 : ndarray, optional
        Feasible starting field; when omitted it is built from ``strategy``.
    tol : float, optional
        Infinity-norm KKT residual tolerance.
    max_iter : int, optional
        Maximum accepted finest-level corrections.
    use_multilevel : bool, optional
        Enable the FMG warm start on aligned hierarchies.  Linear problems
        always use a single level, preserving the existing direct-solve
        accuracy.
    strategy : {'linear', 'cold'}, optional
        Initial-field strategy used when ``u0`` is not supplied.

    Returns
    -------
    result : dict
        Field, status code, residual and full conservation diagnostics.
    """
    multilevel = use_multilevel and not _is_linear(problem)
    solver = ConstrainedNonlinearSolver(
        problem, tol=tol, max_iter=max_iter, use_multilevel=multilevel)
    return solver.solve(u0=u0, strategy=strategy)
