"""Revision-bounded cleanup of Key-Value delete/purge markers (tombstones).

A cleanup run first captures a stream snapshot revision. Every deletion is
then expressed as an *exclusive* sequence bound against that snapshot, so a
value written concurrently (a resurrected key) is never removed even when the
older tombstone for the same key is cleaned.

The cleaner never guesses about ordering:

* a tombstone whose timestamp cannot be verified is deferred rather than
  treated as old or new;
* a key whose current boundary cannot be proven (missing record, node error,
  revision past the snapshot) is deferred while unrelated keys keep being
  processed;
* duplicate observations of the same marker collapse into a single purge and
  a single confirmation.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Protocol


class CleanupOutcome(Enum):
    """What happened to a single observed tombstone."""

    PURGED = "purged"
    """An expired tombstone (and any older revisions) was actually removed."""

    RETAINED = "retained"
    """The tombstone has not reached the age threshold and must be kept."""

    RESURRECTED = "resurrected"
    """A newer live value replaced the tombstone; old revisions were bounded
    out while the new value was retained."""

    DEFERRED = "deferred"
    """The cleanup boundary cannot be proven; the key is left for a later run."""


@dataclass(slots=True)
class TombstoneMarker:
    """A delete/purge marker observed during the scan."""

    key: str
    """The key the marker belongs to."""

    subject: str
    """The backing stream subject for the key."""

    revision: int
    """The stream sequence of the marker."""

    created: datetime
    """When the marker was stored. Must be timezone-aware to be verifiable."""


@dataclass(slots=True)
class BoundaryRecord:
    """The current last record for a key, used to prove the cleanup boundary."""

    key: str
    """The key this record belongs to."""

    revision: int
    """The stream sequence of the current last record."""

    created: datetime
    """When the current last record was stored. Must be timezone-aware."""

    is_tombstone: bool
    """True for a delete/purge marker, False for a live (PUT) value."""


@dataclass(slots=True)
class CleanupItem:
    """The per-key result of a cleanup run."""

    key: str
    """The key that was evaluated."""

    marker_revision: int
    """The revision of the tombstone that triggered the evaluation."""

    outcome: CleanupOutcome
    """What the run did with this key."""

    purge_up_to: int | None = None
    """Exclusive sequence bound sent in the purge request, if any."""

    retained_revision: int | None = None
    """Revision of the value that survived the purge, for resurrected keys."""

    purged_count: int = 0
    """Number of messages the server confirmed as purged for this key."""

    reason: str = ""
    """Human-readable detail, particularly for retained/deferred items."""


@dataclass(slots=True)
class Resurrection:
    """Evidence that a key was rewritten after its original tombstone."""

    key: str
    """The key that came back to life."""

    tombstone_revision: int
    """The revision of the original delete/purge marker."""

    tombstone_created: datetime
    """When the original marker was stored."""

    new_revision: int
    """The revision of the live value that replaced it."""

    new_created: datetime
    """When the live value was stored; always later than the marker."""


@dataclass(slots=True)
class CleanupReport:
    """The full, auditable result of one cleanup run."""

    snapshot_revision: int
    """Head stream sequence captured before any cleanup. No revision above
    this may be deleted by the run."""

    older_than: timedelta
    """The age threshold that was applied."""

    items: list[CleanupItem] = field(default_factory=list)
    """One entry per distinct observed tombstone."""

    resurrections: list[Resurrection] = field(default_factory=list)
    """Resurrections detected while proving boundaries."""

    def _items(self, outcome: CleanupOutcome) -> list[CleanupItem]:
        return [item for item in self.items if item.outcome is outcome]

    @property
    def purged(self) -> list[CleanupItem]:
        """Keys whose expired tombstones were actually removed."""
        return self._items(CleanupOutcome.PURGED)

    @property
    def retained(self) -> list[CleanupItem]:
        """Keys kept because their tombstone was still fresh."""
        return self._items(CleanupOutcome.RETAINED)

    @property
    def resurrected(self) -> list[CleanupItem]:
        """Keys where a newer live value was protected."""
        return self._items(CleanupOutcome.RESURRECTED)

    @property
    def deferred(self) -> list[CleanupItem]:
        """Keys left for a later run because the boundary was unprovable."""
        return self._items(CleanupOutcome.DEFERRED)


class TombstoneStore(Protocol):
    """Storage operations the cleaner needs.

    Implemented against a real JetStream-backed bucket, and by an in-memory
    double in tests so the requested revision ranges can be inspected
    deterministically.
    """

    async def head_revision(self) -> int:
        """Return the current head (last) stream sequence."""
        ...

    async def scan_tombstones(self) -> list[TombstoneMarker]:
        """Return every delete/purge marker currently visible in the bucket."""
        ...

    async def current_last(self, key: str) -> BoundaryRecord | None:
        """Return the current last record for a key, or None if it is gone."""
        ...

    async def purge_up_to(self, subject: str, sequence: int) -> int:
        """Purge a subject up to (exclusive of) a sequence and return the
        number of messages the server confirmed as purged."""
        ...


def _is_verifiable(moment: datetime) -> bool:
    """A timestamp can only be compared when it carries timezone info."""
    return moment.tzinfo is not None


def _dedupe(markers: Iterable[TombstoneMarker]) -> list[TombstoneMarker]:
    """Collapse repeated observations to one marker per key (highest revision)."""
    latest: dict[str, TombstoneMarker] = {}
    for marker in markers:
        current = latest.get(marker.key)
        if current is None or marker.revision > current.revision:
            latest[marker.key] = marker
    return sorted(latest.values(), key=lambda marker: marker.key)


class TombstoneCleaner:
    """Cleans expired tombstones within an explicit revision boundary."""

    def __init__(
        self,
        store: TombstoneStore,
        *,
        older_than: timedelta,
        now: datetime | None = None,
    ) -> None:
        self._store = store
        self._older_than = older_than
        self._now = now or datetime.now(timezone.utc)

    async def run(
        self,
        observations: Sequence[Sequence[TombstoneMarker]] | None = None,
    ) -> CleanupReport:
        """Run one cleanup pass.

        Args:
            observations: Optional marker batches from one or more observers.
                Duplicate markers across observers are collapsed. When omitted,
                the store is scanned directly.
        """
        snapshot_revision = await self._store.head_revision()
        report = CleanupReport(snapshot_revision=snapshot_revision, older_than=self._older_than)

        if observations is None:
            batches: Sequence[Sequence[TombstoneMarker]] = [await self._store.scan_tombstones()]
        else:
            batches = observations

        markers = _dedupe(marker for batch in batches for marker in batch)
        for marker in markers:
            report.items.append(await self._clean_one(marker, snapshot_revision, report))

        return report

    def _is_expired(self, created: datetime) -> bool:
        # A non-positive threshold removes markers regardless of age, matching
        # the historical "purge all markers" behavior.
        if self._older_than <= timedelta(0):
            return True
        return self._now - created >= self._older_than

    async def _clean_one(
        self,
        marker: TombstoneMarker,
        snapshot_revision: int,
        report: CleanupReport,
    ) -> CleanupItem:
        if not _is_verifiable(marker.created):
            return CleanupItem(
                key=marker.key,
                marker_revision=marker.revision,
                outcome=CleanupOutcome.DEFERRED,
                reason="marker timestamp cannot be verified",
            )

        if not self._is_expired(marker.created):
            return CleanupItem(
                key=marker.key,
                marker_revision=marker.revision,
                outcome=CleanupOutcome.RETAINED,
                reason="tombstone has not reached the age threshold",
            )

        try:
            current = await self._store.current_last(marker.key)
        except Exception as exc:  # noqa: BLE001 - one unprovable key must not stop the run
            return CleanupItem(
                key=marker.key,
                marker_revision=marker.revision,
                outcome=CleanupOutcome.DEFERRED,
                reason=f"current boundary unavailable: {exc}",
            )

        if current is None:
            return CleanupItem(
                key=marker.key,
                marker_revision=marker.revision,
                outcome=CleanupOutcome.DEFERRED,
                reason="subject no longer holds any record",
            )

        if not _is_verifiable(current.created):
            return CleanupItem(
                key=marker.key,
                marker_revision=marker.revision,
                outcome=CleanupOutcome.DEFERRED,
                reason="current record timestamp cannot be verified",
            )

        if current.revision > snapshot_revision:
            return CleanupItem(
                key=marker.key,
                marker_revision=marker.revision,
                outcome=CleanupOutcome.DEFERRED,
                reason=(
                    f"current revision {current.revision} is past snapshot {snapshot_revision}; "
                    "refusing to guess the boundary"
                ),
            )

        if current.is_tombstone:
            return await self._purge_tombstone(marker, current)

        return await self._handle_resurrection(marker, current, report)

    async def _purge_tombstone(
        self,
        marker: TombstoneMarker,
        current: BoundaryRecord,
    ) -> CleanupItem:
        if not self._is_expired(current.created):
            return CleanupItem(
                key=marker.key,
                marker_revision=marker.revision,
                outcome=CleanupOutcome.RETAINED,
                reason="current tombstone has not reached the age threshold",
            )

        # Exclusive bound: remove through the tombstone revision, nothing newer.
        purge_up_to = current.revision + 1
        try:
            purged_count = await self._store.purge_up_to(marker.subject, purge_up_to)
        except Exception as exc:  # noqa: BLE001 - keep going with other keys
            return CleanupItem(
                key=marker.key,
                marker_revision=marker.revision,
                outcome=CleanupOutcome.DEFERRED,
                reason=f"purge request failed: {exc}",
            )

        return CleanupItem(
            key=marker.key,
            marker_revision=marker.revision,
            outcome=CleanupOutcome.PURGED,
            purge_up_to=purge_up_to,
            purged_count=purged_count,
        )

    async def _handle_resurrection(
        self,
        marker: TombstoneMarker,
        current: BoundaryRecord,
        report: CleanupReport,
    ) -> CleanupItem:
        # The live value is the current last record. Purging up to (exclusive)
        # its revision drops the dead tombstone/history while retaining it.
        purge_up_to = current.revision
        try:
            purged_count = await self._store.purge_up_to(marker.subject, purge_up_to)
        except Exception as exc:  # noqa: BLE001 - keep going with other keys
            return CleanupItem(
                key=marker.key,
                marker_revision=marker.revision,
                outcome=CleanupOutcome.DEFERRED,
                reason=f"purge request failed: {exc}",
            )

        report.resurrections.append(
            Resurrection(
                key=marker.key,
                tombstone_revision=marker.revision,
                tombstone_created=marker.created,
                new_revision=current.revision,
                new_created=current.created,
            )
        )

        return CleanupItem(
            key=marker.key,
            marker_revision=marker.revision,
            outcome=CleanupOutcome.RESURRECTED,
            purge_up_to=purge_up_to,
            retained_revision=current.revision,
            purged_count=purged_count,
        )
