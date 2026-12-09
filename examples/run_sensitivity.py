"""端到端示例：正向场、伴随场、局部灵敏度与内存复核。

设置环境变量 ``RUN_HIGH_PRECISION=1`` 可额外运行 mpmath 高精度复核，
该复核在小网格上仍需约一分钟，默认关闭。
"""

from __future__ import annotations

import os

import numpy as np

from adjoint_solver import (ConvectionDiffusionProblem, SensitivitySolver,
                            gaussian_source,
                            high_precision_sensitivity,
                            measure_adjoint_footprint)


def main() -> None:
    problem = ConvectionDiffusionProblem(
        n_cells=16,
        k_left=1.0,
        k_right=5.0,
        interface=0.5,
        velocity=(0.4, 0.1),
        t_in=300.0,
        source=gaussian_source())
    solver = SensitivitySolver(problem, tol=1e-13)

    action = solver.check_linear_action()
    print(f"线性作用内积误差: {action['inner_product_error']:.3e}")

    forward = solver.solve_forward()
    adjoint = solver.solve_adjoint()
    print(f"正向: {forward.status}，{forward.iterations} 次 V-cycle，"
          f"相对残差 {forward.residual_ratio:.3e}")
    print(f"伴随: {adjoint.status}，{adjoint.iterations} 次 V-cycle，"
          f"相对残差 {adjoint.residual_ratio:.3e}")

    cell = (8, 8)
    result = solver.sensitivity(*cell)
    finite_difference = solver.finite_difference_sensitivity(*cell)
    print(f"单元 {cell} 灵敏度: {result.sensitivity:.10f}")
    print(f"双精度有限差分:   {finite_difference:.10f}")
    if os.environ.get("RUN_HIGH_PRECISION") == "1":
        reference = high_precision_sensitivity(
            problem, cell[0], cell[1], precision=35)
        print(f"高精度参考:       {reference:.10f}")

    footprint = measure_adjoint_footprint(
        SensitivitySolver(problem, verify_action=False))
    print(f"正向驻留 {footprint.forward_bytes} 字节，"
          f"伴随新增数据 {footprint.adjoint_data_bytes} 字节，"
          f"比例 {footprint.ratio:.4f}")


if __name__ == "__main__":
    main()
