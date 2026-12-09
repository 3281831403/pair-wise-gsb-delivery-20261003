"""共享的问题构造夹具与误差工具。"""

from __future__ import annotations

import numpy as np
import pytest

from adjoint_solver import SensitivitySolver

from tests.factories import make_problem


@pytest.fixture(scope="session")
def small_problem() -> ConvectionDiffusionProblem:
    return make_problem(n_cells=8)


@pytest.fixture(scope="session")
def problem() -> ConvectionDiffusionProblem:
    return make_problem(n_cells=16)


@pytest.fixture
def solver(problem) -> SensitivitySolver:
    return SensitivitySolver(problem, tol=1e-13)


def relative_error(value: float, reference: float) -> float:
    return abs(value - reference) / max(abs(reference), 1e-300)
