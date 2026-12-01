# Tenacity 回调 attempt_number 口径诊断报告

## 运行入口与产物

- 复跑命令：`python diagnostics/callback_timeline.py`
- 模块入口：`python -m diagnostics.callback_timeline`
- 输出目录：`F:\GSB\workspaces\midnight-personal-110-20261202\native\56598\diagnostics\output`
- 原始事件：`events.jsonl`（每行一个真实事件，共 150 条；未为报告补写任何事件）
- 结构化报告：`report.json`
- Tenacity 版本：`0.1.dev1+gb48bac1f6`
- Tenacity 源码：`F:\GSB\workspaces\midnight-personal-110-20261202\native\56598\tenacity\__init__.py`
- Python：`3.12.14`
- 时钟：替换 `tenacity.time.monotonic` 为可控时钟；记录式 sleep 只推进虚拟时钟，不真实等待。
- 自动校验：19/19 通过。

## 核心解释

1. `before(k)` 发生在第 k 次真实业务调用之前，此时 `RetryCallState.attempt_number=k`，且 `outcome is None`；调用方传入的原始 `args/kwargs` 一直保存在同一个调用状态中，重试时不会被改写。
2. `after(k)` 只在第 k 次业务结果被 `retry` 判定为需要重试后运行，看到的是刚结束的第 k 次结果；普通成功结果会直接返回，因此成功的最后一次调用没有 `after`、`before_sleep` 或错误回调。
3. `wait(k)` 给出的是第 k 次结果之后的计划睡眠；它不等于已经发生的 sleep。若 `stop(k)` 判定耗尽，这个计划仍可能被记录，但不会设置 `next_action`，也不会运行 `before_sleep` 或注入的 sleep。
4. 当决定继续重试时，Tenacity 先执行 `next_action`，把 `statistics['attempt_number']` 从 k 增加到 k+1；随后才运行 `before_sleep(k)`。所以同一事件里 `retry_state.attempt_number=k` 而统计值可能是 k+1。
5. `RetryCallState.prepare_for_next_attempt()` 在注入 sleep 前清空 outcome 并把状态编号增到 k+1；因此 sleep 事件观察到的是“下一次准备状态”，但第 k+1 次真实业务调用尚未发生。
6. 耗尽且配置了 `retry_error_callback` 时，错误回调看到的是最后一次已完成尝试 N；它的返回值会作为 `Retrying.__call__` 的最终返回值。没有该回调时才会抛出 `RetryError`（或按 `reraise` 抛出原异常）。
7. 每个直接 `Retrying(...)` 调用拥有独立的 `RetryCallState`；同一 `Retrying` 实例两次调用会在 `begin()` 清空统计并重新从 1 计数。嵌套重试器的内部尝试属于内层调用，不能累加为外层真实动作。

## 统一口径表

| 观察点 | rs.attempt_number | stats.attempt_number | outcome | 后续真实动作 |
| --- | --- | --- | --- | --- |
| before(k) | k | k | None | 执行第 k 次业务函数 |
| 业务函数入口/返回或异常 | k | k | 返回后由 Retrying 写入 | 进入 retry 判定 |
| after(k) | k（刚完成） | k | 第 k 次真实结果 | 计算 wait 和 stop |
| wait(k) | k | k | 第 k 次真实结果 | 得到 planned_sleep |
| stop 决定继续 | k | k → k+1 | 第 k 次真实结果 | 设置 next_action 并运行 before_sleep |
| before_sleep(k) | k | k+1 | 第 k 次真实结果 | 调用记录式 sleep |
| sleep 记录 | k+1（prepare 后） | k+1 | None | 下一轮 before(k+1) |
| stop 决定耗尽 | N | N | 第 N 次真实结果 | error_callback 返回值或抛 RetryError |
| 非重试成功 | N | N | 成功值 | 直接把 outcome.result() 返回调用方 |

## 1. 场景一：成功前失败一次

第一次真实业务调用抛出 DiagnosticError；第一次失败后执行 after、等待计划、before_sleep 和记录式 sleep；第二次真实调用成功。成功结果不再进入 after、wait、stop、before_sleep 或错误回调。

**最终传出**：`direct-call-A` 正常传出：`{"status": "success", "business_call": 2, "payload": {"request_id": "success-A", "pattern": "fail-once-then-success"}}`

**回调编号序列**

owner=`primary`：

```text
before(rs=1, stats=1, plan=None) → after(rs=1, stats=1, plan=None) → before_sleep(rs=1, stats=2, plan=0.1) → before(rs=2, stats=2, plan=None)
```

**所有权计数**

| owner | retrying_id | state 数 | 真实业务调用 | before | after | before_sleep | error_cb | sleep | call_id |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| primary | [2595737838480] | 1 | 2 | 2 | 1 | 1 | 0 | 1 | ["direct-call-A"] |

**完整原始事件时间线**

