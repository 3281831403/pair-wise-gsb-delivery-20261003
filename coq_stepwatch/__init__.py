"""Per-command timing and diagnostics for Coq proof exercises.

The package measures wall/CPU time at the same sentence boundaries that
``coqc -time`` reports, keeps goal text bounded, and distinguishes measured,
waiting and missing steps.
"""

from .model import StepKind, StepStatus, StepRecord, RunResult
from .splitter import Sentence, split_sentences
from .coqc_backend import measure_file
from .step import step_file

__all__ = [
    "StepKind",
    "StepStatus",
    "StepRecord",
    "RunResult",
    "Sentence",
    "split_sentences",
    "measure_file",
    "step_file",
]
