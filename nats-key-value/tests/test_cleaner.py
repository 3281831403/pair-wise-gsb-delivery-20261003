"""Unit tests for the revision-bounded tombstone cleaner using an in-memory double.

The fake store records the exact purge requests (subject + exclusive sequence)
and the objects that remain, so the cleanup boundary can be asserted directly
without a NATS server.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest

from nats.key_value.cleaner import (
    BoundaryRecord,
    CleanupOutcome,
    TombstoneCleaner,
    TombstoneMarker,
)

UTC = timezone.utc


@dataclass(slots=True)
class _Record:
    seq: int
    key: str
    subject: str
    created: datetime
    is_tombstone: bool


class FakeTombstoneStore:
    """Deterministic in-memory stand-in for the JetStream-backed bucket."""

    def __init__(self) -> None:
        self._records: list[_Record] = []
        self._next_seq = 1
        self.requests: list[tuple[str, int]] = []
        self.fail_current_last: set[str] = set()
        self.fail_purge: set[str] = set()
        self.override_current_revision: dict[str, int] = {}

    def put(self, key: str, created: datetime, *, is_tombstone: bool = False) -> int:
        seq = self._next_seq
        self._next_seq += 1
        self._records.append(_Record(seq, key, f"$KV.BUCKET.{key}", created, is_tombstone))
        return seq

    def tombstone(self, key: str, created: datetime) -> int:
        return self.put(key, created, is_tombstone=True)

    async def head_revision(self) -> int:
        return max((record.seq for record in self._records), default=0)

    async def scan_tombstones(self) -> list[TombstoneMarker]:
        return [
            TombstoneMarker(
                key=record.key,
                subject=record.subject,
                revision=record.seq,
                created=record.created,
            )
            for record in self._records
            if record.is_tombstone
        ]

    async def current_last(self, key: str) -> BoundaryRecord | None:
        if key in self.fail_current_last:
            raise RuntimeError("node cannot prove boundary")

        matching = [record for record in self._records if record.key == key]
        if not matching:
            return None
        last = matching[-1]
        revision = self.override_current_revision.get(key, last.seq)
        return BoundaryRecord(
            key=key,
            revision=revision,
            created=last.created,
            is_tombstone=last.is_tombstone,
        )

    async def purge_up_to(self, subject: str, sequence: int) -> int:
        self.requests.append((subject, sequence))
        key = subject.removeprefix("$KV.BUCKET.")
        if key in self.fail_purge:
            raise RuntimeError("purge rejected by node")

        before = len(self._records)
        self._records = [
            record
            for record in self._records
            if not (record.subject == subject and record.seq < sequence)
        ]
        return before - len(self._records)

    def remaining(self, key: str) -> list[int]:
        return [record.seq for record in self._records if record.key == key]


@pytest.mark.asyncio
async def test_resurrected_key_retained_while_other_tombstone_cleaned():
    """A and B are expired tombstones; A is resurrected, B stays a tombstone."""
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    store = FakeTombstoneStore()

    a_put = store.put("A", now - timedelta(hours=2))
    a_tomb = store.tombstone("A", now - timedelta(minutes=90))
    b_put = store.put("B", now - timedelta(hours=2))
    b_tomb = store.tombstone("B", now - timedelta(minutes=90))
    a_revived = store.put("A", now - timedelta(minutes=10))

    report = await TombstoneCleaner(store, older_than=timedelta(minutes=30), now=now).run()

    assert report.snapshot_revision == a_revived

    by_key = {item.key: item for item in report.items}

    # A's new version survives; the purge is bounded below the live revision.
    assert by_key["A"].outcome is CleanupOutcome.RESURRECTED
    assert by_key["A"].purge_up_to == a_revived
    assert by_key["A"].retained_revision == a_revived
    assert store.remaining("A") == [a_revived]

    # B is fully cleaned using the same snapshot boundary.
    assert by_key["B"].outcome is CleanupOutcome.PURGED
    assert by_key["B"].purge_up_to == b_tomb + 1
    assert by_key["B"].purged_count == 2
    assert store.remaining("B") == []

    # Every request stays within the snapshot and is exclusive.
    assert store.requests == [
        ("$KV.BUCKET.A", a_revived),
        ("$KV.BUCKET.B", b_tomb + 1),
    ]
    for _subject, sequence in store.requests:
        assert sequence <= report.snapshot_revision + 1

    # The report proves the resurrection happened after the original marker.
    assert len(report.resurrections) == 1
    resurrection = report.resurrections[0]
    assert resurrection.key == "A"
    assert resurrection.tombstone_revision == a_tomb
    assert resurrection.new_revision == a_revived
    assert resurrection.new_created > resurrection.tombstone_created

    # The dead revisions of A (original value + marker) were reclaimed.
    assert a_put not in store.remaining("A")
    assert a_tomb not in store.remaining("A")
    assert b_put not in store.remaining("B")


@pytest.mark.asyncio
async def test_fresh_tombstone_is_retained_without_purge():
    """Tombstones below the time threshold are kept for a later run."""
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    store = FakeTombstoneStore()
    tomb = store.tombstone("fresh", now - timedelta(minutes=5))

    report = await TombstoneCleaner(store, older_than=timedelta(minutes=30), now=now).run()

    assert len(report.items) == 1
    assert report.retained[0].key == "fresh"
    assert report.purged == []
    assert store.requests == []
    assert store.remaining("fresh") == [tomb]


@pytest.mark.asyncio
async def test_unverifiable_marker_time_is_deferred():
    """A marker whose revision time cannot be verified is left for later."""
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    store = FakeTombstoneStore()
    tomb = store.tombstone("naive", datetime(2026, 12, 1))  # naive datetime

    report = await TombstoneCleaner(store, older_than=timedelta(minutes=30), now=now).run()

    assert report.deferred[0].key == "naive"
    assert store.requests == []
    assert store.remaining("naive") == [tomb]


@pytest.mark.asyncio
async def test_two_observers_share_one_cleanup_confirmation():
    """Duplicate observations of one marker collapse into a single purge."""
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    store = FakeTombstoneStore()
    marker_rev = store.tombstone("shared", now - timedelta(hours=1))
    markers = await store.scan_tombstones()

    report = await TombstoneCleaner(store, older_than=timedelta(minutes=30), now=now).run(
        observations=[markers, list(markers)]
    )

    purged = report.purged
    assert len(purged) == 1
    assert purged[0].marker_revision == marker_rev
    assert len(store.requests) == 1
    assert store.remaining("shared") == []


@pytest.mark.asyncio
async def test_revision_past_snapshot_is_deferred_not_guessed():
    """A boundary record beyond the snapshot cannot be proven, so it is skipped."""
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    store = FakeTombstoneStore()
    tomb = store.tombstone("racer", now - timedelta(hours=1))
    snapshot = await store.head_revision()
    store.override_current_revision["racer"] = snapshot + 10

    report = await TombstoneCleaner(store, older_than=timedelta(minutes=30), now=now).run()

    assert report.deferred[0].key == "racer"
    assert "snapshot" in report.deferred[0].reason
    assert store.requests == []
    assert store.remaining("racer") == [tomb]


@pytest.mark.asyncio
async def test_unprovable_key_stops_but_other_keys_continue():
    """A node that cannot prove one boundary does not block independent keys."""
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    store = FakeTombstoneStore()
    bad_tomb = store.tombstone("bad", now - timedelta(hours=1))
    good_tomb = store.tombstone("good", now - timedelta(hours=1))
    store.fail_current_last.add("bad")

    report = await TombstoneCleaner(store, older_than=timedelta(minutes=30), now=now).run()

    assert report.deferred[0].key == "bad"
    assert report.purged[0].key == "good"
    assert store.remaining("bad") == [bad_tomb]
    assert store.remaining("good") == []
    assert good_tomb not in store.remaining("good")


@pytest.mark.asyncio
async def test_non_positive_threshold_purges_regardless_of_age():
    """Without concurrency, a non-positive threshold keeps the legacy 'purge all' effect."""
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    store = FakeTombstoneStore()
    young = store.tombstone("young", now - timedelta(seconds=1))
    old = store.tombstone("old", now - timedelta(hours=2))

    report = await TombstoneCleaner(store, older_than=timedelta(seconds=-1), now=now).run()

    assert {item.key for item in report.purged} == {"young", "old"}
    assert store.remaining("young") == []
    assert store.remaining("old") == []


@pytest.mark.asyncio
async def test_purge_failure_is_deferred_and_does_not_stop_run():
    """A rejected purge request is reported as deferred; siblings still clean."""
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    store = FakeTombstoneStore()
    failed = store.tombstone("fail", now - timedelta(hours=1))
    store.tombstone("ok", now - timedelta(hours=1))
    store.fail_purge.add("fail")

    report = await TombstoneCleaner(store, older_than=timedelta(minutes=30), now=now).run()

    assert report.deferred[0].key == "fail"
    assert report.purged[0].key == "ok"
    assert store.remaining("fail") == [failed]
