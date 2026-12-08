"""Data models for the short tactic-trace records."""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any


def first_tactic_line(text: str, default: str = "<unavailable tactic text>") -> str:
    """Return the first non-empty-ish display line used in compact records."""
    lines = (text or "").splitlines()
    for line in lines:
        if line.strip():
            return line[:200]
    return default


# Tactic parser kinds that merely structure a proof rather than performing a
# substantive state transition. These are kept in the full trace but flagged
# as glue in the curated proof record.
STRUCTURAL_TACTIC_KINDS = {
    "Lean.Parser.Tactic.tacticSeq",
    "Lean.Parser.Tactic.tacticSeq1Indented",
    "Lean.Parser.Term.byTactic",
    "Lean.Parser.Tactic.byTactic",
    "Lean.cdot",
    "Lean.cdotTk",
    "Lean.Parser.Tactic.paren",
    "Lean.Parser.Tactic.focus",
    "Lean.Parser.Tactic.withAnnotateState",
    "Lean.Parser.Tactic.case",
    "Lean.Parser.Tactic.rotateRight",
    "Lean.Parser.Tactic.tacticRefine_lift_",
    "Lean.Parser.Tactic.«;»",
}

COMBINATOR_KINDS = {
    "Lean.Parser.Tactic.first",
    "Lean.Parser.Tactic.orelse",
    "Lean.Parser.Tactic.<|>",
}


@dataclass(frozen=True)
class Pos:
    line: int
    column: int

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Pos | None":
        if not isinstance(data, dict):
            return None
        return cls(int(data.get("line", 0)), int(data.get("column", 0)))

    def to_dict(self) -> dict[str, int]:
        return {"line": self.line, "column": self.column}


