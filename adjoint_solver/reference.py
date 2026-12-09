"""高精度离散参考解与灵敏度。

使用 mpmath 的任意精度稠密 LU 分解求解同一份离散算子，而不是求解更细
网格上的连续问题：因此误差界限衡量的是双精度求解路径相对于“同一离散
问题高精度答案”的偏差，可直接用于复核符号与方向。
"""

from __future__ import annotations

import mpmath
import numpy as np

from .problem import (ConvectionDiffusionProblem, _assemble_rows,
                      parameter_derivative)


def _mp_matrix_from_problem(problem: ConvectionDiffusionProblem,
                            precision: int):
    mpmath.mp.dps = precision
    rows, cols, vals, rhs, _ = _assemble_rows(problem)
    size = problem.n_dof
    matrix = mpmath.zeros(size)
    for row, col, value in zip(rows, cols, vals):
        matrix[int(row), int(col)] = mpmath.mpf(float(value))
    vector = mpmath.matrix([mpmath.mpf(float(value)) for value in rhs])
    return matrix, vector


def high_precision_solve(problem: ConvectionDiffusionProblem,
                         precision: int = 50):
    """返回高精度正向温度场、伴随场与出口泛函值。"""
    matrix, rhs = _mp_matrix_from_problem(problem, precision)
    temperature = mpmath.lu_solve(matrix, rhs)

    g = mpmath.matrix([mpmath.mpf(float(value))
                       for value in problem.functional_weights()])
    adjoint = mpmath.lu_solve(matrix.T, g)
    functional = sum(g[i] * temperature[i] for i in range(len(g)))
    return {
        "temperature": np.asarray([float(value) for value in temperature]),
        "adjoint": np.asarray([float(value) for value in adjoint]),
        "functional": float(functional),
    }


def high_precision_sensitivity(problem: ConvectionDiffusionProblem,
                               ci: int, cj: int,
                               precision: int = 50,
                               finite_step: float | None = None):
    """高精度中心有限差分灵敏度，作为双精度伴随灵敏度的独立参考。

    有限差分在 mpmath 高精度下完成，步长默认取 ``10**(-precision/4)``，
    从而同时压低截断误差与舍入误差。
    """
    mpmath.mp.dps = precision
    step = (mpmath.mpf(10) ** (-precision // 4)
            if finite_step is None else mpmath.mpf(str(finite_step)))
    derivative = parameter_derivative(problem, ci, cj).tocoo()
    size = problem.n_dof
    base, rhs = _mp_matrix_from_problem(problem, precision)
    g = mpmath.matrix([mpmath.mpf(float(value))
                       for value in problem.functional_weights()])

    def functional_with(scale: mpmath.mpf) -> mpmath.mpf:
        matrix = base.copy()
        for row, col, value in zip(derivative.row, derivative.col,
                                   derivative.data):
            matrix[int(row), int(col)] += scale * mpmath.mpf(float(value))
        temperature = mpmath.lu_solve(matrix, rhs)
        return sum(g[i] * temperature[i] for i in range(size))

    j_plus = functional_with(step)
    j_minus = functional_with(-step)
    return float((j_plus - j_minus) / (2 * step))
