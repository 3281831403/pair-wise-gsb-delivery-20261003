# Coq 练习工具验收报告（真实 Coq 前后目标 + 独立编译）

- 生成时间：2026-12-09T03:54:08+08:00
- 仓库根：`E:\GSB\lowlevel-formal-20261209\workspaces\retries\74880-codex-attempt-004`
- Python：`E:\GSB\lowlevel-formal-20261209\workspaces\retries\74880-codex-attempt-004\.venv\Scripts\python.exe`
- coqtop：The Coq Proof Assistant, version 8.20.1
- coqc：The Coq Proof Assistant, version 8.20.1
- 总体结论：**全部验收项通过**

## 1. 验收检查清单

| 检查 | 结果 | 说明 |
| --- | --- | --- |
| `coqc_compiles::nonempty_list.v` | ✅ 通过 | exit=0; E:\GSB\lowlevel-formal-20261209\tools\rocq\bin\coqc.EXE nonempty_list.v |
| `coqc_compiles::surprise_check.v` | ✅ 通过 | exit=0; E:\GSB\lowlevel-formal-20261209\tools\rocq\bin\coqc.EXE surprise_check.v |
| `lexer_distinction::nonempty_list.v` | ✅ 通过 | 18 executable sentences, 14 comment/string mentions |
| `lexer_distinction::surprise_check.v` | ✅ 通过 | 14 executable sentences, 5 comment/string mentions |
| `coqtop_executes_file::nonempty_list.v` | ✅ 通过 | 360 ms; 0 error lines |
| `coqtop_executes_file::surprise_check.v` | ✅ 通过 | 313 ms; 0 error lines |
| `scenario_passed::nonempty-list-ladder` | ✅ 通过 | pid=7876, queries=22, steps=5, conclude_ok=True |
| `scenario_passed::surprise-expected-failure-rejected` | ✅ 通过 | pid=7876, queries=10, steps=1, conclude_ok=True |
| `scenario_passed::ordinary-failure-and-check-labels` | ✅ 通过 | pid=7876, queries=10, steps=2, conclude_ok=True |
| `latency_reuses_single_session` | ✅ 通过 | 16 queries on pid=7876; median=141ms p95=156ms max=186ms total=2294ms |
| `scenarios_share_one_persistent_session` | ✅ 通过 | all scenario reports reference pid=7876; total session queries=59 |

## 2. 独立编译结果（coqc）

两份教学 Coq 文件由独立的 `coqc` 进程编译，不依赖练习工具的会话：

### `nonempty_list.v` — ✅ 通过（exit=0）

命令：`E:\GSB\lowlevel-formal-20261209\tools\rocq\bin\coqc.EXE nonempty_list.v`

coqc 无输出（编译成功，未产生错误/警告文本）。

编译期间生成 `.vo`（校验 `E:\GSB\lowlevel-formal-20261209\workspaces\retries\74880-codex-attempt-004\exercises\nonempty_list.vo` 存在；验收后已清理 `exercises/` 下的构建产物，源码目录只保留 `.v`）。

### `surprise_check.v` — ✅ 通过（exit=0）

命令：`E:\GSB\lowlevel-formal-20261209\tools\rocq\bin\coqc.EXE surprise_check.v`

coqc 无输出（编译成功，未产生错误/警告文本）。

编译期间生成 `.vo`（校验 `E:\GSB\lowlevel-formal-20261209\workspaces\retries\74880-codex-attempt-004\exercises\surprise_check.vo` 存在；验收后已清理 `exercises/` 下的构建产物，源码目录只保留 `.v`）。

## 3. 注释 / 字符串 vs 真正执行

词法分析器对 Coq 源码做嵌套注释与字符串掩码；只有顶层代码句会被执行，
注释和字符串里的命令文本只作为 `comment` / `string` 提及保留。

### `nonempty_list.v` — 区分检查 ✅ 通过

- 可执行代码句数量：18
- 注释/字符串中的命令提及：14