@dataclass(frozen=True)
class Range:
    start: Pos | None
    finish: Pos | None
    synthetic: bool

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Range | None":
        if not isinstance(data, dict):
            return None
        return cls(
            start=Pos.from_dict(data.get("start")),
            finish=Pos.from_dict(data.get("finish")),
            synthetic=bool(data.get("synthetic", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start.to_dict() if self.start else None,
            "finish": self.finish.to_dict() if self.finish else None,
            "synthetic": self.synthetic,
        }

    @property
    def has_independent_position(self) -> bool:
        if self.synthetic:
            return False
        if self.start is None:
            return False
        return not (self.start.line == 0 and self.start.column == 0)


@dataclass
class StepRecord:
    """One tactic observation in the reconstructed trace."""

    step_id: str
    ordinal: int
    node_path: list[int]
    tactic_name: str | None
    syntax_kind: str | None
    text: str
    range: Range | None
    position_kind: str  # "original" | "synthetic" | "missing"
    macro_generated: bool
    is_structural: bool
    is_combinator: bool
    goals_before: list[str] = field(default_factory=list)
    goals_after: list[str] = field(default_factory=list)
    goal_effect: str = "unknown"  # closed|split|advanced|merged|unchanged|unknown
    state_advanced: bool = False
    branch_id: str | None = None
    delivery_status: str = "glue"  # committed|failed_attempt|glue
    used_constants: list[str] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["range"] = self.range.to_dict() if self.range else None
        return data


@dataclass
class OmissionMarker:
    """Explicit marker for observations dropped by the trace budget."""

    marker_type: str
    scope: str
    omitted_count: int
    retained_count: int
    budget: int | None
    reason: str
    after_step_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FactReference:
    """A candidate binding for an auxiliary-fact name."""

    name: str
    binding_kind: str  # aux_lemma|local_hypothesis|declaration
    qualified_name: str | None
    branch_id: str | None
    step_id: str | None
    source_location: dict[str, Any] | None
    participates_in_final_proof: bool
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SameNameResolution:
    """Resolution of a name shared by the failed and successful branches."""

    name: str
    selected: FactReference
    candidates: list[FactReference] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "selected": self.selected.to_dict(),
            "candidates": [c.to_dict() for c in self.candidates],
            "note": self.note,
        }


@dataclass
class BranchRecord:
    """One alternative arm of a tactic combinator."""

    branch_id: str
    arm_index: int
    source_text: str
    source_range: dict[str, Any] | None
    tree_node_id: str | None
    evaluated: bool
    outcome: str  # committed|aborted|skipped
    goals_before_count: int
    goals_after_count: int
    closed: bool
    substantive_step_ids: list[str] = field(default_factory=list)
    all_step_ids: list[str] = field(default_factory=list)
    goal_progression: list[dict[str, Any]] = field(default_factory=list)
    fact_names: list[str] = field(default_factory=list)
    replay: dict[str, Any] | None = None
    failure: dict[str, Any] | None = None
    source_block: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TraceReport:
    """Full branch-aware trace record for one theorem in a Lean command batch."""

    sample_id: str
    theorem: str
    source_file: str
    code: str
    command_valid: bool
    compile_ok: bool | None
    outcome: str  # rollback|first_success|direct|budget_storm
    committed_branch_id: str | None
    namespace: str | None = None
    branches: list[BranchRecord] = field(default_factory=list)
    steps: list[StepRecord] = field(default_factory=list)
    same_name_resolutions: list[SameNameResolution] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    raw_archive: str | None = None
    notes: list[str] = field(default_factory=list)

    def branch(self, branch_id: str) -> BranchRecord | None:
        for branch in self.branches:
            if branch.branch_id == branch_id:
                return branch
        return None

    def get_failed_attempt(self, branch_id: str) -> dict[str, Any] | None:
        """Return the preserved observation for a rolled-back attempt.

        The returned view contains the branch source, the reconstructed goal
        progression, every retained step id, and (when a replay was run) the
        exact Lean error and replay command. The complete raw REPL response is
        available at `raw_archive`.
        """
        branch = self.branch(branch_id)
        if branch is None or branch.outcome != "aborted":
            return None
        steps = [s.to_dict() for s in self.steps if s.step_id in set(branch.all_step_ids)]
        return {
            "sample_id": self.sample_id,
            "theorem": self.theorem,
            "branch": branch.to_dict(),
            "observations": steps,
            "raw_archive": self.raw_archive,
        }

    def short_record(self, trace_budget: int | None = None) -> dict[str, Any]:
        """Compact, JSON-serializable proof record for the question bank.

        Committed-branch substantive steps are always retained. Detailed
        aborted-branch observations are capped by `trace_budget`; excess is
        replaced by explicit `omissions` markers. Every arm keeps a summary.
        """
        committed_steps = [
            s for s in self.steps
            if s.delivery_status == "committed" and not s.is_structural
        ]
        aborted_steps = [
            s for s in self.steps
            if s.delivery_status == "failed_attempt" and not s.is_structural
        ]
        retained_aborted = aborted_steps
        omissions: list[OmissionMarker] = []
        if trace_budget is not None and len(aborted_steps) > trace_budget:
            retained_aborted = aborted_steps[:trace_budget]
            omissions.append(
                OmissionMarker(
                    marker_type="aborted_step_observations_budget",
                    scope="aborted_branch_substantive_steps",
                    omitted_count=len(aborted_steps) - len(retained_aborted),
                    retained_count=len(retained_aborted),
                    budget=trace_budget,
                    reason=(
                        "Trace budget reached; the committed branch and every "
                        "branch summary are preserved, while detailed aborted "
                        "observations are omitted. Full observations remain in "
                        "the raw archive and via get_failed_attempt."
                    ),
                    after_step_id=retained_aborted[-1].step_id if retained_aborted else None,
                )
            )

        def compact_step(step: StepRecord) -> dict[str, Any]:
            return {
                "step_id": step.step_id,
                "ordinal": step.ordinal,
                "tactic": first_tactic_line(step.text),
                "tactic_name": step.tactic_name,
                "position": step.range.to_dict() if step.range else None,
                "position_kind": step.position_kind,
                "macro_generated": step.macro_generated,
                "goal_effect": step.goal_effect,
                "goals_before_count": len(step.goals_before),
                "goals_after_count": len(step.goals_after),
                "branch_id": step.branch_id,
                "status": step.delivery_status,
                "used_constants": step.used_constants,
                "mentions": step.mentions,
            }

        short_steps = [compact_step(s) for s in committed_steps]
        short_steps.extend(compact_step(s) for s in retained_aborted)

        failed_attempts = []
        for branch in self.branches:
            if branch.outcome != "aborted":
                continue
            failed_attempts.append(
                {
                    "branch_id": branch.branch_id,
                    "arm_index": branch.arm_index,
                    "tactic": first_tactic_line(branch.source_text),
                    "source_range": branch.source_range,
                    "evaluated": branch.evaluated,
                    "goals_before_count": branch.goals_before_count,
                    "goals_after_count": branch.goals_after_count,
                    "goal_progression": branch.goal_progression,
                    "substantive_step_count": len(branch.substantive_step_ids),
                    "fact_names": branch.fact_names,
                    "failure": branch.failure,
                    "replay": branch.replay,
                    "detail": (
                        "call TraceReport.get_failed_attempt(branch_id) or "
                        f"inspect raw archive {self.raw_archive}"
                    ),
                }
            )

        return {
            "schema": "gsb.tactic-trace-short/v1",
            "sample_id": self.sample_id,
            "theorem": self.theorem,
            "source_file": self.source_file,
            "outcome": self.outcome,
            "command_valid": self.command_valid,
            "compile_ok": self.compile_ok,
            "committed_branch_id": self.committed_branch_id,
            "trace_budget": trace_budget,
            "truncated": bool(omissions),
            "omissions": [o.to_dict() for o in omissions],
            "committed_steps": short_steps[: len(committed_steps)],
            "observed_failed_steps": short_steps[len(committed_steps):],
            "branches": [
                {
                    "branch_id": b.branch_id,
                    "arm_index": b.arm_index,
                    "outcome": b.outcome,
                    "evaluated": b.evaluated,
                    "tactic": first_tactic_line(b.source_text),
                    "goals_before_count": b.goals_before_count,
                    "goals_after_count": b.goals_after_count,
                    "closed": b.closed,
                    "substantive_step_count": len(b.substantive_step_ids),
                    "fact_names": b.fact_names,
                }
                for b in self.branches
            ],
            "failed_attempts": failed_attempts,
            "same_name_resolutions": [r.to_dict() for r in self.same_name_resolutions],
            "notes": self.notes,
            "raw_archive": self.raw_archive,
        }

    def to_full_dict(self) -> dict[str, Any]:
        return {
            "schema": "gsb.tactic-trace-full/v1",
            **self.short_record(trace_budget=None),
            "steps": [s.to_dict() for s in self.steps],
            "messages": self.messages,
        }

    def write_json(self, path: str | Path, *, short: bool = True, trace_budget: int | None = None) -> Path:
        payload = self.short_record(trace_budget) if short else self.to_full_dict()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path


@dataclass
class BatchTraceReport:
    """All theorem reports extracted from one REPL command batch (one file)."""

    sample_id: str
    source_file: str
    raw: dict[str, Any]
    reports: dict[str, TraceReport] = field(default_factory=dict)

    def __getitem__(self, theorem: str) -> TraceReport:
        return self.reports[theorem]

    def get(self, theorem: str) -> TraceReport | None:
        return self.reports.get(theorem)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_id": self.sample_id,
            "source_file": self.source_file,
            "theorems": {name: report.short_record() for name, report in self.reports.items()},
        }


