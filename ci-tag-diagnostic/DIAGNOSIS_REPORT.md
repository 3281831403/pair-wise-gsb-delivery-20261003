# 诊断报告：`work: :io` 派生 `slow` 与共享 context 标签/hook 的生效顺序

- 任务编号：56570（标签派生与共享 context 生效顺序）
- 运行环境：Ruby 4.0.7 (2026-09-15 revision 229531a6cf) +PRISM [x64-mingw-ucrt]，Windows PowerShell
- RSpec 版本：工作区源码快照 `RSpec 4.0.0.beta1`（`rspec-core` / `rspec-support` / `rspec-expectations` / `rspec-mocks` 同为 `4.0.0.beta1`，快照提交 `cf6084e`）
- 实验入口：`ci-tag-diagnostic/run_diagnostic.ps1`，11 个 CLI 用例全部真实执行；原始数据在 `ci-tag-diagnostic/runs/<case>/`，汇总在 `ci-tag-diagnostic/runs/MATRIX_REPORT.md` 与 `runs/matrix.json`

## 一、结论速览

1. **选择发生在定义期形成的 example metadata 快照上，筛选本身不回溯父组。** 每个 example 的 metadata 是 `ExampleHash.create` 里对“当时所属组 metadata”的一次 `dup`（`rspec-core/lib/rspec/core/metadata.rb:206`）；`--tag slow` 的匹配只 `fetch` example 自己的 metadata（`rspec-core/lib/rspec/core/metadata_filter.rb:21`），标签键不会沿 `:example_group`/`:parent_example_group` 上溯（只有 `:ids`、`:locations` 上溯）。
2. **`slow` 有两个写入来源，且写入时刻不同**：配置的 `define_derived_metadata` 在**组创建时、组体求值前**把 `work: :io` 派生为 `slow`（`rspec-core/lib/rspec/core/example_group.rb:458`）；共享 context 携带的 `slow: true, io_ctx: true` 在 `include_context` 执行时通过 `update_inherited_metadata` 合并进组并递归到已存在的 example/子组（`rspec-core/lib/rspec/core/shared_example_group.rb:35`、`rspec-core/lib/rspec/core/example_group.rb:706`、`rspec-core/lib/rspec/core/example.rb:141`）。最终 metadata 把两个来源折叠成同一个键，所以只看最终值无法解释选中原因——本实验用带序号的阶段事件把两次写入分别记录了下来。
3. **显式 `slow: false` 靠“继承覆盖”生效**：子组 metadata 先 splat 父组（含派生/context 的 `slow: true`），再 `metadata.update(user_metadata)` 用用户声明覆盖（`rspec-core/lib/rspec/core/metadata.rb:129`、`metadata.rb:234`）；我们的派生块再对“已显式为 false”的键跳过，于是 `slow-cancelled Io subgroup` 及其 example 在 `--tag slow` 下不被选中、在 `--tag ~slow` 下被选中。
4. **“hook 没装上”和“装上但未调度”是两类不同现象，本实验都复现了**：
   - 未安装：`R4_context_skipped`（context 已注册进注册表但本树从不 `include`，共享块不求值，4 个 `ctx:io:*` hook 在任何仓库里都不存在）与 `R5_context_missing`（先 `include_context` 后注册/未加载，加载期直接 `ArgumentError: Could not find shared context "io_shared"`，exit 1）。
   - 已安装未调度：`R1_exclude_slow` 中全局 `cfg:slow:before/after_each` 已拷贝到 Io/Cpu 组仓库，但唯一运行的 Io 例 `slow=false`、Cpu 例无 `slow`，匹配为假，触发计数为 0；`R2_exclude_slow` 中 context 自有 hook 装在 plain 子组上，而该分支被 `~slow` 整体滤空，连 context hook 的组级开关 `descendant_filtered_examples.any?` 都不满足（`rspec-core/lib/rspec/core/example_group.rb:601`）。
5. **对未被筛选的组/例直接预读最终 metadata 不会改变结果。** 三组预读/注册顺序对照（`R3_preread_on_audit_last`、`R3_preread_on_audit_first`、`R3_preread_off_audit_first`）与基线 `R1_none` 的选中集合相同、归一化后的 hook 调度序列逐字相同。metadata 是即时构建的普通 Hash，读取无副作用；剪枝是纯选择且结果 memoize。会改变结果的是“写 metadata / 晚注册 hook / 替换 filter”这类**变更**动作，而不是读取。

