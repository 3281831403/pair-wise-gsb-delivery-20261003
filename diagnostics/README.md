# Tenacity 回调时间线诊断

这个目录提供一个可重复运行的本地诊断，用来核对 `before`、`after`、
`before_sleep`、`retry_error_callback` 交出的 `attempt_number` 为什么不能直接
按同一口径拼接，以及 `statistics["attempt_number"]` 为什么可能提前记录下一次
准备状态。

## 运行

```powershell
python diagnostics/callback_timeline.py

# 或使用包模块入口
python -m diagnostics.callback_timeline

# 或使用诊断包入口
python -m diagnostics

# 指定产物目录
python diagnostics/callback_timeline.py --output-dir diagnostics/output
python -m diagnostics --output-dir diagnostics/output
```

脚本使用仓库内当前 Tenacity 源码，不替换重试循环，也不补写报告事件。它会把
`tenacity.time.monotonic` 替换为可控时钟，并把注入的 `sleep` 换成只记录计划秒数、
推进虚拟时钟的记录器；整个诊断不发生真实等待。

## 产物

- `output/events.jsonl`：150 条原始事件，按真实触发顺序记录动作、回调名、owner、
  `RetryCallState.attempt_number`、`statistics["attempt_number"]`、outcome、
  计划睡眠、实际 sleep、输入和最终传出值。
- `output/report.md`：中文最终报告，包含口径表、五个场景的逐事件时间线、所有权
  计数和 19 项自动校验。
- `output/report.json`：同一份结构化结果和完整事件，便于程序复查。

重新运行命令会覆盖这三个文件。脚本退出码为 `0` 时，内置不变量全部通过。

## 覆盖的对照

1. `success_after_one_failure`：失败一次后成功；观察最终成功尝试缺少 `after`、
   `before_sleep` 和错误回调。
2. `both_fail_then_error_callback`：两次均失败；观察最后一次 wait 计划仍被计算，
   但 stop 耗尽后没有 `before_sleep`/sleep，错误回调返回值成为最终结果。
3. `iterator_entry_active_result`：公开迭代器入口中主动 `set_result`；观察上下文
   退出写入 `None` 与块后显式结果的覆盖关系。
4. `nested_retryers`：外层和内层两个 `Retrying` 互相嵌套，内层同一实例被外层两次
   动作调用；区分外层动作数与内层业务尝试数。
5. `same_instance_two_independent_calls`：同一个 `Retrying` 实例顺序执行两次调用；
   观察 `RetryCallState` 和统计按调用重置，而业务函数累计调用序号继续增长。

## 快速复查原始事件

```powershell
Get-Content diagnostics/output/events.jsonl | ConvertFrom-Json |
  Where-Object { $_.callback -in @('before','after','before_sleep','retry_error_callback') } |
  Select-Object seq, scenario, owner, callback, attempt_number, statistics_attempt_number, planned_sleep
```