def compile_lean_file(
    lean_exe: str | Path,
    file_path: str | Path,
    *,
    timeout: float = 180.0,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Independently compile one Lean file with the `lean` executable.

    This is the ground-truth compilation check, separate from the REPL trace.
    Returns a JSON-serializable result dictionary.
    """
    lean_exe = str(lean_exe)
    file_path = Path(file_path)
    env = None
    if extra_env:
        import os

        env = os.environ.copy()
        env.update(extra_env)
    started = time.time()
    try:
        proc = subprocess.run(
            [lean_exe, str(file_path)],
            cwd=str(file_path.parent),
            capture_output=True,
            timeout=timeout,
            env=env,
        )
        duration = time.time() - started
        stdout = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
        stderr = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
        return {
            "file": str(file_path),
            "command": f"{lean_exe} {file_path.name}",
            "returncode": proc.returncode,
            "ok": proc.returncode == 0,
            "duration_s": round(duration, 3),
            "stdout": stdout,
            "stderr": stderr,
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "file": str(file_path),
            "command": f"{lean_exe} {file_path.name}",
            "returncode": None,
            "ok": False,
            "duration_s": round(time.time() - started, 3),
            "stdout": (exc.stdout or b"").decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else "",
            "stderr": f"timeout after {timeout}s",
        }
