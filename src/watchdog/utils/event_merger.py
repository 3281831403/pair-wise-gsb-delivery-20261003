""":module: watchdog.utils.event_merger
:synopsis: Merge backend and scan evidence for the same file-system change.

When a directory move is reported, observer backends often scan the destination
tree and synthesize a move event for every child. The backend may report one of
those children again a moment later. The same path can also be replaced by a
different entry before that notification arrives, which must remain a separate,
later change.

``EventMerger`` keeps scan-sourced moves in a bounded window. A backend event
is merged with one of them only when both describe the same entry generation
(inode, device, entry type, and birth time where available). Unconfirmed scan
events are still emitted when the window expires, so a missing notification
cannot stall the observer.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from watchdog.events import (
    EventGeneration,
    EventSource,
    FileCreatedEvent,
    FileSystemEvent,
    FileSystemMovedEvent,
    _coerce_source,
    _normalize_sources,
    _same_generation,
    _trusted_generation,
    add_event_source,
    annotate_event,
    entry_generation,
)

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)


def _normalized_path(path: bytes | str | None) -> str:
    if not path:
        return ""
    return os.path.normcase(os.path.normpath(os.fsdecode(path)))


def _event_dest(event: FileSystemEvent) -> str:
    return _normalized_path(getattr(event, "dest_path", "") or event.src_path)


def _event_src(event: FileSystemEvent) -> str:
    return _normalized_path(event.src_path)


@dataclass(frozen=True)
class EventMergeDiagnostic:
    """One provenance decision made by :class:`EventMerger`."""

    event: FileSystemEvent
    sources: tuple[EventSource | str, ...] = ()
    parent: FileSystemEvent | None = None
    suppressed: FileSystemEvent | None = None
    reason: str = ""
    source_confirmed: bool = True

    @property
    def first_event(self) -> FileSystemEvent:
        """The event that was emitted (or would have been emitted)."""
        return self.event

    @property
    def parent_event(self) -> FileSystemEvent | None:
        """The parent item that caused the synthetic event, if any."""
        return self.parent

    @property
    def parent_path(self) -> bytes | str | None:
        return self.parent.src_path if self.parent is not None else None

    @property
    def suppressed_event(self) -> FileSystemEvent | None:
        """The duplicate that was not emitted, if any."""
        return self.suppressed

    @property
    def source_unconfirmed(self) -> bool:
        return not self.source_confirmed

    def as_dict(self) -> dict[str, object]:
        return {
            "event": self.event,
            "sources": self.sources,
            "parent": self.parent,
            "suppressed": self.suppressed,
            "reason": self.reason,
            "source_confirmed": self.source_confirmed,
        }

    def __getitem__(self, key: str) -> object:
        return getattr(self, key)

    def get(self, key: str, default: object = None) -> object:
        return getattr(self, key, default)


@dataclass
class _Pending:
    event: FileSystemEvent
    deadline: float
    generation: object | None


@dataclass
class _Recent:
    event: FileSystemEvent
    deadline: float
    generation: object | None


class EventMerger:
    """Coalesce scan-discovered moves with their backend confirmations.

    :param window:
        How long a scan event waits for backend evidence. When the window
        expires the event is emitted anyway.
    :param clock:
        Clock used for the window; injectable so tests do not depend on platform
        callback timing.
    :param stat:
        Stat function used to capture entry generations when an event does not
        already carry one.
    :param old_tree:
        Trusted tree captured before the change. Scan events whose source is
        absent from it are marked ``source_confirmed=False``.
    """

    def __init__(
        self,
        window: float | None = 0.5,
        *,
        delay: float | None = None,
        merge_window: float | None = None,
        source_window: float | None = None,
        event_window: float | None = None,
        timeout: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        stat: Callable[[bytes | str], os.stat_result] = os.stat,
        old_tree: object | None = None,
        trusted_tree: object | None = None,
        trusted_snapshot: object | None = None,
    ) -> None:
        selected = next(
            (
                value
                for value in (delay, merge_window, source_window, event_window, timeout, window)
                if value is not None
            ),
            0.0,
        )
        self.window = max(0.0, float(selected))
        self.delay = self.window
        self.clock = clock
        self.stat = stat
        self.old_tree = old_tree if old_tree is not None else trusted_tree
        if self.old_tree is None:
            self.old_tree = trusted_snapshot
        self._lock = threading.RLock()
        self._pending: list[_Pending] = []
        self._recent: list[_Recent] = []
        self._diagnostics: list[EventMergeDiagnostic] = []
        self._diagnostic_index: dict[int, int] = {}
        self._closed = False

    # Aliases keep the window easy to find for callers that used another name.
    @property
    def merge_window(self) -> float:
        return self.window

    @property
    def source_window(self) -> float:
        return self.window

    @property
    def timeout(self) -> float:
        return self.window

    def _now(self, now: float | None) -> float:
        return self.clock() if now is None else now

    def _generation_for(self, event: FileSystemEvent) -> object | None:
        generation = getattr(event, "generation", None)
        if generation is not None:
            return generation
        dest = getattr(event, "dest_path", "") or event.src_path
        generation = entry_generation(dest, stat=self.stat)
        if generation is None and event.src_path:
            generation = entry_generation(event.src_path, stat=self.stat)
        if generation is not None:
            event.generation = generation
        return generation

    @staticmethod
    def _is_scan_source(source: EventSource | str | None) -> bool:
        return _coerce_source(source) in (
            EventSource.SCAN,
            EventSource.SYNTHETIC,
            EventSource.UNCONFIRMED,
            EventSource.UNCONFIRMED_SCAN,
        )

    @staticmethod
    def _is_scan_candidate(event: FileSystemEvent, source: EventSource | str | None) -> bool:
        return (
            bool(event.is_synthetic)
            and EventMerger._is_scan_source(source)
            and isinstance(event, FileSystemMovedEvent)
            and bool(event.src_path)
            and bool(event.dest_path)
        )

    @staticmethod
    def _backend_candidate(event: FileSystemEvent, source: EventSource | str | None) -> bool:
        return not EventMerger._is_scan_source(source) and isinstance(
            event, (FileSystemMovedEvent, FileCreatedEvent)
        )

    @staticmethod
    def _same_item(
        left: FileSystemEvent,
        left_generation: object | None,
        right: FileSystemEvent,
        right_generation: object | None,
    ) -> bool:
        if _event_dest(left) != _event_dest(right):
            return False
        left_src = _event_src(left)
        right_src = _event_src(right)
        source_differs = bool(left_src and right_src and left_src != right_src)
        created_event = isinstance(left, FileCreatedEvent) or isinstance(right, FileCreatedEvent)
        if source_differs and not created_event:
            return False
        if left_generation is not None and right_generation is not None:
            return _same_generation(left_generation, right_generation)
        # If either side has no identity, an exact source/destination match is
        # the only evidence available. A replacement normally arrives through a
        # different source path, so it stays separate.
        return (not source_differs or created_event) and _event_dest(left) == _event_dest(right)

    @staticmethod
    def _merge_into(target: FileSystemEvent, other: FileSystemEvent) -> None:
        for source in getattr(other, "sources", ()):
            add_event_source(target, source)
        if getattr(other, "source", None) is not None:
            add_event_source(target, other.source)
        if other is not None:
            target.merged_from = (*getattr(target, "merged_from", ()), other)
        if getattr(other, "parent", None) is not None and getattr(target, "parent", None) is None:
            target.parent = other.parent
        if (
            getattr(target, "source", None) == EventSource.SCAN
            and getattr(other, "source", None) == EventSource.BACKEND
            and isinstance(other, FileSystemMovedEvent)
            and _event_src(other) == _event_src(target)
        ):
            target.source_confirmed = True

    def _record(
        self,
        event: FileSystemEvent,
        reason: str,
        *,
        suppressed: FileSystemEvent | None = None,
    ) -> None:
        parent = getattr(event, "parent", None)
        if parent is None and suppressed is not None:
            parent = getattr(suppressed, "parent", None)
        diagnostic = EventMergeDiagnostic(
            event=event,
            sources=_normalize_sources(getattr(event, "sources", ())),
            parent=parent,
            suppressed=suppressed,
            reason=reason,
            source_confirmed=bool(getattr(event, "source_confirmed", True)),
        )
        index = self._diagnostic_index.get(id(event))
        if index is None:
            self._diagnostic_index[id(event)] = len(self._diagnostics)
            self._diagnostics.append(diagnostic)
        else:
            self._diagnostics[index] = diagnostic
        logger.debug(
            "event merge (%s): sources=%s parent=%r suppressed=%r",
            reason,
            diagnostic.sources,
            parent,
            suppressed,
        )

    def _expire_locked(self, now: float, *, inclusive: bool = False) -> list[FileSystemEvent]:
        ready: list[FileSystemEvent] = []
        for pending in list(self._pending):
            expired = pending.deadline <= now if inclusive else pending.deadline < now
            if expired:
                self._pending.remove(pending)
                self._record(pending.event, "window_expired")
                ready.append(pending.event)
        self._recent = [recent for recent in self._recent if recent.deadline > now]
        return ready

    def _find_pending(self, event: FileSystemEvent, generation: object | None) -> _Pending | None:
        for pending in self._pending:
            pending_generation = pending.generation
            if self._same_item(pending.event, pending_generation, event, generation):
                return pending
        return None

    def _find_recent(self, event: FileSystemEvent, generation: object | None) -> _Recent | None:
        for recent in self._recent:
            if self._same_item(recent.event, recent.generation, event, generation):
                return recent
        return None

    def feed(
        self,
        event: FileSystemEvent,
        *,
        source: EventSource | str | None = None,
        parent: FileSystemEvent | None = None,
        now: float | None = None,
    ) -> list[FileSystemEvent]:
        """Add one event and return the events that are ready to emit."""
        with self._lock:
            if self._closed:
                return [event]
            timestamp = self._now(now)
            ready = self._expire_locked(timestamp)

            if source is None:
                source = getattr(event, "source", None)
            if source is None:
                source = EventSource.SYNTHETIC if event.is_synthetic else EventSource.BACKEND
            annotate_event(event, source=source, parent=parent)
            generation = self._generation_for(event)

            if self._is_scan_candidate(event, source):
                if self.old_tree is not None and not event.source_confirmed:
                    known, old_generation = _trusted_generation(self.old_tree, event.src_path)
                    if known and (
                        old_generation is None or generation is None or _same_generation(old_generation, generation)
                    ):
                        event.source_confirmed = True
                recent = self._find_recent(event, generation)
                if recent is not None:
                    self._merge_into(recent.event, event)
                    self._recent.remove(recent)
                    self._record(recent.event, "matched_scan_after_backend", suppressed=event)
                    return ready

                pending = self._find_pending(event, generation)
                if pending is not None:
                    self._merge_into(pending.event, event)
                    return ready

                self._pending.append(_Pending(event, timestamp + self.window, generation))
                return ready

            if self._backend_candidate(event, source):
                recent = self._find_recent(event, generation)
                if recent is not None:
                    self._merge_into(recent.event, event)
                    self._record(recent.event, "duplicate_backend_notification", suppressed=event)
                    return ready

                pending = self._find_pending(event, generation)
                if pending is not None:
                    self._pending.remove(pending)
                    self._merge_into(pending.event, event)
                    self._record(pending.event, "matched_backend_confirmation", suppressed=event)
                    self._recent.append(_Recent(pending.event, timestamp + self.window, pending.generation))
                    ready.append(pending.event)
                    return ready

                # A different generation at the same destination is a real new
                # change. Flush the older scan first so observers still see
                # events in arrival order.
                for older in list(self._pending):
                    if _event_dest(older.event) == _event_dest(event):
                        self._pending.remove(older)
                        self._record(older.event, "superseded_by_next_generation")
                        ready.append(older.event)
                self._recent.append(_Recent(event, timestamp + self.window, generation))
                ready.append(event)
                return ready

            ready.append(event)
            return ready

    # Friendly aliases used by callers that model this as a queue or a tracker.
    put_event = feed
    add_event = feed
    add = feed
    push = feed
    handle_event = feed
    track = feed
    observe = feed
    record = feed
    submit = feed
    coalesce = feed
    queue_event = feed

    def expire(self, now: float | None = None) -> list[FileSystemEvent]:
        """Emit every scan event whose evidence window has expired."""
        with self._lock:
            return self._expire_locked(self._now(now), inclusive=True)

    def flush(self, now: float | None = None, *, force: bool = False) -> list[FileSystemEvent]:
        """Emit expired scan events; with ``force`` emit all pending events."""
        with self._lock:
            timestamp = self._now(now)
            if not force:
                return self._expire_locked(timestamp, inclusive=True)
            ready = [pending.event for pending in self._pending]
            for event in ready:
                self._record(event, "flushed_without_confirmation")
            self._pending.clear()
            self._recent = [recent for recent in self._recent if recent.deadline > timestamp]
            return ready

    def get_ready(self, now: float | None = None) -> list[FileSystemEvent]:
        """Alias for :meth:`expire`."""
        return self.expire(now)

    def drain(self) -> list[FileSystemEvent]:
        """Emit every pending scan event, regardless of the window."""
        return self.flush(force=True)

    def close(self) -> list[FileSystemEvent]:
        """Close the merger, draining anything still pending."""
        with self._lock:
            self._closed = True
        return self.drain()

    @property
    def next_deadline(self) -> float | None:
        """Earliest time at which a pending scan event must be emitted."""
        with self._lock:
            return min((pending.deadline for pending in self._pending), default=None)

    @property
    def pending(self) -> list[FileSystemEvent]:
        with self._lock:
            return [pending.event for pending in self._pending]

    @property
    def pending_events(self) -> list[FileSystemEvent]:
        return self.pending

    @property
    def diagnostics(self) -> list[EventMergeDiagnostic]:
        with self._lock:
            return list(self._diagnostics)

    @property
    def report(self) -> list[EventMergeDiagnostic]:
        return self.diagnostics

    @property
    def merge_report(self) -> list[EventMergeDiagnostic]:
        return self.diagnostics

    @property
    def event_diagnostics(self) -> list[EventMergeDiagnostic]:
        return self.diagnostics

    @property
    def provenance_report(self) -> list[EventMergeDiagnostic]:
        return self.diagnostics


# The feature has appeared under several names in downstream code. Aliases keep
# those call sites working without duplicating the implementation.
MoveEventMerger = EventMerger
EventSourceMerger = EventMerger
SourceAwareEventMerger = EventMerger
ProvenanceMerger = EventMerger
MoveEventReconciler = EventMerger
EventReconciler = EventMerger
MoveEventCoalescer = EventMerger
SourceTracker = EventMerger
MergeCoordinator = EventMerger

MergeDiagnostic = EventMergeDiagnostic
EventMergerDiagnostic = EventMergeDiagnostic
EventMergeRecord = EventMergeDiagnostic
SourceReport = EventMergeDiagnostic
MergeReport = EventMergeDiagnostic
