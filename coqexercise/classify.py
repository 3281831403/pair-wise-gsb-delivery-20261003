"""Exercise scenario execution and command classification.

A scenario is a short sequence of teaching steps over one persistent
:class:`~coqexercise.session.CoqSession`.  Each step is classified from the
*observed* real Coq behaviour plus the lesson's expectation:

======================  ======================================================
label                   meaning
======================  ======================================================
``progress``             Coq accepted and the parsed goal/local context changed
``check``               Coq accepted but nothing changed (query or accepted no-op)
``expected_failure``    a step marked ``expect: fail`` fails exactly as taught
``failure``             an unmarked/ordinary command fails
``unexpected_success``  a marked negative check succeeds -> rejected + rolled back
======================  ======================================================

Speculative (``expect: fail``) groups are transactional: after observing the
raw result the runner rolls the session back to the pre-step goal state with
``Undo`` and verifies the restored ``Show.`` output.  In particular a
temporary local auxiliary lemma introduced inside a failed check cannot leak
into the visible context afterwards.
"""

from __future__ import annotations

import json
import statistics
import time
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from .coqparse import GoalState, parse_goals, diff_hypotheses
from .session import CoqSession, ExecResult


class Label(str, Enum):
    PROGRESS = "progress"
    CHECK = "check"
    EXPECTED_FAILURE = "expected_failure"
    FAILURE = "failure"
    UNEXPECTED_SUCCESS = "unexpected_success"


LABEL_ZH = {
    Label.PROGRESS.value: "实际推进",
    Label.CHECK.value: "只是检查",
    Label.EXPECTED_FAILURE.value: "预期失败",
    Label.FAILURE.value: "正常失败",
    Label.UNEXPECTED_SUCCESS.value: "期望失败却成功（已拒绝）",
}


EXPECT_AUTO = "auto"
EXPECT_FAIL = "fail"
EXPECT_OK = "ok"


@dataclass
class StepSpec:
    id: str
    command: str
    title: str = ""
    expect: str = EXPECT_AUTO
    transactional: Optional[bool] = None
    forbid_hypotheses: list[str] = field(default_factory=list)
    expect_changed: Optional[bool] = None
    note: str = ""

    @property
    def is_negative_check(self) -> bool:
        return self.expect == EXPECT_FAIL

    @property
    def rollback_enabled(self) -> bool:
        return self.is_negative_check if self.transactional is None else self.transactional

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StepSpec":
        return cls(
            id=str(data["id"]),
            command=str(data["command"]),
            title=str(data.get("title", "")),
            expect=str(data.get("expect", EXPECT_AUTO)),
            transactional=data.get("transactional"),
            forbid_hypotheses=list(data.get("forbid_hypotheses", [])),
            expect_changed=data.get("expect_changed"),
            note=str(data.get("note", "")),
        )


@dataclass
class ScenarioSpec:
    name: str
    description: str = ""
    prelude: list[str] = field(default_factory=list)
    setup: list[str] = field(default_factory=list)
    steps: list[StepSpec] = field(default_factory=list)
    conclude: list[str] = field(default_factory=list)
    source_v: Optional[str] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScenarioSpec":
        return cls(
            name=str(data["name"]),
            description=str(data.get("description", "")),
            prelude=list(data.get("prelude", [])),
            setup=list(data.get("setup", [])),
            steps=[StepSpec.from_dict(item) for item in data.get("steps", [])],
            conclude=list(data.get("conclude", [])),
            source_v=data.get("source_v"),
        )


def load_scenario(path: str | Path) -> ScenarioSpec:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return ScenarioSpec.from_dict(data)


@dataclass
class HypothesisCheck:
    name: str
    present_immediately_after: bool
    absent_after_rollback: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class StepRecord:
    id: str
    title: str
    command: str
    expectation: str
    label: str
    label_zh: str
    coq_accepted: bool
    timed_out: bool
    state_changed: Optional[bool]
    rejected: bool
    rollback_undone: int
    rollback_verified: Optional[bool]
    hypothesis_checks: list[HypothesisCheck]
    new_hypotheses: list[str]
    removed_hypotheses: list[str]
    elapsed_ms: int
    total_step_ms: int
    pid: Optional[int]
    goals_before: dict[str, Any]
    goals_after_raw: dict[str, Any]
    goals_after: dict[str, Any]
    error_lines: list[str]
    diagnostics_excerpt: str
    note: str
    expectation_met: bool
    expect_changed: Optional[bool] = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["hypothesis_checks"] = [check.to_dict() for check in self.hypothesis_checks]
        return data


