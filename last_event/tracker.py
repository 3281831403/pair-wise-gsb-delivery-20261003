"""Ordered folding of event segments into one confirmed last result."""

from __future__ import annotations

from threading import RLock
from typing import Any, Generic, Iterable, TypeVar

from .model import (
    BatchClosedError,
    ConfirmedLast,
    LastEvent,
    Segment,
    check_payload_type,
    make_confirmation,
    type_name,
)

T = TypeVar("T")


def fold_segment(
    state: LastEvent[T],
    events: Iterable[T],
    segment_index: int,
    segment_id: str | None = None,
    payload_type: type[Any] | tuple[type[Any], ...] | None = None,
) -> LastEvent[T]:
    """Fold one segment into a prefix state without retaining its payloads."""

    current = state
    local_index = 0
    for event in events:
        check_payload_type(event, payload_type)
        current = LastEvent.found(
            event,
            segment_index=segment_index,
            event_index=local_index,
            global_event_index=current.event_count,
            segment_count=segment_index + 1,
            event_count=current.event_count + 1,
            segment_id=segment_id,
            batch_id=current.batch_id,
            payload_type_name=current.payload_type_name or type_name(payload_type),
        )
        local_index += 1
    return current.with_segment_count(segment_index + 1)


def _segment_parts(
    segment: Segment[T] | Iterable[T],
    default_segment_id: str | None = None,
) -> tuple[Iterable[T], str | None]:
    if isinstance(segment, Segment):
        return segment.events, segment.segment_id or default_segment_id
    return segment, default_segment_id


def resolve_segments(
    segments: Iterable[Segment[T] | Iterable[T]],
    *,
    payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    batch_id: str | None = None,
) -> LastEvent[T]:
    """Resolve an arbitrary number of ordered segments.

    Empty segments are folded as no-ops for the winning payload, while their
    segment count is still advanced.  Thus trailing empty segments do not hide
    an earlier valid zero or any other final value.
    """

    state: LastEvent[T] = LastEvent.empty(
        batch_id=batch_id,
        payload_type_name=type_name(payload_type),
    )
    for segment_index, segment in enumerate(segments):
        events, segment_id = _segment_parts(segment)
        state = fold_segment(
            state,
            events,
            segment_index,
            segment_id=segment_id,
            payload_type=payload_type,
        )
    return state


def last_of_events(
    events: Iterable[T],
    *,
    payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    batch_id: str | None = None,
    segment_id: str | None = "events",
) -> LastEvent[T]:
    """Resolve one complete batch represented as a single segment."""
    state: LastEvent[T] = LastEvent.empty(
        batch_id=batch_id,
        payload_type_name=type_name(payload_type),
    )
    return fold_segment(
        state,
        events,
        0,
        segment_id=segment_id,
        payload_type=payload_type,
    )


def resolve_main_and_tail(
    main: Segment[T] | Iterable[T],
    tail: Segment[T] | Iterable[T],
    *,
    payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    batch_id: str | None = None,
    main_segment_id: str = "main",
    tail_segment_id: str = "tail",
) -> LastEvent[T]:
    """Resolve the canonical main-record plus tail-supplement split."""
    main_events, main_id = _segment_parts(main, main_segment_id)
    tail_events, tail_id = _segment_parts(tail, tail_segment_id)
    return resolve_segments(
        [
            Segment(main_events, segment_id=main_id),
            Segment(tail_events, segment_id=tail_id),
        ],
        payload_type=payload_type,
        batch_id=batch_id,
    )


