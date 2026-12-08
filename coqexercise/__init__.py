"""Coq Exercise Lab — classify Coq teaching commands with real Coq evidence.

The package drives one long-lived ``coqtop`` process per exercise lab and
classifies every teaching command as one of:

* ``progress``        — 实际推进: the real goal/local context changed;
* ``check``           — 只是检查: read-only query or accepted no-op;
* ``expected_failure``— 预期失败: a marked negative check fails as expected;
* ``failure``         — 正常失败: an unmarked command fails;
* ``unexpected_success`` — 期望失败却成功: the check is rejected and rolled back.

Commands that only appear inside Coq comments or string literals are never
executed; :mod:`coqexercise.lexer` separates them from real sentences.
"""

from .session import CoqSession, ExecResult
from .coqparse import GoalState, Goal, parse_goals, states_equal, contains_hypothesis
from .lexer import CoqSource, Sentence, Mention, split_sentences, scan_source
from .classify import (
    Label,
    EXPECT_AUTO,
    EXPECT_FAIL,
    EXPECT_OK,
    StepSpec,
    StepRecord,
    ScenarioSpec,
    ScenarioReport,
    ExerciseRunner,
    ExerciseLab,
    load_scenario,
    run_scenario_file,
)
from .verify import VerificationResult, run_verification  # noqa: F401

__version__ = "0.1.0"

__all__ = [
    "CoqSession",
    "ExecResult",
    "GoalState",
    "Goal",
    "parse_goals",
    "states_equal",
    "contains_hypothesis",
    "CoqSource",
    "Sentence",
    "Mention",
    "split_sentences",
    "scan_source",
    "Label",
    "EXPECT_AUTO",
    "EXPECT_FAIL",
    "EXPECT_OK",
    "StepSpec",
    "StepRecord",
    "ScenarioSpec",
    "ScenarioReport",
    "ExerciseRunner",
    "ExerciseLab",
    "load_scenario",
    "run_scenario_file",
    "VerificationResult",
    "run_verification",
    "__version__",
]
