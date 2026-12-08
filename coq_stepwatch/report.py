"""Render per-step timing comparisons without holding expanded goal text."""

from __future__ import annotations

from .memory import truncate_text
from .model import StepStatus
from .stats import RepeatedResult, StepStats, align_versions


STATUS_GLYPH = {
    StepStatus.MEASURED: "measured",
    StepStatus.WAITING: "waiting ",
    StepStatus.FAILED: "failed  ",
    StepStatus.MISSING: "missing ",
}


def render_comparison(
    before: RepeatedResult,
    after: RepeatedResult,
    *,
    declarations: list[str] | None = None,
    goal_limit: int = 160,
) -> str:
    """Tabulate two versions, aligned by declaration.

    ``declarations`` restricts the report to selected steps; snippets are
    truncated to ``goal_limit`` so peak retained text stays bounded.
    """

    lines = [
        "step                                                      status   before median  after median   speed-up   peak MB",
        "-" * 122,
    ]
    for left, right in align_versions(before, after):
        stats = left or right
        assert stats is not None
        if declarations is not None and stats.key not in declarations and stats.declaration not in declarations:
            continue
        before_cell = _format_stats(left)
        after_cell = _format_stats(right)
        speedup = _speedup(left, right)
        peak = _peak(left, right)
        label = truncate_text(stats.key, 56)
        lines.append(
            f"{label:<58} {STATUS_GLYPH[stats.status]:<8} "
            f"{before_cell:<14} {after_cell:<14} {speedup:<10} {peak}"
        )
    return "\n".join(lines)


def render_run(result, *, goal_limit: int = 160) -> str:
    """One-shot view used for the unclosed and interactive samples."""

    lines = [
        f"# run closed={result.closed} returncode={result.returncode} "
        f"steps={len(result.steps)}",
        "idx  line  status    wall(s)   peak MB   declaration",
        "-" * 90,
    ]
    for step in result.steps:
        wall = "-" if step.wall_s is None else f"{step.wall_s:8.3f}"
        peak = "-" if step.peak_ws_mb is None else f"{step.peak_ws_mb:7.1f}"
        lines.append(
            f"{step.index:<4} {step.line:<5} {STATUS_GLYPH[step.status]:<8} "
            f"{wall:<9} {peak:<9} {truncate_text(step.declaration, goal_limit)}"
        )
        if step.status in (StepStatus.FAILED, StepStatus.MISSING) and step.message:
            lines.append(f"      note: {truncate_text(step.message, goal_limit)}")
    return "\n".join(lines)


def _format_stats(stats: StepStats | None) -> str:
    if stats is None:
        return "absent"
    if stats.wall_median_s is None:
        return STATUS_GLYPH[stats.status].strip()
    return f"{stats.wall_median_s:.3f}s"


def _speedup(left: StepStats | None, right: StepStats | None) -> str:
    if (
        left is None
        or right is None
        or left.wall_median_s is None
        or right.wall_median_s is None
        or right.wall_median_s == 0
    ):
        return "-"
    ratio = left.wall_median_s / right.wall_median_s
    return f"{ratio:.2f}x"


def _peak(left: StepStats | None, right: StepStats | None) -> str:
    values = [s.peak_ws_mb for s in (left, right) if s and s.peak_ws_mb is not None]
    if not values:
        return "-"
    return f"{max(values):.1f}"
