"""Nonlinear solvers for constrained reaction-diffusion on joined plates.

This subpackage solves steady heat conduction with a (possibly strong)
nonlinear reaction on a thin plate made of two joined materials, where every
material imposes an admissible temperature interval.  The discretization is a
locally conservative finite-volume scheme so that the interface flux and the
per-zone heat source can be checked against the same discrete state that
produces the field and the residual.

Return statuses
---------------
CONVERGED : int
    The free equations meet the requested tolerance and no temperature is
    pinned to a material bound.
AT_LIMIT : int
    A legitimate constrained stationary point: the free equations are solved
    and the active nodes satisfy the box KKT conditions.  Physical equilibrium
    inside the admissible interval does not exist, so this is not a converged
    steady state.
NOT_CONVERGED : int
    The iteration budget was exhausted before either of the above held.
"""

from ._bimaterial import (
    AT_LIMIT,
    BimaterialPlate1D,
    CONVERGED,
    NOT_CONVERGED,
)
from ._fas import ConstrainedNonlinearSolver, solve_bimaterial

__all__ = [
    'AT_LIMIT',
    'BimaterialPlate1D',
    'CONVERGED',
    'ConstrainedNonlinearSolver',
    'NOT_CONVERGED',
    'solve_bimaterial',
]