@dataclass
class ConcludeRecord:
    command: str
    ok: bool
    elapsed_ms: int
    error_lines: list[str]
    excerpt: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScenarioReport:
    name: str
    description: str
    pid: Optional[int]
    session_restarts: int
    query_count: int
    elapsed_ms: int
    prelude_ok: bool
    setup_ok: bool
    steps: list[StepRecord]
    conclude: list[ConcludeRecord]
    checks: list[dict[str, Any]]
    passed: bool
    naive_accepted_count: int = 0
    real_progress_count: int = 0
    rejected_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "pid": self.pid,
            "session_restarts": self.session_restarts,
            "query_count": self.query_count,
            "elapsed_ms": self.elapsed_ms,
            "prelude_ok": self.prelude_ok,
            "setup_ok": self.setup_ok,
            "passed": self.passed,
            "checks": self.checks,
            "naive_accepted_count": self.naive_accepted_count,
            "real_progress_count": self.real_progress_count,
            "rejected_count": self.rejected_count,
            "steps": [step.to_dict() for step in self.steps],
            "conclude": [item.to_dict() for item in self.conclude],
        }


@dataclass
class LatencyStats:
    queries: int
    pid: Optional[int]
    same_pid: bool
    min_ms: int
    median_ms: int
    p95_ms: int
    max_ms: int
    total_ms: int
    timings_ms: list[int]
    session_restarts: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _goal_brief(state: GoalState, limit: int = 2000) -> dict[str, Any]:
    raw = state.raw.strip()
    return {
        "goal_count": state.goal_count,
        "raw": raw if len(raw) <= limit else raw[:limit] + "\n...[truncated]",
    }


