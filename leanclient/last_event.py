"""Re-export the segmented last-event confirmation API.

The implementation lives in the top-level ``last_event`` package so the
domain component remains independent of the Lean LSP client.  This module
provides the same API under the repository's packaged namespace.
"""

from last_event import (
    BatchClosedError,
    BatchRound,
    ConfirmedLast,
    EventPresence,
    LastEvent,
    LastEventLedger,
    LastEventService,
    LastEventSession,
    LastEventTracker,
    LeanCheckResult,
    LeanVerificationError,
    NoConfirmedEventError,
    PayloadTypeError,
    Segment,
    SegmentReplay,
    SegmentRef,
    check_formal_module,
    find_lean_executable,
    fold_segment,
    last_of_events,
    render_replay_claim,
    resolve_main_and_tail,
    resolve_segments,
    verify_replay_claim,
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
