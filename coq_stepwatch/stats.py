"""Aggregate repeated short compiles into robust per-step statistics."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from .coqc_backend import measure_file
from .model import RunResult, StepKind, StepStatus


@dataclass
class StepStats:
    key: str
    declaration: str
    line: int
    status: StepStatus
    runs: int
    wall_median_s: float | None
    wall_min_s: float | None
    wall_max_s: float | None
    iqr_s: float | None
    cv: float | None
    peak_ws_mb: float | None
    message: str | None = None


@dataclass
class RepeatedResult:
    path: str
    runs: list[RunResult]
    closed: bool
    warmup: RunResult | None

    def stats_by_declaration(self) -> dict[str, StepStats]:
        if not self.runs:
            return {}
        template = self.runs[0].steps
        out: dict[str, StepStats] = {}
        enclosing = _enclosing_map(template)
        for step in template:
            peers = [
                run.steps[step.index]
                for run in self.runs
                if step.index < len(run.steps)
            ]
            key = step.alignment_key(enclosing[step.index])
            out[key] = _summarize(peers, key)
        return out


def measure_repeated(
    path: str,
    *,
    runs: int = 5,
    warmup_runs: int = 1,
    **measure_kwargs,
) -> RepeatedResult:
    """Run a warm-up first, then ``runs`` timed compiles."""

    if runs < 1:
        raise ValueError("runs must be >= 1")
    warmup = None
    for _ in range(max(0, warmup_runs)):
        warmup = measure_file(path, **measure_kwargs)
    timed = [measure_file(path, **measure_kwargs) for _ in range(runs)]
    closed = all(run.closed for run in timed)
    return RepeatedResult(path=path, runs=timed, closed=closed, warmup=warmup)


def _summarize(peers, key: str | None = None) -> StepStats:
    first = peers[0]
    walls = [step.wall_s for step in peers if step.wall_s is not None]
    peaks = [step.peak_ws_mb for step in peers if step.peak_ws_mb is not None]
    if not walls:
        return StepStats(
            key=key or first.declaration,
            declaration=first.declaration,
            line=first.line,
            status=first.status,
            runs=len(peers),
            wall_median_s=None,
            wall_min_s=None,
            wall_max_s=None,
            iqr_s=None,
            cv=None,
            peak_ws_mb=max(peaks) if peaks else None,
            message=first.message,
        )
    ordered = sorted(walls)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        q1 = median(ordered[:mid] or ordered[:1])
        q3 = median(ordered[mid + 1 :] or ordered[-1:])
    else:
        q1 = median(ordered[:mid])
        q3 = median(ordered[mid:])
    med = median(ordered)
    mean = sum(ordered) / len(ordered)
    variance = sum((value - mean) ** 2 for value in ordered) / len(ordered)
    std = variance**0.5
    return StepStats(
        key=key or first.declaration,
        declaration=first.declaration,
        line=first.line,
        status=StepStatus.MEASURED,
        runs=len(walls),
        wall_median_s=med,
        wall_min_s=ordered[0],
        wall_max_s=ordered[-1],
        iqr_s=q3 - q1,
        cv=(std / mean) if mean > 0 else 0.0,
        peak_ws_mb=max(peaks) if peaks else None,
        message=first.message,
    )


def align_versions(
    before: RepeatedResult, after: RepeatedResult
) -> list[tuple[StepStats | None, StepStats | None]]:
    """Pair steps from two versions by declaration in before-version order."""

    left = before.stats_by_declaration()
    right = after.stats_by_declaration()
    keys = list(left)
    for stats in right.values():
        if stats.key not in keys:
            keys.append(stats.key)
    return [(left.get(key), right.get(key)) for key in keys]


def _enclosing_map(steps) -> dict[int, str | None]:
    """Map each step index to the declaration currently open, if any."""

    mapping: dict[int, str | None] = {}
    current: str | None = None
    open_proof = False
    for step in steps:
        if step.kind is StepKind.LEMMA:
            current = step.declaration
            open_proof = False
            mapping[step.index] = None
        elif step.kind is StepKind.PROOF:
            open_proof = True
            mapping[step.index] = current
        elif step.kind is StepKind.QED:
            mapping[step.index] = current
            current = None
            open_proof = False
        else:
            mapping[step.index] = current if open_proof else None
    return mapping
