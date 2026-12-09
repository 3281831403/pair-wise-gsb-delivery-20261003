"""Self-contained learning-page rendering for quota review records."""

from __future__ import annotations

import html
from collections.abc import Iterable
from typing import Any

from .core import CandidateReview, ConfirmedConclusion, QuotaEvaluation

PAGE_TITLE = "额度恢复复核学习页"

AVAILABILITY_LABELS = {
    "available": "额度内可用",
    "unavailable": "超额不可用",
}

BALANCE_LABELS = {
    "positive_balance": "正余额",
    "exactly_exhausted": "恰好用尽",
    "over_quota": "超额请求",
}

SCOPE_LABELS = {
    "exact_input": "精确输入",
    "zero_displayed_remaining": "所有显示余量为零",
    "within_capacity": "所有额度内请求",
    "all_natural_inputs": "所有自然数输入",
}

CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0; background: #f5f7fb; color: #172033; font-family: "Segoe UI", "Microsoft YaHei", system-ui, sans-serif; }
header { background: linear-gradient(135deg, #10243f, #1d4e89); color: #fff; padding: 30px 34px; }
header h1 { margin: 0 0 8px; font-size: 28px; }
header p { margin: 0; color: #d9e7f7; max-width: 980px; line-height: 1.7; }
main { max-width: 1220px; margin: 0 auto; padding: 24px 20px 72px; }
.card { background: #fff; border: 1px solid #dce3ee; border-radius: 14px; padding: 18px 20px; margin: 18px 0; box-shadow: 0 1px 2px rgba(16,36,63,.05); }
.card h2 { margin-top: 0; font-size: 21px; }
.card h3 { margin: 18px 0 8px; font-size: 17px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; }
.metric { background: #f8faff; border: 1px solid #dce3ee; border-radius: 12px; padding: 13px 15px; }
.metric span { display: block; color: #667085; font-size: 13px; }
.metric b { display: block; margin-top: 4px; font-size: 25px; }
table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
th, td { border-bottom: 1px solid #e6ebf4; padding: 9px 10px; text-align: left; vertical-align: top; }
th { background: #f1f4fa; color: #344054; font-weight: 700; }
tr:last-child td { border-bottom: 0; }
.badge { display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 12px; font-weight: 700; white-space: nowrap; }
.badge.ok { background: #e4f7ec; color: #08713b; }
.badge.bad { background: #fdeaea; color: #a11212; }
.badge.neutral { background: #eef2f8; color: #33415c; }
.mono, code { font-family: "Cascadia Mono", Consolas, monospace; }
code { background: #f1f4fa; padding: 1px 5px; border-radius: 4px; font-size: 12.5px; }
.muted { color: #667085; font-size: 12.5px; }
.warning { border-left: 5px solid #d97706; background: #fff7ed; padding: 13px 15px; border-radius: 8px; line-height: 1.7; }
.principle { border-left: 5px solid #1d4e89; background: #eef5ff; padding: 13px 15px; border-radius: 8px; line-height: 1.7; }
details { margin-top: 8px; }
summary { cursor: pointer; color: #1d4e89; font-weight: 600; }
.review-card { border-left: 5px solid #98a2b3; }
.review-card.rejected { border-left-color: #d92d20; }
.review-card.accepted { border-left-color: #067647; }
.footer { color: #667085; font-size: 12px; line-height: 1.7; }
"""


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def badge(text: str, kind: str = "neutral") -> str:
    return f'<span class="badge {esc(kind)}">{esc(text)}</span>'


def _evaluation_row(evaluation: QuotaEvaluation) -> str:
    recovery = evaluation.recovery
    status_kind = "ok" if evaluation.availability.value == "available" else "bad"
    recovery_kind = "ok" if recovery.confirmed else "bad"
    conclusion = (
        "已确认：本输入满足容量前提，余额恢复原容量"
        if recovery.confirmed
        else "前提不成立：仅返回超额不可用，不确认恢复结论"
    )
    evidence = (
        f'<details><summary>复核证据</summary>'
        f'<p class="muted">评估 ID：<code>{esc(evaluation.evaluation_id)}</code><br>'
        f'状态 ID：<code>{esc(evaluation.kernel_state.state_id)}</code><br>'
        f'摘要：<code>{esc(evaluation.result_digest[:24])}…</code></p>'
        f'<p class="muted">证明：{esc(recovery.proof)}</p></details>'
    )
    label = f'<br><span class="muted">{esc(evaluation.input.label)}</span>' if evaluation.input.label else ""
    return (
        "<tr>"
        f'<td class="mono">{evaluation.input.capacity}{label}</td>'
        f'<td class="mono">{evaluation.input.request}</td>'
        f'<td class="mono"><b>{evaluation.displayed_remaining}</b></td>'
        f"<td>{badge(AVAILABILITY_LABELS[evaluation.availability.value], status_kind)}"
        f'<div class="muted">{esc(BALANCE_LABELS[evaluation.balance_class.value])}</div></td>'
        f'<td><code>{esc(recovery.premise_expression)}</code><br>'
        f"{badge('前提成立' if recovery.premise_satisfied else '前提缺失/不成立', 'ok' if recovery.premise_satisfied else 'bad')}</td>"
        f'<td><code>{esc(recovery.equation_expression)}</code><br>'
        f"{badge('等式成立' if recovery.holds else '等式不成立', 'ok' if recovery.holds else 'bad')}</td>"
        f"<td>{badge(conclusion, recovery_kind)}{evidence}</td>"
        "</tr>"
    )


def _collision_section(evaluations: list[QuotaEvaluation]) -> str:
    groups: dict[int, list[QuotaEvaluation]] = {}
    for evaluation in evaluations:
        groups.setdefault(evaluation.displayed_remaining, []).append(evaluation)

    sections = ['<section class="card"><h2>相同显示余量的碰撞检查</h2>']
    sections.append(
        '<p class="principle">显示余量只是求值结果，不是输入身份。结论始终绑定完整的 '
        "<code>(capacity, request)</code> 与 <code>request &lt;= capacity</code> 前提。</p>"
    )
    for remaining in sorted(groups):
        group = groups[remaining]
        keys = {evaluation.input.key for evaluation in group}
        sections.append(f"<h3>显示余量 = {remaining}（{len(group)} 条输入）</h3>")
        if remaining == 0 and {(4, 7), (7, 7)} <= keys:
            sections.append(
                '<div class="warning"><b>关键对照：</b>'
                "<code>容量 4、请求 7</code> 是超额请求，自然减法显示 0，恢复式得到 "
                "<code>0 + 7 = 7 ≠ 4</code>，状态为不可用；"
                "<code>容量 7、请求 7</code> 是恰好用尽，同样显示 0，但满足前提，"
                "<code>0 + 7 = 7</code> 可恢复原容量。只有后一组获得恢复结论。</div>"
            )
        rows = []
        for evaluation in sorted(group, key=lambda item: item.input.key):
            recovery_text = (
                "恢复结论已确认"
                if evaluation.recovery.confirmed
                else "无恢复结论 / 不可用"
            )
            rows.append(
                "<tr>"
                f'<td class="mono">({evaluation.input.capacity}, {evaluation.input.request})</td>'
                f"<td>{badge(AVAILABILITY_LABELS[evaluation.availability.value], 'ok' if evaluation.availability.value == 'available' else 'bad')}</td>"
                f"<td>{esc(BALANCE_LABELS[evaluation.balance_class.value])}</td>"
                f'<td><code>{esc(evaluation.recovery.equation_expression)}</code></td>'
                f"<td>{badge(recovery_text, 'ok' if evaluation.recovery.confirmed else 'bad')}</td>"
                "</tr>"
            )
        sections.append(
            '<table><thead><tr><th>完整输入</th><th>可用性</th><th>余额类型</th>'
            "<th>恢复等式</th><th>归属结论</th></tr></thead><tbody>"
            f"{''.join(rows)}</tbody></table>"
        )
    sections.append("</section>")
    return "".join(sections)


def _confirmed_section(confirmed: Iterable[ConfirmedConclusion]) -> str:
    conclusions = list(confirmed)
    parts = ['<section class="card"><h2>已通过且受原前提约束的结论</h2>']
    if not conclusions:
        parts.append('<p class="muted">本轮没有已确认的恢复结论。</p></section>')
        return "".join(parts)
    parts.append(
        '<p class="principle">这些记录只对应各自的精确输入和原始前提；后续页面宽化范围时，'
        "失败候选只会被追加为复核记录，不会改写或删除这里的旧结论。</p>"
    )
    for conclusion in conclusions:
        equation = conclusion.equation
        parts.append(
            '<div class="review-card accepted card" style="margin:12px 0;">'
            f"<h3><code>{esc(conclusion.input.capacity)}, {esc(conclusion.input.request)}</code> "
            f"{badge('已确认', 'ok')}</h3>"
            f'<p>{esc(conclusion.statement)}</p>'
            f'<p>结论 ID：<code>{esc(conclusion.conclusion_id)}</code>；'
            f'来源评估：<code>{esc(conclusion.evaluation_id)}</code>；'
            f"轮次：{conclusion.round_number}</p>"
            f'<p>原前提：<code>{esc(conclusion.premise.expression)}</code> '
            f"{badge('成立', 'ok')}</p>"
            f'<p>核对式：<code>{esc(equation.equation_expression)}</code>；'
            f'证明：{esc(conclusion.proof)}</p>'
            "</div>"
        )
    parts.append("</section>")
    return "".join(parts)


def _reviews_section(reviews: Iterable[CandidateReview]) -> str:
    review_list = list(reviews)
    parts = ['<section class="card"><h2>宽化范围候选复核</h2>']
    if not review_list:
        parts.append('<p class="muted">没有提交宽化候选。</p></section>')
        return "".join(parts)
    for review in review_list:
        candidate = review.candidate
        kind = "accepted" if review.accepted else "rejected"
        status = "候选通过" if review.accepted else "候选未通过"
        counterexamples = ", ".join(
            f"({item.capacity}, {item.request})" for item in review.counterexamples
        ) or "无"
        check_rows = []
        for check in review.checks:
            check_rows.append(
                "<tr>"
                f'<td class="mono">({check.input.capacity}, {check.input.request})</td>'
                f"<td>{'是' if check.in_scope else '否'}</td>"
                f"<td>{'是' if check.premise_satisfied else '否'}</td>"
                f"<td>{'成立' if check.equation_holds else '不成立'}</td>"
                f"<td>{badge(check.reason, 'ok' if check.passes else 'bad')}</td>"
                "</tr>"
            )
        parts.append(
            f'<div class="card review-card {kind}">'
            f"<h3>{esc(candidate.name)} {badge(status, 'ok' if review.accepted else 'bad')}</h3>"
            f'<p>范围：{esc(SCOPE_LABELS.get(candidate.scope.value, candidate.scope.value))}；'
            f'要求前提：<code>{esc(candidate.required_premise)}</code></p>'
            f"<p>{esc(review.reason)}</p>"
            f"<p>反例：<code>{esc(counterexamples)}</code></p>"
            '<details><summary>逐项求值与条件检查</summary>'
            '<table><thead><tr><th>输入</th><th>在范围内</th><th>原前提</th>'
            "<th>恢复式</th><th>结果</th></tr></thead>"
            f'<tbody>{"".join(check_rows)}</tbody></table></details></div>'
        )
    parts.append("</section>")
    return "".join(parts)


def render_learning_page(
    evaluations: Iterable[QuotaEvaluation],
    *,
    confirmed: Iterable[ConfirmedConclusion] = (),
    reviews: Iterable[CandidateReview] = (),
    title: str = PAGE_TITLE,
) -> str:
    evaluation_list = list(evaluations)
    confirmed_list = list(confirmed)
    review_list = list(reviews)
    available_count = sum(
        evaluation.availability.value == "available" for evaluation in evaluation_list
    )
    unavailable_count = len(evaluation_list) - available_count
    confirmed_count = sum(
        evaluation.recovery.confirmed for evaluation in evaluation_list
    )
    rejected_count = sum(not review.accepted for review in review_list)

    metrics = [
        ("请求总数", len(evaluation_list)),
        ("额度内可用", available_count),
        ("超额不可用", unavailable_count),
        ("本轮确认恢复", confirmed_count),
        ("宽化候选拒绝", rejected_count),
    ]
    metric_html = "".join(
        f'<div class="metric"><span>{esc(label)}</span><b>{value}</b></div>'
        for label, value in metrics
    )

    evaluation_rows = "".join(_evaluation_row(evaluation) for evaluation in evaluation_list)
    body = [
        '<section class="card"><h2>本轮求值总览</h2>',
        f'<div class="grid">{metric_html}</div>',
        '<p class="principle" style="margin-top:16px;">'
        "每条记录都包含真实求值结果、适用条件、完整输入指纹和本轮内核状态。"
        "额度内申请具有可独立核对的余额恢复结论；超额请求始终显示明确的不可用状态。"
        "</p></section>",
        _collision_section(evaluation_list),
        _confirmed_section(confirmed_list),
        _reviews_section(review_list),
        '<section class="card"><h2>逐条可复核结果</h2>',
        '<table><thead><tr><th>容量 / 请求</th><th>显示余量</th><th>可用性</th>'
        "<th>容量前提</th><th>恢复等式</th><th>结论与证据</th></tr></thead>",
        f"<tbody>{evaluation_rows}</tbody></table></section>",
        '<p class="footer">记录采用 UTF-8 JSONL；页面为无外部依赖的静态 HTML。'
        "所有结论均可由原始自然数输入重新计算。</p>",
    ]

    return (
        "<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc(title)}</title>\n"
        f"<style>{CSS}</style>\n</head>\n<body>\n"
        f"<header><h1>{esc(title)}</h1>"
        "<p>区分相同数值示例与本轮真实适用的条件结论：零余量不等于可恢复原容量，"
        "只有满足 <code>request &lt;= capacity</code> 的精确输入才能确认恢复。</p>"
        "</header>\n<main>\n"
        + "\n".join(body)
        + "\n</main>\n</body>\n</html>\n"
    )
