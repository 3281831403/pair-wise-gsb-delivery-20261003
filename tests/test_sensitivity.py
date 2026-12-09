"""局部灵敏度、方向正确性与高精度参考一致性测试。"""

from __future__ import annotations

import numpy as np

from adjoint_solver import (SUCCESS, SensitivitySolver,
                            high_precision_sensitivity)
from tests.factories import make_problem, relative_error


def test_sensitivity_matches_finite_difference(solver):
    result = solver.sensitivity(5, 5)
    assert result.status == SUCCESS
    finite_difference = solver.finite_difference_sensitivity(5, 5)
    assert relative_error(result.sensitivity,
                          finite_difference) < 5e-4


def test_sensitivity_sign_matches_reference(small_problem):
    solver = SensitivitySolver(small_problem, tol=1e-13)
    for cell in [(1, 1), (4, 4), (6, 2)]:
        result = solver.sensitivity(*cell)
        reference = high_precision_sensitivity(
            small_problem, cell[0], cell[1], precision=40)
        assert np.sign(result.sensitivity) == np.sign(reference)
        assert relative_error(result.sensitivity, reference) < 5e-3


def test_sensitivity_locations_near_source_and_jump(solver, problem):
    source_cell = (4, problem.n_cells // 2)
    jump_cell = (problem.n_cells // 2 - 1, problem.n_cells // 2)
    for cell in (source_cell, jump_cell):
        result = solver.sensitivity(*cell)
        finite_difference = solver.finite_difference_sensitivity(*cell)
        assert result.status == SUCCESS
        assert np.isfinite(result.sensitivity)
        assert relative_error(result.sensitivity,
                              finite_difference) < 1e-3


def test_repeated_locations_reuse_hierarchy(problem):
    solver = SensitivitySolver(problem, tol=1e-13)
    first = solver.sensitivity(2, 3)
    hierarchy_id = id(solver.multigrid)
    for cell in [(2, 4), (3, 3), (7, 7)]:
        result = solver.sensitivity(*cell)
        assert id(solver.multigrid) == hierarchy_id
        assert result.status == SUCCESS
    assert first.status == SUCCESS


def test_sensitivity_independent_of_direction_order(problem):
    solver = SensitivitySolver(problem, tol=1e-13)
    solver.solve_adjoint()
    ordered = solver.sensitivity(4, 6).sensitivity

    fresh = SensitivitySolver(problem, tol=1e-13)
    direct = fresh.sensitivity(4, 6).sensitivity
    np.testing.assert_allclose(ordered, direct, rtol=1e-12, atol=1e-12)


def test_stronger_contrast_keeps_correct_direction():
    problem = make_problem(n_cells=8, k_left=1.0, k_right=50.0)
    solver = SensitivitySolver(problem, tol=1e-12)
    result = solver.sensitivity(6, 4)
    reference = high_precision_sensitivity(
        problem, 6, 4, precision=45)
    assert np.sign(result.sensitivity) == np.sign(reference)