## 二、实验设计

同一份夹具 spec：`ci-tag-diagnostic/project/spec/io_work_groups_spec.rb`，通过环境变量 `DIAG_CONTEXT_TIMING` 切换时序，CLI 参数切换筛选入口；每个用例是独立进程，互不污染。

夹具树（身份简称）：

| 身份 | 声明 | 作用 |
| --- | --- | --- |
| `P` | `RSpec.describe "Io work family", work: :io` | Io 父组；`work: :io` 是派生 `slow` 的输入 |
| `D` | `P` 内 `it "io-parent-direct example"` | 父组直接 example |
| `G1` | `describe "plain Io subgroup"`（无任何标签） | 未标记 Io 子组 |
| `E1/E2` | `G1` 内两个 `it` | 未标记子组的两个 example |
| `G2` | `describe "slow-cancelled Io subgroup", slow: false` | 显式取消 slow 的子组（继承覆盖观察点） |
| `E3` | `G2` 内 `it "opted-out io example"` | 显式取消例 |
| `C` / `GC` / `EC` | `RSpec.describe "Cpu control family", work: :cpu` 及 `plain Cpu subgroup` / `cpu example one` | Cpu 对照组 |

埋点配置（实验台内，均为我们自己的文件）：

- `project/spec/support/ci_slow_filter.rb`：被诊断的“CI 筛选配置”。`define_derived_metadata` 实现 `work: :io → slow: true`，但尊重显式 `slow: false`；同时注册 4 个带过滤的全局标记 hook（`cfg:slow:before_each`、`cfg:slow:after_each`、`cfg:io_ctx:before_each`、`cfg:slow:before_context`），每个 hook 触发时写 `hook_fire` 事件。
- `project/spec/support/io_shared_context.rb`：`RSpec.shared_context "io_shared", slow: true, io_ctx: true`，块内安装 4 个 hook：无过滤的 `ctx:io:before_context`、`ctx:io:before_each`、`ctx:io:after_each`，以及带 `io_ctx: true` 过滤的 `ctx:io:tagged_io_ctx_before`。
- `project/spec/support/diag_audit.rb`：三个只读读取点——`on_example_group_definition`（定义完成）、`before(:suite)`（筛选剪枝后导出审计快照）、无过滤 `before(:each)` 观察者（执行期读到的 example 标签）；`DIAG_PREREAD=1` 时在定义回调里主动遍历整棵子树预读所有组/例 metadata。

每轮记录三类事实：**实际读取到的父子组 metadata**（含 `@user_metadata` 显式声明 vs 派生/继承值）、**筛选实际选中的 example 身份**（审计时用 `group.filtered_examples.include?(ex)` 复算 RSpec 的剪枝结果）、**hook 标记序列与安装清单**（遍历各 HookCollections 仓库的 `items_and_filters`，记录 scope/owner/filter/源码位置）。

## 三、实测矩阵总表

选中身份（完整 `full_description` 见 `runs/matrix.json`）：

| 用例 | 时序 | 入口 | 选中 example | 数量 |
| --- | --- | --- | --- | --- |
| `R1_slow` | R1 共现 | `--tag slow` | `D, E1, E2` | 3 |
| `R1_exclude_slow` | R1 共现 | `--tag ~slow` | `E3, EC` | 2 |
| `R1_none` | R1 共现 | 无 | `D, E1, E2, E3, EC` | 5 |
| `R2_slow` | R2 延迟纳入 | `--tag slow` | `D, E1, E2` | 3 |
| `R2_exclude_slow` | R2 延迟纳入 | `--tag ~slow` | `E3, EC` | 2 |
| `R2_none` | R2 延迟纳入 | 无 | `D, E1, E2, E3, EC` | 5 |
| `R3_preread_on_audit_last` | 预读+探针最后注册 | 无 | 同 `R1_none` | 5 |
| `R3_preread_on_audit_first` | 预读+探针最先注册 | 无 | 同 `R1_none` | 5 |
| `R3_preread_off_audit_first` | 不预读+探针最先注册 | 无 | 同 `R1_none` | 5 |
| `R4_context_skipped` | context 注册但不纳入 | 无 | `D, E1, E2, E3, EC` | 5 |
| `R5_context_missing` | 未注册就纳入 | 专用 spec | 加载失败，0 example，exit 1 | 0 |
| `writeback_smoke` | 写回版探针 | `--tag ~slow` | `E3, EC`（`runs/writeback_smoke/audit.json`） | 2 |