| 提及行 | 来源 | 命令文本 |
| --- | --- | --- |
| 18 | `string` | `apply temp_nonempty_decomp.` |
| 32 | `comment` | `Lemma nonempty_length_pos {A : Type} (l : list A) (H : l <> []) :` |
| 33 | `comment` | `0 < length l.` |
| 34 | `comment` | `Proof.` |
| 35 | `comment` | `intros A l H0.` |
| 36 | `comment` | `simpl.` |
| 37 | `comment` | `Coq 接受 simpl：变量 l 没有已知构造子，目标其实不变，` |
| 39 | `comment` | `assert (temp_nonempty_decomp :` |
| 41 | `comment` | `exists (h : X) (t : list X), xs = h :: t)` |
| 42 | `comment` | `by (intros X xs Hx; destruct xs as [\| h t];` |
| 43 | `comment` | `[ contradiction \| exists h, t; reflexivity ]).` |
| 44 | `comment` | `apply temp_nonempty_decomp.` |
| 45 | `comment` | `不成立的推理：辅助引理的结论是 exists ... = ...，` |
| 54 | `comment` | `正确的那一步：destruct 真正引入辅助证据 h : A 与 t : list A。` |

关键命令出现位置分类：

- `apply temp_nonempty_decomp.` → L18:string, L44:comment
- `temp_nonempty_decomp` → L18:string, L39:comment, L44:comment, L47:comment
- `simpl.` → L36:comment, L57:code

### `surprise_check.v` — 区分检查 ✅ 通过

- 可执行代码句数量：14
- 注释/字符串中的命令提及：5

| 提及行 | 来源 | 命令文本 |
| --- | --- | --- |
| 5 | `comment` | `把下面这条检查标注为 expect = "fail"（教学上的负面检查），但在真实 Coq 8.20` |
| 7 | `comment` | `判定为 unexpected_success，清楚地拒绝整条检查命令，用 Undo 回滚，` |
| 19 | `string` | `expected-to-fail probe: apply cons_length_pos.` |
| 31 | `comment` | `apply cons_length_pos.` |
| 33 | `comment` | `作者原以为目标仍是变量列表 l : list nat，apply 无法统一；` |

关键命令出现位置分类：

- `apply cons_length_pos.` → L19:string, L31:comment, L42:code

## 4. 真实 coqtop 会话执行整个 .v 文件

- `nonempty_list.v`：✅ 通过，耗时 360 ms，错误行 0
- `surprise_check.v`：✅ 通过，耗时 313 ms，错误行 0

## 5. 练习场景的命令分类与真实前后目标

### 场景 `nonempty-list-ladder` — ✅ 通过

非空列表短引理教学：先有一条被 Coq 接受却无效果的 simpl 陷阱；再跑一个内部含临时局部辅助引理的预期失败检查并事务回滚；最后用 destruct 成功引入真正的辅助证据并完成证明。

- 会话 PID：`7876`；本场景查询数：22；重启次数：0；场景耗时：2968 ms
- 前置加载：✅ 通过；证明状态就绪：✅ 通过；收尾命令全部接受：✅ 通过
- 进度口径对比：朴素统计（Coq 接受的步骤数）= 4；真实推进（目标快照变化且未被拒绝）= 3；被拒绝的意外成功检查 = 0。被 Coq 接受但目标不变的空操作不计入真实推进，期望失败却成功的检查会被回滚拒绝。

| 步骤 | 分类 | Coq 接受 | 目标变化 | 拒绝 | Undo | 回滚校验 | 耗时 ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `noop_simpl_trap` | 只是检查 (`check`) | 是 | 否 | 否 | 0 | — | 125 |
| `bad_check_with_temp_aux` | 预期失败 (`expected_failure`) | 否 | 是 | 否 | 1 | 是 | 125 |
| `introduce_real_evidence` | 实际推进 (`progress`) | 是 | 是 | 否 | 0 | — | 157 |
| `close_nil_branch` | 实际推进 (`progress`) | 是 | 是 | 否 | 0 | — | 125 |
| `simpl_cons_goal` | 实际推进 (`progress`) | 是 | 是 | 否 | 0 | — | 125 |

