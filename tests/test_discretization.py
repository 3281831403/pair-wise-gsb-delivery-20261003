"""离散算子、边界条件与材料界面的单元测试。"""

from __future__ import annotations

import numpy as np

from adjoint_solver import assemble, parameter_derivative


def test_dirichlet_rows_are_identity(small_problem):
    matrix, rhs = assemble(small_problem)
    entry_nodes = [small_problem.dof_index(0, j)
                   for j in range(small_problem.n_nodes)]
    for dof in entry_nodes:
        row = matrix.getrow(dof)
        assert row.nnz == 1
        assert row[0, dof] == 1.0
        assert rhs[dof] == small_problem.t_in


def test_interior_rows_have_no_dirichlet_coupling(small_problem):
    matrix, _ = assemble(small_problem)
    entry_nodes = {small_problem.dof_index(0, j)
                   for j in range(small_problem.n_nodes)}
    for dof in range(matrix.shape[0]):
        if dof in entry_nodes:
            continue
        cols = set(matrix.getrow(dof).nonzero()[1])
        assert cols.isdisjoint(entry_nodes)


def test_convection_makes_operator_nonsymmetric(small_problem):
    matrix, _ = assemble(small_problem)
    symmetric_norm = abs((matrix - matrix.T).data).max()
    assert symmetric_norm > 0.0


def test_zero_velocity_operator_is_symmetric():
    problem = _problem_with_velocity((0.0, 0.0))
    matrix, _ = assemble(problem)
    np.testing.assert_allclose(matrix.toarray(), matrix.T.toarray(),
                               atol=1e-12)


def test_matrix_nonsingular(small_problem):
    matrix, _ = assemble(small_problem)
    determinant = np.linalg.det(matrix.toarray())
    assert abs(determinant) > 0.0


def test_parameter_derivative_matches_finite_difference(small_problem):
    matrix, _ = assemble(small_problem)
    ci, cj = 3, 4
    derivative = parameter_derivative(small_problem, ci, cj)
    step = np.sqrt(np.finfo(float).eps)
    perturbed = matrix + step * derivative
    np.testing.assert_allclose(
        derivative.toarray(),
        (perturbed - matrix).toarray() / step, atol=1e-8)


def test_parameter_derivative_preserves_dirichlet(small_problem):
    derivative = parameter_derivative(small_problem, 2, 2)
    entry_nodes = [small_problem.dof_index(0, j)
                   for j in range(small_problem.n_nodes)]
    for dof in entry_nodes:
        assert derivative.getrow(dof).nnz == 0


def _problem_with_velocity(velocity):
    from tests.factories import make_problem
    return make_problem(velocity=velocity)

