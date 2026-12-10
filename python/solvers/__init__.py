from ngsolve.eigenvalues import PINVIT, LOBPCG
from ngsolve.krylovspace import CG, QMR, TFQMR, MinRes, PreconditionedRichardson, GMRes
from ngsolve.krylovspace import CGSolver, QMRSolver, TFQMRSolver, MinResSolver, GMResSolver
from ngsolve.nonlinearsolvers import Newton, NewtonMinimization
from ngsolve.bvp import BVP
from ngsolve.condensation import (
    CondensedSolver,
    condensed_solve,
    solve_condensed,
    static_condensation_solve,
)
from ngsolve.directsolvers import SuperLU

from ngsolve.la import SparseCholesky


