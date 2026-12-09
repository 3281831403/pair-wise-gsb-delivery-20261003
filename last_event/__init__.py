"""Segmented last-event confirmation for Python rounds and Lean evidence."""

from .lean_bridge import (
    LeanCheckResult,
    LeanVerificationError,
    check_formal_module,
    find_lean_executable,
    render_replay_claim,
    verify_replay_claim,
)
from .ledger import (
    BatchRound,
    LastEventLedger,
    LastEventService,
    LastEventSession,
    SegmentReplay,
)
from .model import (
    ConfirmedLast,
    EventPresence,
    LastEvent,
    NoConfirmedEventError,
    PayloadTypeError,
    Segment,
    SegmentRef,
    BatchClosedError,
)
from .tracker import (
    LastEventTracker,
    fold_segment,
    last_of_events,
    resolve_main_and_tail,
    resolve_segments,
)

__all__ = [
    "BatchClosedError",
    "BatchRound",
    "ConfirmedLast",
    "EventPresence",
    "LastEvent",
    "LastEventLedger",
    "LastEventService",
    "LastEventSession",
    "LastEventTracker",
    "LeanCheckResult",
    "LeanVerificationError",
    "NoConfirmedEventError",
    "PayloadTypeError",
    "Segment",
    "SegmentReplay",
    "SegmentRef",
    "check_formal_module",
    "find_lean_executable",
    "fold_segment",
    "last_of_events",
    "render_replay_claim",
    "resolve_main_and_tail",
    "resolve_segments",
    "verify_replay_claim",
]
