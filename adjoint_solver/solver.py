"""正向温度场、离散伴随场与局部材料灵敏度的统一求解入口。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .multigrid import GeometricMultigrid
from .problem import (ConvectionDiffusionProblem, assemble,
                      parameter_derivative)


SUCCESS = "success"
NOT_CONVERGED = "not_converged"
INCONSISTENT_ACTION = "inconsistent_action"


@dataclass
class FieldResult:
    """一次线性求解（正向或伴随）的完整结果。"""

    status: str
    field: np.ndarray | None
    iterations: int
    residual_ratio: float
    residual_history: np.ndarray
    message: str = ""

    @property
    def converged(self) -> bool:
        return self.status == SUCCESS


@dataclass
class SensitivityResult:
    """局部材料系数灵敏度请求的结果。"""

    status: str
    cell: tuple[int, int]
    sensitivity: float | None
    forward: FieldResult
    adjoint: FieldResult
    finite_difference: float | None = None
    message: str = ""

    @property
    def converged(self) -> bool:
        return self.status == SUCCESS


@dataclass
class _SolverConfig:
    pre_steps: int
    post_steps: int
    tol: float
    max_iterations: int
    verify_action: bool
    action_tol: float


class SensitivitySolver:
    """持有单一几何多重网格层级，重复服务正向与伴随两个方向。

    层级在构造时只按当前问题的系数与边界构建一次；伴随方向不复制算子，
    只通过零拷贝转置视图复用。对象不缓存任何依赖历史方向的状态，因此
    先做哪个方向、是否切换初始猜测，都不会改变已成功请求的结果。
    """

    def __init__(self, problem: ConvectionDiffusionProblem,
                 pre_steps: int = 2, post_steps: int = 2,
                 tol: float = 1e-12, max_iterations: int = 200,
                 verify_action: bool = True,
                 action_tol: float = 1e-9):
        self.problem = problem
        self._config = _SolverConfig(
            pre_steps=pre_steps, post_steps=post_steps, tol=tol,
            max_iterations=max_iterations, verify_action=verify_action,
            action_tol=action_tol)
        matrix, rhs = assemble(problem)
        self.matrix = matrix
        self.rhs = rhs
        self.functional = problem.functional_weights()
        self.multigrid = GeometricMultigrid(matrix, problem.n_cells)
        self._action_consistent: bool | None = None

    def check_linear_action(self, n_samples: int = 6,
                            seed: int = 12345) -> dict:
        """核验 V-cycle 与其转置的双线性内积一致性。

        对随机向量 ``u, v`` 检查 ``v.T M u == u.T M.T v``，同时检查
        Galerkin 粗化保持转置关系 ``(R A P).T = P.T A.T R.T``。
        结果只依赖当前层级，不依赖对象之前服务过的方向。
        """
        rng = np.random.default_rng(seed)
        config = self._config
        errors: list[float] = []
        n_dof = self.matrix.shape[0]
        for _ in range(n_samples):
            u = rng.standard_normal(n_dof)
            v = rng.standard_normal(n_dof)
            mu = self.multigrid.v_cycle(
                u, np.zeros(n_dof),
                pre_steps=config.pre_steps, post_steps=config.post_steps)
            mtv = self.multigrid.v_cycle_transpose(
                v, np.zeros(n_dof),
                pre_steps=config.pre_steps, post_steps=config.post_steps)
            left = v @ mu
            right = u @ mtv
            errors.append(abs(left - right)
                          / max(1.0, abs(left), abs(right)))

        coarse_errors: list[float] = []
        for level in self.multigrid.levels[:-1]:
            coarse = level.restriction @ level.matrix @ level.prolongation
            transpose = (level.prolongation.T
                         @ level.matrix.T @ level.restriction.T)
            diff = (coarse.T - transpose).data
            if diff.size:
                scale = max(1.0, float(np.abs(coarse.data).max()))
                coarse_errors.append(float(np.max(np.abs(diff)) / scale))

        max_error = max(errors)
        max_coarse_error = max(coarse_errors, default=0.0)
        consistent = (max_error < config.action_tol
                      and max_coarse_error < config.action_tol)
        self._action_consistent = consistent
        return {
            "consistent": consistent,
            "inner_product_error": max_error,
            "coarse_transpose_error": max_coarse_error,
        }

    def _guard_action(self) -> str | None:
        if not self._config.verify_action:
            self._action_consistent = True
            return None
        report = self.check_linear_action()
        if report["consistent"]:
            return None
        return ("线性作用与其转置不一致："
                f"内积误差 {report['inner_product_error']:.3e}，"
                f"粗层转置误差 {report['coarse_transpose_error']:.3e}")

    def _wrap(self, transpose: bool, report: dict) -> FieldResult:
        if not np.all(np.isfinite(report["x"])) \
                or not np.all(np.isfinite(report["residual_history"])):
            return FieldResult(NOT_CONVERGED, None, report["iterations"],
                               report["residual_ratio"],
                               report["residual_history"],
                               "求解过程中出现非有限值")
        if not report["converged"]:
            return FieldResult(
                NOT_CONVERGED, None, report["iterations"],
                report["residual_ratio"], report["residual_history"],
                f"相对残差 {report['residual_ratio']:.3e} 未达到容差")
        return FieldResult(SUCCESS, report["x"], report["iterations"],
                           report["residual_ratio"],
                           report["residual_history"])

    def solve_forward(self, initial_guess: np.ndarray | None = None) -> FieldResult:
        """求解 ``A T = b``，返回正向温度场。"""
        message = self._guard_action()
        if message is not None:
            return FieldResult(INCONSISTENT_ACTION, None, 0, np.inf,
                               np.array([]), message)
        config = self._config
        report = self.multigrid.solve(
            self.rhs, transpose=False, initial_guess=initial_guess,
            pre_steps=config.pre_steps, post_steps=config.post_steps,
            tol=config.tol, max_iterations=config.max_iterations)
        return self._wrap(False, report)

    def solve_adjoint(self, initial_guess: np.ndarray | None = None) -> FieldResult:
        """求解离散伴随 ``A.T lambda = g``，``g`` 为出口泛函权重。"""
        self.activate_adjoint()
        message = self._guard_action()
        if message is not None:
            return FieldResult(INCONSISTENT_ACTION, None, 0, np.inf,
                               np.array([]), message)
        config = self._config
        report = self.multigrid.solve(
            self.functional, transpose=True, initial_guess=initial_guess,
            pre_steps=config.pre_steps, post_steps=config.post_steps,
            tol=config.tol, max_iterations=config.max_iterations)
        return self._wrap(True, report)

    def sensitivity(self, ci: int, cj: int,
                    initial_guess: np.ndarray | None = None,
                    adjoint_guess: np.ndarray | None = None) -> SensitivityResult:
        """计算出口平均温度对单元 ``(ci, cj)`` 导热系数的灵敏度。

        离散伴随恒等式给出 ``dJ/dk = -lambda.T (dA/dk) T``。两个方向
        复用同一层级，结果只取决于当前问题与请求单元。
        """
        forward = self.solve_forward(initial_guess)
        adjoint = self.solve_adjoint(adjoint_guess)
        if forward.status != SUCCESS:
            return SensitivityResult(forward.status, (ci, cj), None,
                                     forward, adjoint,
                                     message=forward.message)
        if adjoint.status != SUCCESS:
            return SensitivityResult(adjoint.status, (ci, cj), None,
                                     forward, adjoint,
                                     message=adjoint.message)
        derivative = parameter_derivative(self.problem, ci, cj)
        value = float(-adjoint.field @ (derivative @ forward.field))
        return SensitivityResult(SUCCESS, (ci, cj), value, forward, adjoint)

    def finite_difference_sensitivity(self, ci: int, cj: int,
                                      delta: float | None = None) -> float:
        """用中心有限差分复核灵敏度，仅用于测试与独立复核。

        扰动直接施加在解析导数矩阵 ``dA/dk`` 上，因此不依赖伴随路径。
        """
        step = delta if delta is not None else np.sqrt(np.finfo(float).eps)
        derivative = parameter_derivative(self.problem, ci, cj)
        matrix_plus = self.matrix + step * derivative
        matrix_minus = self.matrix - step * derivative
        temperature_plus = np.linalg.solve(matrix_plus.toarray(), self.rhs)
        temperature_minus = np.linalg.solve(matrix_minus.toarray(), self.rhs)
        j_plus = float(self.functional @ temperature_plus)
        j_minus = float(self.functional @ temperature_minus)
        return (j_plus - j_minus) / (2.0 * step)

    def forward_resident_bytes(self) -> int:
        """仅正向路径所需稀疏数组的驻留字节数（不含伴随转置视图）。"""
        return sum(array.nbytes
                   for array in
                   self.multigrid.resident_arrays(include_adjoint=False))

    def adjoint_extra_bytes(self) -> int:
        """启用伴随方向后新增的常驻字节数。

        转置视图只共享正向 CSR 的数值与索引数组，默认雅可比路径的
        新增稀疏数据驻留为零。
        """
        return self.multigrid.adjoint_resident_bytes()

    def activate_adjoint(self) -> None:
        """显式准备伴随转置层级，供内存测量与重复伴随求解复用。"""
        self.multigrid.activate_adjoint_storage()


def solve_problem(problem: ConvectionDiffusionProblem, **kwargs) -> SensitivitySolver:
    """便捷入口：构建 :class:`SensitivitySolver`，层级随后可重复使用。"""
    return SensitivitySolver(problem, **kwargs)
