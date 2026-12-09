"""Explain the real conclusion of a small type-class resolution derivation.

The exercise tooling answers a narrow question: given an indexed type-class
goal (for example ``Solve 4`` where ``Solve`` is one type constructor applied
to different indices), which *closed* evidence actually proves the goal, and if
no closed evidence exists, what precisely went wrong?

The module deliberately keeps the resolution engine in pure Python
(:mod:`leanclient.exercise.engine`) so that candidate graphs, local scopes and
budget bookkeeping can be unit-tested without a running language server, while
:mod:`leanclient.exercise.verify` hands any genuinely closed evidence back to a
real ``lean`` process for independent confirmation.
"""

from .engine import (
    GoalKey,
    InstanceCandidate,
    DependencyEdge,
    ResolutionBudget,
    ResolutionStatus,
    ResolvedEvidence,
    Resolver,
)
from .rounds import ExerciseRound, StepResult
from .verify import LeanVerificationError, LeanVerifier, VerificationResult

__all__ = [
    "DependencyEdge",
    "ExerciseRound",
    "GoalKey",
    "InstanceCandidate",
    "LeanVerificationError",
    "LeanVerifier",
    "ResolutionBudget",
    "ResolutionStatus",
    "ResolvedEvidence",
    "Resolver",
    "StepResult",
    "VerificationResult",
]
