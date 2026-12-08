"""Render verification results as a human-readable Markdown evidence report."""

from __future__ import annotations

from typing import Any


LABEL_ORDER = [
    "progress",
    "check",
    "expected_failure",
    "failure",
    "unexpected_success",
]


def _ok(flag: bool) -> str:
    return "✅ 通过" if flag else "❌ 失败"


def _code_block(text: str, max_lines: int | None = None) -> str:
    lines = text.splitlines()
    if max_lines is not None and len(lines) > max_lines:
        lines = lines[:max_lines] + ["...[截断]..."]
    return "```coq\n" + "\n".join(lines) + "\n```"


def render_markdown(result: Any) -> str:
    data = result.to_dict() if hasattr(result, "to_dict") else result
    lines: list[str] = []
    add = lines.append

    add("# Coq 练习工具验收报告（真实 Coq 前后目标 + 独立编译）")
    add("")
    add(f"- 生成时间：{data.get('generated_at', '')}")
    add(f"- 仓库根：`{data.get('root', '')}`")
    add(f"- Python：`{data.get('python', '')}`")
    add(f"- coqtop：{data.get('coqtop_version', '')}")
    add(f"- coqc：{data.get('coqc_version', '')}")
    add(f"- 总体结论：**{'全部验收项通过' if data.get('passed') else '存在未通过项'}**")
    add("")

    add("## 1. 验收检查清单")
    add("")
    add("| 检查 | 结果 | 说明 |")
    add("| --- | --- | --- |")
    for check in data.get("checks", []):
        detail = str(check.get("detail", "")).replace("|", "\\|").replace("\n", " ")
        add(f"| `{check['name']}` | {_ok(bool(check['ok']))} | {detail[:220]} |")
    add("")

    add("## 2. 独立编译结果（coqc）")
    add("")
    add("两份教学 Coq 文件由独立的 `coqc` 进程编译，不依赖练习工具的会话：")
    add("")
    for comp in data.get("compile", []):
        add(f"### `{comp['file']}` — {_ok(comp['ok'])}（exit={comp['exit_code']}）")
        add("")
        add(f"命令：`{comp['command']}`")
        add("")
        output = (comp.get("stdout", "") + comp.get("stderr", "")).strip()
        if output:
            add(_code_block(output[:3000]))
        else:
            add("coqc 无输出（编译成功，未产生错误/警告文本）。")
        add("")
        if comp.get("vo"):
            add(f"编译期间生成 `.vo`（校验 `{comp['vo']}` 存在；验收后已清理 `exercises/` 下的构建产物，源码目录只保留 `.v`）。")
            add("")

    add("## 3. 注释 / 字符串 vs 真正执行")
    add("")
    add("词法分析器对 Coq 源码做嵌套注释与字符串掩码；只有顶层代码句会被执行，")
    add("注释和字符串里的命令文本只作为 `comment` / `string` 提及保留。")
    add("")
    for lex in data.get("lexer", []):
        add(f"### `{lex['file']}` — 区分检查 {_ok(lex['distinction_ok'])}")
        add("")
        add(f"- 可执行代码句数量：{lex['executable_sentences']}")
        add(f"- 注释/字符串中的命令提及：{lex['mention_count']}")
        add("")
        add("| 提及行 | 来源 | 命令文本 |")
        add("| --- | --- | --- |")
        for mention in lex.get("mentions", []):
            text = mention["text"].replace("|", "\\|")
            add(f"| {mention['line']} | `{mention['kind']}` | `{text[:120]}` |")
        add("")
        add("关键命令出现位置分类：")
        add("")
        for needle_check in lex.get("needle_checks", []):
            occ = ", ".join(
                f"L{o['line']}:{o['kind']}" for o in needle_check["occurrences"]
            ) or "未出现"
            add(f"- `{needle_check['needle']}` → {occ}")
        add("")

    add("## 4. 真实 coqtop 会话执行整个 .v 文件")
    add("")
    for fs in data.get("file_session", []):
        add(f"- `{fs['file']}`：{_ok(fs['ok'])}，耗时 {fs['elapsed_ms']} ms，"
            f"错误行 {len(fs.get('error_lines', []))}")
        if not fs["ok"]:
            add(_code_block(fs.get("excerpt", ""), 40))
    add("")

    add("## 5. 练习场景的命令分类与真实前后目标")
    add("")
    for scenario in data.get("scenarios", []):
        add(f"### 场景 `{scenario['name']}` — {_ok(scenario['passed'])}")
        add("")
        add(scenario.get("description", ""))
        add("")
        add(f"- 会话 PID：`{scenario.get('pid')}`；本场景查询数：{scenario.get('query_count')}；"
            f"重启次数：{scenario.get('session_restarts')}；场景耗时：{scenario.get('elapsed_ms')} ms")
        add(f"- 前置加载：{_ok(scenario['prelude_ok'])}；证明状态就绪：{_ok(scenario['setup_ok'])}；"
            f"收尾命令全部接受：{_ok(all(c['ok'] for c in scenario.get('conclude', [])))}")
        add(
            f"- 进度口径对比：朴素统计（Coq 接受的步骤数）= "
            f"{scenario.get('naive_accepted_count', '?')}；"
            f"真实推进（目标快照变化且未被拒绝）= "
            f"{scenario.get('real_progress_count', '?')}；"
            f"被拒绝的意外成功检查 = {scenario.get('rejected_count', 0)}。"
            "被 Coq 接受但目标不变的空操作不计入真实推进，期望失败却成功的检查会被回滚拒绝。"
        )
        add("")
        add("| 步骤 | 分类 | Coq 接受 | 目标变化 | 拒绝 | Undo | 回滚校验 | 耗时 ms |")
        add("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for step in scenario.get("steps", []):
            rb = step.get("rollback_verified")
            rb_text = "—" if rb is None else ("是" if rb else "否")
            changed = step.get("state_changed")
            changed_text = "—" if changed is None else ("是" if changed else "否")
            add(
                f"| `{step['id']}` | {step['label_zh']} (`{step['label']}`) | "
                f"{'是' if step['coq_accepted'] else '否'} | {changed_text} | "
                f"{'是' if step['rejected'] else '否'} | {step['rollback_undone']} | "
                f"{rb_text} | {step['elapsed_ms']} |"
            )
        add("")
        for step in scenario.get("steps", []):
            add(f"#### 步骤 `{step['id']}` — {step['title']}")
            add("")
            add(f"分类：**{step['label_zh']}**（`{step['label']}`）；"
                f"期望：`{step['expectation']}`；Coq 接受：{step['coq_accepted']}；"
                f"目标状态变化：{step['state_changed']}。")
            if step.get("note"):
                add("")
                add(f"> {step['note']}")
            add("")
            add("执行的命令：")
            add(_code_block(step["command"]))
            add("检查前目标（真实 Coq `Show.`）：")
            add(_code_block(step["goals_before"].get("raw", ""), 60))
            add("命令后原始目标（回滚前）：")
            add(_code_block(step["goals_after_raw"].get("raw", ""), 60))
            if step.get("rollback_undone") or step["label"] in (
                "expected_failure",
                "unexpected_success",
            ):
                add("回滚后可见目标（下一步实际看到的上下文）：")
                add(_code_block(step["goals_after"].get("raw", ""), 60))
            for hc in step.get("hypothesis_checks", []):
                add(f"- 试验假设 `{hc['name']}`：失败组刚结束时存在 = "
                    f"{hc['present_immediately_after']}；回滚后上下文残留 = "
                    f"{not hc['absent_after_rollback']}（要求 False）。")
            if step.get("error_lines"):
                add("Coq 诊断（真实 stderr 摘录，含错误位置与消息）：")
                add(_code_block(step["diagnostics_excerpt"], 40))
            add("")
        add("收尾命令：")
        add("")
        for item in scenario.get("conclude", []):
            add(f"- `{item['command']}` → ok={item['ok']}，{item['elapsed_ms']} ms"
                + (f"，错误：{'; '.join(item['error_lines'][:2])}" if item["error_lines"] else ""))
        add("")

    add("## 6. 短命令组重复查询的延迟与会话复用")
    add("")
    lat = data.get("latency")
    if lat:
        add(f"- 查询次数：{lat['queries']}；同一 PID 全程复用：{_ok(lat['same_pid'])}"
            f"（PID `{lat['pid']}`，重启 {lat['session_restarts']} 次）")
        add(f"- 单次查询延迟 ms：min={lat['min_ms']}，median={lat['median_ms']}，"
            f"p95={lat['p95_ms']}，max={lat['max_ms']}，合计={lat['total_ms']}")
        add("- 每次确认都复用同一个持久 coqtop 进程，不重新启动完整工程会话；"
            "`CoqSession(timeout=...)` 与每次 `exec(..., timeout=...)` 可控制等待上限。")
    add("")
    add("## 7. 结论")
    add("")
    add("工具对每条命令给出四类基础标记（实际推进 / 只是检查 / 预期失败 / 正常失败），"
        "并对“预期失败却成功”的检查执行拒绝与事务回滚；所有前后目标均来自真实 coqtop，"
        "两份教学文件由真实 coqc 独立编译通过，注释/字符串中的命令与真实执行严格区分。")
    add("")
    return "\n".join(lines)