Hook 触发计数（每个数字是该用例 trace 中 `hook_fire` 事件数；`—` 表示该 hook 在本时序下不属于任何运行链路）：

| Hook 标记 | 过滤 | R1_slow | R1_excl | R1_none | R2_slow | R2_excl | R2_none | R3×3 | R4 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `cfg:slow:before_context` | 组 metadata `slow:true` | 1 (P) | 1 (P) | 1 (P) | 1 (P) | 1 (P) | 1 (P) | 1 | 1 |
| `ctx:io:before_context` | 无（context 自有） | 1 (P) | 1 (P) | 1 (P) | 1 (G1) | 0 | 1 (G1) | 1 (P) | 0 |
| `cfg:slow:before_each` | 例 metadata `slow:true` | 3 | 0 | 3 | 3 | 0 | 3 | 3 | 3 |
| `cfg:slow:after_each` | 例 metadata `slow:true` | 3 | 0 | 3 | 3 | 0 | 3 | 3 | 3 |
| `cfg:io_ctx:before_each` | 例 metadata `io_ctx:true` | 3 | 1 (E3) | 4 | 2 (E1,E2) | 0 | 2 | 4 | 0 |
| `ctx:io:before_each` | 无（context 自有） | 3 | 1 (E3) | 4 | 2 (E1,E2) | 0 | 2 | 4 | 0 |
| `ctx:io:after_each` | 无（context 自有） | 3 | 1 (E3) | 4 | 2 (E1,E2) | 0 | 2 | 4 | 0 |
| `ctx:io:tagged_io_ctx_before` | 例 metadata `io_ctx:true` | 3 | 1 (E3) | 4 | 2 (E1,E2) | 0 | 2 | 4 | 0 |

`R3×3` 三行的归一化 hook 序列（去掉事件序号后的 `hook -> example` 列表）与 `R1_none` 逐字相同（脚本比对 `identical-to-R1_none: True`）。

## 四、第一轮：父组派生 + 共享 context 双来源共现（`DIAG_CONTEXT_TIMING=parent`）

### 4.1 实际读取到的父子组 metadata（`R1_none/trace.json` 审计快照）

| 组 | 显式 `@user_metadata` | 审计读到的组标签 | 组内 example 标签 |
| --- | --- | --- | --- |
| `Io work family` (P) | `{work: "io"}` | `{work:"io", slow:true, io_ctx:true}` | D：同左 |
| `plain Io subgroup` (G1) | `{}` | `{work:"io", slow:true, io_ctx:true}` | E1/E2：同左 |
| `slow-cancelled Io subgroup` (G2) | `{slow:false}` | `{work:"io", slow:false, io_ctx:true}` | E3：`{work:"io", slow:false, io_ctx:true}` |
| `Cpu control family` (C) | `{work:"cpu"}` | `{work:"cpu"}` | — |
| `plain Cpu subgroup` (GC) | `{}` | `{work:"cpu"}` | EC：`{work:"cpu"}` |

事件序号还原的写入顺序（`R1_slow`  trace）：

1. seq 1：`io_shared` 在 `-r` 加载时注册（`shared_context_registered`，metadata `{slow:true, io_ctx:true}`，定义位置 `project/spec/support/io_shared_context.rb:21`）。
2. seq 3-4：P 组创建，派生块运行，`work:io` 且无显式 slow → 写入 `slow=true`（`slow_tag_derived_from_work_io`）。
3. seq 5：P 组体第一行 `include_context "io_shared"` 求值共享块（`shared_context_block_evaluated`，host=`RSpec::ExampleGroups::IoWorkFamily`），把 context 的 `{slow:true, io_ctx:true}` 合并进 P，并在 P 上安装 4 个 context hook。
4. seq 6-13：D、G1、E1、E2 依次创建；它们的 metadata 快照经 splat/dup 同时携带派生 slow 与 context 的 `io_ctx`/slow。
5. seq 14-17：G2 与 E3 创建；用户元数据 `slow:false` 覆盖继承的 `slow:true`，派生块两次记录 `slow_derivation_respects_explicit_false` 并跳过。
6. seq 18：P 的 `RSpec.describe` 包装器在组体结束后触发 `group_defined` 回调（顶层组才触发，见第六节注）。
7. seq 19-22：C/GC/EC 创建，`work:cpu` 不派生 slow。
8. seq 23：派生块还在合成的 `SuiteHookContext`（`RSpec::Core::Example::SuiteHookContext < Example`，`rspec-core/lib/rspec/core/example.rb:611`）上运行一次，描述为 ``a `before(:suite)` hook``；这是 RSpec 为 suite hook 构造的 Example，不影响任何选择。

