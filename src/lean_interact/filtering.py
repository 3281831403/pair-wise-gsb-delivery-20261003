"""Value-preserving filtering helpers with duplicate-aware provenance."""

from lean_interact.course import (
    Candidate,
    CandidateDecision,
    CandidateVerification,
    FilterSpec,
    FilterResult,
    FilteredList,
    FilteredSequence,
    Submission,
    VerificationResult,
    check_candidate,
    compare_orderings,
    filter_list,
    filter_samples,
    filter_sequence,
    filter_values,
    verify_candidate,
)

__all__ = [
    "Candidate",
    "CandidateDecision",
    "CandidateVerification",
    "FilterSpec",
    "FilterResult",
    "FilteredList",
    "FilteredSequence",
    "Submission",
    "VerificationResult",
    "check_candidate",
    "compare_orderings",
    "filter_list",
    "filter_samples",
    "filter_sequence",
    "filter_values",
    "verify_candidate",
]
