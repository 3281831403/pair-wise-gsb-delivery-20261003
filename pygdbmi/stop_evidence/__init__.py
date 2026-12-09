"""Read-only, provenance-aware evidence collection from GDB stop events.

This package never writes to the inferior or alters its sampling flow.  Every
captured value is bound to the concrete stop during which its read actually
completed, so values originating from different stops can never be merged into
one record even when addresses, symbols or values coincide.
"""

from pygdbmi.stop_evidence.coordinator import StopCoordinator
from pygdbmi.stop_evidence.journal import HistoryJournal
from pygdbmi.stop_evidence.models import (
    EvidenceStatus,
    FieldRead,
    ReadFragment,
    ReadOnlyViolation,
    StopEvidence,
    StopState,
)
from pygdbmi.stop_evidence.report import build_report, render_text_report
from pygdbmi.stop_evidence.session import ReadOnlyGdbSession

__all__ = [
    "EvidenceStatus",
    "FieldRead",
    "HistoryJournal",
    "build_report",
    "ReadFragment",
    "ReadOnlyGdbSession",
    "ReadOnlyViolation",
    "render_text_report",
    "StopCoordinator",
    "StopEvidence",
    "StopState",
]