### 4.2 三个入口的选择与 hook 行为

- **`R1_slow`（`Run options: include {slow: true}`）**：选中 D/E1/E2。E3 因快照 `slow=false` 被包含规则判否（`metadata.fetch(:slow)` 取到 false，`true === false` 不成立）；EC 无 `slow` 键，`fetch` 直接 `return false`。执行期：P 的两个 context 级 hook 各跑 1 次（`cfg:slow:before_context` 匹配的是 **P 组实时 metadata** 的 `slow:true`；`ctx:io:before_context` 无过滤，且 `descendant_filtered_examples.any?` 为真）。三个被选 Io 例上，`cfg:slow` 前后 hook 各 3 次、`cfg:io_ctx` 与 3 个 context 例级 hook 各 3 次——因为 R1 中所有 Io 例快照都有 `io_ctx:true`。
- **`R1_exclude_slow`（`Run options: exclude {slow: true}`）**：选中 E3 与 EC。排除规则对 `slow=true` 的 D/E1/E2 生效；E3 的 `slow=false` 不匹配排除值。关键差异：E3 虽然 slow 被显式取消，但它经父组 splat 仍带有 context 来源的 `io_ctx:true`，所以 `cfg:io_ctx:before_each`、`ctx:io:before_each/after_each`、`ctx:io:tagged_io_ctx_before` 都在 E3 上触发（各 1 次）；而 `cfg:slow:before_each/after_each` 在整个进程**计数为 0**——hook 早已安装在 P/C 仓库里（审计清单可见 `filter={"slow"=>true}` 与源码位置 `ci_slow_filter.rb:45/49`），但运行的两个例都不满足过滤，这就是“**已装上但未调度**”。`cfg:slow:before_context` 仍在 P 上触发 1 次，因为 context 级 hook 用组 metadata 匹配，P 组的 `slow` 仍是派生/合并来的 `true`。
- **`R1_none`**：5 例全跑。`cfg:slow` 例级 hook 恰好 3 次（只在 D/E1/E2），`cfg:io_ctx` 与 context 例级 hook 各 4 次（全部 Io 例，含 E3），Cpu 例 EC 上没有任何 Io 家族 hook 触发（这些 hook 的仓库在 P 链路；C 的全局 hook 过滤也不匹配 `work:cpu`/无标签）。

这一轮直观说明：**只看 E3 的最终 metadata `{work:io, slow:false, io_ctx:true}`，你能知道它“不带 slow”，但看不出 `io_ctx` 来自共享 context、`slow:false` 是用户覆盖还是派生从未写入**；而 trace 的阶段事件给出了完整因果。

## 五、第二轮：改变共享 context 登记/纳入时机（`DIAG_CONTEXT_TIMING=late_child`）

改动只有一处时序：`io_shared` 不再在 P 开头纳入，而是在 `G1` 组体内、**E1/E2 两个 example 定义之后**才 `include_context`（`project/spec/io_work_groups_spec.rb` 中 `TIMING == "late_child"` 分支）。context 的注册文件与名字不变，变的是它的元数据合并与 hook 安装发生在组树定义序列中的位置。

### 5.1 实际 metadata 落位（`R2_none/trace.json`）