class LastEventTracker(Generic[T]):
    """Mutable ordered round with explicit empty/present confirmation."""

    def __init__(
        self,
        *,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
        batch_id: str | None = None,
    ) -> None:
        self._payload_type = payload_type
        self._payload_type_name = type_name(payload_type)
        self._batch_id = batch_id
        self._lock = RLock()
        self._state: LastEvent[T] = LastEvent.empty(
            batch_id=batch_id,
            payload_type_name=self._payload_type_name,
        )
        self._confirmation: ConfirmedLast[T] | None = None
        self._sealed = False

    @classmethod
    def from_segments(
        cls,
        segments: Iterable[Segment[T] | Iterable[T]],
        *,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
        batch_id: str | None = None,
    ) -> LastEventTracker[T]:
        tracker = cls(payload_type=payload_type, batch_id=batch_id)
        tracker.add_segments(segments)
        return tracker

    @property
    def payload_type(self) -> type[Any] | tuple[type[Any], ...] | None:
        return self._payload_type

    @property
    def batch_id(self) -> str | None:
        return self._batch_id

    @property
    def sealed(self) -> bool:
        return self._sealed

    def snapshot(self) -> LastEvent[T]:
        """Return the immutable result for all segments processed so far."""
        return self._state

    @property
    def result(self) -> LastEvent[T]:
        return self._state

    def add_segment(
        self,
        events: Segment[T] | Iterable[T] | None = None,
        segment_id: str | None = None,
        *,
        segment: Segment[T] | None = None,
    ) -> LastEvent[T]:
        """Append one ordered segment and return the updated result."""
        if segment is not None:
            if events is not None:
                raise TypeError("pass either Segment(...) or an event iterable")
            source: Iterable[T] = segment.events
            resolved_id = segment_id if segment_id is not None else segment.segment_id
        elif isinstance(events, Segment):
            source = events.events
            resolved_id = segment_id if segment_id is not None else events.segment_id
        elif events is not None:
            source = events
            resolved_id = segment_id
        else:
            raise TypeError("add_segment requires an event iterable or Segment")

        with self._lock:
            if self._sealed:
                raise BatchClosedError(f"round {self._batch_id or '<unlabeled>'} is sealed")
            segment_index = self._state.segment_count
            self._state = fold_segment(
                self._state,
                source,
                segment_index,
                segment_id=resolved_id,
                payload_type=self._payload_type,
            )
            self._confirmation = None
            return self._state

    def add_main(
        self,
        events: Iterable[T] | Segment[T],
        record_id: str = "main",
    ) -> LastEvent[T]:
        return self.add_segment(events, segment_id=record_id)

    def add_tail(
        self,
        events: Iterable[T] | Segment[T],
        report_id: str = "tail",
    ) -> LastEvent[T]:
        return self.add_segment(events, segment_id=report_id)

    def add_segments(
        self,
        segments: Iterable[Segment[T] | Iterable[T]],
    ) -> LastEvent[T]:
        for item in segments:
            self.add_segment(item)
        return self._state

    def replay(
        self,
        segments: Iterable[Segment[T] | Iterable[T]],
    ) -> LastEvent[T]:
        """Replay segments in order on this round's fixed payload type."""
        return self.add_segments(segments)

    def confirm(self) -> ConfirmedLast[T]:
        """Return a cached immutable confirmation for the current result."""
        with self._lock:
            if self._confirmation is not None and self._confirmation.result == self._state:
                return self._confirmation
            self._confirmation = make_confirmation(self._state)
            return self._confirmation

    def read_confirmed(self) -> ConfirmedLast[T]:
        """Read the current confirmed result without consuming the round."""
        return self.confirm()

    @property
    def confirmed(self) -> ConfirmedLast[T] | None:
        return self._confirmation

    def finish(self) -> ConfirmedLast[T]:
        """Confirm the final result and seal this round against later writes."""
        confirmation = self.confirm()
        with self._lock:
            self._sealed = True
        return confirmation

    def reset(self) -> None:
        """Clear this round while retaining its payload-type constraint."""
        with self._lock:
            self._state = LastEvent.empty(
                batch_id=self._batch_id,
                payload_type_name=self._payload_type_name,
            )
            self._confirmation = None
            self._sealed = False
