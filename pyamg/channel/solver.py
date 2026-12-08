"""User-facing solver for budgeted convection-diffusion channel problems.

The facade in this module separates three outcomes that a Python caller must
be able to distinguish:

* the hierarchy was built within budget *and* the requested residual reduction
  was achieved (:attr:`SolveStatus.CONVERGED`);
* the hierarchy was usable and within budget, but the iterate did not reach
  the requested accuracy (:attr:`SolveStatus.INACCURATE`);
* the input could not support a coarse layer, so no hierarchy was produced
  (:attr:`SolveStatus.UNCOARSENABLE`).

Diagnostics always include the residual history, outlet flux and any
user-supplied interior probes so that a matching outlet flux cannot hide an
internal error accumulation near a narrow corner.
"""

import enum
from dataclasses import dataclass, field

import numpy as np

from .grid import face_flux, reference_solve
from .hierarchy import SetupStatus, budgeted_air_hierarchy

__all__ = ['SolveStatus', 'ChannelSolveResult', 'solve_channel',
           'probe_values', 'accuracy_report']


class SolveStatus(enum.IntEnum):
    """Terminal state of :func:`solve_channel`."""

    CONVERGED = 0
    INACCURATE = 1
    UNCOARSENABLE = 2


@dataclass
class ChannelSolveResult:
    """Solution bundle with machine-readable status and diagnostics.

    Attributes
    ----------
    status : SolveStatus
        Terminal state.
    x : ndarray or None
        Computed solution, or ``None`` when the input is uncoarsenable.
    residuals : list[float]
        Residual norms including the initial residual.
    reduction : float
        Final relative residual reduction ``residuals[-1] / residuals[0]``.
    outlet_flux : float or None
        Total flux through the outlet cells.
    probes : dict
        Mapping of probe label to the solution value at that cell.
    setup : BudgetedSetup or None
        Underlying hierarchy setup record.
    iterations : int
        Number of multigrid iterations performed.
    probe_coords : dict
        Mapping of probe label to the lattice coordinate it was evaluated at.

    """

    status: SolveStatus
    x: object = None
    residuals: list = field(default_factory=list)
    reduction: float = float('inf')
    outlet_flux: object = None
    probes: dict = field(default_factory=dict)
    setup: object = None
    iterations: int = 0
    probe_coords: dict = field(default_factory=dict)

    @property
    def converged(self):
        """Whether the requested residual reduction was achieved."""
        return self.status == SolveStatus.CONVERGED


def probe_values(grid, u, probes):
    """Extract named probe values from a solution vector.

    Parameters
    ----------
    grid : ChannelGrid
        Grid used to resolve probe coordinates.
    u : ndarray
        Solution vector.
    probes : dict
        Mapping of label to lattice coordinate ``(i, j)``.

    Returns
    -------
    dict
        Mapping of label to the scalar value at the probe cell.

    """
    if u is None or not probes:
        return {label: None for label in probes}
    index = grid.index()
    values = {}
    for label, coord in probes.items():
        cell = index[coord]
        values[label] = None if u is None else float(u[cell])
    return values


def solve_channel(problem, *, row_budget=6, transfer_budget=None,
                  tol=1e-8, maxiter=60, max_coarse=20, theta=0.05,
                  degree=1,
                  probes=None, accel='bicgstab'):
    """Solve a channel convection-diffusion problem with budgeted AIR.

    Parameters
    ----------
    problem : ChannelProblem
        Discretized problem produced by :func:`pyamg.channel.discretize`.
    row_budget : int, default 6
        Maximum strong F-point neighbors per restriction row.
    transfer_budget : int, optional
        Hard cap on cumulative restriction/prolongation nonzeros.
    tol : float, default 1e-8
        Relative residual tolerance.  A reduction of at least eight orders of
        magnitude requires ``tol <= 1e-8`` from an order-one initial residual.
    maxiter : int, default 60
        Maximum number of accelerated multigrid iterations.
    max_coarse : int, default 20
        Coarsest permitted level size.
    theta : float, default 0.1
        Relative strength tolerance.
    degree : int, default 1
        Neighborhood expansion degree of the local AIR restriction.
    probes : dict, optional
        Named lattice coordinates whose solution values are reported.
    accel : str or None, default 'bicgstab'
        Krylov acceleration handed to :meth:`MultilevelSolver.solve`.

    Returns
    -------
    ChannelSolveResult

    """
    probes = {} if probes is None else dict(probes)
    setup = budgeted_air_hierarchy(problem.A, row_budget=row_budget,
                                   transfer_budget=transfer_budget,
                                   max_coarse=max_coarse, theta=theta,
                                   degree=degree)
    if setup.status == SetupStatus.UNCOARSENABLE:
        return ChannelSolveResult(status=SolveStatus.UNCOARSENABLE,
                                  setup=setup,
                                  probes=probe_values(problem.grid, None,
                                                      probes),
                                  probe_coords=dict(probes))

    ml = setup.as_solver()
    residuals = []
    x0 = np.zeros(problem.A.shape[0], dtype=float)
    x, info = ml.solve(problem.b, x0=x0, tol=tol, maxiter=maxiter,
                       residuals=residuals, accel=accel, return_info=True)

    initial = residuals[0] if residuals else np.linalg.norm(problem.b)
    final = residuals[-1] if residuals else initial
    reduction = float(final / initial) if initial > 0.0 else 0.0
    converged = reduction <= tol and info == 0
    status = SolveStatus.CONVERGED if converged else SolveStatus.INACCURATE

    return ChannelSolveResult(
        status=status,
        x=x,
        residuals=[float(r) for r in residuals],
        reduction=reduction,
        outlet_flux=face_flux(problem, x),
        probes=probe_values(problem.grid, x, probes),
        setup=setup,
        iterations=len(residuals) - 1,
        probe_coords=dict(probes))


def accuracy_report(problem, result):
    """Compare a result against the double-precision direct reference.

    Returns a dictionary with the reference outlet flux, relative flux error
    and, when probes are present, relative probe errors.  This is a convenience
    for acceptance checks; it does not modify the solver result.
    """
    u_ref = reference_solve(problem)
    flux_ref = face_flux(problem, u_ref)
    probe_values_ref = probe_values(problem.grid, u_ref,
                                    result.probe_coords)
    report = {
        'reference_flux': flux_ref,
        'flux_relative_error': (abs(result.outlet_flux - flux_ref)
                                / abs(flux_ref)),
        'reference_probes': probe_values_ref,
    }
    probe_errors = {}
    for label, ref_value in probe_values_ref.items():
        value = result.probes.get(label)
        if ref_value is not None and abs(ref_value) > 0.0:
            probe_errors[label] = abs(value - ref_value) / abs(ref_value)
        else:
            probe_errors[label] = abs(value - ref_value)
    report['probe_relative_errors'] = probe_errors
    return report
