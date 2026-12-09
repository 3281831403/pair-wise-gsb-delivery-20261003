"""Data types describing why and where a debug target stopped.

When a target is running, two different actors can make it stop:

- the program itself, for instance because it hit a breakpoint, received a
  signal or exited;
- the person driving the debugger, by explicitly interrupting it.

GDB only reports the resulting ``*stopped`` MI notification, it does not label
it with the actor that caused it. The types in this module keep the observed
stop reason (which always comes from GDB) separate from the attribution (which
is inferred from the ordering of the interrupt and the stop).
"""

from enum import Enum
from typing import Any, Dict, Optional


__all__ = [
    "StopAttribution",
    "StopPoint",
    "WaitOutcome",
]


class StopAttribution(Enum):
    """Who or what made the target reach a StopPoint."""

    # The target stopped on its own before any interrupt was delivered: a
    # breakpoint, a watchpoint, a signal, an exit, ...
    NATURAL = "natural"
    # The target was known to be running when the interrupt was acknowledged,
    # and the stop was observed after that acknowledgement.
    INTERRUPT = "interrupt"
    # The interrupt and a natural stop raced. GDB's stream alone cannot prove
    # which one happened first, so no definitive attribution is claimed.
    UNCERTAIN = "uncertain"


class StopPoint:
    """A single, immutable target stop.

    Each ``*stopped`` MI notification produces exactly one StopPoint.
    Re-reading the state of a stopped target never creates another one, which
    is how the same stop cannot be reported twice.

    Attributes:
        reason: The ``reason`` field of the ``*stopped`` notification
            (``breakpoint-hit``, ``signal-received``, ``exited-normally``,
            ...). It is ``None`` if GDB did not include one.
        thread_id: The thread GDB reported as stopped, or ``None`` if absent.
        frame: The ``frame`` payload of the stop, or ``None``. It contains the
            function, file and line the operator may want to inspect.
        payload: The full, unmodified ``*stopped`` payload.
        record: The full parsed MI record, for advanced callers.
        sequence: Monotonically increasing position of the stop, 0-based.
    """

    def __init__(
        self,
        payload: Dict[str, Any],
        record: Dict[str, Any],
        sequence: int,
    ) -> None:
        self.payload = payload
        self.record = record
        self.sequence = sequence
        self.reason: Optional[str] = payload.get("reason")
        thread_id = payload.get("thread-id")
        self.thread_id: Optional[str] = (
            str(thread_id) if thread_id is not None else None
        )
        frame = payload.get("frame")
        self.frame: Optional[Dict[str, Any]] = (
            frame if isinstance(frame, dict) else None
        )

    @property
    def file(self) -> Optional[str]:
        """Source file the stopped thread is in, if GDB reported one."""
        if self.frame is None:
            return None
        return self.frame.get("fullname") or self.frame.get("file")

    @property
    def line(self) -> Optional[int]:
        """Source line the stopped thread is at, if GDB reported one."""
        if self.frame is None or self.frame.get("line") is None:
            return None
        try:
            return int(self.frame["line"])
        except (TypeError, ValueError):
            return None

    @property
    def function(self) -> Optional[str]:
        """Function the stopped thread is in, if GDB reported one."""
        if self.frame is None:
            return None
        return self.frame.get("func")

    @property
    def is_exit(self) -> bool:
        """Whether the stop represents the inferior exiting."""
        return self.reason in ("exited-normally", "exited")

    def __repr__(self) -> str:
        location = self.function or "?"
        if self.file is not None:
            location = "%s (%s:%s)" % (location, self.file, self.line)
        return "StopPoint(#%d, reason=%r, thread=%r, at=%s)" % (
            self.sequence,
            self.reason,
            self.thread_id,
            location,
        )


class WaitOutcome:
    """Result of waiting for a target to stop.

    Attributes:
        timed_out: ``True`` when the caller's budget elapsed before the target
            stopped. In that case ``stop`` is ``None`` and the target keeps
            running (or is already stopping); the session remains fully usable
            for an immediate status query.
        attribution: How the stop should be credited, or ``None`` on timeout.
        stop: The unique StopPoint reached, or ``None`` on timeout.
        observed_reason: Convenience accessor for the GDB-reported reason of
            the stop. It is still readable on an uncertain attribution.
        interrupt_sent: Whether an interrupt was actually requested during the
            wait.
    """

    def __init__(
        self,
        timed_out: bool,
        attribution: Optional[StopAttribution],
        stop: Optional[StopPoint],
        interrupt_sent: bool,
    ) -> None:
        self.timed_out = timed_out
        self.attribution = attribution
        self.stop = stop
        self.interrupt_sent = interrupt_sent

    @property
    def observed_reason(self) -> Optional[str]:
        """The reason GDB itself reported, regardless of attribution."""
        if self.stop is None:
            return None
        return self.stop.reason

    @property
    def stopped(self) -> bool:
        """Whether the wait ended on an actual stop."""
        return self.stop is not None

    def __repr__(self) -> str:
        if self.timed_out:
            detail = "timed out"
        elif self.attribution is not None:
            detail = "%s %s" % (self.attribution.value, self.stop)
        else:
            detail = str(self.stop)
        return "WaitOutcome(%s)" % detail
