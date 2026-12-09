"""Human-readable Markdown rendering for the public report."""

from __future__ import annotations

from typing import Any

from .model import ARCHIVE_LIMIT_BYTES, REGION_LABELS_ZH, Region


def _format_bool(value: bool) -> str:
    return "是" if value else "否"


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    parameters = report["parameters"]
    lines: list[str] = []
    lines.append("# 八位采样编号回卷公开核验报告")
    lines.append("")
    lines.append(f"- 报告指纹：`{report['fingerprint']}`")
    lines.append(f"- 生成时间：{report['generated_at']}")
    lines.append(f"- 总体状态：**{summary['overall_status']}**")
    lines.append(
        f"- 本地连续案例：{summary['verified']}/{summary['total']} 已核验；"
        f"失败 {summary['failed']}"
    )
    lines.append(
        f"- 耗时：{summary['elapsed_seconds']:.3f} 秒；"
        f"预算 {parameters['time_budget_seconds']:.0f} 秒；"
        f"预算内：{summary['within_time_budget']}"
    )
    lines.append(
        f"- 归档：`evidence.zip`，上限 "
        f"{ARCHIVE_LIMIT_BYTES // (1024 * 1024)} MiB"
    )
    lines.append(
        f"- 全量有序 UInt8 对模型检查：{summary.get('exhaustive_pairs', 0)} 对"
    )
    lines.append("")
    lines.append("## 三个区域")
    lines.append("")
    lines.append("| 区域 | 含义 | 案例数 |")
    lines.append("| --- | --- | ---: |")
    for region in Region:
        count = summary["region_counts"].get(region.value, 0)
        lines.append(f"| `{region.value}` | {REGION_LABELS_ZH[region]} | {count} |")
    lines.append("")
    lines.append(
        "三类状态互斥：有进位优先记为 `rollover`；无进位且读数为 255 记为 "
        "`max_representable`；其余无进位结果记为 `ordinary_small`。"
    )
    lines.append("")
    lines.append("## 关键双来路核对")
    lines.append("")
    for group in report["dual_provenance_groups"]:
        lines.append(f"### {group['title_zh']}")
        lines.append("")
        lines.append(
            f"- 组 ID：`{group['group_id']}`；状态：`{group['status']}`；"
            f"可区分：`{group['distinguishable']}`"
        )
        lines.append(
            f"- 相同机器读数：`{group['shared_reading']}`；"
            f"进位集合：`{group['carry_values']}`；"
            f"原始总量：`{group['total_values']}`"
        )
        lines.append(f"- 核对说明：{group['check_description']}")
        lines.append("")
        lines.append(
            "| 来路 | 输入 `a+b` | 机器读数 | 进位 | 原始总量 | 区域 | 状态 |"
        )
        lines.append("| --- | --- | --- | ---: | ---: | --- | --- |")
        for source in group["sources"]:
            observation = source.get("observation") or {}
            source_input = source.get("source") or {}
            expression = f"{source_input.get('a')} + {source_input.get('b')}"
            lines.append(
                "| "
                f"`{source['record_id']}` ({source['collection']}) | "
                f"{expression} | "
                f"{observation.get('reading')} "
                f"({observation.get('reading_hex')}) | "
                f"{_format_bool(bool(observation.get('carry')))} | "
                f"{observation.get('total')} | "
                f"`{observation.get('region')}` | "
                f"{source['status']} |"
            )
        lines.append("")
    lines.append("## 连续本地案例")
    lines.append("")
    lines.append("| # | 案例 | 输入 | 读数 | 进位 | 总量 | 区域 | 结论 |")
    lines.append("| ---: | --- | --- | ---: | ---: | ---: | --- | --- |")
    for record in report["cases"]:
        observation = record.get("observation") or {}
        source = record.get("source") or {}
        lines.append(
            f"| {record.get('sequence', -1) + 1} | `{record['case_id']}` | "
            f"{source.get('a')} + {source.get('b')} | "
            f"{observation.get('reading')} | "
            f"{_format_bool(bool(observation.get('carry')))} | "
            f"{observation.get('total')} | "
            f"`{observation.get('region')}` | "
            f"{record.get('status')} |"
        )
    lines.append("")
    lines.append("## 证明与复现")
    lines.append("")
    proof = report.get("proof", {})
    lean = proof.get("lean", {})
    pantograph = proof.get("pantograph", {})
    lines.append(
        f"- 通用 Lean 源文件：`{proof.get('canonical_file')}`；"
        f"SHA-256：`{proof.get('source_sha256')}`"
    )
    lines.append(
        f"- Lean 批量证书：`{proof.get('batch_certificate')}`；"
        f"状态：`{lean.get('status', 'unknown')}`；"
        f"版本：`{lean.get('version', 'unknown')}`"
    )
    lines.append(
        f"- Pantograph 任意输入入口：`{pantograph.get('status', 'skipped')}`"
    )
    lines.append("")
    lines.append("```powershell")
    lines.append(
        "python -m uint8_sampling run --cases 160 "
        "--output artifacts/uint8-sampling --with-pantograph"
    )
    lines.append("python -m pytest tests/test_uint8_sampling.py -q")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)
