# 纯重排步骤核验：交付与验收对照

本目录是在 PyPantograph 检出（Lean 4.33.1 + 随包 `pantograph/pantograph-repl.exe`）上新增的
“多重集/重排核验实验室”。没有改动 `pantograph/` 上游包代码；新增内容为
`rearrange_lab/`、`tests/`、`lean/`、三个根入口脚本、`conftest.py`、`pytest.ini`，
以及运行产物目录 `rearrange_output/`。全程离线可运行。

## 一键复现

```powershell
# 规范批次：200 个带重复样点，约 4–6 秒墙钟，输出正常/拒绝两类
.\.venv\Scripts\python.exe run_rearrange_batch.py

# 新会话消费已核验关系，对任意目标值做独立检查
.\.venv\Scripts\python.exe run_rearrange_consumer.py --targets 2,5,7,99

# 仅传入值集合时的不完整诊断（默认即 2/5 重复 witness）
.\.venv\Scripts\python.exe run_rearrange_setonly.py --a 2,5 --b 2,5,5

# 重型整文件内核核验（fresh lean + Pantograph frontend），不计入 12 秒批次
.\.venv\Scripts\python.exe -m rearrange_lab.cli deep-check

# 契约测试
.\.venv\Scripts\python.exe -m pytest tests -q
```

## 需求逐条对照

| 讲义中的要求 | 实现与证据 |
| --- | --- |
| 重复值被省掉一项就不是允许的重排（`[2,5]` vs `[2,5,5]`） | 规范用例 `G0001`/`G0004`：Python 预言机判 `rejected/multiplicity_mismatch_same_set`，Pantograph 以 `decide` 闭合 `¬ List.Perm [2, 5] [2, 5, 5]`；Lean 定理 `RearrangeLab.demo_not_rearrangement`、`demo_multiplicity_at_five_differs`。 |
| 普通演示只用互不相同样品，问题未显出来；用二和五的几个值复测 | 8 个精选组全部围绕 2/5（含 `[2,5,2]` vs `[2,2,5]` 接受、`[2,5]` vs `[2,5,5]` 拒绝、四副本、同集三值等）；`lean/RearrangeGuarantee.lean` 的 `ConcreteTwoFive` 小节。 |
| 换成任意列表和待统计值，通用候选要覆盖 | 通用定理 `RearrangeLab.rearrangement_iff_multiplicity {A : Type u} ... (l r : List A)` 即 `List.perm_iff_count`；每组生成 `generic_guarantee_instance`；消费端接受任意整数目标。 |
| 发布保证覆盖：位置重排、同值集但重数不同、取不到目标值 | `lean/RearrangeGuarantee.lean`：`rearrangement_iff_multiplicity`（位置重排 `List.Perm` ↔ 重数全等）、`value_set_alone_is_not_rearrangement`（同集不同重数的 2/5 反例）、`absent_target_count_zero` 与 `demo_missing_target_ninety_nine`（缺值计数 0）、`rearrangement_preserves_membership/count`。`lean` 直接编译退出码 0。 |
| 每个指定样点的重数结论可被另一个短声明直接使用 | 每组生成独立定理 `Group_XXXX.count_left_v`/`count_right_v`（`by decide`），短声明 `sample_points_consumer` 用匿名构造直接引用这些定理；保证文件另有 `demo_consumer_uses_point_facts` 与 `multiplicity_of_agree_on_union`（有限样点推出任意目标）。 |
| 具体整数样本与通用声明核对 | 保证文件中 `demo_rejected_crosscheck_generic`、`demo_accepted_crosscheck_generic` 把具体 2/5 列表实例化到通用等价定理；200 组每组都有 `generic_guarantee_instance := List.perm_iff_count`；`deep_verification.json` 显示 fresh `lean` 与 Pantograph frontend（2924 units、0 errors）均通过。 |
| 多个列表使用相同元素名时结果必须归到正确输入组 | 每个输入组独立命名空间 `RearrangeLabGenerated.Group_0001…Group_0200`，组内复用 `left`/`right` 与值 2/5；Python 记录一律以 `group_id` 为主键并保存全限定 Lean 名。`G0001` 与 `G0004`、`G0002` 与 `G0005` 是同载荷碰撞对；测试 `test_name_collision_groups_keep_distinct_identities`、`test_rendered_lean_is_namespaced_and_compiles`（重名会导致 Lean 编译失败，实际通过）、子进程消费测试断言 `G0005` 命中而失败组 `G0002` 不出现。 |
| 只有值集合信息、信息不足时给不完整诊断 | `oracle.diagnose_set_only`：集合相等 → `status="incomplete"`、`code="SET_ONLY_EQUAL_INSUFFICIENT"`，附 2/5 witness 与所需信息；集合不同 → 可直接 `rejected`（重排保持成员关系）。批次写出 53 条查询（52 条 `incomplete` + 1 条集合不同的可靠拒绝），CLI `set-only` 可即时查询。 |
| 确认真重排等价后，允许后续对任意目标值独立检查 | `rearrange_lab/consumer.py` 在全新 Pantograph 会话中只读取 `verified_relations.json`，对 100 个接受组检查任意目标；本次对 `2,5,7,99` 共 400/400 通过（含 `G0006` 在 `[11,13,17,13]` 上检查缺席目标 2/5/99 得 0=0）；接受组还生成 Lean 定理 `arbitrary_target_contract`。 |
| 200 个带重复样点的本地批次 12 秒内输出正常/拒绝两类 | 确定性数据集恰 200 组且每组至少一侧含重复；最终运行 `batch_size=200 normal=100 rejected=100 failures=0`，进程内 `total_s=3.5742`（墙钟约 4.7 s），`batch_summary.json` 的 `within_time_limit=true`。 |
| 额外证据归档 ≤ 16 MiB | `rearrange_output/evidence.zip` 实测 71,750 字节（约 70 KiB；上限 16,777,216），`archive_manifest.json` 记录逐成员大小与 `within_limit=true`；`archive.py` 在超限时报错。zip 完整性 `testzip()=None`，含注册表、JSONL、摘要、诊断、两份 Lean 源、deep 报告、消费报告。 |
| 某实例无法完成时，其他已核验关系可在新会话稳定使用 | 批次逐组 try/except 隔离、JSONL 逐条 flush、注册表原子替换；`--inject-fail G0002` 的 24 组演示见 `rearrange_output/fault_demo/`：1 个失败、23 条关系保留；随后**新 Python 进程 + 新 REPL 会话**的 consumer 对 11 个存活接受组 × 3 目标完成 33/33 检查。该流程也是 pytest 用例 `test_failed_instance_is_isolated_and_usable_in_new_session`（子进程断言）。 |

