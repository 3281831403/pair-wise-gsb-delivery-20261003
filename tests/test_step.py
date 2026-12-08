from __future__ import annotations

import os
import shutil

import pytest

from coq_stepwatch.model import StepStatus
from coq_stepwatch.step import step_file

pytestmark = pytest.mark.skipif(
    shutil.which("coqc") is None, reason="coqc not on PATH"
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_prefix_step_leaves_later_sentences_waiting():
    path = os.path.join(ROOT, "samples", "slow_exercise", "before.v")
    result = step_file(path, up_to=5)
    statuses = [step.status for step in result.steps]
    assert statuses[:6] == [StepStatus.MEASURED] * 6
    assert all(status is StepStatus.WAITING for status in statuses[6:])
    assert result.closed is False


def test_full_step_closes_the_file():
    path = os.path.join(ROOT, "samples", "slow_exercise", "before.v")
    result = step_file(path)
    assert result.closed is True
    assert all(step.status is StepStatus.MEASURED for step in result.steps)


def test_unclosed_step_reports_failure():
    path = os.path.join(ROOT, "samples", "unclosed", "unclosed.v")
    result = step_file(path)
    assert result.closed is False
    assert result.steps[-1].status is StepStatus.FAILED
