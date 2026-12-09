"""带弱对流的稳态导热边值问题及其五点离散。

控制方程（二维单位正方形区域，带体热源 f）::

    -div(k(x, y) grad T) + c . grad T = f

边界条件：

* 左边界 x=0：Dirichlet 入口温度 ``T_in``；
* 上、下、右边界：齐次 Neumann（绝热壁面与出口）。

材料系数 ``k`` 为分片常数，在与网格对齐的界面上允许跳变。扩散通量在
单元界面上采用调和平均，保证跳变界面处的局部通量守恒；对流项采用中心
差分，因此离散矩阵一般是非对称的，但转置伴随仍有明确定义。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import scipy.sparse as sp


@dataclass(frozen=True)
class ConvectionDiffusionProblem:
    """一次完整的离散问题描述。

    Parameters
    ----------
    n_cells : int
        每个空间方向上的单元数，节点数为 ``n_cells + 1``。
    k_left, k_right : float
        界面左右两侧的材料导热系数。
    interface : float
        材料界面的 x 坐标，必须落在网格线上。
    velocity : tuple[float, float]
        恒定对流速度 ``(cx, cy)``。
    t_in : float
        左边界入口温度。
    source : callable
        ``source(x, y) -> float``，连续的体热源。
    """

    n_cells: int
    k_left: float
    k_right: float
    interface: float
    velocity: tuple[float, float]
    t_in: float
    source: object

    @property
    def n_nodes(self) -> int:
        return self.n_cells + 1

    @property
    def n_dof(self) -> int:
        return self.n_nodes * self.n_nodes

    @property
    def h(self) -> float:
        return 1.0 / self.n_cells

    def conductivity(self, x: np.ndarray) -> np.ndarray:
        """返回坐标 ``x`` 处的分片常数导热系数。"""
        x = np.asarray(x, dtype=float)
        return np.where(x < self.interface, self.k_left, self.k_right)

    def dof_index(self, i: int, j: int) -> int:
        """节点 ``(i, j)`` 的全局自由度编号，i 沿 x、j 沿 y。"""
        return i + j * self.n_nodes

    def outlet_dofs(self) -> np.ndarray:
        """出口（右边界）上的自由度编号。"""
        n = self.n_nodes
        return np.arange(n) * n + (n - 1)

    def functional_weights(self) -> np.ndarray:
        """出口平均温度泛函 J(T) = g.T @ T 的离散权重向量。"""
        g = np.zeros(self.n_dof)
        g[self.outlet_dofs()] = 1.0 / self.n_nodes
        return g

    def cell_dof(self, ci: int, cj: int) -> int:
        """返回单元 ``(ci, cj)`` 左下角节点的全局编号。

        灵敏度以单元导热系数为参数，参数单元与该锚点节点一一对应。
        """
        n_cells = self.n_cells
        if not (0 <= ci < n_cells and 0 <= cj < n_cells):
            raise ValueError("单元下标越界")
        return self.dof_index(ci, cj)


def _interface_conductivity(problem: ConvectionDiffusionProblem) -> np.ndarray:
    """计算 x 方向所有单元界面上的调和平均导热系数。

    返回形状 ``(n_cells + 1, n_nodes)`` 的数组，行对应界面 i=0..n_cells，
    列对应节点行 j=0..n_cells；同一界面沿 y 方向导热系数不变。
    """
    n_cells = problem.n_cells
    n_nodes = n_cells + 1
    h = problem.h
    x_centers = (np.arange(n_cells) + 0.5) * h
    k_cells = problem.conductivity(x_centers)

    k_face_x = np.empty((n_cells + 1, n_nodes), dtype=float)
    interior = 2.0 / (1.0 / k_cells[:-1] + 1.0 / k_cells[1:])
    k_face_x[1:-1, :] = interior[:, None]
    k_face_x[0, :] = k_cells[0]
    k_face_x[-1, :] = k_cells[-1]
    return k_face_x


def _assemble_rows(problem: ConvectionDiffusionProblem):
    """生成五点格式的 COO 三元组、右端项与 Dirichlet 自由度。

    Dirichlet 节点取单位行；内部行中指向 Dirichlet 节点的耦合被删除，
    其贡献移到右端项，保证内部行对角占优且离散系统保持方阵。
    """
    n = problem.n_nodes
    n_cells = problem.n_cells
    h = problem.h
    cx, cy = problem.velocity

    x = np.arange(n) * h
    xx, yy = np.meshgrid(x, x, indexing="ij")
    rhs = problem.source(xx, yy).reshape(-1) * h * h

    k_face_x = _interface_conductivity(problem)
    k_face_y = np.broadcast_to(
        problem.conductivity((np.arange(n_cells) + 0.5) * h)[:, None],
        (n_cells, n_cells + 1)).copy()

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []

    def add(row: int, col: int, value: float) -> None:
        rows.append(row)
        cols.append(col)
        vals.append(value)

    dirichlet_dofs: list[int] = []
    pending: list[tuple[int, int, float]] = []

    for j in range(n):
        for i in range(n):
            p = problem.dof_index(i, j)
            if i == 0:
                pending.append((p, p, 1.0))
                rhs[p] = problem.t_in
                dirichlet_dofs.append(p)
                continue

            west = k_face_x[i, j]
            east = k_face_x[i + 1, j] if i < n_cells else 0.0
            south = k_face_y[i - 1, j] if j > 0 else 0.0
            north = k_face_y[i - 1, j + 1] if j < n_cells else 0.0

            center = (west + east + south + north) / (h * h)
            pending.append((p, p, center))
            west_coefficient = -west / (h * h) + cx / (2.0 * h)
            if i < n_cells:
                add(p, problem.dof_index(i + 1, j),
                    -east / (h * h) - cx / (2.0 * h))
            if j > 0:
                add(p, problem.dof_index(i, j - 1),
                    -south / (h * h) + cy / (2.0 * h))
            if j < n_cells:
                add(p, problem.dof_index(i, j + 1),
                    -north / (h * h) - cy / (2.0 * h))
            if i - 1 == 0:
                rhs[p] -= west_coefficient * problem.t_in
            else:
                pending.append(
                    (p, problem.dof_index(i - 1, j), west_coefficient))

    for row, col, value in pending:
        add(row, col, value)
    return (np.asarray(rows), np.asarray(cols), np.asarray(vals),
            rhs, np.asarray(sorted(dirichlet_dofs), dtype=np.int64))


def assemble(problem: ConvectionDiffusionProblem):
    """组装离散算子 ``A`` 与右端项 ``b``，满足 ``A T = b``。

    Dirichlet 行被整体替换为单位行，非对称对流贡献保留在其余行中，
    因此 ``A`` 与转置问题 ``A.T`` 作用在同一自由度集合上。
    """
    rows, cols, vals, rhs, _ = _assemble_rows(problem)
    matrix = sp.coo_matrix((vals, (rows, cols)),
                           shape=(problem.n_dof, problem.n_dof)).tocsr()
    matrix.eliminate_zeros()
    return matrix, rhs


def parameter_derivative(problem: ConvectionDiffusionProblem,
                         ci: int, cj: int):
    """返回算子对单元 ``(ci, cj)`` 导热系数的导数 ``dA/dk_cell``。

    导数只影响包围该单元的四个界面调和平均，Dirichlet 单位行保持不变。
    返回与 ``A`` 同结构的稀疏矩阵，可重复用于不同参数位置。
    """
    n = problem.n_nodes
    n_cells = problem.n_cells
    h = problem.h
    if not (0 <= ci < n_cells and 0 <= cj < n_cells):
        raise ValueError("单元下标越界")

    x_centers = (np.arange(n_cells) + 0.5) * h
    k_cells = problem.conductivity(x_centers)
    k0 = k_cells[ci]

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []

    def add(row: int, col: int, value: float) -> None:
        rows.append(row)
        cols.append(col)
        vals.append(value)

    def face_derivative(neighbor_k: float) -> float:
        return 2.0 * neighbor_k * neighbor_k / (k0 + neighbor_k) ** 2

    def add_face(row_p: int, row_q: int, dk_face: float) -> None:
        """界面 (p, q) 上 dk_face 对扩散模板的贡献。"""
        weight = dk_face / (h * h)
        for row in (row_p, row_q):
            if row % n == 0:  # Dirichlet 单位行不受参数影响
                continue
            add(row, row_p, weight if row == row_p else -weight)
            add(row, row_q, weight if row == row_q else -weight)

    # x 方向：单元左界面 i=ci、右界面 i=ci+1，各覆盖上下两个节点行。
    x_faces = []
    if ci > 0:
        x_faces.append((ci, face_derivative(k_cells[ci - 1])))
    if ci < n_cells - 1:
        x_faces.append((ci + 1, face_derivative(k_cells[ci + 1])))
    for face_i, dk_face in x_faces:
        for jj in (cj, cj + 1):
            add_face(problem.dof_index(face_i - 1, jj),
                     problem.dof_index(face_i, jj), dk_face)

    # y 方向：材料只沿 x 跳变，同一 x 列内 k 相同，界面导数为 1。
    for ii in (ci, ci + 1):
        for face_j in (cj, cj + 1):
            add_face(problem.dof_index(ii, face_j),
                     problem.dof_index(ii, face_j + 1), 1.0)

    derivative = sp.coo_matrix(
        (vals, (rows, cols)), shape=(problem.n_dof, problem.n_dof)).tocsr()
    derivative.sum_duplicates()
    derivative.eliminate_zeros()
    return derivative


def gaussian_source(x0: float = 0.25, y0: float = 0.5,
                    sigma: float = 0.08, amplitude: float = 1.0):
    """生成一个局部高斯热源，供问题定义复用。"""

    def source(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        r2 = (x - x0) ** 2 + (y - y0) ** 2
        return amplitude * np.exp(-r2 / (2.0 * sigma * sigma))

    return source