#### 步骤 `noop_simpl_trap` — 被 Coq 接受但没有适用对象的 simpl（进度统计陷阱）

分类：**只是检查**（`check`）；期望：`auto`；Coq 接受：True；目标状态变化：False。

> 变量 l 没有已知构造子，simpl 无可化简的 redex；Coq 返回成功但前后目标完全相同。只统计成功命令数或目标打印次数的 Python 进度口径会把它误记为推进；本工具按前后目标快照判定为“只是检查/无推进”。

执行的命令：
```coq
simpl.
```
检查前目标（真实 Coq `Show.`）：
```coq
1 goal
  
  A : Type
  l : list A
  H : l <> []
  ============================
  0 < Datatypes.length l
```
命令后原始目标（回滚前）：
```coq
1 goal
  
  A : Type
  l : list A
  H : l <> []
  ============================
  0 < Datatypes.length l
```

#### 步骤 `bad_check_with_temp_aux` — 失败检查内部临时尝试局部辅助引理 temp_nonempty_decomp

分类：**预期失败**（`expected_failure`）；期望：`fail`；Coq 接受：False；目标状态变化：True。

> 先在同一条检查组里用 assert (... ) by (...) 临时引入并证明一个非空分解用的局部辅助引理 temp_nonempty_decomp，再用它去统一长度目标；其结论是 exists (h,t), xs = h::t，与 0 < length l 无法统一，Coq 报 Error。工具把整组检查作为事务回滚（一次 Undo 撤掉该 assert），之后可见上下文不得残留 temp_nonempty_decomp。

执行的命令：
```coq
assert (temp_nonempty_decomp : forall (X : Type) (xs : list X), xs <> [] -> exists (h : X) (t : list X), xs = h :: t) by (intros X xs Hx; destruct xs as [| h t]; [ contradiction | exists h, t; reflexivity ]).
apply temp_nonempty_decomp.
```
检查前目标（真实 Coq `Show.`）：
```coq
1 goal
  
  A : Type
  l : list A
  H : l <> []
  ============================
  0 < Datatypes.length l
```
命令后原始目标（回滚前）：
```coq
1 goal
  
  A : Type
  l : list A
  H : l <> []
  temp_nonempty_decomp :
    forall (X : Type) (xs : list X),
    xs <> [] -> exists (h : X) (t : list X), xs = h :: t
  ============================
  0 < Datatypes.length l
```
回滚后可见目标（下一步实际看到的上下文）：
```coq
1 goal
  
  A : Type
  l : list A
  H : l <> []
  ============================
  0 < Datatypes.length l
```
- 试验假设 `temp_nonempty_decomp`：失败组刚结束时存在 = True；回滚后上下文残留 = False（要求 False）。
Coq 诊断（真实 stderr 摘录，含错误位置与消息）：
```coq
nonempty_length_pos < 
nonempty_length_pos < Toplevel input, characters 6-26:
> apply temp_nonempty_decomp.
>       ^^^^^^^^^^^^^^^^^^^^
Error:
In environment
A : Type
l : list A
H : l <> []
temp_nonempty_decomp :
  forall (X : Type) (xs : list X),
  xs <> [] -> exists (h : X) (t : list X), xs = h :: t
Unable to unify "exists (h : ?M1371) (t : list ?M1371), ?M1372 = h :: t" with
 "1 <= Datatypes.length l".

nonempty_length_pos < 
```

#### 步骤 `introduce_real_evidence` — 正确的一步：destruct 引入真正的辅助证据 h 与 t

分类：**实际推进**（`progress`）；期望：`ok`；Coq 接受：True；目标状态变化：True。

> destruct 把 l 的非空假设落到 nil 与 h::t 两个分支；cons 分支中出现 h : A、t : list A 以及 h :: t 形状，这才是真正改变可用前提的一步。

