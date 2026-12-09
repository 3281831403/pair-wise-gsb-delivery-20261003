"""带弱对流导热问题的正向/离散伴随灵敏度求解包。

公开入口围绕 :class:`~adjoint_solver.solver.SensitivitySolver`：同一几何
多重网格层级同时服务 ``A T = b`` 与 ``A.T lambda = g``，伴随路径使用
零拷贝转置视图，并在返回结果前校验线性作用的内积一致性。
"""

from .memory import AdjointFootprint, measure_adjoint_footprint
from .multigrid import GeometricMultigrid, build_prolongation
from .problem import (ConvectionDiffusionProblem, assemble,
                      gaussian_source, parameter_derivative)
from .reference import high_precision_sensitivity, high_precision_solve
from .solver import (INCONSISTENT_ACTION, NOT_CONVERGED, SUCCESS,
                     FieldResult, SensitivityResult, SensitivitySolver,
                     solve_problem)

__all__ = [
    "AdjointFootprint",
    "ConvectionDiffusionProblem",
    "FieldResult",
    "GeometricMultigrid",
    "INCONSISTENT_ACTION",
    "NOT_CONVERGED",
    "SensitivityResult",
    "SensitivitySolver",
    "SUCCESS",
    "assemble",
    "build_prolongation",
    "gaussian_source",
    "high_precision_sensitivity",
    "high_precision_solve",
    "measure_adjoint_footprint",
    "parameter_derivative",
    "solve_problem",
]
