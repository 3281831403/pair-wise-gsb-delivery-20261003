"""正向与伴随层级的驻留内存核算。

正向层级的稀疏数组通过 :meth:`numpy.ndarray.nbytes` 直接统计；伴随路径
只产生零拷贝转置视图，因此新增的“数据驻留量”严格为零。为覆盖视图
对象本身与调用期临时量，再用 :mod:`tracemalloc` 测量启用伴随方向时
Python 分配器新增的驻留峰值。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import tracemalloc

from .solver import SensitivitySolver


@dataclass
class AdjointFootprint:
    """一次伴随启用过程的内存核算结果。"""

    forward_bytes: int
    adjoint_data_bytes: int
    adjoint_peak_python_bytes: int
    ratio: float

    @property
    def within_ten_percent(self) -> bool:
        return self.ratio <= 0.10


def measure_adjoint_footprint(solver: SensitivitySolver,
                              rhs=None) -> AdjointFootprint:
    """测量伴随方向相对已准备正向层级的新增驻留量。

    测量期间会实际执行一次伴随 V-cycle，确保所有转置视图都被实例化。
    """
    forward_bytes = solver.forward_resident_bytes()
    adjoint_data_bytes = solver.adjoint_extra_bytes()

    target_rhs = solver.functional if rhs is None else rhs
    tracemalloc.start()
    tracemalloc.clear_traces()
    current_before, _ = tracemalloc.get_traced_memory()
    solver.multigrid.v_cycle_transpose(
        target_rhs, np.zeros_like(target_rhs))
    current_after, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    ratio = adjoint_data_bytes / max(forward_bytes, 1)
    return AdjointFootprint(
        forward_bytes=forward_bytes,
        adjoint_data_bytes=adjoint_data_bytes,
        adjoint_peak_python_bytes=max(0, current_after - current_before),
        ratio=ratio)