| # | 虚拟时钟 | 真实动作 | 回调/策略 | 归属 | rs.attempt | stats.attempt | outcome | 计划睡眠 | 关键数据 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | +0.000 | call_enter |  | primary |  |  | — | — | call_id=direct-call-A；retrying_id=2595737838480 |
| 2 | +0.000 | before | before | primary | 1 | 1 | — | — | call_id=direct-call-A；state_id=2595700178144 |
| 3 | +0.000 | business_call_enter |  | primary | 1 | 1 | — | — | business_call_number=1；call_id=direct-call-A；state_id=2595700178144 |
| 4 | +0.040 | business_call_raise |  | primary | 1 | 1 | — | — | exception={"type": "DiagnosticError", "message": "first real business call fails once", "…；business_call_number=1；call_… |
| 5 | +0.040 | retry_strategy | retry | primary | 1 | 1 | 异常#1: DiagnosticError: first real business call fails once | — | decision=是；call_id=direct-call-A；state_id=2595700178144 |
| 6 | +0.040 | after | after | primary | 1 | 1 | 异常#1: DiagnosticError: first real business call fails once | — | call_id=direct-call-A；state_id=2595700178144 |
| 7 | +0.040 | wait_strategy | wait | primary | 1 | 1 | 异常#1: DiagnosticError: first real business call fails once | 0.1 | call_id=direct-call-A；state_id=2595700178144 |
| 8 | +0.040 | stop_strategy | stop | primary | 1 | 1 | 异常#1: DiagnosticError: first real business call fails once | — | decision=否；call_id=direct-call-A；state_id=2595700178144 |
| 9 | +0.040 | before_sleep | before_sleep | primary | 1 | 2 | 异常#1: DiagnosticError: first real business call fails once | 0.1 | call_id=direct-call-A；state_id=2595700178144 |
| 10 | +0.140 | sleep | sleep | primary | 2 | 2 | — | 0.1 | call_id=direct-call-A；state_id=2595700178144 |
| 11 | +0.140 | before | before | primary | 2 | 2 | — | — | call_id=direct-call-A；state_id=2595700178144 |
| 12 | +0.140 | business_call_enter |  | primary | 2 | 2 | — | — | business_call_number=2；call_id=direct-call-A；state_id=2595700178144 |
| 13 | +0.180 | business_call_return |  | primary | 2 | 2 | — | — | business_call_number=2；call_id=direct-call-A；state_id=2595700178144 |
| 14 | +0.180 | retry_strategy | retry | primary | 2 | 2 | 结果#2: {"status": "success", "business_call": 2, "payload": {"request_id": "success-A", "pattern": "fail-once-then-succe… | — | decision=否；call_id=direct-call-A；state_id=2595700178144 |
| 15 | +0.180 | call_exit |  | primary |  | 2 | — | — | final_value={"status": "success", "business_call": 2, "payload": {"request_id": "success-A"…；call_id=direct-call-A；stat… |

## 2. 场景二：两次均失败并耗尽

两次真实业务调用都失败。第二次失败后仍计算 wait 计划并运行 after；stop 判定耗尽后不再增加统计准备值，也不运行 before_sleep/sleep，而是运行 retry_error_callback；该回调的返回值成为公开调用的最终传出值。

**最终传出**：`direct-call-B` 正常传出：`{"kind": "retry_error_callback_final_value", "owner": "primary", "label": "exhausted-B", "callback_attempt_number": 2, "statistics_attempt_number": 2, "last_outcome_attempt_number": 2, "last_error": {"type": "DiagnosticError", "message": "…`

**回调编号序列**

owner=`primary`：

```text
before(rs=1, stats=1, plan=None) → after(rs=1, stats=1, plan=None) → before_sleep(rs=1, stats=2, plan=0.1) → before(rs=2, stats=2, plan=None) → after(rs=2, stats=2, plan=None) → retry_error_callback(rs=2, stats=2, plan=0.2)
```

**所有权计数**

| owner | retrying_id | state 数 | 真实业务调用 | before | after | before_sleep | error_cb | sleep | call_id |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| primary | [2595737840016] | 1 | 2 | 2 | 2 | 1 | 1 | 1 | ["direct-call-B"] |

**完整原始事件时间线**

| # | 虚拟时钟 | 真实动作 | 回调/策略 | 归属 | rs.attempt | stats.attempt | outcome | 计划睡眠 | 关键数据 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 16 | +0.180 | call_enter |  | primary |  |  | — | — | call_id=direct-call-B；retrying_id=2595737840016 |
| 17 | +0.180 | before | before | primary | 1 | 1 | — | — | call_id=direct-call-B；state_id=2595737840112 |
| 18 | +0.180 | business_call_enter |  | primary | 1 | 1 | — | — | business_call_number=1；call_id=direct-call-B；state_id=2595737840112 |
| 19 | +0.220 | business_call_raise |  | primary | 1 | 1 | — | — | exception={"type": "DiagnosticError", "message": "exhausted-B real business call 1 failed…；business_call_number=1；call_… |
| 20 | +0.220 | retry_strategy | retry | primary | 1 | 1 | 异常#1: DiagnosticError: exhausted-B real business call 1 failed | — | decision=是；call_id=direct-call-B；state_id=2595737840112 |
| 21 | +0.220 | after | after | primary | 1 | 1 | 异常#1: DiagnosticError: exhausted-B real business call 1 failed | — | call_id=direct-call-B；state_id=2595737840112 |
| 22 | +0.220 | wait_strategy | wait | primary | 1 | 1 | 异常#1: DiagnosticError: exhausted-B real business call 1 failed | 0.1 | call_id=direct-call-B；state_id=2595737840112 |
| 23 | +0.220 | stop_strategy | stop | primary | 1 | 1 | 异常#1: DiagnosticError: exhausted-B real business call 1 failed | — | decision=否；call_id=direct-call-B；state_id=2595737840112 |
| 24 | +0.220 | before_sleep | before_sleep | primary | 1 | 2 | 异常#1: DiagnosticError: exhausted-B real business call 1 failed | 0.1 | call_id=direct-call-B；state_id=2595737840112 |
| 25 | +0.320 | sleep | sleep | primary | 2 | 2 | — | 0.1 | call_id=direct-call-B；state_id=2595737840112 |
| 26 | +0.320 | before | before | primary | 2 | 2 | — | — | call_id=direct-call-B；state_id=2595737840112 |
| 27 | +0.320 | business_call_enter |  | primary | 2 | 2 | — | — | business_call_number=2；call_id=direct-call-B；state_id=2595737840112 |
| 28 | +0.360 | business_call_raise |  | primary | 2 | 2 | — | — | exception={"type": "DiagnosticError", "message": "exhausted-B real business call 2 failed…；business_call_number=2；call_… |
| 29 | +0.360 | retry_strategy | retry | primary | 2 | 2 | 异常#2: DiagnosticError: exhausted-B real business call 2 failed | — | decision=是；call_id=direct-call-B；state_id=2595737840112 |
| 30 | +0.360 | after | after | primary | 2 | 2 | 异常#2: DiagnosticError: exhausted-B real business call 2 failed | — | call_id=direct-call-B；state_id=2595737840112 |
| 31 | +0.360 | wait_strategy | wait | primary | 2 | 2 | 异常#2: DiagnosticError: exhausted-B real business call 2 failed | 0.2 | call_id=direct-call-B；state_id=2595737840112 |
| 32 | +0.360 | stop_strategy | stop | primary | 2 | 2 | 异常#2: DiagnosticError: exhausted-B real business call 2 failed | — | decision=是；call_id=direct-call-B；state_id=2595737840112 |
| 33 | +0.360 | retry_error_callback | retry_error_callback | primary | 2 | 2 | 异常#2: DiagnosticError: exhausted-B real business call 2 failed | 0.2 | callback_mode=fallback；callback_return={"kind": "retry_error_callback_final_value", "owner": "primary", "label": "exha…… |
| 34 | +0.360 | call_exit |  | primary |  | 2 | — | — | final_value={"kind": "retry_error_callback_final_value", "owner": "primary", "label": "exha…；call_id=direct-call-B；stat… |

## 3. 场景三：迭代入口主动设定结果

使用公开迭代器入口。业务块在入口写入候选结果；AttemptManager 正常退出时会写入 None，因此在 with 块后按公开模式再次 set_result，重试谓词看到的是后者。

**最终传出**：迭代循环结束后 `retry_state.outcome.result()` = `{"source": "result_set_after_context", "value": 3}`

**回调编号序列**

owner=`iterator`：

```text
before(rs=1, stats=1, plan=None) → after(rs=1, stats=1, plan=None) → before_sleep(rs=1, stats=2, plan=0.1) → before(rs=2, stats=2, plan=None) → after(rs=2, stats=2, plan=None) → before_sleep(rs=2, stats=3, plan=0.2) → before(rs=3, stats=3, plan=None)
```

**所有权计数**

| owner | retrying_id | state 数 | 真实业务调用 | before | after | before_sleep | error_cb | sleep | call_id |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| iterator | [2595737841456] | 1 | 3 | 3 | 2 | 2 | 0 | 2 | ["iterator-active-result"] |

**完整原始事件时间线**

| # | 虚拟时钟 | 真实动作 | 回调/策略 | 归属 | rs.attempt | stats.attempt | outcome | 计划睡眠 | 关键数据 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 35 | +0.360 | call_enter |  | iterator |  |  | — | — | call_id=iterator-active-result；retrying_id=2595737841456 |
| 36 | +0.360 | before | before | iterator | 1 | 1 | — | — | call_id=iterator-active-result；state_id=2595737841552 |
| 37 | +0.360 | attempt_yield |  | iterator | 1 | 1 | — | — | call_id=iterator-active-result；state_id=2595737841552 |
| 38 | +0.360 | business_call_enter |  | iterator | 1 | 1 | — | — | business_call_number=1；call_id=iterator-active-result；state_id=2595737841552 |
| 39 | +0.400 | active_set_result_inside_context |  | iterator | 1 | 1 | 结果#1: {"source": "entry_active_set", "value": 10} | — | set_value={"source": "entry_active_set", "value": 10}；call_id=iterator-active-result；state_id=2595737841552 |
| 40 | +0.410 | context_exit_observation |  | iterator | 1 | 1 | 结果#1: null | — | observed_after_context={"status": "result", "attempt_number": 1, "value": null}；call_id=iterator-active-result；state_id… |
| 41 | +0.410 | manual_set_result_after_context |  | iterator | 1 | 1 | 结果#1: {"source": "result_set_after_context", "value": 1} | — | set_value={"source": "result_set_after_context", "value": 1}；call_id=iterator-active-result；state_id=2595737841552 |
| 42 | +0.410 | retry_strategy | retry | iterator | 1 | 1 | 结果#1: {"source": "result_set_after_context", "value": 1} | — | decision=是；call_id=iterator-active-result；state_id=2595737841552 |
| 43 | +0.410 | after | after | iterator | 1 | 1 | 结果#1: {"source": "result_set_after_context", "value": 1} | — | call_id=iterator-active-result；state_id=2595737841552 |
| 44 | +0.410 | wait_strategy | wait | iterator | 1 | 1 | 结果#1: {"source": "result_set_after_context", "value": 1} | 0.1 | call_id=iterator-active-result；state_id=2595737841552 |
| 45 | +0.410 | stop_strategy | stop | iterator | 1 | 1 | 结果#1: {"source": "result_set_after_context", "value": 1} | — | decision=否；call_id=iterator-active-result；state_id=2595737841552 |
| 46 | +0.410 | before_sleep | before_sleep | iterator | 1 | 2 | 结果#1: {"source": "result_set_after_context", "value": 1} | 0.1 | call_id=iterator-active-result；state_id=2595737841552 |
| 47 | +0.510 | sleep | sleep | iterator | 2 | 2 | — | 0.1 | call_id=iterator-active-result；state_id=2595737841552 |
| 48 | +0.510 | before | before | iterator | 2 | 2 | — | — | call_id=iterator-active-result；state_id=2595737841552 |
| 49 | +0.510 | attempt_yield |  | iterator | 2 | 2 | — | — | call_id=iterator-active-result；state_id=2595737841552 |
| 50 | +0.510 | business_call_enter |  | iterator | 2 | 2 | — | — | business_call_number=2；call_id=iterator-active-result；state_id=2595737841552 |
| 51 | +0.550 | active_set_result_inside_context |  | iterator | 2 | 2 | 结果#2: {"source": "entry_active_set", "value": 20} | — | set_value={"source": "entry_active_set", "value": 20}；call_id=iterator-active-result；state_id=2595737841552 |
| 52 | +0.560 | context_exit_observation |  | iterator | 2 | 2 | 结果#2: null | — | observed_after_context={"status": "result", "attempt_number": 2, "value": null}；call_id=iterator-active-result；state_id… |
| 53 | +0.560 | manual_set_result_after_context |  | iterator | 2 | 2 | 结果#2: {"source": "result_set_after_context", "value": 2} | — | set_value={"source": "result_set_after_context", "value": 2}；call_id=iterator-active-result；state_id=2595737841552 |
| 54 | +0.560 | retry_strategy | retry | iterator | 2 | 2 | 结果#2: {"source": "result_set_after_context", "value": 2} | — | decision=是；call_id=iterator-active-result；state_id=2595737841552 |
| 55 | +0.560 | after | after | iterator | 2 | 2 | 结果#2: {"source": "result_set_after_context", "value": 2} | — | call_id=iterator-active-result；state_id=2595737841552 |
| 56 | +0.560 | wait_strategy | wait | iterator | 2 | 2 | 结果#2: {"source": "result_set_after_context", "value": 2} | 0.2 | call_id=iterator-active-result；state_id=2595737841552 |
| 57 | +0.560 | stop_strategy | stop | iterator | 2 | 2 | 结果#2: {"source": "result_set_after_context", "value": 2} | — | decision=否；call_id=iterator-active-result；state_id=2595737841552 |
| 58 | +0.560 | before_sleep | before_sleep | iterator | 2 | 3 | 结果#2: {"source": "result_set_after_context", "value": 2} | 0.2 | call_id=iterator-active-result；state_id=2595737841552 |
| 59 | +0.760 | sleep | sleep | iterator | 3 | 3 | — | 0.2 | call_id=iterator-active-result；state_id=2595737841552 |
| 60 | +0.760 | before | before | iterator | 3 | 3 | — | — | call_id=iterator-active-result；state_id=2595737841552 |
| 61 | +0.760 | attempt_yield |  | iterator | 3 | 3 | — | — | call_id=iterator-active-result；state_id=2595737841552 |
| 62 | +0.760 | business_call_enter |  | iterator | 3 | 3 | — | — | business_call_number=3；call_id=iterator-active-result；state_id=2595737841552 |
| 63 | +0.800 | active_set_result_inside_context |  | iterator | 3 | 3 | 结果#3: {"source": "entry_active_set", "value": 30} | — | set_value={"source": "entry_active_set", "value": 30}；call_id=iterator-active-result；state_id=2595737841552 |
| 64 | +0.810 | context_exit_observation |  | iterator | 3 | 3 | 结果#3: null | — | observed_after_context={"status": "result", "attempt_number": 3, "value": null}；call_id=iterator-active-result；state_id… |
| 65 | +0.810 | manual_set_result_after_context |  | iterator | 3 | 3 | 结果#3: {"source": "result_set_after_context", "value": 3} | — | set_value={"source": "result_set_after_context", "value": 3}；call_id=iterator-active-result；state_id=2595737841552 |
| 66 | +0.810 | retry_strategy | retry | iterator | 3 | 3 | 结果#3: {"source": "result_set_after_context", "value": 3} | — | decision=否；call_id=iterator-active-result；state_id=2595737841552 |
| 67 | +0.810 | call_exit |  | iterator |  | 3 | — | — | final_value={"source": "result_set_after_context", "value": 3}；call_id=iterator-active-result；state_id=2595737841552；re… |

## 4. 对照 A：两个互相嵌套的重试器

外层每次真实动作调用一次内层 Retrying。第一次外层动作中的内层耗尽并由其错误回调抛出最后异常，外层因此重试；第二次外层动作再次调用同一个内层实例。内层 4 次业务调用属于两个内层调用，不能计入外层动作；外层真实业务动作只有 2 次。

**最终传出**：`outer-top-call` 正常传出：`{"owner": "inner-business", "global_business_call": 4, "payload": {"request_id": "nested-1", "depth": 2}}`

**回调编号序列**

owner=`inner`：

```text
before(rs=1, stats=1, plan=None) → after(rs=1, stats=1, plan=None) → before_sleep(rs=1, stats=2, plan=0.1) → before(rs=2, stats=2, plan=None) → after(rs=2, stats=2, plan=None) → retry_error_callback(rs=2, stats=2, plan=0.2) → before(rs=1, stats=1, plan=None) → after(rs=1, stats=1, plan=None) → before_sleep(rs=1, stats=2, plan=0.1) → before(rs=2, stats=2, plan=None)
```

owner=`outer`：

```text
before(rs=1, stats=1, plan=None) → after(rs=1, stats=1, plan=None) → before_sleep(rs=1, stats=2, plan=0.1) → before(rs=2, stats=2, plan=None)
```

**所有权计数**

| owner | retrying_id | state 数 | 真实业务调用 | before | after | before_sleep | error_cb | sleep | call_id |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| inner | [2595737842848] | 2 | 4 | 4 | 3 | 2 | 1 | 2 | ["inner-invocation-1", "inner-invocation-2"] |
| outer | [2595737844240] | 1 | 2 | 2 | 1 | 1 | 0 | 1 | ["outer-top-call"] |

**完整原始事件时间线**

| # | 虚拟时钟 | 真实动作 | 回调/策略 | 归属 | rs.attempt | stats.attempt | outcome | 计划睡眠 | 关键数据 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 68 | +0.810 | call_enter |  | outer |  |  | — | — | call_id=outer-top-call；retrying_id=2595737844240 |
| 69 | +0.810 | before | before | outer | 1 | 1 | — | — | call_id=outer-top-call；state_id=2595737844336 |
| 70 | +0.810 | business_call_enter |  | outer | 1 | 1 | — | — | business_call_number=1；call_id=outer-top-call；state_id=2595737844336 |
| 71 | +0.830 | call_enter |  | inner |  |  | — | — | call_id=inner-invocation-1；retrying_id=2595737842848 |
| 72 | +0.830 | before | before | inner | 1 | 1 | — | — | call_id=inner-invocation-1；state_id=2595737844528 |
| 73 | +0.830 | business_call_enter |  | inner | 1 | 1 | — | — | business_call_number=1；call_id=inner-invocation-1；state_id=2595737844528 |
| 74 | +0.860 | business_call_raise |  | inner | 1 | 1 | — | — | exception={"type": "NestedInnerError", "message": "inner invocation 1 real call 1 fails",…；business_call_number=1；call_… |
| 75 | +0.860 | retry_strategy | retry | inner | 1 | 1 | 异常#1: NestedInnerError: inner invocation 1 real call 1 fails | — | decision=是；call_id=inner-invocation-1；state_id=2595737844528 |
| 76 | +0.860 | after | after | inner | 1 | 1 | 异常#1: NestedInnerError: inner invocation 1 real call 1 fails | — | call_id=inner-invocation-1；state_id=2595737844528 |
| 77 | +0.860 | wait_strategy | wait | inner | 1 | 1 | 异常#1: NestedInnerError: inner invocation 1 real call 1 fails | 0.1 | call_id=inner-invocation-1；state_id=2595737844528 |
| 78 | +0.860 | stop_strategy | stop | inner | 1 | 1 | 异常#1: NestedInnerError: inner invocation 1 real call 1 fails | — | decision=否；call_id=inner-invocation-1；state_id=2595737844528 |
| 79 | +0.860 | before_sleep | before_sleep | inner | 1 | 2 | 异常#1: NestedInnerError: inner invocation 1 real call 1 fails | 0.1 | call_id=inner-invocation-1；state_id=2595737844528 |
| 80 | +0.960 | sleep | sleep | inner | 2 | 2 | — | 0.1 | call_id=inner-invocation-1；state_id=2595737844528 |
| 81 | +0.960 | before | before | inner | 2 | 2 | — | — | call_id=inner-invocation-1；state_id=2595737844528 |
| 82 | +0.960 | business_call_enter |  | inner | 2 | 2 | — | — | business_call_number=2；call_id=inner-invocation-1；state_id=2595737844528 |
| 83 | +0.990 | business_call_raise |  | inner | 2 | 2 | — | — | exception={"type": "NestedInnerError", "message": "inner invocation 1 real call 2 fails",…；business_call_number=2；call_… |
| 84 | +0.990 | retry_strategy | retry | inner | 2 | 2 | 异常#2: NestedInnerError: inner invocation 1 real call 2 fails | — | decision=是；call_id=inner-invocation-1；state_id=2595737844528 |
| 85 | +0.990 | after | after | inner | 2 | 2 | 异常#2: NestedInnerError: inner invocation 1 real call 2 fails | — | call_id=inner-invocation-1；state_id=2595737844528 |
| 86 | +0.990 | wait_strategy | wait | inner | 2 | 2 | 异常#2: NestedInnerError: inner invocation 1 real call 2 fails | 0.2 | call_id=inner-invocation-1；state_id=2595737844528 |
| 87 | +0.990 | stop_strategy | stop | inner | 2 | 2 | 异常#2: NestedInnerError: inner invocation 1 real call 2 fails | — | decision=是；call_id=inner-invocation-1；state_id=2595737844528 |
| 88 | +0.990 | retry_error_callback | retry_error_callback | inner | 2 | 2 | 异常#2: NestedInnerError: inner invocation 1 real call 2 fails | 0.2 | callback_mode=raise_last；callback_raises={"type": "NestedInnerError", "message": "inner invocation 1 real call 2 fails"… |
| 89 | +0.990 | call_exit |  | inner |  | 2 | — | — | final_exception={"type": "NestedInnerError", "message": "inner invocation 1 real call 2 fails",…；call_id=inner-invocati… |
| 90 | +0.990 | business_call_raise |  | outer | 1 | 1 | — | — | exception={"type": "NestedInnerError", "message": "inner invocation 1 real call 2 fails",…；business_call_number=1；call_… |
| 91 | +0.990 | retry_strategy | retry | outer | 1 | 1 | 异常#1: NestedInnerError: inner invocation 1 real call 2 fails | — | decision=是；call_id=outer-top-call；state_id=2595737844336 |
| 92 | +0.990 | after | after | outer | 1 | 1 | 异常#1: NestedInnerError: inner invocation 1 real call 2 fails | — | call_id=outer-top-call；state_id=2595737844336 |
| 93 | +0.990 | wait_strategy | wait | outer | 1 | 1 | 异常#1: NestedInnerError: inner invocation 1 real call 2 fails | 0.1 | call_id=outer-top-call；state_id=2595737844336 |
| 94 | +0.990 | stop_strategy | stop | outer | 1 | 1 | 异常#1: NestedInnerError: inner invocation 1 real call 2 fails | — | decision=否；call_id=outer-top-call；state_id=2595737844336 |
| 95 | +0.990 | before_sleep | before_sleep | outer | 1 | 2 | 异常#1: NestedInnerError: inner invocation 1 real call 2 fails | 0.1 | call_id=outer-top-call；state_id=2595737844336 |
| 96 | +1.090 | sleep | sleep | outer | 2 | 2 | — | 0.1 | call_id=outer-top-call；state_id=2595737844336 |
| 97 | +1.090 | before | before | outer | 2 | 2 | — | — | call_id=outer-top-call；state_id=2595737844336 |
| 98 | +1.090 | business_call_enter |  | outer | 2 | 2 | — | — | business_call_number=2；call_id=outer-top-call；state_id=2595737844336 |
| 99 | +1.110 | call_enter |  | inner |  |  | — | — | call_id=inner-invocation-2；retrying_id=2595737842848 |
| 100 | +1.110 | before | before | inner | 1 | 1 | — | — | call_id=inner-invocation-2；state_id=2595737844768 |
| 101 | +1.110 | business_call_enter |  | inner | 1 | 1 | — | — | business_call_number=3；call_id=inner-invocation-2；state_id=2595737844768 |
| 102 | +1.140 | business_call_raise |  | inner | 1 | 1 | — | — | exception={"type": "NestedInnerError", "message": "inner invocation 2 first real call fai…；business_call_number=3；call_… |
| 103 | +1.140 | retry_strategy | retry | inner | 1 | 1 | 异常#1: NestedInnerError: inner invocation 2 first real call fails (global business call 3) | — | decision=是；call_id=inner-invocation-2；state_id=2595737844768 |
| 104 | +1.140 | after | after | inner | 1 | 1 | 异常#1: NestedInnerError: inner invocation 2 first real call fails (global business call 3) | — | call_id=inner-invocation-2；state_id=2595737844768 |
| 105 | +1.140 | wait_strategy | wait | inner | 1 | 1 | 异常#1: NestedInnerError: inner invocation 2 first real call fails (global business call 3) | 0.1 | call_id=inner-invocation-2；state_id=2595737844768 |
| 106 | +1.140 | stop_strategy | stop | inner | 1 | 1 | 异常#1: NestedInnerError: inner invocation 2 first real call fails (global business call 3) | — | decision=否；call_id=inner-invocation-2；state_id=2595737844768 |
| 107 | +1.140 | before_sleep | before_sleep | inner | 1 | 2 | 异常#1: NestedInnerError: inner invocation 2 first real call fails (global business call 3) | 0.1 | call_id=inner-invocation-2；state_id=2595737844768 |
| 108 | +1.240 | sleep | sleep | inner | 2 | 2 | — | 0.1 | call_id=inner-invocation-2；state_id=2595737844768 |
| 109 | +1.240 | before | before | inner | 2 | 2 | — | — | call_id=inner-invocation-2；state_id=2595737844768 |
| 110 | +1.240 | business_call_enter |  | inner | 2 | 2 | — | — | business_call_number=4；call_id=inner-invocation-2；state_id=2595737844768 |
| 111 | +1.270 | business_call_return |  | inner | 2 | 2 | — | — | business_call_number=4；call_id=inner-invocation-2；state_id=2595737844768 |
| 112 | +1.270 | retry_strategy | retry | inner | 2 | 2 | 结果#2: {"owner": "inner-business", "global_business_call": 4, "payload": {"request_id": "nested-1", "depth": 2}} | — | decision=否；call_id=inner-invocation-2；state_id=2595737844768 |
| 113 | +1.270 | call_exit |  | inner |  | 2 | — | — | final_value={"owner": "inner-business", "global_business_call": 4, "payload": {"request_id"…；call_id=inner-invocation-2… |
| 114 | +1.270 | business_call_return |  | outer | 2 | 2 | — | — | business_call_number=2；call_id=outer-top-call；state_id=2595737844336 |
| 115 | +1.270 | retry_strategy | retry | outer | 2 | 2 | 结果#2: {"owner": "inner-business", "global_business_call": 4, "payload": {"request_id": "nested-1", "depth": 2}} | — | decision=否；call_id=outer-top-call；state_id=2595737844336 |
| 116 | +1.270 | call_exit |  | outer |  | 2 | — | — | final_value={"owner": "inner-business", "global_business_call": 4, "payload": {"request_id"…；call_id=outer-top-call；sta… |

## 5. 对照 B：同一重试实例的两次独立调用

同一个 Retrying 对象顺序执行两次公开调用。每次 __call__ 都新建 RetryCallState 并由 begin() 清空统计；业务函数的全局调用序号继续增长，但回调看到的 attempt_number 和统计在第二次调用开始时重新从 1 开始。

**最终传出**：`shared-call-A` 正常传出：`{"call": "A", "local_attempt": 2, "global_business_call": 2}`<br>`shared-call-B` 正常传出：`{"kind": "retry_error_callback_final_value", "owner": "shared", "label": "shared-call-B", "callback_attempt_number": 2, "statistics_attempt_number": 2, "last_outcome_attempt_number": 2, "last_error": {"type": "SharedInstanceError", "messag…`

**回调编号序列**

owner=`shared`：

```text
before(rs=1, stats=1, plan=None) → after(rs=1, stats=1, plan=None) → before_sleep(rs=1, stats=2, plan=0.1) → before(rs=2, stats=2, plan=None) → before(rs=1, stats=1, plan=None) → after(rs=1, stats=1, plan=None) → before_sleep(rs=1, stats=2, plan=0.1) → before(rs=2, stats=2, plan=None) → after(rs=2, stats=2, plan=None) → retry_error_callback(rs=2, stats=2, plan=0.1)
```

**所有权计数**

| owner | retrying_id | state 数 | 真实业务调用 | before | after | before_sleep | error_cb | sleep | call_id |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| shared | [2595738108800] | 2 | 4 | 4 | 3 | 2 | 1 | 2 | ["shared-call-A", "shared-call-B"] |

**完整原始事件时间线**

| # | 虚拟时钟 | 真实动作 | 回调/策略 | 归属 | rs.attempt | stats.attempt | outcome | 计划睡眠 | 关键数据 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 117 | +1.270 | call_enter |  | shared |  |  | — | — | call_id=shared-call-A；retrying_id=2595738108800 |
| 118 | +1.270 | before | before | shared | 1 | 1 | — | — | call_id=shared-call-A；state_id=2595738108896 |
| 119 | +1.270 | business_call_enter |  | shared | 1 | 1 | — | — | business_call_number=1；call_id=shared-call-A；state_id=2595738108896 |
| 120 | +1.310 | business_call_raise |  | shared | 1 | 1 | — | — | exception={"type": "SharedInstanceError", "message": "same instance call A local attempt …；business_call_number=1；call_… |
| 121 | +1.310 | retry_strategy | retry | shared | 1 | 1 | 异常#1: SharedInstanceError: same instance call A local attempt 1 fails | — | decision=是；call_id=shared-call-A；state_id=2595738108896 |
| 122 | +1.310 | after | after | shared | 1 | 1 | 异常#1: SharedInstanceError: same instance call A local attempt 1 fails | — | call_id=shared-call-A；state_id=2595738108896 |
| 123 | +1.310 | wait_strategy | wait | shared | 1 | 1 | 异常#1: SharedInstanceError: same instance call A local attempt 1 fails | 0.1 | call_id=shared-call-A；state_id=2595738108896 |
| 124 | +1.310 | stop_strategy | stop | shared | 1 | 1 | 异常#1: SharedInstanceError: same instance call A local attempt 1 fails | — | decision=否；call_id=shared-call-A；state_id=2595738108896 |
| 125 | +1.310 | before_sleep | before_sleep | shared | 1 | 2 | 异常#1: SharedInstanceError: same instance call A local attempt 1 fails | 0.1 | call_id=shared-call-A；state_id=2595738108896 |
| 126 | +1.410 | sleep | sleep | shared | 2 | 2 | — | 0.1 | call_id=shared-call-A；state_id=2595738108896 |
| 127 | +1.410 | before | before | shared | 2 | 2 | — | — | call_id=shared-call-A；state_id=2595738108896 |
| 128 | +1.410 | business_call_enter |  | shared | 2 | 2 | — | — | business_call_number=2；call_id=shared-call-A；state_id=2595738108896 |
| 129 | +1.450 | business_call_return |  | shared | 2 | 2 | — | — | business_call_number=2；call_id=shared-call-A；state_id=2595738108896 |
| 130 | +1.450 | retry_strategy | retry | shared | 2 | 2 | 结果#2: {"call": "A", "local_attempt": 2, "global_business_call": 2} | — | decision=否；call_id=shared-call-A；state_id=2595738108896 |
| 131 | +1.450 | call_exit |  | shared |  | 2 | — | — | final_value={"call": "A", "local_attempt": 2, "global_business_call": 2}；call_id=shared-call-A；state_id=2595738108896；r… |
| 132 | +1.450 | call_enter |  | shared |  |  | — | — | call_id=shared-call-B；retrying_id=2595738108800 |
| 133 | +1.450 | before | before | shared | 1 | 1 | — | — | call_id=shared-call-B；state_id=2595738108992 |
| 134 | +1.450 | business_call_enter |  | shared | 1 | 1 | — | — | business_call_number=3；call_id=shared-call-B；state_id=2595738108992 |
| 135 | +1.490 | business_call_raise |  | shared | 1 | 1 | — | — | exception={"type": "SharedInstanceError", "message": "same instance call B local attempt …；business_call_number=3；call_… |
| 136 | +1.490 | retry_strategy | retry | shared | 1 | 1 | 异常#1: SharedInstanceError: same instance call B local attempt 1 fails | — | decision=是；call_id=shared-call-B；state_id=2595738108992 |
| 137 | +1.490 | after | after | shared | 1 | 1 | 异常#1: SharedInstanceError: same instance call B local attempt 1 fails | — | call_id=shared-call-B；state_id=2595738108992 |
| 138 | +1.490 | wait_strategy | wait | shared | 1 | 1 | 异常#1: SharedInstanceError: same instance call B local attempt 1 fails | 0.1 | call_id=shared-call-B；state_id=2595738108992 |
| 139 | +1.490 | stop_strategy | stop | shared | 1 | 1 | 异常#1: SharedInstanceError: same instance call B local attempt 1 fails | — | decision=否；call_id=shared-call-B；state_id=2595738108992 |
| 140 | +1.490 | before_sleep | before_sleep | shared | 1 | 2 | 异常#1: SharedInstanceError: same instance call B local attempt 1 fails | 0.1 | call_id=shared-call-B；state_id=2595738108992 |
| 141 | +1.590 | sleep | sleep | shared | 2 | 2 | — | 0.1 | call_id=shared-call-B；state_id=2595738108992 |
| 142 | +1.590 | before | before | shared | 2 | 2 | — | — | call_id=shared-call-B；state_id=2595738108992 |
| 143 | +1.590 | business_call_enter |  | shared | 2 | 2 | — | — | business_call_number=4；call_id=shared-call-B；state_id=2595738108992 |
| 144 | +1.630 | business_call_raise |  | shared | 2 | 2 | — | — | exception={"type": "SharedInstanceError", "message": "same instance call B local attempt …；business_call_number=4；call_… |
| 145 | +1.630 | retry_strategy | retry | shared | 2 | 2 | 异常#2: SharedInstanceError: same instance call B local attempt 2 fails | — | decision=是；call_id=shared-call-B；state_id=2595738108992 |
| 146 | +1.630 | after | after | shared | 2 | 2 | 异常#2: SharedInstanceError: same instance call B local attempt 2 fails | — | call_id=shared-call-B；state_id=2595738108992 |
| 147 | +1.630 | wait_strategy | wait | shared | 2 | 2 | 异常#2: SharedInstanceError: same instance call B local attempt 2 fails | 0.1 | call_id=shared-call-B；state_id=2595738108992 |
| 148 | +1.630 | stop_strategy | stop | shared | 2 | 2 | 异常#2: SharedInstanceError: same instance call B local attempt 2 fails | — | decision=是；call_id=shared-call-B；state_id=2595738108992 |
| 149 | +1.630 | retry_error_callback | retry_error_callback | shared | 2 | 2 | 异常#2: SharedInstanceError: same instance call B local attempt 2 fails | 0.1 | callback_mode=fallback；callback_return={"kind": "retry_error_callback_final_value", "owner": "shared", "label": "share…… |
| 150 | +1.630 | call_exit |  | shared |  | 2 | — | — | final_value={"kind": "retry_error_callback_final_value", "owner": "shared", "label": "share…；call_id=shared-call-B；stat… |

## 自动校验

| 结果 | 校验项 | 证据 |
| --- | --- | --- |
| PASS | 使用仓库当前公开 Tenacity 源码 | F:\GSB\workspaces\midnight-personal-110-20261202\native\56598\tenacity\__init__.py |
| PASS | 场景一回调编号与时序符合源码实际顺序 | [["before", 1, 1, null], ["after", 1, 1, null], ["before_sleep", 1, 2, 0.1], ["before", 2, 2, null]] |
| PASS | 场景一发生两次真实业务调用和一次记录 sleep |  |
| PASS | 场景一 before_sleep 的状态编号与统计准备值不同 | {"callback_attempt": 1, "statistics_attempt": 2, "planned_sleep": 0.1} |
| PASS | 场景一 sleep 时状态已进入第二次尝试且 outcome 已清空 | {"seq": 10, "scenario": "success_after_one_failure", "owner": "primary", "kind": "sleep", "action": "sleep", "callback"… |
| PASS | 场景一调用方收到第二次业务调用的成功值 | {"value": {"status": "success", "business_call": 2, "payload": {"request_id": "success-A", "pattern": "fail-once-then-s… |
| PASS | 场景一没有错误回调，也没有最终成功 attempt 2 的 after |  |
| PASS | 场景二耗尽路径保留两次 after 和一次错误回调 | [["before", 1, 1, null], ["after", 1, 1, null], ["before_sleep", 1, 2, 0.1], ["before", 2, 2, null], ["after", 2, 2, nu… |
| PASS | 场景二最后一次失败仍产生 0.2 计划等待，但没有对应睡前事件或 sleep | [0.1, 0.2] |
| PASS | 场景二错误回调观察到候选等待但 next_action 为空，返回值成为最终传出 | {"error_event": {"seq": 33, "scenario": "both_fail_then_error_callback", "owner": "primary", "kind": "callback", "actio… |
| PASS | 场景三迭代结果重试序列正确 | [["before", 1, 1, null], ["after", 1, 1, null], ["before_sleep", 1, 2, 0.1], ["before", 2, 2, null], ["after", 2, 2, nu… |
| PASS | 场景三入口候选结果被上下文退出写入的 None 覆盖，随后显式结果生效 | {"entry_values": [10, 20, 30], "context_values": [null, null, null], "manual_values": [1, 2, 3]} |
| PASS | 场景三两次可控 sleep 的状态编号分别为 2 和 3 | [[2, 0.1], [3, 0.2]] |
| PASS | 嵌套场景外层只记录两次外层动作的回调 | [["before", 1, 1, null], ["after", 1, 1, null], ["before_sleep", 1, 2, 0.1], ["before", 2, 2, null]] |
| PASS | 嵌套场景同一内层实例的第二次调用重置状态与统计 | [["before", 1, 1, null], ["after", 1, 1, null], ["before_sleep", 1, 2, 0.1], ["before", 2, 2, null], ["after", 2, 2, nu… |
| PASS | 嵌套计数不串层：外层业务 2 次、内层业务 4 次、外层 sleep 1 次、内层 sleep 2 次 |  |
| PASS | 嵌套状态按调用拥有：内层两次调用两个 state，外层一次调用一个 state | {"inner_state_ids": [2595737844528, 2595737844768], "outer_state_ids": [2595737844336], "inner_call_exits": [{"call_id"… |
| PASS | 同一重试实例两次独立调用的编号各自从 1 开始 | [["before", 1, 1, null], ["after", 1, 1, null], ["before_sleep", 1, 2, 0.1], ["before", 2, 2, null], ["before", 1, 1, n… |
| PASS | 同一 Retrying 实例被复用，但两次调用拥有不同 RetryCallState | {"retrying_id": 2595738108800, "call_enter_retrying_ids": [2595738108800, 2595738108800], "state_ids": [2595738108896, … |

## 复跑验证

```powershell
python diagnostics/callback_timeline.py
python -m diagnostics.callback_timeline --output-dir diagnostics/output
python -m diagnostics --output-dir diagnostics/output
```

脚本退出码为 0 表示上述不变量全部通过；退出码为 1 表示时间线与预期口径不一致。`events.jsonl` 可直接用 `Get-Content diagnostics/output/events.jsonl | ConvertFrom-Json` 或 `python -c "import json; ..."` 复查。
