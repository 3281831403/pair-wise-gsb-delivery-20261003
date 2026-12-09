"""零拷贝转置视图。

CSR 矩阵 ``A`` 的三元组（``data``、列索引、行指针）同时可解释为
``A.T`` 的 CSC 三元组。:class:`TransposeCSRView` 只持有这三个共享
数组的引用，不复制任何数值或索引，即可计算 ``A.T @ x``。

默认的加权雅可比平滑器是自转置的，伴随 V-cycle 仅需要转置矩阵向量乘
和共享的对角向量，因此整个伴随方向的新增稀疏数据驻留为零。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import scipy.sparse as sp


@dataclass
class TransposeCSRView:
    """把 CSR 数组解释为其转置矩阵的轻量视图。"""

    data: np.ndarray
    csr_indices: np.ndarray
    csr_indptr: np.ndarray
    shape: tuple[int, int]

    @classmethod
    def from_csr(cls, matrix: sp.csr_matrix) -> "TransposeCSRView":
        return cls(matrix.data, matrix.indices, matrix.indptr,
                   (matrix.shape[1], matrix.shape[0]))

    def matvec(self, vector: np.ndarray) -> np.ndarray:
        """计算 ``A.T @ vector``，底层数组与原 CSR 完全共享。"""
        result = np.zeros(self.shape[0], dtype=vector.dtype)
        for row in range(self.shape[1]):
            start, end = self.csr_indptr[row], self.csr_indptr[row + 1]
            value = vector[row]
            result[self.csr_indices[start:end]] += (
                self.data[start:end] * value)
        return result

    def extra_nbytes(self) -> int:
        """视图不持有任何独立数据数组，新增驻留始终为零。"""
        return 0
