# 正向/离散伴随灵敏度求解器

`adjoint_solver` 针对带弱对流的稳态导热边值问题

```
-div(k grad T) + c . grad T = f
```

提供正向温度场、离散伴随场与局部材料系数灵敏度，全部基于同一份几何
多重网格层级。

## 问题与离散

* 二维单位正方形，左边界为 Dirichlet 入口温度，其余边界齐次 Neumann；
* 导热系数 `k` 分片常数，界面处采用调和平均保证局部通量守恒；
* 对流项中心差分，离散矩阵 `A` 一般非对称，伴随求解 `A.T lambda = g`；
* 出口泛函 `J(T) = g.T T` 取出口平均温度。

## 基本用法

```python
from adjoint_solver import (ConvectionDiffusionProblem,
                            SensitivitySolver, gaussian_source)

problem = ConvectionDiffusionProblem(
    n_cells=32,
    k_left=1.0,
    k_right=5.0,
    interface=0.5,
    velocity=(0.4, 0.1),
    t_in=300.0,
    source=gaussian_source())

solver = SensitivitySolver(problem, tol=1e-13)
forward = solver.solve_forward()
adjoint = solver.solve_adjoint()
sensitivity = solver.sensitivity(ci=10, cj=20)
```

返回对象携带明确状态：`success`、`not_converged` 或
`inconsistent_action`，失败时场数据为 `None` 并附带诊断信息，调用方
无需依赖异常判断成败。

## 一致性保证

* 每次求解前用随机向量核验 `v.T M u == u.T M.T v`，覆盖预/后平滑
  步数不对称的情形；
* Galerkin 粗化满足 `(R A P).T = P.T A.T R.T`；
* 结果只取决于当前系数、边界与请求方向，与初始猜测、平滑配置之外的
  历史调用无关。

## 内存与复用

* 多重网格层级只构建一次，重复求不同位置灵敏度时复用全部粗层；
* 伴随方向通过零拷贝转置视图复用 CSR 数值数组，默认雅可比路径的新增
  稀疏数据驻留为零，远低于正向层级的一成；
* `measure_adjoint_footprint` 同时报告数据驻留与 Python 临时分配峰值。

## 高精度复核

`high_precision_solve` 与 `high_precision_sensitivity` 使用 mpmath
任意精度 LU，对同一份离散算子给出参考场与参考灵敏度，用于双精度误差
界限与灵敏度方向复核。
