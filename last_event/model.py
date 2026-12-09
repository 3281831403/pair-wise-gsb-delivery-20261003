"""Immutable domain values for segmented last-event confirmation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Generic, Mapping, TypeVar, cast

T = TypeVar("T")
U = TypeVar("U")


class EventPresence(str, Enum):
    """Whether a round contains at least one accepted event."""

    EMPTY = "empty"
    PRESENT = "present"


class LastEventError(RuntimeError):
    """Base class for last-event state errors."""


class NoConfirmedEventError(LastEventError):
    """Raised when a caller asks for a payload from an empty round."""


class BatchClosedError(LastEventError):
    """Raised when a sealed round receives another segment."""


class PayloadTypeError(TypeError):
    """Raised when an event does not match a round's fixed payload type."""


def type_name(payload_type: type[Any] | tuple[type[Any], ...] | None) -> str | None:
    """Return a stable human-readable name for a payload type constraint."""
    if payload_type is None:
        return None
    if isinstance(payload_type, tuple):
        return " | ".join(getattr(item, "__name__", repr(item)) for item in payload_type)
    return getattr(payload_type, "__name__", repr(payload_type))


def check_payload_type(
    event: Any,
    payload_type: type[Any] | tuple[type[Any], ...] | None,
) -> None:
    """Validate one event against the type fixed for a replay round."""
    if payload_type is None:
        return
    if not isinstance(event, payload_type):
        expected = type_name(payload_type)
        actual = type(event).__name__
        raise PayloadTypeError(
            f"event payload has type {actual!r}, but this round requires {expected!r}"
        )


def canonical_json_value(value: Any) -> Any:
    """Convert common payloads to a deterministic JSON-compatible value."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Mapping):
        return {str(key): canonical_json_value(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [canonical_json_value(item) for item in value]
    return {"__python_repr__": repr(value), "__python_type__": type(value).__name__}


def evidence_digest(payload: Mapping[str, Any]) -> str:
    """Return a fixed-size digest of a confirmed result's identity."""
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=repr,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class SegmentRef:
    """Reference to the input segment that determined a result."""

    index: int
    segment_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "segment_id": self.segment_id}