| 组/例 | 标签 | 与 R1 的差异 |
| --- | --- | --- |
| P | `{work:"io", slow:true}` | **没有 `io_ctx`**：延迟合并发生在 G1 子树，不会向上回写 P |
| D（P 直例，先于 G1 定义） | `{work:"io", slow:true}` | 快照无 `io_ctx` |
| G1 | `{work:"io", slow:true, io_ctx:true}` | 纳入时合并进组 |
| E1/E2 | `{work:"io", slow:true, io_ctx:true}` | 定义时快照本无 `io_ctx`；纳入时 `Example#update_inherited_metadata` 把缺失键补进已有 example（已有 `slow:true` 保持不变） |
| G2 / E3 | `{work:"io", slow:false}` | **没有 `io_ctx`**：G2 在 G1 之后创建，只 splat P 当前 metadata，而 P 从未收到 context 标签 |
| C/GC/EC | `{work:"cpu"}` | 不变 |
| context 块求值 host | `RSpec::ExampleGroups::IoWorkFamily::PlainIoSubgroup` | 审计 `context_inclusions` 实证 |

于是“配置派生标签（`slow`，沿 P→所有 Io 分支）”与“context 提供的标签（`io_ctx`/context 的 `slow`，只落在 G1 分支）”**不再在整棵 Io 树上同时出现**。

### 5.2 三个入口

- **`R2_slow`**：选中身份与 `R1_slow` 完全相同（D/E1/E2）——筛选只认派生的 slow 快照，与时序改动无关。但 hook 调度明显不同：D 上只有 `cfg:slow` 前后 hook（无 `cfg:io_ctx`、无任何 `ctx:io:*`，因为 context hook 装在 G1 仓库、`io_ctx` 也没到 D）；E1/E2 上 6 个例级标记齐发。context 级 hook 各 1 次但**归属不同**：`cfg:slow:before_context` 在 P 层级触发，`ctx:io:before_context` 在 G1 层级触发（序列中 target 分别为 `Io work family` 与 `Io work family plain Io subgroup`）。
- **`R2_exclude_slow`**：选中 E3/EC（与 R1_exclude 同身份），但 hook 标记只剩 **1 次** `cfg:slow:before_context`（P 组级）。其余全部沉默，且原因分两类：
  - `cfg:slow:before/after_each`、`cfg:io_ctx:before_each`：已安装在 P/C 仓库，但 E3 是 `slow:false` 且此轮没有 `io_ctx`，EC 两者皆无 → 过滤不匹配（**装上未调度**，元数据原因）。
  - `ctx:io:before/after_each`、`ctx:io:tagged_io_ctx_before`、`ctx:io:before_context`：这些 hook 是 G1 的自有 hook；`~slow` 把 G1 的 E1/E2 全部排除，`G1.descendant_filtered_examples` 为空，`ExampleGroup#run` 中 `should_run_context_hooks=false`（`example_group.rb:601`），G1 的 context hook 不运行、其 example 也不运行（**装上未调度**，分支被筛选整体滤空的原因）。
  - 对照 `R1_exclude_slow`：同样两个选中身份，R1 里 E3 带有早期合并的 `io_ctx` 且 context 装在 P（E3 的祖先链），所以 6 个 context/io_ctx 标记触发；时序一变，这些调度全部消失。这正是“注册时机改变生效范围”的直接观察依据。
- **`R2_none`**：5 例全跑，计数见表；`cfg:io_ctx` 与 context 例级 hook 都只有 2 次（仅 E1/E2），而 `cfg:slow` 仍为 3 次。

## 六、“未安装”探针：R4 与 R5

