"""伴随层级驻留内存与正向质量不回退测试。"""

from __future__ import annotations

from adjoint_solver import SensitivitySolver, measure_adjoint_footprint
from tests.factories import make_problem


def test_adjoint_extra_within_ten_percent():
    problem = make_problem(n_cells=32)
    solver = SensitivitySolver(problem, verify_action=False)
    forward_bytes = solver.forward_resident_bytes()
    solver.activate_adjoint()
    extra_bytes = solver.adjoint_extra_bytes()
    assert extra_bytes <= 0.10 * forward_bytes


def test_footprint_report_flags_compliance():
    problem = make_problem(n_cells=32)
    solver = SensitivitySolver(problem, verify_action=False)
    footprint = measure_adjoint_footprint(solver)
    assert footprint.within_ten_percent
    assert footprint.forward_bytes > 0


def test_transpose_view_shares_value_arrays():
    problem = make_problem(n_cells=16)
    solver = SensitivitySolver(problem, verify_action=False)
    level = solver.multigrid.levels[0]
    view = level.matrix_transpose()
    assert view.data is level.matrix.data


def test_forward_quality_unchanged_after_adjoint(problem):
    solver = SensitivitySolver(problem, tol=1e-13)
    before = solver.solve_forward()
    solver.solve_adjoint()
    after = solver.solve_forward()
    assert before.iterations == after.iterations
    assert after.residual_ratio <= 1e-11

