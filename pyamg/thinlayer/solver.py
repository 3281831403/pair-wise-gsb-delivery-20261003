"""Serial solve entry point and an independent high-accuracy reference.

The production solve uses PyAMG's algebraic multigrid preconditioner with a
tight Krylov tolerance so that the discrete system is solved far beyond the
discretization error.  The reference solve uses a sparse direct factorization
on the identical discrete system, providing an independent high-accuracy
answer without changing the discretization.
"""

from dataclasses import dataclass

import numpy as np
from scipy.sparse.linalg import spsolve

from .assembly import assemble_p1, assemble_rhs, apply_dirichlet


@dataclass
class Solution:
    """Result container for a thin-layer solve."""

    temperature: np.ndarray
    residual: float
    iterations: int
    operator_nnz: int
    problem: object


def _build_system(problem, dirichlet_nodes, dirichlet_values):
    A = assemble_p1(problem)
    b = assemble_rhs(problem)
    if dirichlet_nodes is not None:
        A, b = apply_dirichlet(A, b, dirichlet_nodes, dirichlet_values)
    return A, b


def solve(problem, dirichlet_nodes, dirichlet_values, *, tol=1e-12,
          maxiter=4000, native=False):
    """Solve the thin-layer diffusion problem with PyAMG.

    Parameters
    ----------
    problem : :class:`~pyamg.thinlayer.assembly.InterfaceProblem`
        Discrete problem definition.
    dirichlet_nodes, dirichlet_values : ndarray
        Constrained node indices and their prescribed temperatures.
    tol : float
        Relative residual reduction requested from the Krylov solver.
    maxiter : int
        Krylov iteration cap.
    native : bool
        When ``True``, dispatch the assembly and preconditioned solve to the
        native C++ extension instead of the Python path.  Both paths consume
        the same problem description and are checked to agree.
    """
    if native:
        return _solve_native(problem, dirichlet_nodes, dirichlet_values,
                             tol, maxiter)

    from pyamg import ruge_stuben_solver  # local import keeps module light
    from pyamg.krylov import cg

    A, b = _build_system(problem, dirichlet_nodes, dirichlet_values)
    ml = ruge_stuben_solver(A, max_coarse=20, max_levels=12)
    residual = []
    temperature, _ = cg(A, b, tol=tol, maxiter=maxiter,
                        M=ml.aspreconditioner(), residuals=residual)
    history = np.asarray(residual, dtype=float)
    final_res = float(history[-1] / history[0]) if history.size else 0.0
    return Solution(temperature=np.asarray(temperature),
                    residual=final_res,
                    iterations=int(history.size),
                    operator_nnz=int(A.nnz),
                    problem=problem)


def reference_solve(problem, dirichlet_nodes, dirichlet_values):
    """Direct sparse solve on the identical discrete system."""
    A, b = _build_system(problem, dirichlet_nodes, dirichlet_values)
    temperature = spsolve(A.tocsc(), b)
    residual = float(np.linalg.norm(A @ temperature - b)
                     / max(np.linalg.norm(b), 1e-300))
    return Solution(temperature=np.asarray(temperature),
                    residual=residual,
                    iterations=1,
                    operator_nnz=int(A.nnz),
                    problem=problem)


def _solve_native(problem, dirichlet_nodes, dirichlet_values, tol, maxiter):
    """Native C++ assembly and preconditioned conjugate gradient.

    Geometry clipping is performed once in Python (see
    :func:`pyamg.thinlayer.assembly.cut_subtriangles`); the C++ extension only
    sees plain numeric arrays, builds the CSR operator without any dense copy,
    and runs the iterative solve with RAII-managed working memory.
    """
    from pyamg.amg_core import thinlayer as native
    # Consume the conforming, material-tagged triangulation directly so the
    # native operator is identical to the Python assembled one.
    A_native = native.assemble_subtriangles(
        problem.E, problem.V[problem.E], problem.element_tags,
        problem.K_host, problem.K_band, problem.V.shape[0])
    b_native = assemble_rhs(problem)
    A_native, b_native = apply_dirichlet(A_native, b_native,
                                         dirichlet_nodes, dirichlet_values)
    temperature, info = native.pcg_solve(A_native, b_native, tol, maxiter)
    return Solution(temperature=np.asarray(temperature),
                    residual=float(info['residual']),
                    iterations=int(info['iterations']),
                    operator_nnz=int(A_native.nnz),
                    problem=problem)
