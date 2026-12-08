# Coq Exercise Lab（Coq 教学命令分类练习工具）

面向“阶梯式 Coq 教学证明”的 Python 工具：把教学脚本里的每条命令放到**真实 Coq
（`coqtop` / `coqc`，已在 Coq/Rocq 8.20.1 验证）**中执行，用前后目标快照判断它到底
有没有改变可用前提，并按教学预期给出标签。所有结论都有真实 Coq 目标文本与独立编译结果
作为验收证据。

## 它解决的问题

教学证明里会故意展示一条不成立的推理，再补正确步骤。有些命令（例如变量列表上的
`simpl.`）被 Coq 接受，却因为“没有可适用的对象”而**目标原样不变**；只统计“成功命令数”
或“目标打印次数”的 Python 进度口径会误以为这一步推进了。本工具不看命令是否被接受，
而是比较执行前后由真实 `Show.` 解析出的目标与局部上下文。

## 命令标签

| 标签（`Label`） | 中文含义 | 判定依据 |
| --- | --- | --- |
| `progress` | 实际推进 | Coq 接受，且前后目标/局部上下文的规范化快照不同 |
| `check` | 只是检查 | Coq 接受但状态不变（`Check/Show/Search/...` 查询，或 `simpl` 这类被接受的空操作） |
| `expected_failure` | 预期失败 | 步骤标注 `expect: "fail"`，Coq 如预期报 `Error`；事务回滚并核对状态 |
| `failure` | 正常失败 | 未标注为预期的命令被 Coq 拒绝 |
| `unexpected_success` | 期望失败却成功（已拒绝） | 标注 `expect: "fail"` 的检查在真实 Coq 中成功；工具**拒绝整条检查**、`Undo` 回滚并核对原目标恢复 |

## 两条练习

- `exercises/nonempty_list.v`：关于非空列表的短引理 `nonempty_length_pos`
  （`l <> [] -> 0 < List.length l`）。文件可被 `coqc` 独立编译，只含正确证明；
  那条失败推理以**块注释**和**字符串常量**两种非执行形态保留。
  场景 `exercises/scenarios/nonempty_list.json` 在一个持久 `coqtop` 会话里依次执行：
  1. `simpl.` —— 被接受但目标不变 → `check`（进度统计陷阱）；
  2. 失败检查组：`assert (temp_nonempty_decomp : ...) by (...)` 临时引入局部辅助引理，
     随后 `apply temp_nonempty_decomp.` 因结论无法统一而失败 → `expected_failure`；
     工具用一次 `Undo` 回滚，验证该试验假设在回滚后的可见上下文中**不存在**；
  3. `destruct l as [|h t].` —— 真正引入 `h : A`、`t : list A` 的辅助证据 → `progress`；
  4. `- contradiction.`、`- simpl.` 关闭两个分支，`lia.` + `Qed.` 完成证明。
- `exercises/surprise_check.v` + `exercises/scenarios/surprise_check.json`：
  另一份练习把 `apply cons_length_pos.` 标注为 `expect: "fail"`（旧前提以为目标还是变量
  列表），但真实 Coq 8.20 中目标已是 `0 < List.length (a :: rest)`，该命令忽然成功并关闭
  目标。工具判定 `unexpected_success`，拒绝该检查、`Undo` 回滚，前后目标规范化相等。
- `exercises/scenarios/ordinary_failure.json`：最小标签演示，用一个只读 `Check n.`
  展示 `check`、用一条未标注预期的 `apply no_such_lemma_xyz.` 展示 `failure`
  （正常失败），再用 `reflexivity.` + `Qed.` 收尾。三个场景在同一次 `verify` 中复用
  同一个持久会话，因此四类基础标签与第五种“拒绝态”都有真实 Coq 证据。

## 注释 / 字符串与真实执行的区别

`coqexercise/lexer.py` 是一个理解 Coq **嵌套块注释**与**字符串字面量**的轻量词法分析器：

- `tokenize` 把注释/字符串内容按长度保持地掩码，再按“后跟空白/EOF 的 `.`”切句，
  因此字符串里的 `.`（如 `"apply bad_step."`）和限定名里的 `.`（`List.length`）不会误切；
