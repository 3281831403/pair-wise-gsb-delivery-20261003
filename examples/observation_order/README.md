# Observation-order certificates

这个短练习用两个更新写一个 `Nat × Nat` 状态的两个槽位：

- 先写第一槽 `3`，再写第二槽 `7`：轨迹是 `[(3, 0), (3, 7)]`。
- 先写第二槽 `7`，再写第一槽 `3`：轨迹是 `[(0, 7), (3, 7)]`。

两条轨迹的最终状态都是 `(3, 7)`，但第一条记录分别是 `(3, 0)` 和 `(0, 7)`。
因此，终态交换成立；完整事件序列的无条件交换不成立；只观察最后时刻的小使用方
可以得到一个有明确边界的等价结论。

## 证书分层

| 当前确证范围 | Lean 证书 | 结果 |
| --- | --- | --- |
| 终态一致 | `final_state_exchange`, `canonical_final_states_are_both_3_7` | 两边最终都是 `(3, 7)` |
| 完整观察一致 | `canonical_traces_are_not_exchangeable`, `canonical_first_records_differ` | 轨迹不等，提供原条件下的反例 |
| 只观察最后时刻 | `final_point_view_agrees`, `final_point_view_general` | 两个视图都是 `[(3, 7)]` |
| 同时观察首、末时刻 | `first_and_final_views_differ` | 两个视图分别为两条完整轨迹 |
| 扩大到初始时刻 | `expanded_initial_view_differs` | 差异仍存在 |
| 第一步允许不产生事件 | `silent_first_emission_view_agrees` | 过滤后只保留相同的末事件；首记录差异保持未确证 |
| 第二步允许不产生事件且只留首记录 | `suppress_final_first_view_differs` | 可见记录仍是 `[(3, 0)]` 与 `[(0, 7)]` |
| 两步都不产生事件 | `both_silent_emission_is_vacuous` | 空视图相等，但标记为无信息量 |

主阶梯定理是 `observation_order_ladder`。它把终态、首记录和末时刻判定放在同一个
内核编译中；`lean` 对整个文件返回退出码 `0`，并打印各关键定理的公理依赖。

## 直接重放 Lean 证书

在仓库根目录执行（若 `lean` 不在 `PATH`，可设置 `LEAN_BIN`，或把
`F:\GSB\batches\lowlevel-formal-20261209\tools\lean\lean-4.33.1-windows\bin`
加入 `PATH`）：

```powershell
lean -M 512 examples\observation_order\ObservationOrder.lean
```

实际关键输出为：

```text
[(3, 0), (3, 7)]
[(0, 7), (3, 7)]
(3, 7)
(3, 7)
ObservationOrder.ScopeVerdict.equivalent
ObservationOrder.ScopeVerdict.different
ObservationOrder.ScopeVerdict.different
ObservationOrder.ScopeVerdict.empty
```

## 运行分层证明工具和交互窗口复核

```powershell
.\.venv\Scripts\python.exe -m leanclient.observation_certificates `
  --with-lsp `
  --output examples\observation_order\verification-report.json
```

该命令会：

1. 用纯 Python 模型计算终态、完整轨迹、显式 scope 和静默事件策略；
2. 用同一个有界 `lean -M 512` 编译 `ObservationOrder.lean`；
3. 核对 Lean 实际输出的两条轨迹和所有映射定理名；
4. 通过 `leanclient.LeanLSPClient` 打开本目录的最小 Lake 工程；
5. 读取诊断、递归收集文档符号，并查询 `final_point_view_agrees` 与
   `first_and_final_views_differ` 两个目标；
6. 写入 `verification-report.json`，其中包含内核回执、源码 SHA-256、
   逐步台账、预算和 LSP 回执。

默认预算是 Lean 超时 `20s`、内存 `512MB`、LSP 诊断等待 `8s`、最多 `8` 个
RPC 请求和 `1` 个打开文件。当前报告中的 LSP 观测请求数为 `5`。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests/unit/test_observation_certificates.py `
  tests/integration/test_observation_order_certificates.py `
  -q -p no:cacheprovider
```

新增单元测试不启动 Lean；集成测试会在找到 Lean 4 时真实重放内核和
leanclient 窗口，找不到工具链时跳过。

## 边界语义

- 终态证书只支持“最终存储值相同”，不能替代完整轨迹相等。
- 末时刻 scope 的正向等价只在 `points = [1]`（或等价的末点投影）下成立。
- 把 scope 扩大到首时刻后，工具必须报告区分，而不是沿用旧 scope 的通过结论。
- 某一步被允许不产生事件时，只报告该过滤策略下实际成立的结论；被过滤掉的
  中间差异保留在 `unresolved` 和 `ledger.visible_gap` 中。
- 空观察范围的相等是平凡结论，报告中标记为 `vacuous_observation`。