- **`R4_context_skipped`**（`DIAG_CONTEXT_TIMING=skip`，其余 `-r` 不变）：`io_shared` 支持文件照常加载，注册表快照里仍有 `scope=main name=io_shared metadata={"slow"=>true,"io_ctx"=>true}`；但 spec 树中没有任何 `include_context`。trace 中 `shared_context_block_evaluated` 事件为 0，审计的 `context_inclusions` 为空，所有组的 hook 清单里没有 `io_shared_context.rb` 的 4 个 hook；运行期 `ctx:io:*` 计数全 0，且因为没有任何例获得 `io_ctx`，连全局 `cfg:io_ctx:before_each` 也为 0。只有 CI 配置自身的 `cfg:slow` 三个 hook 按 slow 标签调度（3+3+1）。这说明 **shared context 的 hook 不是在 `shared_context` 定义时安装，而是在 `include_context` 求值共享块时才安装**；“注册进注册表”不等于“装进组”。
- **`R5_context_missing`**：运行专用 `project/spec/timing_context_missing_spec.rb`，`-r` 列表不含 `io_shared_context.rb`。RSpec 在加载 spec 时于 `include_context "io_shared"` 处抛出（`runs/R5_context_missing/console.log` 原文）：

  ```text
  An error occurred while loading ./spec/timing_context_missing_spec.rb.
  Failure/Error: include_context "io_shared"
  ArgumentError:
    Could not find shared context "io_shared"
  # ./spec/timing_context_missing_spec.rb:15:in 'block in <top (required)>'
  # ./spec/timing_context_missing_spec.rb:14:in '<top (required)>'
  No examples found.
  0 examples, 0 failures, 1 error occurred outside of examples
  ```

  进程 exit 1、无 trace（加载期失败，`after(:suite)` 未产出）。这是“登记时机晚于/缺失于纳入时机”的极端形态：上下文查找发生在 spec 文件求值期（`ExampleGroup.find_and_eval_shared` → `Registry#find`，`example_group.rb:387`），所有依赖该 context 的 hook 自然一个都装不上。

  附带观察：`on_example_group_definition` 回调只在顶层 `RSpec.describe` 包装器里经 `RSpec.world.record` 触发（`dsl.rb:37`、`world.rb:82`）；spec 内嵌套的裸 `describe` 走 `ExampleGroup` 类方法并注册到父组 `children`（`example_group.rb:256-271`），不触发该回调——所以本实验中 `group_defined` 事件恰好 2 条（P、C），预读探针改为在回调里 `group.descendants` 全量遍历才覆盖 5 个组（预读事件 10 条 = Io 子树 3 组+4 例、Cpu 子树 2 组+1 例）。维护者写审计探针时应在 `before(:suite)` 遍历 `RSpec.world.all_example_groups` 以求完整覆盖。

## 七、预读最终 metadata 会不会改变结果？——R3 对照

针对问题“针对未被筛选的组直接预读最终 metadata 会不会改变结果”，设计了四种等价条件（均无筛选、R1 父组共现时序）：

| 用例 | 预读 | 审计探针注册位置 | 选中集合 | hook 归一化序列 vs `R1_none` |
| --- | --- | --- | --- | --- |
| `R1_none` | 否 | 最后（基线） | 5 例 | — |
| `R3_preread_off_audit_first` | 否 | 最先 | 5 例 | 相同 |
| `R3_preread_on_audit_last` | 是：定义回调中遍历全部后代，`metadata.to_h` + 逐键读取 | 最后 | 5 例 | 逐字相同 |
| `R3_preread_on_audit_first` | 是 | 最先（先于 CI 配置/context 加载） | 5 例 | 逐字相同 |

机制上的原因（与观察一致）：

- metadata 在组/例构造时由 `Metadata::ExampleGroupHash` / `Metadata::ExampleHash` 一次性构建，派生块在同一时刻应用（`example_group.rb:451-458`、`example.rb:193-200`）；之后读取 Hash 不触发任何回调或派生逻辑。
- 筛选剪枝是纯函数式选择：`FilterManager#prune`（`filter_manager.rb:34`）对 `example.metadata` 做 `MetadataFilter` 匹配，结果缓存在 `World#filtered_examples` 的 Hash 默认值里（`world.rb:43-46`），重复读取/重复触发 `group.filtered_examples` 拿到同一数组。
- hook 仓库的 `QueryOptimized` memo 只缓存“按 hook 过滤键 slice 后的 metadata”的查询结果，且在 append/delete 时清缓存（`metadata_filter.rb` 中 `FilterableItemRepository::QueryOptimized`）；读取 metadata 不改变仓库内容。

边界（什么情况下“诊断动作”会真的改变结果，维护者应避免）：

- **不要在 `before(:suite)` 里才改写组 metadata**。CLI 筛选在 `Runner#setup` 的 `ensure @world.announce_filters` 中已经完成首次 `example_count`/剪枝（`runner.rb:102-104`、`world.rb:186`），早于 `with_suite_hooks` 里的 `before(:suite)`（`runner.rb:116`、`configuration.rb:1927`）。此时给组补 `slow` 不会改变 `--tag` 选择与例级 hook 匹配（它们用 example 快照），但会影响 context 级 hook 对**组实时 metadata** 的匹配，造成“选中集合”和“context hook 行为”不一致。
- **晚注册 hook / 晚 `include_context`** 会改变安装覆盖（R4/R5 与 `register_globals` 的去重逻辑 `hooks.rb:553-565` 所示：配置全局 hook 在每个组 `configure_group` 时拷贝，已存在于祖先仓库的同对象 hook 会被去重）。
- 自定义 runner 中若调用 `World#prepare_example_filtering` 或替换 `configuration.filter_manager`，会重置剪枝 memo；本实验的探针均未这么做。

