# 诊断矩阵自动汇总

由 `tools/summarize.rb` 从各用例的 `trace.json` / `result.json` 生成。

## R1_exclude_slow

- exit code: `0`
- CLI tag args: `--tag ~slow`
- timing mode: `parent`; preread: `0`
- inclusion rules: `{}`
- exclusion rules: `{"slow" => true}`
- trace available: `true` (37 events)

### 选中的 example（filter prune 实际结果）

- `Io work family slow-cancelled Io subgroup opted-out io example`
- `Cpu control family plain Cpu subgroup cpu example one`

### 父子组 metadata 与逐例标签

- 组 `Io work family`
  - 显式 user metadata: `{"work" => "io"}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family io-parent-direct example` [filtered-out] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family plain Io subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family plain Io subgroup plain io example one` [filtered-out] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 例 `work family plain Io subgroup plain io example two` [filtered-out] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family slow-cancelled Io subgroup`
  - 显式 user metadata: `{"slow" => false}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => false, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family slow-cancelled Io subgroup opted-out io example` [SELECTED] tags=`{"work" => "io", "slow" => false, "io_ctx" => true}`
- 组 `Cpu control family`
  - 显式 user metadata: `{"work" => "cpu"}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
- 组 `Cpu control family plain Cpu subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
  - 例 `control family plain Cpu subgroup cpu example one` [SELECTED] tags=`{"work" => "cpu"}`

### Hook 触发标记（按事件顺序）

- 26: cfg:slow:before_context -> Io work family
- 27: ctx:io:before_context -> Io work family
- 29: cfg:io_ctx:before_each -> Io work family slow-cancelled Io subgroup opted-out io example
- 30: ctx:io:before_each -> Io work family slow-cancelled Io subgroup opted-out io example
- 31: ctx:io:tagged_io_ctx_before -> Io work family slow-cancelled Io subgroup opted-out io example
- 33: ctx:io:after_each -> Io work family slow-cancelled Io subgroup opted-out io example

触发计数: `{"cfg:io_ctx:before_each" => 1, "cfg:slow:before_context" => 1, "ctx:io:after_each" => 1, "ctx:io:before_context" => 1, "ctx:io:before_each" => 1, "ctx:io:tagged_io_ctx_before" => 1}`

### 已安装 hook 清单（审计时仓库内条目）

- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:30`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:40`
- `after_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:34`
- `after_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Io work family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`
- `before_context` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:26`
- `before_example` owner=`Cpu control family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Cpu control family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Cpu control family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_example` owner=`RSpec.configuration` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`RSpec.configuration` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`RSpec.configuration` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`

### 共享 context 注册表

- scope=main name=`io_shared` metadata=`{"slow" => true, "io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:21`

### 共享 context 块求值（纳入）记录

- context `io_shared` block evaluated in host group `RSpec::ExampleGroups::IoWorkFamily`

## R1_none

- exit code: `0`
- CLI tag args: `(none)`
- timing mode: `parent`; preread: `0`
- inclusion rules: `{}`
- exclusion rules: `{}`
- trace available: `true` (61 events)

### 选中的 example（filter prune 实际结果）

- `Io work family io-parent-direct example`
- `Io work family plain Io subgroup plain io example one`
- `Io work family plain Io subgroup plain io example two`
- `Io work family slow-cancelled Io subgroup opted-out io example`
- `Cpu control family plain Cpu subgroup cpu example one`

### 父子组 metadata 与逐例标签

- 组 `Io work family`
  - 显式 user metadata: `{"work" => "io"}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family io-parent-direct example` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family plain Io subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family plain Io subgroup plain io example one` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 例 `work family plain Io subgroup plain io example two` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family slow-cancelled Io subgroup`
  - 显式 user metadata: `{"slow" => false}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => false, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family slow-cancelled Io subgroup opted-out io example` [SELECTED] tags=`{"work" => "io", "slow" => false, "io_ctx" => true}`
- 组 `Cpu control family`
  - 显式 user metadata: `{"work" => "cpu"}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
- 组 `Cpu control family plain Cpu subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
  - 例 `control family plain Cpu subgroup cpu example one` [SELECTED] tags=`{"work" => "cpu"}`

### Hook 触发标记（按事件顺序）

