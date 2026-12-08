"""End-to-end checks against the real ``coqc`` binary.

Skipped automatically when Coq is not on PATH.  The Coq samples take roughly
one second each, so this module is marked as an integration test.
"""

from __future__ import annotations

import os
import shutil

import pytest

from coq_stepwatch.coqc_backend import dominant_step, measure_file
from coq_stepwatch.memory import truncate_text
from coq_stepwatch.model import StepKind, StepStatus

pytestmark = pytest.mark.skipif(
    shutil.which("coqc") is None, reason="coqc not on PATH"
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_slow_exercise_attributes_costs_per_sentence():
    result = measure_file(os.path.join(ROOT, "samples", "slow_exercise", "before.v"))
    assert result.closed is True
    by_kind = {}
    for step in result.steps:
        by_kind.setdefault(step.kind, []).append(step)

    tactics = {step.declaration: step for step in by_kind[StepKind.TACTIC]}
    slow = tactics["vm_compute."]
    assert slow.status is StepStatus.MEASURED
    assert slow.wall_s is not None and slow.wall_s >= 0.2

    controls = [
        step
        for step in result.steps
        if step.declaration in ("reflexivity.", "easy.")
    ]
    assert all(step.wall_s is not None and step.wall_s < 0.05 for step in controls)

    init = next(
        step for step in result.steps if step.declaration.startswith("Definition warm_pipeline")
    )
    assert init.wall_s is not None
    tiny_lemma = next(
        step for step in result.steps if step.declaration.startswith("Lemma control_easy")
    )
    assert (tiny_lemma.wall_s or 0) < init.wall_s

    top = dominant_step(result)
    assert top is not None
    assert top.kind in (StepKind.TACTIC, StepKind.QED)


def test_unclosed_proof_is_failed_not_silent_success():
    result = measure_file(os.path.join(ROOT, "samples", "unclosed", "unclosed.v"))
    assert result.closed is False
    assert result.returncode != 0
    assert result.steps[-1].status is StepStatus.FAILED
    assert "never closed" in (result.steps[-1].message or "")


def test_stored_goal_text_is_bounded_even_for_selected_report():
    result = measure_file(os.path.join(ROOT, "samples", "slow_exercise", "before.v"))
    limit = 40
    selected = [step for step in result.steps if step.kind is StepKind.TACTIC]
    rendered = [truncate_text(step.text, limit) for step in selected]
    assert rendered
    assert all(len(item) <= limit for item in rendered)