@dataclass(frozen=True, slots=True)
class LastEvent(Generic[T]):
    """The currently confirmable last event for one ordered segment stream.

    Presence is represented explicitly.  In particular, ``value=0`` with
    ``status=EventPresence.PRESENT`` is a valid result and must never be
    collapsed into an empty round by truthiness checks.
    """

    status: EventPresence
    value: T | None = None
    segment_index: int | None = None
    segment_id: str | None = None
    event_index: int | None = None
    global_event_index: int | None = None
    segment_count: int = 0
    event_count: int = 0
    batch_id: str | None = None
    payload_type_name: str | None = None

    @classmethod
    def empty(
        cls,
        *,
        segment_count: int = 0,
        event_count: int = 0,
        batch_id: str | None = None,
        payload_type_name: str | None = None,
    ) -> LastEvent[T]:
        return cls(
            status=EventPresence.EMPTY,
            segment_count=segment_count,
            event_count=event_count,
            batch_id=batch_id,
            payload_type_name=payload_type_name,
        )

    @classmethod
    def found(
        cls,
        value: T,
        *,
        segment_index: int,
        event_index: int,
        global_event_index: int,
        segment_count: int,
        event_count: int,
        segment_id: str | None = None,
        batch_id: str | None = None,
        payload_type_name: str | None = None,
    ) -> LastEvent[T]:
        return cls(
            status=EventPresence.PRESENT,
            value=value,
            segment_index=segment_index,
            segment_id=segment_id,
            event_index=event_index,
            global_event_index=global_event_index,
            segment_count=segment_count,
            event_count=event_count,
            batch_id=batch_id,
            payload_type_name=payload_type_name,
        )

    @property
    def has_event(self) -> bool:
        return self.status is EventPresence.PRESENT

    @property
    def is_empty(self) -> bool:
        return self.status is EventPresence.EMPTY

    @property
    def segment_ref(self) -> SegmentRef | None:
        if self.segment_index is None:
            return None
        return SegmentRef(index=self.segment_index, segment_id=self.segment_id)

    @property
    def last(self) -> T | None:
        """Alias for the winning payload; use ``has_event`` to test presence."""
        return self.value

    @property
    def source(self) -> SegmentRef | None:
        """The input segment that determined the current result."""
        return self.segment_ref

    def require_value(self) -> T:
        """Return the payload, raising a typed error for a genuinely empty round."""
        if not self.has_event:
            raise NoConfirmedEventError(
                f"round {self.batch_id or '<unlabeled>'} has no accepted event"
            )
        return cast(T, self.value)

    def value_or(self, default: U) -> T | U:
        """Return the payload for a present result, otherwise ``default``."""
        return cast(T, self.value) if self.has_event else default

    def with_segment_count(self, segment_count: int) -> LastEvent[T]:
        return replace(self, segment_count=segment_count)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "has_event": self.has_event,
            "value": canonical_json_value(self.value) if self.has_event else None,
            "segment": self.segment_ref.to_dict() if self.segment_ref else None,
            "event_index": self.event_index,
            "global_event_index": self.global_event_index,
            "segment_count": self.segment_count,
            "event_count": self.event_count,
            "batch_id": self.batch_id,
            "payload_type": self.payload_type_name,
        }

    def public_view(self) -> dict[str, Any]:
        """The minimal caller-facing view.

        ``last`` is ``0`` for a valid zero event and ``None`` only when no
        event was accepted.  The explicit ``received`` field prevents clients
        from conflating those two cases.
        """
        return {
            "received": self.has_event,
            "last": canonical_json_value(self.value) if self.has_event else None,
            "source_segment": (
                self.segment_ref.to_dict() if self.segment_ref else None
            ),
        }


@dataclass(frozen=True, slots=True)
class Segment(Generic[T]):
    """One ordered input segment.

    The event iterable is consumed while folding; the tracker does not retain
    all payloads after the winning result has been selected.
    """

    events: Any
    segment_id: str | None = None


@dataclass(frozen=True, slots=True)
class ConfirmedLast(Generic[T]):
    """Immutable evidence for one repeatedly readable confirmed result."""

    result: LastEvent[T]
    confirmation_id: str
    digest: str
    batch_id: str | None = None
    lean_declaration: str | None = None
    lean_checked: bool = False

    @property
    def value(self) -> T | None:
        return self.result.value

    @property
    def last(self) -> T | None:
        return self.result.value

    @property
    def source(self) -> SegmentRef | None:
        return self.result.segment_ref

    @property
    def has_event(self) -> bool:
        return self.result.has_event

    def to_dict(self) -> dict[str, Any]:
        return {
            "confirmation_id": self.confirmation_id,
            "digest": self.digest,
            "batch_id": self.batch_id or self.result.batch_id,
            "result": self.result.to_dict(),
            "lean_declaration": self.lean_declaration,
            "lean_checked": self.lean_checked,
        }


def make_confirmation(result: LastEvent[T]) -> ConfirmedLast[T]:
    """Create deterministic constant-size evidence for a result."""
    identity = {
        "batch_id": result.batch_id,
        "status": result.status.value,
        "value": canonical_json_value(result.value),
        "segment_index": result.segment_index,
        "segment_id": result.segment_id,
        "event_index": result.event_index,
        "global_event_index": result.global_event_index,
        "segment_count": result.segment_count,
        "event_count": result.event_count,
        "payload_type": result.payload_type_name,
    }
    digest = evidence_digest(identity)
    return ConfirmedLast(
        result=result,
        confirmation_id=f"confirmed-{digest[:16]}",
        digest=digest,
        batch_id=result.batch_id,
    )
