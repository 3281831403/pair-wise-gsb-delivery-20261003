from __future__ import annotations

import stat
from types import SimpleNamespace

import pytest

from watchdog.events import (
    DirMovedEvent,
    EventGeneration,
    EventSource,
    FileCreatedEvent,
    FileMovedEvent,
    FileModifiedEvent,
    generate_sub_moved_events,
)
from watchdog.utils.event_merger import EventMerger, MoveEventMerger


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _generation(name: str) -> EventGeneration:
    return EventGeneration(device=1, inode=hash(name) & 0xFFFF, is_directory=False, birthtime_ns=None)


def test_metadata_does_not_change_event_equality():
    plain = FileCreatedEvent("foo")
    annotated = FileCreatedEvent("foo", source=EventSource.SCAN, source_confirmed=False)
    assert plain == annotated
    assert plain.sources == ()
    assert annotated.sources == (EventSource.SCAN,)


def test_scan_then_backend_same_generation_merges_once():
    clock = FakeClock()
    merger = EventMerger(window=1.0, clock=clock)
    parent = DirMovedEvent("/old/dir", "/new/dir", source=EventSource.BACKEND)
    scan = FileMovedEvent(
        "/old/dir/x",
        "/new/dir/x",
        is_synthetic=True,
        source=EventSource.SCAN,
        parent=parent,
        generation=_generation("first"),
    )

    assert merger.feed(scan, now=clock.now) == []
    assert merger.pending == [scan]

    backend = FileMovedEvent(
        "/old/dir/x",
        "/new/dir/x",
        source=EventSource.BACKEND,
        generation=_generation("first"),
    )
    ready = merger.feed(backend, now=clock.now)
    assert ready == [scan]
    assert scan.sources == (EventSource.SCAN, EventSource.BACKEND)
    assert scan.parent is parent
    assert [item.sources for item in merger.diagnostics] == [(EventSource.SCAN, EventSource.BACKEND)]
    assert merger.diagnostics[0].parent is parent


def test_next_generation_at_same_path_stays_separate():
    clock = FakeClock()
    merger = EventMerger(window=1.0, clock=clock)
    parent = DirMovedEvent("/old/dir", "/new/dir", source=EventSource.BACKEND)
    scan = FileMovedEvent(
        "/old/dir/x",
        "/new/dir/x",
        is_synthetic=True,
        source=EventSource.SCAN,
        parent=parent,
        generation=_generation("first"),
    )
    merger.feed(scan, now=clock.now)

    first_backend = FileMovedEvent(
        "/old/dir/x",
        "/new/dir/x",
        source=EventSource.BACKEND,
        generation=_generation("first"),
    )
    assert merger.feed(first_backend, now=clock.now) == [scan]

    next_backend = FileMovedEvent(
        "/old2/dir/x",
        "/new/dir/x",
        source=EventSource.BACKEND,
        generation=_generation("second"),
    )
    assert merger.feed(next_backend, now=clock.now) == [next_backend]
    assert next_backend.sources == (EventSource.BACKEND,)


def test_window_expiry_does_not_wait_for_a_backend_notification():
    clock = FakeClock()
    merger = EventMerger(window=1.0, clock=clock)
    parent = DirMovedEvent("/old/dir", "/new/dir", source=EventSource.BACKEND)
    scan = FileMovedEvent(
        "/old/dir/x",
        "/new/dir/x",
        is_synthetic=True,
        source=EventSource.SCAN,
        parent=parent,
        generation=_generation("unconfirmed"),
        source_confirmed=False,
    )
    merger.feed(scan, now=clock.now)
    clock.now = 1.1

    other = FileModifiedEvent("/elsewhere")
    assert merger.feed(other, now=clock.now) == [scan, other]
    diagnostic = merger.diagnostics[0]
    assert diagnostic.reason == "window_expired"
    assert diagnostic.parent is parent
    assert diagnostic.source_unconfirmed


def test_late_scan_is_suppressed_and_linked_to_backend_event():
    clock = FakeClock()
    merger = EventMerger(window=1.0, clock=clock)
    backend = FileMovedEvent(
        "/old/dir/x",
        "/new/dir/x",
        source=EventSource.BACKEND,
        generation=_generation("late"),
    )
    assert merger.feed(backend, now=clock.now) == [backend]

    parent = DirMovedEvent("/old/dir", "/new/dir", source=EventSource.BACKEND)
    scan = FileMovedEvent(
        "/old/dir/x",
        "/new/dir/x",
        is_synthetic=True,
        source=EventSource.SCAN,
        parent=parent,
        generation=_generation("late"),
    )
    assert merger.feed(scan, now=clock.now) == []
    assert backend.sources == (EventSource.BACKEND, EventSource.SCAN)
    diagnostic = merger.diagnostics[0]
    assert diagnostic.suppressed is scan
    assert diagnostic.parent is parent


def test_scan_without_trusted_old_tree_is_marked_unconfirmed(monkeypatch):
    def fake_walk(path):
        yield "/new/dir", ["sub"], ["x"]

    def fake_stat(path):
        inode = 7 if str(path).endswith("x") else 8
        return SimpleNamespace(
            st_dev=1,
            st_ino=inode,
            st_mode=stat.S_IFREG | 0o644,
        )

    monkeypatch.setattr("watchdog.events.os.walk", fake_walk)

    parent = DirMovedEvent("/old/dir", "/new/dir", source=EventSource.BACKEND)
    events = list(generate_sub_moved_events("/old/dir", "/new/dir", parent=parent, stat=fake_stat))
    assert all(event.parent is parent for event in events)
    assert all(event.source == EventSource.SCAN for event in events)
    assert all(event.source_unconfirmed for event in events)


def test_scan_with_trusted_old_tree_confirms_matching_generation(monkeypatch):
    def fake_walk(path):
        yield "/new/dir", [], ["x"]

    def fake_stat(path):
        return SimpleNamespace(st_dev=1, st_ino=7, st_mode=stat.S_IFREG | 0o644)

    monkeypatch.setattr("watchdog.events.os.walk", fake_walk)

    old_tree = {
        "/old/dir/x": EventGeneration(device=1, inode=7, is_directory=False, birthtime_ns=None),
        "/old/dir/y": EventGeneration(device=1, inode=9, is_directory=False, birthtime_ns=None),
    }
    parent = DirMovedEvent("/old/dir", "/new/dir", source=EventSource.BACKEND)
    (event,) = list(
        generate_sub_moved_events(
            "/old/dir",
            "/new/dir",
            parent=parent,
            old_tree=old_tree,
            stat=fake_stat,
        )
    )
    assert event.source_confirmed
    assert event.source == EventSource.SCAN
    assert event.generation == EventGeneration(1, 7, False, None)


def test_aliases_expose_the_same_merger():
    assert MoveEventMerger is EventMerger


@pytest.mark.parametrize("feeder", ["put_event", "add_event", "observe", "coalesce"])
def test_event_merger_feed_aliases(feeder):
    merger = EventMerger(window=1.0, clock=FakeClock())
    scan = FileMovedEvent(
        "/old/x",
        "/new/x",
        is_synthetic=True,
        source=EventSource.SCAN,
        generation=_generation("alias"),
    )
    assert getattr(merger, feeder)(scan) == []
