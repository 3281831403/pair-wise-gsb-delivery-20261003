"""Convenience views for inspecting a failed attempt from a returned record.

The analyzer's ``TraceReport.get_failed_attempt`` is the richest in-process
API.  This module additionally works on the JSON-serializable short/full
records returned to Python callers and loaded from ``reports/*.json``.
"""

from __future__ import annotations

from typing import Any


def _branch_summary(record: dict[str, Any], branch_id: str) -> dict[str, Any] | None:
    for branch in record.get("branches") or []:
        if isinstance(branch, dict) and branch.get("branch_id") == branch_id:
            return branch
    return None


def _failed_entry(record: dict[str, Any], branch_id: str) -> dict[str, Any] | None:
    for attempt in record.get("failed_attempts") or []:
        if isinstance(attempt, dict) and attempt.get("branch_id") == branch_id:
            return attempt
    return None


def list_failed_attempts(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Return compact summaries of every preserved aborted branch."""
    entries = record.get("failed_attempts")
    if entries:
        return [
            {
                "branch_id": item.get("branch_id"),
                "arm_index": item.get("arm_index"),
                "tactic": item.get("tactic"),
                "goals_before_count": item.get("goals_before_count"),
                "goals_after_count": item.get("goals_after_count"),
                "substantive_step_count": item.get("substantive_step_count"),
                "failure": item.get("failure"),
            }
            for item in entries
            if isinstance(item, dict)
        ]
    return [
        {
            "branch_id": branch.get("branch_id"),
            "arm_index": branch.get("arm_index"),
            "tactic": branch.get("tactic"),
            "goals_before_count": branch.get("goals_before_count"),
            "goals_after_count": branch.get("goals_after_count"),
            "substantive_step_count": branch.get("substantive_step_count"),
            "failure": None,
        }
        for branch in record.get("branches") or []
        if isinstance(branch, dict) and branch.get("outcome") == "aborted"
    ]


def view_failed_attempt(
    record: dict[str, Any],
    branch_id: str | None = None,
) -> dict[str, Any]:
    """Build a readable failed-attempt view from a short or full record.

    ``branch_id`` defaults to the first aborted branch.  Full records include
    every parsed step; short records include the retained compact observations
    plus the branch's goal progression, replay diagnostic, and budget marker.
    """
    failed = list_failed_attempts(record)
    if branch_id is None:
        if not failed:
            raise KeyError("record contains no aborted/failed attempt")
        branch_id = str(failed[0]["branch_id"])
    elif not any(item.get("branch_id") == branch_id for item in failed):
        raise KeyError(f"no aborted branch {branch_id!r} in record")

    branch = _branch_summary(record, branch_id) or {}
    failed_entry = _failed_entry(record, branch_id) or {}

    if isinstance(record.get("steps"), list):
        full_branch = branch
        step_ids = set(full_branch.get("all_step_ids") or [])
        observations = [
            step
            for step in record["steps"]
            if isinstance(step, dict)
            and (step.get("step_id") in step_ids or step.get("branch_id") == branch_id)
        ]
    else:
        observations = [
            step
            for step in record.get("observed_failed_steps") or []
            if isinstance(step, dict) and step.get("branch_id") == branch_id
        ]

    progression = failed_entry.get("goal_progression") or branch.get("goal_progression") or []
    return {
        "schema": "gsb.tactic-failed-attempt-view/v1",
        "sample_id": record.get("sample_id"),
        "theorem": record.get("theorem"),
        "source_file": record.get("source_file"),
        "branch_id": branch_id,
        "branch": failed_entry or branch,
        "goal_progression": progression,
        "observations": observations,
        "failure": failed_entry.get("failure"),
        "replay": failed_entry.get("replay"),
        "omissions": record.get("omissions") or [],
        "truncated": bool(record.get("truncated")),
        "raw_archive": record.get("raw_archive"),
        "api_hint": (
            "In a live TraceReport, call report.get_failed_attempt(branch_id) "
            "for all StepRecord objects and the complete branch archive."
        ),
    }


def format_failed_attempt(view: dict[str, Any]) -> str:
    """Render the viewer result as a short human-readable terminal report."""
    lines = [
        f"Failed attempt {view.get('branch_id')} for {view.get('theorem')}",
        f"Sample: {view.get('sample_id')} ({view.get('source_file')})",
    ]
    branch = view.get("branch") or {}
    if branch.get("tactic"):
        lines.append(f"Tactic: {branch['tactic']}")
    progression = view.get("goal_progression") or []
    if progression:
        lines.append("Goal progression:")
        for item in progression:
            lines.append(
                f"  {item.get('step_id')}: {item.get('goals_before')} -> "
                f"{item.get('goals_after')} [{item.get('effect')}] {item.get('tactic')}"
            )
    failure = view.get("failure") or {}
    if failure.get("message"):
        lines.append("Lean diagnostic:")
        lines.extend(f"  {line}" for line in str(failure["message"]).splitlines()[:8])
    replay = view.get("replay") or {}
    if replay.get("replay_command"):
        lines.append("Standalone replay command is available in view['replay']['replay_command'].")
    observations = view.get("observations") or []
    lines.append(f"Retained observations: {len(observations)}")
    if view.get("truncated"):
        for omission in view.get("omissions") or []:
            lines.append(
                f"Budget omission: {omission.get('omitted_count')} omitted "
                f"(retained {omission.get('retained_count')}, budget {omission.get('budget')})"
            )
    if view.get("raw_archive"):
        lines.append(f"Raw archive: {view['raw_archive']}")
    return "\n".join(lines)