执行的命令：
```coq
destruct l as [| h t].
```
检查前目标（真实 Coq `Show.`）：
```coq
1 goal
  
  A : Type
  l : list A
  H : l <> []
  ============================
  0 < Datatypes.length l
```
命令后原始目标（回滚前）：
```coq
2 goals
  
  A : Type
  H : [] <> []
  ============================
  0 < Datatypes.length []

goal 2 is:
 0 < Datatypes.length (h :: t)
```

#### 步骤 `close_nil_branch` — nil 分支由 contradiction 关闭

分类：**实际推进**（`progress`）；期望：`ok`；Coq 接受：True；目标状态变化：True。

> nil 分支中 H : [] <> [] 是自相矛盾的假设，contradiction 关闭该目标；焦点转到 cons 分支，Show 的上下文里可以看到 h : A 与 t : list A。

执行的命令：
```coq
- contradiction.
```
检查前目标（真实 Coq `Show.`）：
```coq
2 goals
  
  A : Type
  H : [] <> []
  ============================
  0 < Datatypes.length []

goal 2 is:
 0 < Datatypes.length (h :: t)
```
命令后原始目标（回滚前）：
```coq
This subproof is complete, but there are some unfocused goals.
Focus next goal with bullet -.

1 goal

goal 1 is:
 0 < Datatypes.length (h :: t)
```

#### 步骤 `simpl_cons_goal` — cons 分支化简长度

分类：**实际推进**（`progress`）；期望：`ok`；Coq 接受：True；目标状态变化：True。

> length (h :: t) 化简为 S (length t)，目标从 0 < length (h :: t) 变为 0 < S (length t)。

执行的命令：
```coq
- simpl.
```
检查前目标（真实 Coq `Show.`）：
```coq
This subproof is complete, but there are some unfocused goals.
Focus next goal with bullet -.

1 goal

goal 1 is:
 0 < Datatypes.length (h :: t)
```
命令后原始目标（回滚前）：
```coq
1 goal
  
  A : Type
  h : A
  t : list A
  H : h :: t <> []
  ============================
  0 < S (Datatypes.length t)
```

收尾命令：

- `lia.` → ok=True，125 ms
- `Qed.` → ok=True，125 ms

### 场景 `surprise-expected-failure-rejected` — ✅ 通过

另一份练习：清单把 apply cons_length_pos 标注为 expect=fail（旧目标是变量列表），但真实 Coq 8.20 中目标已固定为 cons 形状，命令忽然成功并关闭目标。工具必须把整条检查判定为 unexpected_success 并清楚拒绝，Undo 回滚后原目标与检查前一致。

- 会话 PID：`7876`；本场景查询数：10；重启次数：0；场景耗时：1343 ms
- 前置加载：✅ 通过；证明状态就绪：✅ 通过；收尾命令全部接受：✅ 通过
- 进度口径对比：朴素统计（Coq 接受的步骤数）= 1；真实推进（目标快照变化且未被拒绝）= 0；被拒绝的意外成功检查 = 1。被 Coq 接受但目标不变的空操作不计入真实推进，期望失败却成功的检查会被回滚拒绝。

| 步骤 | 分类 | Coq 接受 | 目标变化 | 拒绝 | Undo | 回滚校验 | 耗时 ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `surprise_apply_cons_length` | 期望失败却成功（已拒绝） (`unexpected_success`) | 是 | 是 | 是 | 1 | 是 | 140 |

#### 步骤 `surprise_apply_cons_length` — 原本期望失败的检查在 cons 形状目标上忽然成功

分类：**期望失败却成功（已拒绝）**（`unexpected_success`）；期望：`fail`；Coq 接受：True；目标状态变化：True。

> 教学清单按“目标仍是变量列表 l”的旧前提把该检查标为预期失败；当前真实目标是 0 < length (a :: rest)，apply 直接统一 x:=a、t:=rest 并关闭目标。工具不得把这次成功计入推进：判定 unexpected_success，拒绝整条检查并回滚，原目标恢复。

执行的命令：
```coq
apply cons_length_pos.
```
检查前目标（真实 Coq `Show.`）：
```coq
1 goal
  
  a : nat
  rest : list nat
  ============================
  0 < Datatypes.length (a :: rest)
```
命令后原始目标（回滚前）：
```coq
No more goals.
```
回滚后可见目标（下一步实际看到的上下文）：
```coq
1 goal
  
  a : nat
  rest : list nat
  ============================
  0 < Datatypes.length (a :: rest)
```

