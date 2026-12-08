"""tracekit - branch-aware Lean tactic trace records for rollback proofs.

This package analyzes the InfoTree / tactic observations returned by the
LeanInteract REPL for short equivalence proofs that use a combinator such as
`first`. It separates steps that genuinely advance the committed proof branch
from observations that only occurred inside rolled-back attempts, handles
macro-generated steps without independent positions, supports a trace budget
with explicit omission markers, and resolves same-named auxiliary facts to the
declaration that actually participates in the final proof.

The tracing layer is opt-in: `LeanTraceRunner.goal_only` uses the original
goal/validity entry point with no InfoTree options.
"""

from .analyzer import (
    BatchTraceReport,
    TraceReport,
    analyze_batch,
    analyze_theorem,
    merge_observations,
)
from .model import (
    BranchRecord,
    OmissionMarker,
    SameNameResolution,
    StepRecord,
    compile_lean_file,
)
from .viewer import format_failed_attempt, list_failed_attempts, view_failed_attempt
from .lean_runner import LeanTraceRunner, DeliveryPaths

__all__ = [
    "BatchTraceReport",
    "TraceReport",
    "BranchRecord",
    "OmissionMarker",
    "SameNameResolution",
    "StepRecord",
    "LeanTraceRunner",
    "DeliveryPaths",
    "view_failed_attempt",
    "list_failed_attempts",
    "format_failed_attempt",
    "analyze_batch",
    "analyze_theorem",
    "merge_observations",
    "compile_lean_file",
]