- 26: cfg:slow:before_context -> Io work family
- 27: ctx:io:before_context -> Io work family
- 29: cfg:slow:before_each -> Io work family io-parent-direct example
- 30: cfg:io_ctx:before_each -> Io work family io-parent-direct example
- 31: ctx:io:before_each -> Io work family io-parent-direct example
- 32: ctx:io:tagged_io_ctx_before -> Io work family io-parent-direct example
- 34: ctx:io:after_each -> Io work family io-parent-direct example
- 35: cfg:slow:after_each -> Io work family io-parent-direct example
- 37: cfg:slow:before_each -> Io work family plain Io subgroup plain io example one
- 38: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example one
- 39: ctx:io:before_each -> Io work family plain Io subgroup plain io example one
- 40: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example one
- 42: ctx:io:after_each -> Io work family plain Io subgroup plain io example one
- 43: cfg:slow:after_each -> Io work family plain Io subgroup plain io example one
- 45: cfg:slow:before_each -> Io work family plain Io subgroup plain io example two
- 46: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example two
- 47: ctx:io:before_each -> Io work family plain Io subgroup plain io example two
- 48: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example two
- 50: ctx:io:after_each -> Io work family plain Io subgroup plain io example two
- 51: cfg:slow:after_each -> Io work family plain Io subgroup plain io example two
- 53: cfg:io_ctx:before_each -> Io work family slow-cancelled Io subgroup opted-out io example
- 54: ctx:io:before_each -> Io work family slow-cancelled Io subgroup opted-out io example
- 55: ctx:io:tagged_io_ctx_before -> Io work family slow-cancelled Io subgroup opted-out io example
- 57: ctx:io:after_each -> Io work family slow-cancelled Io subgroup opted-out io example

触发计数: `{"cfg:io_ctx:before_each" => 4, "cfg:slow:after_each" => 3, "cfg:slow:before_context" => 1, "cfg:slow:before_each" => 3, "ctx:io:after_each" => 4, "ctx:io:before_context" => 1, "ctx:io:before_each" => 4, "ctx:io:tagged_io_ctx_before" => 4}`

### 已安装 hook 清单（审计时仓库内条目）

- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:30`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:40`
- `after_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:34`
- `after_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Io work family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`
- `before_context` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:26`
- `before_example` owner=`Cpu control family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Cpu control family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Cpu control family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_example` owner=`RSpec.configuration` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`RSpec.configuration` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`RSpec.configuration` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`

### 共享 context 注册表

- scope=main name=`io_shared` metadata=`{"slow" => true, "io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:21`

### 共享 context 块求值（纳入）记录

- context `io_shared` block evaluated in host group `RSpec::ExampleGroups::IoWorkFamily`

## R1_slow

- exit code: `0`
- CLI tag args: `--tag slow`
- timing mode: `parent`; preread: `0`
- inclusion rules: `{"slow" => true}`
- exclusion rules: `{}`
- trace available: `true` (53 events)

### 选中的 example（filter prune 实际结果）

- `Io work family io-parent-direct example`
- `Io work family plain Io subgroup plain io example one`
- `Io work family plain Io subgroup plain io example two`

### 父子组 metadata 与逐例标签

- 组 `Io work family`
  - 显式 user metadata: `{"work" => "io"}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family io-parent-direct example` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family plain Io subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family plain Io subgroup plain io example one` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 例 `work family plain Io subgroup plain io example two` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family slow-cancelled Io subgroup`
  - 显式 user metadata: `{"slow" => false}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => false, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family slow-cancelled Io subgroup opted-out io example` [filtered-out] tags=`{"work" => "io", "slow" => false, "io_ctx" => true}`
- 组 `Cpu control family`
  - 显式 user metadata: `{"work" => "cpu"}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
- 组 `Cpu control family plain Cpu subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
  - 例 `control family plain Cpu subgroup cpu example one` [filtered-out] tags=`{"work" => "cpu"}`

### Hook 触发标记（按事件顺序）

- 26: cfg:slow:before_context -> Io work family
- 27: ctx:io:before_context -> Io work family
- 29: cfg:slow:before_each -> Io work family io-parent-direct example
- 30: cfg:io_ctx:before_each -> Io work family io-parent-direct example
- 31: ctx:io:before_each -> Io work family io-parent-direct example
- 32: ctx:io:tagged_io_ctx_before -> Io work family io-parent-direct example
- 34: ctx:io:after_each -> Io work family io-parent-direct example
- 35: cfg:slow:after_each -> Io work family io-parent-direct example
- 37: cfg:slow:before_each -> Io work family plain Io subgroup plain io example one
- 38: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example one
- 39: ctx:io:before_each -> Io work family plain Io subgroup plain io example one
- 40: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example one
- 42: ctx:io:after_each -> Io work family plain Io subgroup plain io example one
- 43: cfg:slow:after_each -> Io work family plain Io subgroup plain io example one
- 45: cfg:slow:before_each -> Io work family plain Io subgroup plain io example two
- 46: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example two
- 47: ctx:io:before_each -> Io work family plain Io subgroup plain io example two
- 48: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example two
- 50: ctx:io:after_each -> Io work family plain Io subgroup plain io example two
- 51: cfg:slow:after_each -> Io work family plain Io subgroup plain io example two