class ExerciseRunner:
    """Run scenarios against one persistent :class:`CoqSession`."""

    MAX_UNDO = 24

    def __init__(self, session: CoqSession) -> None:
        self.session = session

    def _snapshot(self) -> tuple[ExecResult, GoalState]:
        result = self.session.show_goals()
        return result, parse_goals(result.text)

    def _rollback_to(self, checkpoint: GoalState) -> tuple[int, bool, GoalState]:
        """Undo until the visible goal state equals *checkpoint*."""
        _, current = self._snapshot()
        if current.equals(checkpoint):
            return 0, True, current
        undos = 0
        for _ in range(self.MAX_UNDO):
            self.session.undo(1)
            undos += 1
            _, current = self._snapshot()
            if current.equals(checkpoint):
                return undos, True, current
        return undos, False, current

    def run(self, spec: ScenarioSpec) -> ScenarioReport:
        started = time.monotonic()
        queries_before = self.session.query_count
        checks: list[dict[str, Any]] = []
        records: list[StepRecord] = []
        conclude_records: list[ConcludeRecord] = []

        prelude_text = "\n".join(spec.prelude)
        prelude_res = self.session.exec(prelude_text) if prelude_text.strip() else None
        prelude_ok = prelude_res.ok if prelude_res is not None else True
        checks.append({
            "name": "prelude_loaded",
            "ok": prelude_ok,
            "detail": (prelude_res.diagnostics[-400:] if prelude_res and not prelude_ok else "prelude commands accepted by Coq"),
        })

        setup_text = "\n".join(spec.setup)
        setup_res = self.session.exec(setup_text) if setup_text.strip() else None
        setup_ok = setup_res.ok if setup_res is not None else True
        checks.append({
            "name": "setup_ready",
            "ok": setup_ok,
            "detail": (setup_res.diagnostics[-800:] if setup_res and not setup_ok else "setup proof state reached"),
        })
        if not setup_ok:
            report = ScenarioReport(
                name=spec.name, description=spec.description, pid=self.session.pid,
                session_restarts=self.session.restart_count,
                query_count=self.session.query_count,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                prelude_ok=prelude_ok, setup_ok=False, steps=[], conclude=[],
                checks=checks, passed=False,
            )
            return report

        for step in spec.steps:
            record = self._run_step(step)
            records.append(record)

        for command in spec.conclude:
            res = self.session.exec(command)
            conclude_records.append(ConcludeRecord(
                command=command,
                ok=res.ok,
                elapsed_ms=res.elapsed_ms,
                error_lines=res.error_lines,
                excerpt=res.diagnostics[-600:],
            ))

        conclude_ok = all(item.ok for item in conclude_records)
        checks.append({"name": "proof_concludes", "ok": conclude_ok,
                       "detail": "all concluding commands accepted (Qed)" if conclude_ok
                       else "concluding command failed"})

        for record in records:
            if record.label == Label.EXPECTED_FAILURE.value:
                checks.append({
                    "name": f"step::{record.id}::expected_failure_observed",
                    "ok": record.coq_accepted is False,
                    "detail": f"Coq reported {len(record.error_lines)} Error line(s)",
                })
                if record.rollback_verified is not None:
                    checks.append({
                        "name": f"step::{record.id}::rollback_restored_goal",
                        "ok": bool(record.rollback_verified),
                        "detail": f"Undo x{record.rollback_undone}; goal state matches before check",
                    })
                for hc in record.hypothesis_checks:
                    checks.append({
                        "name": f"step::{record.id}::no_trial_hypothesis::{hc.name}",
                        "ok": hc.absent_after_rollback,
                        "detail": (
                            f"'{hc.name}' present immediately after the failed group: "
                            f"{hc.present_immediately_after}; absent from visible context after rollback: "
                            f"{hc.absent_after_rollback}"
                        ),
                    })
            elif record.label == Label.UNEXPECTED_SUCCESS.value:
                checks.append({
                    "name": f"step::{record.id}::surprise_success_rejected",
                    "ok": record.rejected and bool(record.rollback_verified)
                    and record.state_changed is True,
                    "detail": "expected-fail check succeeded in real Coq; tool rejected it and restored the original goal",
                })
            elif record.label == Label.PROGRESS.value:
                checks.append({
                    "name": f"step::{record.id}::real_progress",
                    "ok": bool(record.state_changed),
                    "detail": "goal/context snapshot changed",
                })
            elif record.label == Label.CHECK.value:
                checks.append({
                    "name": f"step::{record.id}::no_state_change",
                    "ok": record.state_changed is False,
                    "detail": "accepted command left the goal state identical",
                })
            elif record.label == Label.FAILURE.value:
                checks.append({
                    "name": f"step::{record.id}::ordinary_failure_recorded",
                    "ok": not record.coq_accepted,
                    "detail": "unmarked command failed as a normal failure",
                })
            if record.expect_changed is not None and record.state_changed is not None:
                checks.append({
                    "name": f"step::{record.id}::expect_changed_{record.expect_changed}",
                    "ok": record.state_changed == record.expect_changed,
                    "detail": f"observed changed={record.state_changed}",
                })
            if record.expectation == EXPECT_OK:
                checks.append({
                    "name": f"step::{record.id}::expect_ok",
                    "ok": record.coq_accepted,
                    "detail": "command accepted by Coq",
                })

        passed = all(check["ok"] for check in checks)
        return ScenarioReport(
            name=spec.name,
            description=spec.description,
            pid=self.session.pid,
            session_restarts=self.session.restart_count,
            query_count=self.session.query_count - queries_before,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            prelude_ok=prelude_ok,
            setup_ok=setup_ok,
            steps=records,
            conclude=conclude_records,
            checks=checks,
            passed=passed,
            naive_accepted_count=sum(1 for record in records if record.coq_accepted),
            real_progress_count=sum(
                1 for record in records if record.label == Label.PROGRESS.value
            ),
            rejected_count=sum(1 for record in records if record.rejected),
        )

    def _run_step(self, step: StepSpec) -> StepRecord:
        _, before_state = self._snapshot()
        step_started = time.monotonic()
        cmd_res = self.session.exec(step.command)
        _, raw_after_state = self._snapshot()
        command_ms = cmd_res.elapsed_ms
        changed = (
            not before_state.equals(raw_after_state)
            if before_state.active and raw_after_state.active
            else None
        )
        hypothesis_diff = diff_hypotheses(before_state, raw_after_state)
        added, removed = hypothesis_diff["added"], hypothesis_diff["removed"]

        label: Label
        rejected = False
        rollback_undone = 0
        rollback_verified: Optional[bool] = None
        final_state = raw_after_state
        hypothesis_checks: list[HypothesisCheck] = []
        expectation_met = True
        note = step.note

        if step.is_negative_check and cmd_res.ok:
            # The lesson expected this check to fail, but real Coq accepted it.
            # The whole check command is rejected and its effect is undone.
            label = Label.UNEXPECTED_SUCCESS
            rejected = True
            expectation_met = False
            rollback_undone, rollback_verified, final_state = self._rollback_to(before_state)
            note = note or (
                "标注为预期失败的检查在真实 Coq 中成功了；工具拒绝该检查并回滚，"
                "原目标恢复到检查前状态。"
            )
        elif step.is_negative_check and not cmd_res.ok:
            label = Label.EXPECTED_FAILURE
            expectation_met = True
            if step.rollback_enabled and not raw_after_state.equals(before_state):
                rollback_undone, rollback_verified, final_state = self._rollback_to(before_state)
            else:
                rollback_verified = True
                final_state = raw_after_state
            note = note or "失败检查如预期被 Coq 拒绝；事务回滚后可见上下文不含试验假设。"
        elif not cmd_res.ok:
            label = Label.FAILURE
            expectation_met = False
            note = note or "未标注为预期失败的命令被 Coq 拒绝，记为正常失败。"
        elif changed is False:
            label = Label.CHECK
            expectation_met = True
            note = note or "Coq 接受了命令，但前后目标状态完全相同：没有真正推进。"
        else:
            label = Label.PROGRESS
            expectation_met = step.expect != EXPECT_FAIL
            note = note or "命令被 Coq 接受且目标/可用前提发生变化：实际推进。"

        for name in step.forbid_hypotheses:
            present_raw = name in raw_after_state.raw
            absent_after = not final_state.contains_hypothesis(name) and name not in final_state.raw
            hypothesis_checks.append(HypothesisCheck(
                name=name,
                present_immediately_after=present_raw,
                absent_after_rollback=absent_after,
            ))

        total_ms = int((time.monotonic() - step_started) * 1000)
        return StepRecord(
            id=step.id,
            title=step.title,
            command=step.command,
            expectation=step.expect,
            label=label.value,
            label_zh=LABEL_ZH[label.value],
            coq_accepted=cmd_res.ok,
            timed_out=cmd_res.timed_out,
            state_changed=changed,
            rejected=rejected,
            rollback_undone=rollback_undone,
            rollback_verified=rollback_verified,
            hypothesis_checks=hypothesis_checks,
            new_hypotheses=added,
            removed_hypotheses=removed,
            elapsed_ms=command_ms,
            total_step_ms=total_ms,
            pid=cmd_res.pid,
            goals_before=_goal_brief(before_state),
            goals_after_raw=_goal_brief(raw_after_state),
            goals_after=_goal_brief(final_state),
            error_lines=cmd_res.error_lines,
            diagnostics_excerpt=cmd_res.diagnostics[-2000:],
            note=note,
            expectation_met=expectation_met,
            expect_changed=step.expect_changed,
        )

    def latency_probe(self, queries: int = 16, command: str = "Check 1.") -> LatencyStats:
        pids: set[Optional[int]] = set()
        timings: list[int] = []
        for _ in range(queries):
            result = self.session.exec(command)
            timings.append(result.elapsed_ms)
            pids.add(result.pid)
        ordered = sorted(timings)
        median = statistics.median(ordered)
        p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]
        return LatencyStats(
            queries=queries,
            pid=self.session.pid,
            same_pid=len(pids) == 1 and self.session.pid in pids,
            min_ms=ordered[0],
            median_ms=int(median),
            p95_ms=int(p95),
            max_ms=ordered[-1],
            total_ms=sum(timings),
            timings_ms=timings,
            session_restarts=self.session.restart_count,
        )


class ExerciseLab:
    """Convenience owner of one persistent session shared by several scenarios."""

    def __init__(self, session: Optional[CoqSession] = None, *, timeout: float = 30.0) -> None:
        self._owns_session = session is None
        self.session = session or CoqSession(timeout=timeout)
        self.runner = ExerciseRunner(self.session)

    def run_scenario_file(self, path: str | Path) -> ScenarioReport:
        return self.runner.run(load_scenario(path))

    def run_scenario(self, spec: ScenarioSpec) -> ScenarioReport:
        return self.runner.run(spec)

    def latency_probe(self, queries: int = 16, command: str = "Check 1.") -> LatencyStats:
        return self.runner.latency_probe(queries, command)

    def close(self) -> None:
        if self._owns_session:
            self.session.close()

    def __enter__(self) -> "ExerciseLab":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def run_scenario_file(path: str | Path, session: Optional[CoqSession] = None) -> ScenarioReport:
    lab = ExerciseLab(session=session)
    try:
        return lab.run_scenario_file(path)
    finally:
        lab.close()
