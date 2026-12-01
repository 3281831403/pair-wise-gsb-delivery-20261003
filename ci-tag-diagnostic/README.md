# RSpec 标签派生 × 共享 context 生效顺序 —— CLI 诊断实验台

这个目录是一个可重复运行的诊断实验台，用来定位这类问题的真实先后：

- CI 配置按 `work: :io` 给组**派生** `slow` 元数据（`config.define_derived_metadata`）；
- 一个**共享 context**（`RSpec.shared_context "io_shared", slow: true, io_ctx: true`）既带来第二个标签来源，又安装一组 hook；
- 工作组的标签同时来自父组派生与共享 context 两处，单看最终 `example.metadata` 无法判断 example 为什么被 `--tag slow` 选中、某个 hook 为什么没跑。

完整结论、逐轮数据与源码级时序见 `DIAGNOSIS_REPORT.md`。

## 一键运行（Windows / PowerShell）

```powershell
# 在仓库根目录（本目录的上一级，包含 rspec-core/ 等源码树）执行
powershell -NoProfile -ExecutionPolicy Bypass -File .\ci-tag-diagnostic\run_diagnostic.ps1

# 只重跑某个用例（例如 R2_slow）
powershell -NoProfile -ExecutionPolicy Bypass -File .\ci-tag-diagnostic\run_diagnostic.ps1 -Only R2_slow
```

脚本会：

1. 把工作区自带的 RSpec 4.0.0.beta1 源码（`rspec-core` / `rspec-support` / `rspec-expectations` / `rspec-mocks`）加入 `RUBYLIB`，用 `ruby --disable-gems rspec-core/exe/rspec` 运行，不依赖已安装的 rspec gem；
2. 对**同一份** `project/spec/io_work_groups_spec.rb` 跑 11 个用例（两轮 × 三种筛选入口 + 预读/注册顺序对照 + 两个 context 时序探针）；
3. 每个用例产出 `runs/<case>/console.log`、`result.json`、`trace.json`（事件流 + 元数据/hook 清单审计）；
4. 调用 `tools/summarize.rb` 生成 `runs/MATRIX_REPORT.md` 与 `runs/matrix.json`。

Ruby 可用 `$env:DIAG_RUBY = "C:\path\to\ruby.exe"` 覆盖；非 Windows 环境可用报告末尾给出的等价命令手动复现。

## 实验矩阵

| 用例 | 轮次/时序 | CLI 入口 | 实测选中 |
| --- | --- | --- | --- |
| `R1_slow` | R1：context 在 Io 父组开头纳入，标签双来源共现 | `--tag slow` | 父组直例 + plain 两例（3） |
| `R1_exclude_slow` | R1 同上 | `--tag ~slow` | 显式取消例 + Cpu 对照例（2） |
| `R1_none` | R1 同上 | 无筛选 | 全部 5 例 |
| `R2_slow` | R2：context 改到 plain 子组、其 example 定义之后才纳入 | `--tag slow` | 与 R1_slow 相同的 3 个身份 |
| `R2_exclude_slow` | R2 同上 | `--tag ~slow` | 与 R1_exclude 相同的 2 个身份 |
| `R2_none` | R2 同上 | 无筛选 | 全部 5 例 |
| `R3_preread_on_audit_last` | R3：主动预读最终 metadata，探针最后注册 | 无筛选 | 与 R1_none 完全一致 |
| `R3_preread_on_audit_first` | R3：预读开启，探针最先注册 | 无筛选 | 与 R1_none 完全一致 |
| `R3_preread_off_audit_first` | R3：不预读，探针最先注册 | 无筛选 | 与 R1_none 完全一致 |
| `R4_context_skipped` | 时序探针：context 已注册但本树从不 `include` | 无筛选 | 5 例；context 的 hook 全部未安装 |
| `R5_context_missing` | 时序探针：未加载 context 文件就 `include_context` | 专用 spec | 加载期 `ArgumentError`，exit 1 |

## 夹具结构（同一份 spec）

```text
RSpec.describe "Io work family", work: :io            # Io 父组：work: :io → 派生 slow
  include_context "io_shared"                         # R1：父组开头纳入（标签 + hook 第二来源）
  it "io-parent-direct example"
  describe "plain Io subgroup"                        # 未标记 Io 子组
    it "plain io example one"
    it "plain io example two"
    include_context "io_shared"                       # R2：移到此处、example 快照之后
  describe "slow-cancelled Io subgroup", slow: false  # 显式取消 slow（继承覆盖）
    it "opted-out io example"
RSpec.describe "Cpu control family", work: :cpu       # Cpu 对照组
  describe "plain Cpu subgroup"
    it "cpu example one"
```

## 产物怎么读

- `runs/MATRIX_REPORT.md`：每个用例的筛选规则、实际读取的父子组 metadata、逐例标签与 `selected` 判定、hook 触发序列、审计时已安装 hook 清单（scope/owner/filter/源码位置）、共享 context 注册表与块求值记录。
- `runs/<case>/trace.json`：机器可读全量事件（`derived` / `context_registration` / `definition` / `audit` / `execution` / `flush` 各阶段带序号）。
- `runs/<case>/console.log`：RSpec 原始输出（含 `Run options: include/exclude {...}` 与 R5 的加载错误）。
- `runs/writeback_smoke/`：可写回探针在 `--tag ~slow` 下的实测输出与 JSON 快照。

## 写回真实项目

把 `writeback/spec/support/` 下两个文件拷进你的项目：

- `writeback/spec/support/ci_slow_tags.rb`：生产版派生配置。关键点是显式 `slow: false` 优先，不能无条件 `metadata[:slow] = true`。
- `writeback/spec/support/ci_metadata_audit.rb`：零依赖只读审计探针，输出 `CI_AUDIT|` 行，可选 `CI_METADATA_AUDIT_JSON=tmp/audit.json`。

推荐的诊断跑法（在你的项目根目录，用项目自己的 `rspec`）：

```bash
# 同一批 spec，三个入口分别跑；审计探针打印每组/每例实际 metadata、筛选判定与 hook 清单
rspec -r spec/support/ci_slow_tags.rb -r spec/support/ci_metadata_audit.rb spec/your_io_spec.rb --tag slow
rspec -r spec/support/ci_slow_tags.rb -r spec/support/ci_metadata_audit.rb spec/your_io_spec.rb --tag '~slow'
rspec -r spec/support/ci_slow_tags.rb -r spec/support/ci_metadata_audit.rb spec/your_io_spec.rb

# 正常 CI 只需派生配置（写进 .rspec 的 --require 或 CI 的 -r）：
#   --require spec/support/ci_slow_tags.rb
rspec --tag slow        # slow 分片
rspec --tag '~slow'      # 其余分片（slow: false 与无 slow 标签的组都落在这一侧）
```

维护者排查顺序：先看 `CI_AUDIT| group ... group_tags=...` 确认派生标签落在**组**上，再看 `example ... tags=... selected=...` 确认 example 快照与筛选结果，最后对照 `hook ... filter=...` 与运行日志里 hook 是否触发。若要追“标签是谁写的”，可在 `define_derived_metadata` 块里按实验台 `project/spec/support/ci_slow_filter.rb` 的方式记录事件。

## 目录约定

- `project/`：被诊断的临时项目（夹具 + 带事件埋点的配置/context/审计）。
- `writeback/`：可直接拷贝回项目的干净版本（不依赖 `Diag`）。
- `tools/summarize.rb`：把 `runs/` 下用例汇总成 Markdown/JSON。
- `run_diagnostic.ps1`：矩阵入口。
- `DIAGNOSIS_REPORT.md`：定位结论与源码时序。