触发计数: `{"cfg:io_ctx:before_each" => 3, "cfg:slow:after_each" => 3, "cfg:slow:before_context" => 1, "cfg:slow:before_each" => 3, "ctx:io:after_each" => 3, "ctx:io:before_context" => 1, "ctx:io:before_each" => 3, "ctx:io:tagged_io_ctx_before" => 3}`

### 已安装 hook 清单（审计时仓库内条目）

- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:30`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:40`
- `after_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:34`
- `after_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Io work family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`
- `before_context` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:26`
- `before_example` owner=`Cpu control family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Cpu control family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Cpu control family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_example` owner=`RSpec.configuration` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`RSpec.configuration` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`RSpec.configuration` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`

### 共享 context 注册表

- scope=main name=`io_shared` metadata=`{"slow" => true, "io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:21`

### 共享 context 块求值（纳入）记录

- context `io_shared` block evaluated in host group `RSpec::ExampleGroups::IoWorkFamily`

## R2_exclude_slow

- exit code: `0`
- CLI tag args: `--tag ~slow`
- timing mode: `late_child`; preread: `0`
- inclusion rules: `{}`
- exclusion rules: `{"slow" => true}`
- trace available: `true` (32 events)

### 选中的 example（filter prune 实际结果）

- `Io work family slow-cancelled Io subgroup opted-out io example`
- `Cpu control family plain Cpu subgroup cpu example one`

### 父子组 metadata 与逐例标签

- 组 `Io work family`
  - 显式 user metadata: `{"work" => "io"}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family io-parent-direct example` [filtered-out] tags=`{"work" => "io", "slow" => true}`
- 组 `Io work family plain Io subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family plain Io subgroup plain io example one` [filtered-out] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 例 `work family plain Io subgroup plain io example two` [filtered-out] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family slow-cancelled Io subgroup`
  - 显式 user metadata: `{"slow" => false}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => false}`
  - 已纳入的共享 context: `[]`
  - 例 `work family slow-cancelled Io subgroup opted-out io example` [SELECTED] tags=`{"work" => "io", "slow" => false}`
- 组 `Cpu control family`
  - 显式 user metadata: `{"work" => "cpu"}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
- 组 `Cpu control family plain Cpu subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
  - 例 `control family plain Cpu subgroup cpu example one` [SELECTED] tags=`{"work" => "cpu"}`

### Hook 触发标记（按事件顺序）

- 26: cfg:slow:before_context -> Io work family

触发计数: `{"cfg:slow:before_context" => 1}`

### 已安装 hook 清单（审计时仓库内条目）

- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Io work family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`
- `before_example` owner=`Io work family plain Io subgroup` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:30`
- `before_example` owner=`Io work family plain Io subgroup` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:40`
- `after_example` owner=`Io work family plain Io subgroup` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:34`
- `before_context` owner=`Io work family plain Io subgroup` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:26`
- `before_example` owner=`Cpu control family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Cpu control family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Cpu control family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_example` owner=`RSpec.configuration` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`RSpec.configuration` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`RSpec.configuration` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`

### 共享 context 注册表

- scope=main name=`io_shared` metadata=`{"slow" => true, "io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:21`

### 共享 context 块求值（纳入）记录

- context `io_shared` block evaluated in host group `RSpec::ExampleGroups::IoWorkFamily::PlainIoSubgroup`

## R2_none

- exit code: `0`
- CLI tag args: `(none)`
- timing mode: `late_child`; preread: `0`
- inclusion rules: `{}`
- exclusion rules: `{}`
- trace available: `true` (53 events)

### 选中的 example（filter prune 实际结果）

- `Io work family io-parent-direct example`
- `Io work family plain Io subgroup plain io example one`
- `Io work family plain Io subgroup plain io example two`
- `Io work family slow-cancelled Io subgroup opted-out io example`
- `Cpu control family plain Cpu subgroup cpu example one`

### 父子组 metadata 与逐例标签

- 组 `Io work family`
  - 显式 user metadata: `{"work" => "io"}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family io-parent-direct example` [SELECTED] tags=`{"work" => "io", "slow" => true}`
- 组 `Io work family plain Io subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family plain Io subgroup plain io example one` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 例 `work family plain Io subgroup plain io example two` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family slow-cancelled Io subgroup`
  - 显式 user metadata: `{"slow" => false}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => false}`
  - 已纳入的共享 context: `[]`
  - 例 `work family slow-cancelled Io subgroup opted-out io example` [SELECTED] tags=`{"work" => "io", "slow" => false}`
- 组 `Cpu control family`
  - 显式 user metadata: `{"work" => "cpu"}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
