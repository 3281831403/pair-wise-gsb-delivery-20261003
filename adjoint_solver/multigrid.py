"""结构化网格上的几何多重网格层级与正向/伴随 V-cycle。

层级只在准备正向求解时构建一次：

* 每一层保存 CSR 算子、延拓 ``P`` 和限制 ``R = P.T``；
* 粗层算子由 Galerkin 公式 ``A_{l+1} = R A P`` 递推；
* 伴随路径只引用零拷贝转置视图 ``A.T``（CSC，共享底层数组）以及
  已经存在的 ``P/R``，不复制任何算子数据。

V-cycle 的每一步都按线性算子的精确转置排列，因此对任意 ``u, v`` 都有
``v.T M u = u.T M.T v``，与预平滑/后平滑步数是否对称无关。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla

from .smoothers import weighted_jacobi
from .transpose import TransposeCSRView


def _prolongation_1d(n_fine_cells: int) -> sp.csr_matrix:
    """一维线性插值，``n_fine_cells`` 必须为偶数。"""
    if n_fine_cells % 2:
        raise ValueError("每层网格单元数必须为偶数，才能几何粗化")
    n_fine = n_fine_cells + 1
    n_coarse = n_fine_cells // 2 + 1
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    for fine in range(n_fine):
        if fine % 2 == 0:
            rows.append(fine)
            cols.append(fine // 2)
            vals.append(1.0)
        else:
            left = fine // 2
            rows.extend((fine, fine))
            cols.extend((left, left + 1))
            vals.extend((0.5, 0.5))
    return sp.coo_matrix(
        (vals, (rows, cols)), shape=(n_fine, n_coarse)).tocsr()


def build_prolongation(n_fine_cells: int) -> sp.csr_matrix:
    """二维双线性延拓（两个一维插值的 Kronecker 积）。"""
    p1d = _prolongation_1d(n_fine_cells)
    return sp.kron(p1d, p1d, format="csr")


@dataclass
class Level:
    """单层多重网格数据。"""

    matrix: sp.csr_matrix
    prolongation: sp.csr_matrix | None
    restriction: sp.csr_matrix | None
    coarse_solve: object
    _transpose_view: TransposeCSRView | None = None
    _diagonal: np.ndarray | None = None

    @property
    def diagonal(self) -> np.ndarray:
        """缓存的矩阵对角，正向与伴随平滑共享。"""
        if self._diagonal is None:
            self._diagonal = self.matrix.diagonal()
        return self._diagonal

    def matrix_transpose(self) -> TransposeCSRView:
        """``A.T`` 的零拷贝视图，共享 CSR 的全部底层数组。"""
        if self._transpose_view is None:
            self._transpose_view = TransposeCSRView.from_csr(self.matrix)
        return self._transpose_view

    def adjoint_resident_bytes(self) -> int:
        """伴随视图新增的常驻字节数；零拷贝视图下始终为 0。"""
        if self._transpose_view is None:
            return 0
        return self._transpose_view.extra_nbytes()


class GeometricMultigrid:
    """正向与伴随共用的几何多重网格层级容器。"""

    def __init__(self, fine_matrix: sp.csr_matrix, n_cells: int,
                 coarse_cells: int = 2):
        if n_cells % 2:
            raise ValueError("最细网格单元数必须为偶数")
        self.levels: list[Level] = []
        matrix = fine_matrix
        cells = n_cells
        while True:
            if cells <= coarse_cells:
                self.levels.append(
                    Level(matrix, None, None,
                          spla.splu(matrix.tocsc())))
                break
            prolongation = build_prolongation(cells)
            restriction = prolongation.T.tocsr()
            coarse = (restriction @ matrix @ prolongation).tocsr()
            coarse.eliminate_zeros()
            self.levels.append(
                Level(matrix, prolongation, restriction, None))
            matrix = coarse
            cells //= 2

    @property
    def n_levels(self) -> int:
        return len(self.levels)

    @staticmethod
    def _residual_norm(matrix: sp.csr_matrix, rhs: np.ndarray,
                       x: np.ndarray) -> float:
        product = matrix.matvec(x) if isinstance(
            matrix, TransposeCSRView) else matrix @ x
        residual = rhs - product
        return float(np.linalg.norm(residual))

    def v_cycle(self, rhs: np.ndarray, x: np.ndarray,
                pre_steps: int = 2, post_steps: int = 2) -> np.ndarray:
        """正向 V-cycle：前向 GS 预平滑、后向 GS 后平滑。"""
        return self._v_cycle_forward(0, rhs, x, pre_steps, post_steps)

    def _v_cycle_forward(self, level_index: int, rhs: np.ndarray,
                         x: np.ndarray, pre_steps: int,
                         post_steps: int) -> np.ndarray:
        level = self.levels[level_index]
        if level.prolongation is None:
            x[:] = level.coarse_solve.solve(rhs)
            return x

        for _ in range(pre_steps):
            weighted_jacobi(level.matrix, rhs, x, level.diagonal)
        residual = rhs - level.matrix @ x
        coarse_rhs = level.restriction @ residual
        coarse_correction = np.zeros_like(coarse_rhs)
        self._v_cycle_forward(level_index + 1, coarse_rhs,
                              coarse_correction, pre_steps, post_steps)
        x += level.prolongation @ coarse_correction
        for _ in range(post_steps):
            weighted_jacobi(level.matrix, rhs, x, level.diagonal)
        return x

    def v_cycle_transpose(self, rhs: np.ndarray, x: np.ndarray,
                          pre_steps: int = 2,
                          post_steps: int = 2) -> np.ndarray:
        """伴随 V-cycle，作用在 ``A.T`` 上，是 :meth:`v_cycle` 的精确转置。

        雅可比平滑器自转置，但 V-cycle 的线性转置要求平滑序列整体
        反转：进入粗层前应用正向后平滑（``post_steps`` 次），粗层
        修正后再应用正向预平滑（``pre_steps`` 次）。粗求解取 LU 的
        转置求解，限制/延拓互为转置，因此整体是正向 V-cycle 的精确
        线性转置，与预/后步数是否对称无关。
        """
        return self._v_cycle_adjoint(0, rhs, x, pre_steps, post_steps)

    def _v_cycle_adjoint(self, level_index: int, rhs: np.ndarray,
                         x: np.ndarray, pre_steps: int,
                         post_steps: int) -> np.ndarray:
        level = self.levels[level_index]
        if level.prolongation is None:
            x[:] = level.coarse_solve.solve(rhs, trans="T")
            return x

        matrix_t = level.matrix_transpose()
        for _ in range(post_steps):
            weighted_jacobi(matrix_t, rhs, x, level.diagonal,
                            matvec=matrix_t.matvec)
        residual = rhs - matrix_t.matvec(x)
        coarse_rhs = level.prolongation.T @ residual
        coarse_correction = np.zeros_like(coarse_rhs)
        self._v_cycle_adjoint(level_index + 1, coarse_rhs,
                              coarse_correction, pre_steps, post_steps)
        x += level.restriction.T @ coarse_correction
        for _ in range(pre_steps):
            weighted_jacobi(matrix_t, rhs, x, level.diagonal,
                            matvec=matrix_t.matvec)
        return x

    def solve(self, rhs: np.ndarray, transpose: bool = False,
              initial_guess: np.ndarray | None = None,
              pre_steps: int = 2, post_steps: int = 2,
              tol: float = 1e-12, max_iterations: int = 200):
        """反复应用 V-cycle 直到相对残差收敛。

        Returns
        -------
        result : dict
            ``x``、``iterations``、``residual_ratio``、``converged``、
            ``residual_history``。失败时不抛异常，由调用方读取状态。
        """
        x = np.zeros_like(rhs) if initial_guess is None else initial_guess.copy()
        cycle = self.v_cycle_transpose if transpose else self.v_cycle
        matrix = (self.levels[0].matrix_transpose() if transpose
                  else self.levels[0].matrix)

        rhs_norm = float(np.linalg.norm(rhs))
        scale = max(rhs_norm, 1.0)
        initial_residual = self._residual_norm(matrix, rhs, x)
        history = [initial_residual]
        converged = initial_residual <= tol * scale
        iterations = 0
        while not converged and iterations < max_iterations:
            cycle(rhs, x, pre_steps=pre_steps, post_steps=post_steps)
            iterations += 1
            residual_norm = self._residual_norm(matrix, rhs, x)
            history.append(residual_norm)
            if not np.isfinite(residual_norm):
                break
            converged = residual_norm <= tol * scale
        return {
            "x": x,
            "iterations": iterations,
            "residual_ratio": history[-1] / scale,
            "converged": bool(converged),
            "residual_history": np.asarray(history),
        }

    def resident_arrays(self, include_adjoint: bool = True) -> list[np.ndarray]:
        """层级实际驻留的全部 numpy 底层数组，用于内存核算。

        转置视图共享 CSR 的数据与索引数组，因此两种模式统计的数组
        相同；伴随的额外驻留由 :meth:`adjoint_resident_bytes` 报告。
        """
        arrays: list[np.ndarray] = []
        seen: set[int] = set()

        def add(array: np.ndarray) -> None:
            if id(array) not in seen:
                seen.add(id(array))
                arrays.append(array)

        for level in self.levels:
            matrix = level.matrix
            add(matrix.data)
            add(matrix.indices)
            add(matrix.indptr)
            add(level.diagonal)
            if level.prolongation is not None:
                prolongation = level.prolongation
                add(prolongation.data)
                add(prolongation.indices)
                add(prolongation.indptr)
                restriction = level.restriction
                add(restriction.data)
                add(restriction.indices)
                add(restriction.indptr)
        return arrays

    def adjoint_resident_bytes(self) -> int:
        """伴随方向新增的数据/索引驻留字节数（零拷贝视图下为 0）。"""
        return sum(level.adjoint_resident_bytes()
                   for level in self.levels)

    def activate_adjoint_storage(self) -> None:
        """一次性实例化所有层级的零拷贝转置视图（不复制数据数组）。"""
        for level in self.levels:
            _ = level.matrix_transpose()