## 八、真实先后顺序（定位用的时间线）

把四个被追问的步骤按本快照源码的真实执行顺序排列：

1. **进程/配置阶段**：`rspec` 入口 → `RSpec::Core::Runner.run`（`rspec-core/lib/rspec/core/runner.rb:85`）→ `setup`（`:98`）：解析 CLI（`--tag slow` / `--tag ~slow` 写入 `filter_manager` 的 inclusion/exclusion 规则；`~slow` 即排除 `{slow: true}`，实测公告 `exclude {slow: true}`）；`-r` support 文件在 spec 文件加载前 require，因此 `define_derived_metadata` 块、`RSpec.shared_context` 注册、全局 hook 都先于任何组定义。
2. **定义阶段（spec 文件求值）**：顶层 `RSpec.describe` 包装器（`rspec-core/lib/rspec/core/dsl.rb:35`）→ `ExampleGroup` 组方法区分顶层/嵌套注册集合（`rspec-core/lib/rspec/core/example_group.rb:250-279`）→ `subclass` → `set_it_up`（`:427`）：注册组（`:447`）→ 建组 metadata（splat 父组 + 用户 metadata 覆盖，`metadata.rb:234` 与 `:129`）→ **应用派生 metadata**（`example_group.rb:458`）→ `configure_group` 拷贝全局 hook（`:464`、`configuration.rb:1455`）→ 然后才 `module_exec` 组体（`example_group.rb:415`），体内的嵌套 `describe`、`include_context`、`it` 依次发生；每个 `it` 创建 Example 时 dup 组 metadata 快照并再次应用派生（`example.rb:193-200`）。
3. **context 注册/纳入阶段（与定义交织）**：`shared_context` 定义时仅登记模块与 metadata（`shared_example_group.rb:118-135`）；`include_context` 在组体求值到该行时立即 `include_in`：先合并 metadata（带覆盖优先级）并递归传播，再 `class_exec` 共享块安装 hook（`shared_example_group.rb:28-38`）。因此 include 的位置（父组开头 / 子组 example 之后 / 不纳入 / 缺失）决定标签与 hook 进入哪条组树、进入哪些已存在快照。
4. **元数据筛选阶段（spec 全部加载后）**：`announce_filters` → `example_count` 触发各组 `filter_manager.prune`（`world.rb:171-186`、`world.rb:109`、`world.rb:43`、`filter_manager.rb:34`）；匹配对象是 example metadata 快照（含此前 `update_inherited_metadata` 补入的键），结果 memoize。
5. **执行阶段**：`run_specs`（`runner.rb:113`）→ `before(:suite)` → 每个顶层组 `ExampleGroup.run`（`example_group.rb:597`）：先看 `descendant_filtered_examples.any?` 决定是否跑组级 context hook（`:601-604`）；随后逐例 `Example#run`，例级 hook 沿祖先组链按 before 逆序/after 顺序在各自仓库中用 **example metadata** 过滤调度（`hooks.rb:600-617`、`hooks.rb:462-476`）；`after(:suite)` 收尾。

排障映射：“为什么选中”查第 2/4 步的 example 快照与筛选规则；“标签谁加的”查第 2 步派生与第 3 步 context 合并的事件；“hook 没装”查第 3 步共享块是否被求值（R4/R5）；“装了没跑”查第 5 步仓库过滤所依据的 metadata 与该分支是否被剪空（R1_exclude/R2_exclude）。

## 九、给维护者的写回配置与诊断用法

可直接落地的两个文件在 `ci-tag-diagnostic/writeback/spec/support/`：