- 组 `Cpu control family plain Cpu subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
  - 例 `control family plain Cpu subgroup cpu example one` [SELECTED] tags=`{"work" => "cpu"}`

### Hook 触发标记（按事件顺序）

- 26: cfg:slow:before_context -> Io work family
- 28: cfg:slow:before_each -> Io work family io-parent-direct example
- 30: cfg:slow:after_each -> Io work family io-parent-direct example
- 31: ctx:io:before_context -> Io work family plain Io subgroup
- 33: cfg:slow:before_each -> Io work family plain Io subgroup plain io example one
- 34: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example one
- 35: ctx:io:before_each -> Io work family plain Io subgroup plain io example one
- 36: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example one
- 38: ctx:io:after_each -> Io work family plain Io subgroup plain io example one
- 39: cfg:slow:after_each -> Io work family plain Io subgroup plain io example one
- 41: cfg:slow:before_each -> Io work family plain Io subgroup plain io example two
- 42: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example two
- 43: ctx:io:before_each -> Io work family plain Io subgroup plain io example two
- 44: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example two
- 46: ctx:io:after_each -> Io work family plain Io subgroup plain io example two
- 47: cfg:slow:after_each -> Io work family plain Io subgroup plain io example two

触发计数: `{"cfg:io_ctx:before_each" => 2, "cfg:slow:after_each" => 3, "cfg:slow:before_context" => 1, "cfg:slow:before_each" => 3, "ctx:io:after_each" => 2, "ctx:io:before_context" => 1, "ctx:io:before_each" => 2, "ctx:io:tagged_io_ctx_before" => 2}`

### 已安装 hook 清单（审计时仓库内条目）

- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Io work family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`
- `before_example` owner=`Io work family plain Io subgroup` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:30`
- `before_example` owner=`Io work family plain Io subgroup` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:40`
- `after_example` owner=`Io work family plain Io subgroup` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:34`
- `before_context` owner=`Io work family plain Io subgroup` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:26`
- `before_example` owner=`Cpu control family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Cpu control family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Cpu control family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_example` owner=`RSpec.configuration` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`RSpec.configuration` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`RSpec.configuration` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`

### 共享 context 注册表

- scope=main name=`io_shared` metadata=`{"slow" => true, "io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:21`

### 共享 context 块求值（纳入）记录

- context `io_shared` block evaluated in host group `RSpec::ExampleGroups::IoWorkFamily::PlainIoSubgroup`

## R2_slow

- exit code: `0`
- CLI tag args: `--tag slow`
- timing mode: `late_child`; preread: `0`
- inclusion rules: `{"slow" => true}`
- exclusion rules: `{}`
- trace available: `true` (49 events)

### 选中的 example（filter prune 实际结果）

- `Io work family io-parent-direct example`
- `Io work family plain Io subgroup plain io example one`
- `Io work family plain Io subgroup plain io example two`

### 父子组 metadata 与逐例标签

- 组 `Io work family`
  - 显式 user metadata: `{"work" => "io"}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family io-parent-direct example` [SELECTED] tags=`{"work" => "io", "slow" => true}`
- 组 `Io work family plain Io subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family plain Io subgroup plain io example one` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 例 `work family plain Io subgroup plain io example two` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family slow-cancelled Io subgroup`
  - 显式 user metadata: `{"slow" => false}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => false}`
  - 已纳入的共享 context: `[]`
  - 例 `work family slow-cancelled Io subgroup opted-out io example` [filtered-out] tags=`{"work" => "io", "slow" => false}`
- 组 `Cpu control family`
  - 显式 user metadata: `{"work" => "cpu"}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
