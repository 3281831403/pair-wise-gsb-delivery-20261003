"""正向/伴随求解、内积一致性与确定性测试。"""

from __future__ import annotations

import numpy as np

from adjoint_solver import (INCONSISTENT_ACTION, SUCCESS,
                            ConvectionDiffusionProblem, SensitivitySolver,
                            assemble)
from tests.factories import make_problem


def test_forward_matches_dense_direct(solver, problem):
    result = solver.solve_forward()
    assert result.status == SUCCESS
    reference = np.linalg.solve(solver.matrix.toarray(), solver.rhs)
    assert np.max(np.abs(result.field - reference)) < 1e-9


def test_adjoint_matches_dense_direct(solver, problem):
    result = solver.solve_adjoint()
    assert result.status == SUCCESS
    reference = np.linalg.solve(solver.matrix.T.toarray(),
                                solver.functional)
    assert np.max(np.abs(result.field - reference)) < 1e-9


def test_residual_reaches_tolerance(solver):
    result = solver.solve_forward()
    residual = solver.matrix @ result.field - solver.rhs
    assert np.linalg.norm(residual) / max(np.linalg.norm(solver.rhs), 1.0) \
        < 1e-11


def test_vcycle_transpose_inner_product(solver):
    report = solver.check_linear_action(n_samples=8)
    assert report["consistent"]
    assert report["inner_product_error"] < 1e-10


def test_inner_product_consistency_asymmetric_smoothing(problem):
    solver = SensitivitySolver(problem, pre_steps=1, post_steps=3,
                               tol=1e-13)
    report = solver.check_linear_action()
    assert report["consistent"]


def test_initial_guess_independence(problem):
    rng = np.random.default_rng(7)
    baseline = SensitivitySolver(problem, tol=1e-13)
    zero = baseline.solve_forward().field

    guesses = [
        rng.standard_normal(problem.n_dof),
        np.full(problem.n_dof, problem.t_in),
        rng.uniform(-50.0, 50.0, size=problem.n_dof),
    ]
    for guess in guesses:
        solver = SensitivitySolver(problem, tol=1e-13)
        result = solver.solve_forward(initial_guess=guess)
        np.testing.assert_allclose(result.field, zero, atol=1e-9, rtol=1e-9)


def test_adjoint_initial_guess_independence(problem):
    rng = np.random.default_rng(11)
    baseline = SensitivitySolver(problem, tol=1e-13)
    zero = baseline.solve_adjoint().field
    for guess in (rng.standard_normal(problem.n_dof),
                  np.ones(problem.n_dof)):
        solver = SensitivitySolver(problem, tol=1e-13)
        result = solver.solve_adjoint(initial_guess=guess)
        np.testing.assert_allclose(result.field, zero, atol=1e-9, rtol=1e-9)


def test_results_depend_only_on_current_configuration():
    problem_a = make_problem(n_cells=16, velocity=(0.4, 0.1))
    problem_b = make_problem(n_cells=16, velocity=(0.9, -0.2))
    solver_a_first = SensitivitySolver(problem_a, tol=1e-13)
    solver_a_first.solve_forward()
    solver_a_first.solve_adjoint()

    solver_b = SensitivitySolver(problem_b, tol=1e-13)
    field_b = solver_b.solve_forward().field

    solver_a_fresh = SensitivitySolver(problem_a, tol=1e-13)
    field_a = solver_a_fresh.solve_forward().field
    assert not np.allclose(field_a, field_b)


def test_request_history_does_not_change_results(problem):
    solver = SensitivitySolver(problem, tol=1e-13)
    solver.solve_adjoint()
    solver.solve_forward()
    solver.solve_adjoint()
    temperature = solver.solve_forward().field

    fresh = SensitivitySolver(problem, tol=1e-13)
    np.testing.assert_allclose(
        temperature, fresh.solve_forward().field, atol=1e-12, rtol=1e-12)


def test_non_convergence_returns_explicit_status(problem):
    solver = SensitivitySolver(problem, max_iterations=1, tol=1e-13)
    result = solver.solve_forward()
    assert result.status == "not_converged"
    assert result.field is None
    assert result.message


def test_inconsistent_action_returns_status(monkeypatch, problem):
    solver = SensitivitySolver(problem)

    def broken_check(*args, **kwargs):
        return {"consistent": False,
                "inner_product_error": 1.0,
                "coarse_transpose_error": 0.0}

    monkeypatch.setattr(solver, "check_linear_action", broken_check)
    result = solver.solve_forward()
    assert result.status == INCONSISTENT_ACTION
    assert result.field is None

