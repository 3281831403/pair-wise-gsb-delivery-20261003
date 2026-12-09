"""Session-scoped ownership for batch reads and segment replays."""

from __future__ import annotations

from threading import RLock
from typing import Any, Generic, Iterable, TypeVar
from uuid import uuid4

from .model import (
    BatchClosedError,
    ConfirmedLast,
    LastEvent,
    PayloadTypeError,
    Segment,
)
from .tracker import LastEventTracker

T = TypeVar("T")


class BatchRound(LastEventTracker[T]):
    """A tracker owned by one named accepted batch."""


class SegmentReplay(Generic[T]):
    """An independent ordered replay with its own cursor and result."""

    def __init__(
        self,
        segments: Iterable[Segment[T] | Iterable[T]] | None = None,
        *,
        replay_id: str | None = None,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> None:
        self.replay_id = replay_id or f"replay-{uuid4().hex[:12]}"
        self._tracker = LastEventTracker[T](
            payload_type=payload_type,
            batch_id=self.replay_id,
        )
        if segments is not None:
            self.run(segments)

    @property
    def tracker(self) -> LastEventTracker[T]:
        return self._tracker

    @property
    def result(self) -> LastEvent[T]:
        return self._tracker.snapshot()

    def run(
        self,
        segments: Iterable[Segment[T] | Iterable[T]],
    ) -> LastEvent[T]:
        return self._tracker.replay(segments)

    def confirm(self) -> ConfirmedLast[T]:
        return self._tracker.confirm()

    def read_confirmed(self) -> ConfirmedLast[T]:
        return self._tracker.read_confirmed()

    def finish(self) -> ConfirmedLast[T]:
        return self._tracker.finish()


class LastEventLedger:
    """Owns batch rounds and replay rounds separately.

    A batch read addresses a named batch.  A segment replay has its own replay
    identity and cursor.  Interleaving the two patterns therefore cannot move
    another call's last-event state.
    """

    def __init__(self, *, session_id: str | None = None) -> None:
        self.session_id = session_id or f"ledger-{uuid4().hex[:12]}"
        self._lock = RLock()
        self._batches: dict[str, LastEventTracker[Any]] = {}
        self._replays: dict[str, SegmentReplay[Any]] = {}

    def begin_batch(
        self,
        batch_id: str,
        *,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> LastEventTracker[Any]:
        with self._lock:
            existing = self._batches.get(batch_id)
            if existing is not None:
                if (
                    payload_type is not None
                    and existing.payload_type is not None
                    and existing.payload_type != payload_type
                ):
                    raise PayloadTypeError(
                        f"batch {batch_id!r} already uses payload type "
                        f"{existing.payload_type!r}; this round requires {payload_type!r}"
                    )
                return existing
            tracker = LastEventTracker[Any](
                payload_type=payload_type,
                batch_id=batch_id,
            )
            self._batches[batch_id] = tracker
            return tracker

    def get_batch(self, batch_id: str) -> LastEventTracker[Any]:
        with self._lock:
            try:
                return self._batches[batch_id]
            except KeyError:
                raise KeyError(f"unknown batch id: {batch_id!r}") from None

    def record_segment(
        self,
        batch_id: str,
        events: Segment[Any] | Iterable[Any] | None = None,
        segment_id: str | None = None,
        *,
        segment: Segment[Any] | None = None,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> LastEvent[Any]:
        tracker = self.begin_batch(batch_id, payload_type=payload_type)
        return tracker.add_segment(events, segment_id, segment=segment)

    def record_main(
        self,
        batch_id: str,
        events: Segment[Any] | Iterable[Any],
        record_id: str = "main",
        *,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> LastEvent[Any]:
        tracker = self.begin_batch(batch_id, payload_type=payload_type)
        return tracker.add_main(events, record_id=record_id)

    def record_tail(
        self,
        batch_id: str,
        events: Segment[Any] | Iterable[Any],
        report_id: str = "tail",
        *,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> LastEvent[Any]:
        tracker = self.begin_batch(batch_id, payload_type=payload_type)
        return tracker.add_tail(events, report_id=report_id)

    def read_batch(self, batch_id: str) -> LastEvent[Any]:
        return self.get_batch(batch_id).snapshot()

    def confirm_batch(self, batch_id: str) -> ConfirmedLast[Any]:
        return self.get_batch(batch_id).confirm()

    def read_confirmed_batch(self, batch_id: str) -> ConfirmedLast[Any]:
        return self.get_batch(batch_id).read_confirmed()

    def get_confirmed_batch(self, batch_id: str) -> ConfirmedLast[Any] | None:
        return self.get_batch(batch_id).confirmed

    def start_replay(
        self,
        replay_id: str | None = None,
        *,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> SegmentReplay[Any]:
        replay = SegmentReplay(replay_id=replay_id, payload_type=payload_type)
        with self._lock:
            self._replays[replay.replay_id] = replay
        return replay

    def run_replay(
        self,
        segments: Iterable[Segment[Any] | Iterable[Any]],
        *,
        replay_id: str | None = None,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> SegmentReplay[Any]:
        if replay_id is None:
            replay = SegmentReplay(segments, payload_type=payload_type)
            with self._lock:
                self._replays[replay.replay_id] = replay
            return replay

        with self._lock:
            replay = self._replays.get(replay_id)
            if replay is None:
                replay = SegmentReplay(
                    segments,
                    replay_id=replay_id,
                    payload_type=payload_type,
                )
                self._replays[replay_id] = replay
            else:
                replay.run(segments)
            return replay

    def get_replay(self, replay_id: str) -> SegmentReplay[Any]:
        with self._lock:
            try:
                return self._replays[replay_id]
            except KeyError:
                raise KeyError(f"unknown replay id: {replay_id!r}") from None

    def read_replay(self, replay_id: str) -> LastEvent[Any]:
        return self.get_replay(replay_id).result

    def confirm_replay(self, replay_id: str) -> ConfirmedLast[Any]:
        return self.get_replay(replay_id).confirm()

    @property
    def batch_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._batches)

    @property
    def replay_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._replays)


class LastEventSession:
    """A long-lived ownership boundary that can serve many active batches."""

    def __init__(self, session_id: str | None = None) -> None:
        self.session_id = session_id or f"session-{uuid4().hex[:12]}"
        self.ledger = LastEventLedger(session_id=self.session_id)
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def begin_batch(
        self,
        batch_id: str,
        *,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> LastEventTracker[Any]:
        self._ensure_open()
        return self.ledger.begin_batch(batch_id, payload_type=payload_type)

    def record_segment(
        self,
        batch_id: str,
        events: Segment[Any] | Iterable[Any] | None = None,
        segment_id: str | None = None,
        *,
        segment: Segment[Any] | None = None,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> LastEvent[Any]:
        self._ensure_open()
        return self.ledger.record_segment(
            batch_id,
            events,
            segment_id,
            segment=segment,
            payload_type=payload_type,
        )

    def record_main(
        self,
        batch_id: str,
        events: Segment[Any] | Iterable[Any],
        record_id: str = "main",
        *,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> LastEvent[Any]:
        self._ensure_open()
        return self.ledger.record_main(
            batch_id,
            events,
            record_id=record_id,
            payload_type=payload_type,
        )

    def record_tail(
        self,
        batch_id: str,
        events: Segment[Any] | Iterable[Any],
        report_id: str = "tail",
        *,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> LastEvent[Any]:
        self._ensure_open()
        return self.ledger.record_tail(
            batch_id,
            events,
            report_id=report_id,
            payload_type=payload_type,
        )

    def read_batch(self, batch_id: str) -> LastEvent[Any]:
        return self.ledger.read_batch(batch_id)

    def confirm_batch(self, batch_id: str) -> ConfirmedLast[Any]:
        return self.ledger.confirm_batch(batch_id)

    def read_confirmed_batch(self, batch_id: str) -> ConfirmedLast[Any]:
        return self.ledger.read_confirmed_batch(batch_id)

    def run_replay(
        self,
        segments: Iterable[Segment[Any] | Iterable[Any]],
        *,
        replay_id: str | None = None,
        payload_type: type[Any] | tuple[type[Any], ...] | None = None,
    ) -> SegmentReplay[Any]:
        self._ensure_open()
        return self.ledger.run_replay(
            segments,
            replay_id=replay_id,
            payload_type=payload_type,
        )

    def read_replay(self, replay_id: str) -> LastEvent[Any]:
        return self.ledger.read_replay(replay_id)

    def _ensure_open(self) -> None:
        if self._closed:
            raise BatchClosedError(f"session {self.session_id!r} is closed")

    def close(self) -> None:
        self._closed = True

    def __enter__(self) -> LastEventSession:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()


class LastEventService:
    """Registry for multiple independent long-lived sessions."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._sessions: dict[str, LastEventSession] = {}

    def open_session(self, session_id: str | None = None) -> LastEventSession:
        with self._lock:
            if session_id is not None and session_id in self._sessions:
                return self._sessions[session_id]
            session = LastEventSession(session_id=session_id)
            self._sessions[session.session_id] = session
            return session

    def get_session(self, session_id: str) -> LastEventSession:
        with self._lock:
            try:
                return self._sessions[session_id]
            except KeyError:
                raise KeyError(f"unknown session id: {session_id!r}") from None

    def close_session(self, session_id: str) -> None:
        with self._lock:
            self.get_session(session_id).close()

    @property
    def session_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._sessions)

    def __enter__(self) -> LastEventService:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        with self._lock:
            for session in self._sessions.values():
                session.close()