- `scan_source(...).sentences` 只包含真正的代码句；
- `mentions` 与 `occurrence_kinds(needle)` 把注释/字符串里的命令文本标记为
  `comment` / `string`，并给出所在行；场景 JSON 里的同名命令才通过持久会话真正执行。

## 持久会话与延迟控制

`coqexercise/session.py` 的 `CoqSession` 持有**一个长期存活的 `coqtop` 进程**：

- 每条命令组后附一个唯一 fence（加载 `String` 与 `string_scope` 后用纯查询
  `Check "gsb_fence_<uuid>"` 定界 stdout；无 String 时回退 `Definition`+`Check`），
  不依赖写到 stderr 的交互提示符；
- stdout 承载目标/结果，stderr 承载提示符与 `Error:` 块，分别采集；
- `CoqSession(timeout=...)` 与 `exec(command, timeout=...)` 可控制每次查询等待上限，
  `ExecResult.elapsed_ms` 记录真实延迟，`timings_ms` 保留全部耗时；
- 多个场景与反复查询共用同一 PID（验收中 16 次短查询 median≈125 ms、无重启），
  每次确认都不启动新的完整工程会话；`restart(prefix=...)` 仅作为超时失步后的恢复手段。

事务回滚由 `ExerciseRunner._rollback_to` 实现：发送 `Undo.` 后重新 `Show.` 并解析目标，
直到规范化目标状态与检查前快照相等（带次数上限与校验）。fence 全部是查询命令，不进入
proof 的 undo 栈。

## 使用方式

```powershell
# 工具链发现：COQTOP/COQC 环境变量 -> PATH -> 仓库上层 tools/rocq/bin -> 常见安装位置
$env:PYTHONUTF8=1

# 扫描一个 .v：列出可执行句子 vs 注释/字符串里的命令提及
.\.venv\Scripts\python.exe -m coqexercise scan exercises/nonempty_list.v

# 运行单个场景，输出完整 JSON 分类报告
.\.venv\Scripts\python.exe -m coqexercise run exercises/scenarios/nonempty_list.json

# 完整验收：coqc 独立编译 + 词法区分 + 整文件 coqtop 执行 + 两场景 + 延迟探测，
# 生成 exercise_evidence/exercise_report.json 与 exercise_evidence/EXERCISE_EVIDENCE.md
.\.venv\Scripts\python.exe -m coqexercise verify
# 或： .\.venv\Scripts\python.exe verify_exercises.py

# 测试（全部使用真实 Coq；找不到 coqtop/coqc 时 Coq 用例自动 skip）
.\.venv\Scripts\python.exe -m pytest tests/ -q -p no:cacheprovider
```

作为库使用：

```python
from coqexercise import ExerciseLab, load_scenario

with ExerciseLab(timeout=45) as lab:
    report = lab.run_scenario(load_scenario("exercises/scenarios/nonempty_list.json"))
    for step in report.steps:
        print(step.id, step.label_zh, step.state_changed, step.rollback_verified)
    latency = lab.latency_probe(16)
```

## 验收证据

最近一次完整运行写入：

- `exercise_evidence/EXERCISE_EVIDENCE.md`：人读报告，含每张分类表、关键步骤的真实
  前后目标、回滚后上下文、Coq 错误诊断、`coqc` 结果与延迟统计；
- `exercise_evidence/exercise_report.json`：机读完整结果（每步 `goals_before` /
  `goals_after_raw` / `goals_after`、假设检查、检查项、延迟）。

`tests/` 下 20 个测试覆盖词法、目标解析、会话定界/错误检测/进程复用、两个场景的全部
关键不变量，以及两个 `.v` 文件的 `coqc` 独立编译。

## 模块布局

- `coqexercise/discovery.py`：发现 `coqtop`/`coqc` 并准备 `COQLIB` 等环境；
- `coqexercise/session.py`：持久 `coqtop` 进程、fence 定界、超时与计时；
- `coqexercise/coqparse.py`：`Show.` 目标文本解析与规范化比较；
- `coqexercise/lexer.py`：注释/字符串掩码、句子切分、提及与出现位置分类；
- `coqexercise/classify.py`：场景模型、执行器、标签判定与事务回滚；
- `coqexercise/report.py` / `verify.py` / `cli.py`：Markdown/JSON 报告、端到端验收与命令行。
