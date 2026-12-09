"""Batch checking of named Coq proof candidates."""

from .checker import Candidate, CandidateResult, MessageTable, Verdict, \
    check_candidates, evaluate_fragments, read_report, run_compiler, \
    run_driver, write_report

__all__ = [
    "Candidate", "CandidateResult", "MessageTable", "Verdict",
    "check_candidates", "evaluate_fragments", "read_report",
    "run_compiler", "run_driver", "write_report",
]
