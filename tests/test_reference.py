"""高精度离散参考与多重网格结构测试。"""

from __future__ import annotations

import numpy as np

from adjoint_solver import (GeometricMultigrid, assemble,
                            build_prolongation, high_precision_solve)


def test_high_precision_forward_and_adjoint(small_problem):
    from adjoint_solver import SensitivitySolver
    solver = SensitivitySolver(small_problem, tol=1e-13)
    forward = solver.solve_forward()
    adjoint = solver.solve_adjoint()
    reference = high_precision_solve(small_problem, precision=40)
    assert np.max(np.abs(forward.field - reference["temperature"])) < 1e-8
    assert np.max(np.abs(adjoint.field - reference["adjoint"])) < 1e-8


def test_prolongation_preserves_constants():
    prolongation = build_prolongation(16)
    coarse_ones = np.ones(prolongation.shape[1])
    np.testing.assert_allclose(prolongation @ coarse_ones,
                               np.ones(prolongation.shape[0]))


def test_galerkin_coarse_operator_transpose(small_problem):
    matrix, _ = assemble(small_problem)
    multigrid = GeometricMultigrid(matrix, small_problem.n_cells)
    for level in multigrid.levels[:-1]:
        coarse = level.restriction @ level.matrix @ level.prolongation
        transpose = (level.prolongation.T
                     @ level.matrix.T @ level.restriction.T)
        np.testing.assert_allclose(
            coarse.toarray(), transpose.T.toarray(), atol=1e-12)


def test_hierarchy_coarsens_until_small_grid(small_problem):
    matrix, _ = assemble(small_problem)
    multigrid = GeometricMultigrid(matrix, small_problem.n_cells)
    assert multigrid.levels[-1].prolongation is None
    assert multigrid.levels[-1].coarse_solve is not None
