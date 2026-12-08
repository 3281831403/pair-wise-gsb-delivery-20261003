# 74875 Lean tactic 回退追踪交付说明

本次交付位于 `tactic_trace_delivery/`，使用当前工作区的 `lean_interact`
和本机 Lean 4.33.1 工具链。所有 Lean 样本均为纯 Lean core 文件，可直接用
`lean.exe` 独立编译；Python 分析层读取真实 LeanInteract REPL 的
InfoTree、`allTactics` 和 `declarations` 响应。

## 交付结论

- `tactic_trace_delivery/lean/Equivalence.lean:60` 补齐了缺失的反向证明
  `isEven_reverse`；正向证明在 `tactic_trace_delivery/lean/Equivalence.lean:44`，
  两向组合在 `tactic_trace_delivery/lean/Equivalence.lean:69`。
- 回退臂在 `tactic_trace_delivery/lean/Equivalence.lean:62` 用
  `refine ⟨?w, ?h⟩` 真实产生 witness 与 equality 两个子目标；
  `tactic_trace_delivery/lean/Equivalence.lean:63` 真正关闭 witness 目标；
  `tactic_trace_delivery/lean/Equivalence.lean:64` 引入与顶层辅助事实同名的局部
  `parity_bridge`，`tactic_trace_delivery/lean/Equivalence.lean:65` 因类型不匹配失败。
- 回退后的成功臂在 `tactic_trace_delivery/lean/Equivalence.lean:66` 引用真正参与
  最终证明的顶层 `TacticTraceDelivery.parity_bridge`
  （定义于 `tactic_trace_delivery/lean/Equivalence.lean:36`）和局部假设 `h`。
- 只差一个条件的对照样本位于
  `tactic_trace_delivery/lean/TraceSamples.lean:52`（`hcond : n % 2 = 1`，回退）
  与 `tactic_trace_delivery/lean/TraceSamples.lean:61`
  （`hcond : n % 2 = 0`，第一次成功）；两者的外层 `first` 战术块字节级相同。
- 宏展开安全样本在 `tactic_trace_delivery/lean/TraceSamples.lean:47`；
  预算风暴在 `tactic_trace_delivery/lean/BudgetStorm.lean`，包含 40 个短失败臂和
  1 个 `omega` 成功臂。

## 题面要求映射