收尾命令：

- `apply cons_length_pos.` → ok=True，141 ms
- `Qed.` → ok=True，125 ms

### 场景 `ordinary-failure-and-check-labels` — ✅ 通过

最小标签演示：证明中一条只读 Check 被记为“只是检查”（状态不变）；一条未标注预期的错误 apply 被 Coq 拒绝，记为“正常失败”；随后用 reflexivity 正常关闭引理。

- 会话 PID：`7876`；本场景查询数：10；重启次数：0；场景耗时：1342 ms
- 前置加载：✅ 通过；证明状态就绪：✅ 通过；收尾命令全部接受：✅ 通过
- 进度口径对比：朴素统计（Coq 接受的步骤数）= 1；真实推进（目标快照变化且未被拒绝）= 0；被拒绝的意外成功检查 = 0。被 Coq 接受但目标不变的空操作不计入真实推进，期望失败却成功的检查会被回滚拒绝。

| 步骤 | 分类 | Coq 接受 | 目标变化 | 拒绝 | Undo | 回滚校验 | 耗时 ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `read_only_check` | 只是检查 (`check`) | 是 | 否 | 否 | 0 | — | 140 |
| `unmarked_bad_apply` | 正常失败 (`failure`) | 否 | 否 | 否 | 0 | — | 125 |

#### 步骤 `read_only_check` — 只读 Check n 是“只是检查”，不改变目标

分类：**只是检查**（`check`）；期望：`auto`；Coq 接受：True；目标状态变化：False。

> Check 只打印假设 n 的类型，前后目标快照相同，归类为只是检查。

执行的命令：
```coq
Check n.
```
检查前目标（真实 Coq `Show.`）：
```coq
1 goal
  
  n : nat
  ============================
  n = n
```
命令后原始目标（回滚前）：
```coq
1 goal
  
  n : nat
  ============================
  n = n
```

#### 步骤 `unmarked_bad_apply` — 未标注预期的错误 apply 记为“正常失败”

分类：**正常失败**（`failure`）；期望：`auto`；Coq 接受：False；目标状态变化：False。

> 引用不存在的引理，Coq 报 Error；该步骤没有预期失败标注，因此归类为正常失败而非预期失败。失败的 apply 是原子的，目标保持 n = n。

执行的命令：
```coq
apply no_such_lemma_xyz.
```
检查前目标（真实 Coq `Show.`）：
```coq
1 goal
  
  n : nat
  ============================
  n = n
```
命令后原始目标（回滚前）：
```coq
1 goal
  
  n : nat
  ============================
  n = n
```
Coq 诊断（真实 stderr 摘录，含错误位置与消息）：
```coq
ordinary_failure_demo < Toplevel input, characters 6-23:
> apply no_such_lemma_xyz.
>       ^^^^^^^^^^^^^^^^^
Error: The variable no_such_lemma_xyz was not found in the current
environment.

ordinary_failure_demo < 
```

收尾命令：

- `reflexivity.` → ok=True，125 ms
- `Qed.` → ok=True，139 ms

## 6. 短命令组重复查询的延迟与会话复用

- 查询次数：16；同一 PID 全程复用：✅ 通过（PID `7876`，重启 0 次）
- 单次查询延迟 ms：min=108，median=141，p95=156，max=186，合计=2294
- 每次确认都复用同一个持久 coqtop 进程，不重新启动完整工程会话；`CoqSession(timeout=...)` 与每次 `exec(..., timeout=...)` 可控制等待上限。

## 7. 结论

工具对每条命令给出四类基础标记（实际推进 / 只是检查 / 预期失败 / 正常失败），并对“预期失败却成功”的检查执行拒绝与事务回滚；所有前后目标均来自真实 coqtop，两份教学文件由真实 coqc 独立编译通过，注释/字符串中的命令与真实执行严格区分。
