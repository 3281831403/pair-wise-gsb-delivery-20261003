"""加权雅可比平滑器。

默认平滑器是加权雅可比：它只用矩阵对角和矩阵向量乘，对角向量在正向
层级中一次性缓存，且算子是自转置的——伴随方向复用同一对角、同一
CSR 数据数组，不引入任何额外稀疏索引。
"""

from __future__ import annotations

import numpy as np
import scipy.sparse as sp


def weighted_jacobi(matrix, rhs: np.ndarray,
                    x: np.ndarray, diagonal: np.ndarray,
                    omega: float = 0.7, matvec=None) -> np.ndarray:
    """单步加权雅可比更新，``diagonal`` 由调用方缓存复用。

    ``matvec`` 用于传入零拷贝转置视图的矩阵向量乘；缺省时直接使用
    CSR 的 ``@`` 运算。
    """
    product = matrix @ x if matvec is None else matvec(x)
    x += omega * (rhs - product) / diagonal
    return x