## 验证结果（本机本次实测）

- `python -m pytest tests -q`：`8 passed in 13.66s`，覆盖数据集契约、2/5 预言机、碰撞归属、Lean 编译、Pantograph 实时核验、批次时序/归档、故障恢复+新会话子进程。
- `deep-check`：`lean RearrangeGuarantee.lean` OK；`lean GeneratedBatch.lean` OK；Pantograph `frontend.process`：`units=2924 errors=0`，`ok=true`（19.25 s，独立重 lane）。
- 规范批次产物：`rearrange_output/batch_summary.json`、`verified_relations.json`（200 条）、`batch_results.jsonl`（200 行）、`set_only_diagnostics.json`（53 条）、`deep_verification.json`、`consumer_checks.json`（400/400）、`evidence.zip`（10 个成员）。
- 工具链：Lean 4.33.1（`lean`/`lake` 在 PATH；`lean_bridge.find_lean()` 还会回退到 `.gsb-environment.json` 的 `toolchain_root`），REPL 使用仓库内 `pantograph/pantograph-repl.exe`，Python 3.12.14（`.venv`）。不需要网络。

## 设计说明

- 快批次的 200 个分类结论由单个常驻 Pantograph 会话对每组发一个紧凑 `decide` 目标完成（每组仅一个小命题，约 1.3–1.5 s 总计；前 8 个精选组额外取 `goal.root` 证明项）。
- 每个指定样点的重数由独立 Python `Counter` 预言机给出，并以同名 Lean 定理形式落入 `GeneratedBatch.lean`；这些定理与全部短声明由 `deep-check`（fresh `lean` + REPL frontend）和 pytest 编译核验，避免把约 2000 个 `decide` 重复塞进 12 秒关键路径。
- 所有跨组状态都以 `group_id` 隔离；REPL 会话内的目标状态按批 GC，单组异常不会中断循环。