- 组 `Cpu control family plain Cpu subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
  - 例 `control family plain Cpu subgroup cpu example one` [filtered-out] tags=`{"work" => "cpu"}`

### Hook 触发标记（按事件顺序）

- 26: cfg:slow:before_context -> Io work family
- 28: cfg:slow:before_each -> Io work family io-parent-direct example
- 30: cfg:slow:after_each -> Io work family io-parent-direct example
- 31: ctx:io:before_context -> Io work family plain Io subgroup
- 33: cfg:slow:before_each -> Io work family plain Io subgroup plain io example one
- 34: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example one
- 35: ctx:io:before_each -> Io work family plain Io subgroup plain io example one
- 36: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example one
- 38: ctx:io:after_each -> Io work family plain Io subgroup plain io example one
- 39: cfg:slow:after_each -> Io work family plain Io subgroup plain io example one
- 41: cfg:slow:before_each -> Io work family plain Io subgroup plain io example two
- 42: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example two
- 43: ctx:io:before_each -> Io work family plain Io subgroup plain io example two
- 44: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example two
- 46: ctx:io:after_each -> Io work family plain Io subgroup plain io example two
- 47: cfg:slow:after_each -> Io work family plain Io subgroup plain io example two

触发计数: `{"cfg:io_ctx:before_each" => 2, "cfg:slow:after_each" => 3, "cfg:slow:before_context" => 1, "cfg:slow:before_each" => 3, "ctx:io:after_each" => 2, "ctx:io:before_context" => 1, "ctx:io:before_each" => 2, "ctx:io:tagged_io_ctx_before" => 2}`

### 已安装 hook 清单（审计时仓库内条目）

- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Io work family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`
- `before_example` owner=`Io work family plain Io subgroup` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:30`
- `before_example` owner=`Io work family plain Io subgroup` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:40`
- `after_example` owner=`Io work family plain Io subgroup` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:34`
- `before_context` owner=`Io work family plain Io subgroup` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:26`
- `before_example` owner=`Cpu control family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Cpu control family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Cpu control family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_example` owner=`RSpec.configuration` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`RSpec.configuration` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`RSpec.configuration` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`

### 共享 context 注册表

- scope=main name=`io_shared` metadata=`{"slow" => true, "io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:21`

### 共享 context 块求值（纳入）记录

- context `io_shared` block evaluated in host group `RSpec::ExampleGroups::IoWorkFamily::PlainIoSubgroup`

## R3_preread_off_audit_first

- exit code: `0`
- CLI tag args: `(none)`
- timing mode: `parent`; preread: `0`
- inclusion rules: `{}`
- exclusion rules: `{}`
- trace available: `true` (61 events)

### 选中的 example（filter prune 实际结果）

- `Io work family io-parent-direct example`
- `Io work family plain Io subgroup plain io example one`
- `Io work family plain Io subgroup plain io example two`
- `Io work family slow-cancelled Io subgroup opted-out io example`
- `Cpu control family plain Cpu subgroup cpu example one`

### 父子组 metadata 与逐例标签

- 组 `Io work family`
  - 显式 user metadata: `{"work" => "io"}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family io-parent-direct example` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family plain Io subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family plain Io subgroup plain io example one` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 例 `work family plain Io subgroup plain io example two` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family slow-cancelled Io subgroup`
  - 显式 user metadata: `{"slow" => false}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => false, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family slow-cancelled Io subgroup opted-out io example` [SELECTED] tags=`{"work" => "io", "slow" => false, "io_ctx" => true}`
- 组 `Cpu control family`
  - 显式 user metadata: `{"work" => "cpu"}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
- 组 `Cpu control family plain Cpu subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
  - 例 `control family plain Cpu subgroup cpu example one` [SELECTED] tags=`{"work" => "cpu"}`

### Hook 触发标记（按事件顺序）

- 26: cfg:slow:before_context -> Io work family
- 27: ctx:io:before_context -> Io work family
- 29: cfg:slow:before_each -> Io work family io-parent-direct example
- 30: cfg:io_ctx:before_each -> Io work family io-parent-direct example
- 31: ctx:io:before_each -> Io work family io-parent-direct example
- 32: ctx:io:tagged_io_ctx_before -> Io work family io-parent-direct example
- 34: ctx:io:after_each -> Io work family io-parent-direct example
- 35: cfg:slow:after_each -> Io work family io-parent-direct example
- 37: cfg:slow:before_each -> Io work family plain Io subgroup plain io example one
- 38: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example one
- 39: ctx:io:before_each -> Io work family plain Io subgroup plain io example one
- 40: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example one
- 42: ctx:io:after_each -> Io work family plain Io subgroup plain io example one
- 43: cfg:slow:after_each -> Io work family plain Io subgroup plain io example one
- 45: cfg:slow:before_each -> Io work family plain Io subgroup plain io example two
- 46: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example two
- 47: ctx:io:before_each -> Io work family plain Io subgroup plain io example two
- 48: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example two
- 50: ctx:io:after_each -> Io work family plain Io subgroup plain io example two
- 51: cfg:slow:after_each -> Io work family plain Io subgroup plain io example two
- 53: cfg:io_ctx:before_each -> Io work family slow-cancelled Io subgroup opted-out io example
- 54: ctx:io:before_each -> Io work family slow-cancelled Io subgroup opted-out io example
- 55: ctx:io:tagged_io_ctx_before -> Io work family slow-cancelled Io subgroup opted-out io example
- 57: ctx:io:after_each -> Io work family slow-cancelled Io subgroup opted-out io example

触发计数: `{"cfg:io_ctx:before_each" => 4, "cfg:slow:after_each" => 3, "cfg:slow:before_context" => 1, "cfg:slow:before_each" => 3, "ctx:io:after_each" => 4, "ctx:io:before_context" => 1, "ctx:io:before_each" => 4, "ctx:io:tagged_io_ctx_before" => 4}`

### 已安装 hook 清单（审计时仓库内条目）

- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:30`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:40`
- `after_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:34`
- `after_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Io work family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`
- `before_context` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:26`
- `before_example` owner=`Cpu control family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Cpu control family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Cpu control family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_example` owner=`RSpec.configuration` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`RSpec.configuration` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`RSpec.configuration` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`

### 共享 context 注册表

- scope=main name=`io_shared` metadata=`{"slow" => true, "io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:21`

### 共享 context 块求值（纳入）记录

- context `io_shared` block evaluated in host group `RSpec::ExampleGroups::IoWorkFamily`

## R3_preread_on_audit_first

- exit code: `0`
- CLI tag args: `(none)`
- timing mode: `parent`; preread: `1`
- inclusion rules: `{}`
- exclusion rules: `{}`
- trace available: `true` (71 events)

### 选中的 example（filter prune 实际结果）

- `Io work family io-parent-direct example`
- `Io work family plain Io subgroup plain io example one`
- `Io work family plain Io subgroup plain io example two`
- `Io work family slow-cancelled Io subgroup opted-out io example`
- `Cpu control family plain Cpu subgroup cpu example one`

### 父子组 metadata 与逐例标签

- 组 `Io work family`
  - 显式 user metadata: `{"work" => "io"}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family io-parent-direct example` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family plain Io subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family plain Io subgroup plain io example one` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 例 `work family plain Io subgroup plain io example two` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family slow-cancelled Io subgroup`
  - 显式 user metadata: `{"slow" => false}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => false, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family slow-cancelled Io subgroup opted-out io example` [SELECTED] tags=`{"work" => "io", "slow" => false, "io_ctx" => true}`
- 组 `Cpu control family`
  - 显式 user metadata: `{"work" => "cpu"}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
- 组 `Cpu control family plain Cpu subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
  - 例 `control family plain Cpu subgroup cpu example one` [SELECTED] tags=`{"work" => "cpu"}`

### Hook 触发标记（按事件顺序）

- 36: cfg:slow:before_context -> Io work family
- 37: ctx:io:before_context -> Io work family
- 39: cfg:slow:before_each -> Io work family io-parent-direct example
- 40: cfg:io_ctx:before_each -> Io work family io-parent-direct example
- 41: ctx:io:before_each -> Io work family io-parent-direct example
- 42: ctx:io:tagged_io_ctx_before -> Io work family io-parent-direct example
- 44: ctx:io:after_each -> Io work family io-parent-direct example
- 45: cfg:slow:after_each -> Io work family io-parent-direct example
- 47: cfg:slow:before_each -> Io work family plain Io subgroup plain io example one
- 48: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example one
- 49: ctx:io:before_each -> Io work family plain Io subgroup plain io example one
- 50: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example one
- 52: ctx:io:after_each -> Io work family plain Io subgroup plain io example one
- 53: cfg:slow:after_each -> Io work family plain Io subgroup plain io example one
- 55: cfg:slow:before_each -> Io work family plain Io subgroup plain io example two
- 56: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example two
- 57: ctx:io:before_each -> Io work family plain Io subgroup plain io example two
- 58: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example two
- 60: ctx:io:after_each -> Io work family plain Io subgroup plain io example two
- 61: cfg:slow:after_each -> Io work family plain Io subgroup plain io example two
- 63: cfg:io_ctx:before_each -> Io work family slow-cancelled Io subgroup opted-out io example
- 64: ctx:io:before_each -> Io work family slow-cancelled Io subgroup opted-out io example
- 65: ctx:io:tagged_io_ctx_before -> Io work family slow-cancelled Io subgroup opted-out io example
- 67: ctx:io:after_each -> Io work family slow-cancelled Io subgroup opted-out io example

触发计数: `{"cfg:io_ctx:before_each" => 4, "cfg:slow:after_each" => 3, "cfg:slow:before_context" => 1, "cfg:slow:before_each" => 3, "ctx:io:after_each" => 4, "ctx:io:before_context" => 1, "ctx:io:before_each" => 4, "ctx:io:tagged_io_ctx_before" => 4}`

### 已安装 hook 清单（审计时仓库内条目）

- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:30`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:40`
- `after_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:34`
- `after_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Io work family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`
- `before_context` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:26`
- `before_example` owner=`Cpu control family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Cpu control family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Cpu control family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_example` owner=`RSpec.configuration` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`RSpec.configuration` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`RSpec.configuration` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`

### 共享 context 注册表

- scope=main name=`io_shared` metadata=`{"slow" => true, "io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:21`

### 共享 context 块求值（纳入）记录

- context `io_shared` block evaluated in host group `RSpec::ExampleGroups::IoWorkFamily`

## R3_preread_on_audit_last

- exit code: `0`
- CLI tag args: `(none)`
- timing mode: `parent`; preread: `1`
- inclusion rules: `{}`
- exclusion rules: `{}`
- trace available: `true` (71 events)

### 选中的 example（filter prune 实际结果）

- `Io work family io-parent-direct example`
- `Io work family plain Io subgroup plain io example one`
- `Io work family plain Io subgroup plain io example two`
- `Io work family slow-cancelled Io subgroup opted-out io example`
- `Cpu control family plain Cpu subgroup cpu example one`

### 父子组 metadata 与逐例标签

- 组 `Io work family`
  - 显式 user metadata: `{"work" => "io"}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family io-parent-direct example` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family plain Io subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family plain Io subgroup plain io example one` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
  - 例 `work family plain Io subgroup plain io example two` [SELECTED] tags=`{"work" => "io", "slow" => true, "io_ctx" => true}`
- 组 `Io work family slow-cancelled Io subgroup`
  - 显式 user metadata: `{"slow" => false}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => false, "io_ctx" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family slow-cancelled Io subgroup opted-out io example` [SELECTED] tags=`{"work" => "io", "slow" => false, "io_ctx" => true}`
- 组 `Cpu control family`
  - 显式 user metadata: `{"work" => "cpu"}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
- 组 `Cpu control family plain Cpu subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
  - 例 `control family plain Cpu subgroup cpu example one` [SELECTED] tags=`{"work" => "cpu"}`

### Hook 触发标记（按事件顺序）

- 36: cfg:slow:before_context -> Io work family
- 37: ctx:io:before_context -> Io work family
- 38: cfg:slow:before_each -> Io work family io-parent-direct example
- 39: cfg:io_ctx:before_each -> Io work family io-parent-direct example
- 41: ctx:io:before_each -> Io work family io-parent-direct example
- 42: ctx:io:tagged_io_ctx_before -> Io work family io-parent-direct example
- 44: ctx:io:after_each -> Io work family io-parent-direct example
- 45: cfg:slow:after_each -> Io work family io-parent-direct example
- 46: cfg:slow:before_each -> Io work family plain Io subgroup plain io example one
- 47: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example one
- 49: ctx:io:before_each -> Io work family plain Io subgroup plain io example one
- 50: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example one
- 52: ctx:io:after_each -> Io work family plain Io subgroup plain io example one
- 53: cfg:slow:after_each -> Io work family plain Io subgroup plain io example one
- 54: cfg:slow:before_each -> Io work family plain Io subgroup plain io example two
- 55: cfg:io_ctx:before_each -> Io work family plain Io subgroup plain io example two
- 57: ctx:io:before_each -> Io work family plain Io subgroup plain io example two
- 58: ctx:io:tagged_io_ctx_before -> Io work family plain Io subgroup plain io example two
- 60: ctx:io:after_each -> Io work family plain Io subgroup plain io example two
- 61: cfg:slow:after_each -> Io work family plain Io subgroup plain io example two
- 62: cfg:io_ctx:before_each -> Io work family slow-cancelled Io subgroup opted-out io example
- 64: ctx:io:before_each -> Io work family slow-cancelled Io subgroup opted-out io example
- 65: ctx:io:tagged_io_ctx_before -> Io work family slow-cancelled Io subgroup opted-out io example
- 67: ctx:io:after_each -> Io work family slow-cancelled Io subgroup opted-out io example

触发计数: `{"cfg:io_ctx:before_each" => 4, "cfg:slow:after_each" => 3, "cfg:slow:before_context" => 1, "cfg:slow:before_each" => 3, "ctx:io:after_each" => 4, "ctx:io:before_context" => 1, "ctx:io:before_each" => 4, "ctx:io:tagged_io_ctx_before" => 4}`

### 已安装 hook 清单（审计时仓库内条目）

- `before_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:30`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:40`
- `after_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:34`
- `after_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Io work family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`
- `before_context` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:26`
- `before_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Cpu control family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `before_example` owner=`Cpu control family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `after_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Cpu control family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`RSpec.configuration` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `before_example` owner=`RSpec.configuration` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `after_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`RSpec.configuration` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`

### 共享 context 注册表

- scope=main name=`io_shared` metadata=`{"slow" => true, "io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:21`

### 共享 context 块求值（纳入）记录

- context `io_shared` block evaluated in host group `RSpec::ExampleGroups::IoWorkFamily`

## R4_context_skipped

- exit code: `0`
- CLI tag args: `(none)`
- timing mode: `skip`; preread: `0`
- inclusion rules: `{}`
- exclusion rules: `{}`
- trace available: `true` (44 events)

### 选中的 example（filter prune 实际结果）

- `Io work family io-parent-direct example`
- `Io work family plain Io subgroup plain io example one`
- `Io work family plain Io subgroup plain io example two`
- `Io work family slow-cancelled Io subgroup opted-out io example`
- `Cpu control family plain Cpu subgroup cpu example one`

### 父子组 metadata 与逐例标签

- 组 `Io work family`
  - 显式 user metadata: `{"work" => "io"}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family io-parent-direct example` [SELECTED] tags=`{"work" => "io", "slow" => true}`
- 组 `Io work family plain Io subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => true}`
  - 已纳入的共享 context: `[]`
  - 例 `work family plain Io subgroup plain io example one` [SELECTED] tags=`{"work" => "io", "slow" => true}`
  - 例 `work family plain Io subgroup plain io example two` [SELECTED] tags=`{"work" => "io", "slow" => true}`
- 组 `Io work family slow-cancelled Io subgroup`
  - 显式 user metadata: `{"slow" => false}`
  - 组级标签(实际读取): `{"work" => "io", "slow" => false}`
  - 已纳入的共享 context: `[]`
  - 例 `work family slow-cancelled Io subgroup opted-out io example` [SELECTED] tags=`{"work" => "io", "slow" => false}`
- 组 `Cpu control family`
  - 显式 user metadata: `{"work" => "cpu"}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
- 组 `Cpu control family plain Cpu subgroup`
  - 显式 user metadata: `{}`
  - 组级标签(实际读取): `{"work" => "cpu"}`
  - 已纳入的共享 context: `[]`
  - 例 `control family plain Cpu subgroup cpu example one` [SELECTED] tags=`{"work" => "cpu"}`

### Hook 触发标记（按事件顺序）

- 26: cfg:slow:before_context -> Io work family
- 28: cfg:slow:before_each -> Io work family io-parent-direct example
- 30: cfg:slow:after_each -> Io work family io-parent-direct example
- 32: cfg:slow:before_each -> Io work family plain Io subgroup plain io example one
- 34: cfg:slow:after_each -> Io work family plain Io subgroup plain io example one
- 36: cfg:slow:before_each -> Io work family plain Io subgroup plain io example two
- 38: cfg:slow:after_each -> Io work family plain Io subgroup plain io example two

触发计数: `{"cfg:slow:after_each" => 3, "cfg:slow:before_context" => 1, "cfg:slow:before_each" => 3}`

### 已安装 hook 清单（审计时仓库内条目）

- `before_example` owner=`Io work family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Io work family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Io work family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`Io work family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`
- `before_example` owner=`Cpu control family` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`Cpu control family` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`Cpu control family` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`Cpu control family` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_example` owner=`RSpec.configuration` filter=`{}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/diag_audit.rb:176`
- `before_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:45`
- `before_example` owner=`RSpec.configuration` filter=`{"io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:56`
- `after_example` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:49`
- `around_example` owner=`RSpec.configuration` filter=`{"aggregate_failures" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/rspec-core/lib/rspec/core/configuration.rb:2119`
- `before_context` owner=`RSpec.configuration` filter=`{"slow" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/ci_slow_filter.rb:62`

### 共享 context 注册表

- scope=main name=`io_shared` metadata=`{"slow" => true, "io_ctx" => true}` at `F:/GSB/workspaces/midnight-personal-110-20261202/native/56570/ci-tag-diagnostic/project/spec/support/io_shared_context.rb:21`

### 共享 context 块求值（纳入）记录

_本用例没有任何 shared context 块被求值（context 的 hook 未安装）_

## R5_context_missing

- exit code: `1`
- CLI tag args: `(none)`
- timing mode: `missing_registration`; preread: `0`
- trace available: `false` (0 events)

### 选中的 example（filter prune 实际结果）

_无（或进程在写出 trace 前失败，见 console.log）_

### 父子组 metadata 与逐例标签


### Hook 触发标记（按事件顺序）

_没有任何 hook_fire 事件_

触发计数: `{}`

### 已安装 hook 清单（审计时仓库内条目）

_审计未发现任何已安装 hook_

### 共享 context 注册表


### 共享 context 块求值（纳入）记录

_本用例没有任何 shared context 块被求值（context 的 hook 未安装）_