| 要求 | 实现与证据 |
| --- | --- |
| 组合命令先尝试分支、真实产生子目标、回退再闭合 | `tracekit/analyzer.py` 重建 branch、`goalsBefore/After`、`goal_effect` 和提交分支；报告见 `reports/Equivalence.isEven_reverse.short.json` 与 `reports/raw/Equivalence.raw.json`。 |
| 保留失败尝试的原始观察 | `reports/raw/*.raw.json` 保存未改写 REPL 响应；`reports/raw/*.replay.json` 保存独立失败臂回放和 Lean 诊断；`TraceReport.get_failed_attempt("arm0")` 返回完整观察。 |
| 明确真正推进状态的步骤与仅失败尝试中的步骤 | 每个 `StepRecord` 有 `delivery_status`（`committed`/`failed_attempt`/`glue`）、`is_structural`、`goal_effect`、目标计数和 `branch_id`；短记录只把非结构实质步骤放入 `committed_steps` 与 `observed_failed_steps`。 |
| 两个结构只差一个条件的样本 | `TraceSamples.lean` 中两个 `first` 块由测试逐字节比较；唯一差异是 `hcond` 的奇偶条件。离线测试 `test_pair_samples_one_condition_and_macro_steps_not_duplicated` 验证回退、首次成功和未求值 fallback。 |
| 辅助引理和局部假设进入成功分支的时点 | 成功步骤 `exact parity_bridge n h` 的 `usedConstants` 解析为 `TacticTraceDelivery.parity_bridge`；`same_name_resolutions` 同时列出顶层 aux lemma 与失败臂局部 `<local:parity_bridge>`，并选择最终证明项实际引用的顶层事实。 |
| 两份样本由 Lean 独立编译 | `reports/compile_report.json` 记录三个 `lean.exe` 独立进程均为 returncode 0；`tests/test_tactic_trace_delivery.py::test_lean_files_compile_independently` 会重新编译。 |
| Python 短记录后可再查看失败尝试 | `tracekit/viewer.py:59` 的 `view_failed_attempt(record, "arm0")` 可直接读取 short/full JSON；CLI 为 `show_failed_attempt.py`；测试覆盖序列化短记录和文本渲染。 |
| 宏无独立位置不得误判重复 | `tracekit/analyzer.py:71` 的 `merge_observations` 只合并有独立原始位置且文本相同的事件；合成位置事件永不合并。测试断言宏展开的 `have` 与 `exact hmod` 是两个不同 step id，共享同一 synthetic range。 |
| 大量短尝试可设预算并保留成功分支/遗漏标记 | `TraceReport.short_record(trace_budget=12)` 对 BudgetStorm 保留 41 个 branch summary、40 个 failed attempt 摘要和 `arm40` 的 `omega`，并输出 `aborted_step_observations_budget`（省略 28、保留 12、budget=12）；完整 128 个 tree steps 仍在 full/raw 记录。 |
| 关闭详细追踪后原目标入口不受拖累 | `LeanTraceRunner.goal_only` 只发送普通 `Command(cmd=code)`，不携带 `infotree/allTactics/declarations/setOptions`；`test_goal_only_command_carries_no_trace_options` 校验请求字段，live 测试验证 goal-only 返回 valid。 |
| 同名辅助事实必须指回最终证明使用的那份 | Equivalence 的 resolution selected 为 `TacticTraceDelivery.parity_bridge`，`participates_in_final_proof=true`；失败回放的错误明确来自局部 `parity_bridge : n % 2 = 0` 被用于目标 `n = 2 * (n / 2)`。 |
| 补齐等价命题反向子证明且两向独立成立 | `Equivalence.lean` 中 forward、reverse、iff 均通过 `lean.exe`；端到端 REPL 命令无 error，成功臂 `arm1` `goalsAfter=[]`，结论对应实际通过的 `isEven_reverse`。 |

## 复现命令

```powershell
# 1. 三份 Lean 样本独立编译
$lean = 'E:\GSB\lowlevel-formal-20261209\tools\lean\lean-4.33.1-windows\bin\lean.exe'
& $lean .\tactic_trace_delivery\lean\Equivalence.lean
& $lean .\tactic_trace_delivery\lean\TraceSamples.lean
& $lean .\tactic_trace_delivery\lean\BudgetStorm.lean

# 2. 端到端采集、回放、生成报告并执行全部需求检查
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -X utf8 .\tactic_trace_delivery\run_demo.py

# 3. 交付测试（包含离线 fixture、独立 Lean 编译和真实 REPL）
.\.venv\Scripts\python.exe -m pytest -o addopts='' -p no:cacheprovider -q `
  tests\test_tactic_trace_delivery.py

# 4. 从短记录查看 Equivalence 失败臂
.\.venv\Scripts\python.exe .\tactic_trace_delivery\show_failed_attempt.py `
  .\tactic_trace_delivery\reports\Equivalence.isEven_reverse.short.json `
  --branch arm0 --text
```

最近一次完整验证结果：`run_demo.py` 的全部需求检查为 PASS，
`reports/demo_summary.json` 中 `all_ok=true`；
`tests/test_tactic_trace_delivery.py` 结果为 `7 passed`。

## 主要文件

- `lean/`：三个可独立编译的 Lean 样本。
- `tracekit/analyzer.py`：REPL InfoTree 分支重建、状态效果、预算、宏安全合并、同名事实解析。
- `tracekit/model.py`：短/完整记录模型、JSON 序列化、独立 Lean 编译。
- `tracekit/lean_runner.py`：goal-only 与 detailed tracing 两个隔离入口及失败臂回放。
- `tracekit/viewer.py`：从返回的 short/full 记录查看失败尝试。
- `show_failed_attempt.py`：失败尝试查看 CLI。
- `run_demo.py`：一键编译、REPL 采集、回放、报告和需求检查。
- `fixtures/`：真实 REPL 响应快照，供离线回归。
- `reports/`：本次生成的 short/full JSON、raw、replay、编译报告和 `SUMMARY.md`。
