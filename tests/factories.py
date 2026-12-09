"""测试共享的问题构造与误差工具。"""

from __future__ import annotations

from adjoint_solver import (ConvectionDiffusionProblem,
                            gaussian_source)


def make_problem(n_cells: int = 16,
                 velocity=(0.4, 0.1),
                 k_left: float = 1.0,
                 k_right: float = 5.0) -> ConvectionDiffusionProblem:
    return ConvectionDiffusionProblem(
        n_cells=n_cells,
        k_left=k_left,
        k_right=k_right,
        interface=0.5,
        velocity=velocity,
        t_in=300.0,
        source=gaussian_source(x0=0.25, y0=0.5, sigma=0.08))


def relative_error(value: float, reference: float) -> float:
    return abs(value - reference) / max(abs(reference), 1e-300)