- `ci_slow_tags.rb`：推荐的派生写法（显式 `slow: false` 优先）：

  ```ruby
  RSpec.configure do |config|
    config.define_derived_metadata do |metadata|
      next unless metadata[:work] == :io
      next if metadata.key?(:slow) && !metadata[:slow] # 尊重显式取消
      metadata[:slow] = true
    end
  end
  ```

  反例（本实验台最初用于对照的朴素写法风险）：无条件 `metadata[:slow] = true if metadata[:work] == :io` 会在派生阶段把 `slow: false` 重新覆盖回 `true`——因为派生块在用户 metadata 合并之后运行。写回版已用 R1 的 G2/E3 验证：`--tag slow` 不选取消例、`--tag ~slow` 选取消例。

- `ci_metadata_audit.rb`：只读探针，已用写回版配置实测（`runs/writeback_smoke/console.log`、`audit.json`）。把两个文件放入项目后：

  ```bash
  # 诊断：同一批 spec 跑三个入口，CI_AUDIT| 行给出组/例 metadata、selected、hook 清单
  rspec -r spec/support/ci_slow_tags.rb -r spec/support/ci_metadata_audit.rb \
        spec/your_io_spec.rb --tag slow
  rspec -r spec/support/ci_slow_tags.rb -r spec/support/ci_metadata_audit.rb \
        spec/your_io_spec.rb --tag '~slow'
  rspec -r spec/support/ci_slow_tags.rb -r spec/support/ci_metadata_audit.rb \
        spec/your_io_spec.rb

  # CI 常规分片：.rspec 中加 --require spec/support/ci_slow_tags.rb
  rspec --tag slow      # slow 分片
  rspec --tag '~slow'   # 非 slow 分片（slow:false 与未标记组都在这一侧）
  ```

  若项目的共享 context 也带标签，建议把 context 标签改成独立键（如 `io_context: true`）而不是复用 `slow`，并在审计输出里同时观察两个键；这样“派生来源”与“context 来源”在最终 metadata 里可区分，hook 过滤也不易因键冲突产生意外调度。

## 十、非 Windows / 手动复现

在仓库根目录（含 `rspec-core/` 等源码树）用任意 Ruby ≥ 3.0（本实验用 Ruby 4.0.7）：

```bash
export RUBYLIB="$PWD/rspec-support/lib:$PWD/rspec-core/lib:$PWD/rspec-expectations/lib:$PWD/rspec-mocks/lib"
cd ci-tag-diagnostic/project
# 以 R1_slow 为例（其余用例替换 DIAG_CONTEXT_TIMING 与 --tag 参数，见 run_diagnostic.ps1）
DIAG_RUN_DIR="$PWD/../runs/R1_slow" \
DIAG_CONTEXT_TIMING=parent DIAG_PREREAD=0 \
ruby --disable-gems ../../rspec-core/exe/rspec --order defined --no-color --format documentation \
  -r "$PWD/spec/support/diag_recorder.rb" \
  -r "$PWD/spec/support/diag_audit.rb" \
  -r "$PWD/spec/support/ci_slow_filter.rb" \
  -r "$PWD/spec/support/io_shared_context.rb" \
  "$PWD/spec/io_work_groups_spec.rb" --tag slow
ruby ../../ci-tag-diagnostic/tools/summarize.rb "$PWD/../runs"
```

在真实项目里不需要源码树与 `Diag`：使用 `writeback/` 下两个文件和项目已安装的 `rspec` 即可获得同等的 `CI_AUDIT` 诊断输出。

## 十一、产物清单

- `ci-tag-diagnostic/run_diagnostic.ps1`：矩阵 CLI 入口（含偶发启动失败重试）。
- `ci-tag-diagnostic/project/spec/io_work_groups_spec.rb`：固定夹具（四种组/对照 + 时序开关）。
- `ci-tag-diagnostic/project/spec/timing_context_missing_spec.rb`：R5 加载时序失败探针。
- `ci-tag-diagnostic/project/spec/support/`：`diag_recorder.rb`、`diag_audit.rb`、`ci_slow_filter.rb`、`io_shared_context.rb`。
- `ci-tag-diagnostic/writeback/spec/support/`：可写回项目的 `ci_slow_tags.rb`、`ci_metadata_audit.rb`。
- `ci-tag-diagnostic/tools/summarize.rb`：矩阵汇总器。
- `ci-tag-diagnostic/runs/`：11 个用例的 `console.log`/`result.json`/`trace.json`、`MATRIX_REPORT.md`、`matrix.json`，以及 `writeback_smoke/` 写回探针实测。
