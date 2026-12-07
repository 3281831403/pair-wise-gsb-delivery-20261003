"""Item-by-item inspection and selective cleanup of a client's local file cache.

Unlike :meth:`Client.clear_cache`, which deletes everything in the cache directory,
the helpers here classify every cached file *entity* before removing anything. A cache
entity is identified by its resolved local path, so several :class:`CloudPath`
instances that map to the same local file share one classification.

Statuses:

* :attr:`CacheEntryStatus.idle` -- no live ``CloudPath`` is using the file; safe to remove.
* :attr:`CacheEntryStatus.borrowed` -- a live ``CloudPath`` has the file opened for
  reading, so the cached bytes are still on loan.
* :attr:`CacheEntryStatus.dirty` -- a live ``CloudPath`` has local changes that have not
  been uploaded yet (a pending draft); deleting them would lose data.
"""

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import List, Optional, Tuple


class CacheEntryStatus(str, Enum):
    """Lifecycle state of a file in a client's local cache.

    Attributes:
        idle: No live ``CloudPath`` object is using the cached file, so it can be
            reclaimed and re-downloaded from the cloud later.
        borrowed: A live ``CloudPath`` object currently has the file opened for
            reading; the cached copy is still in use.
        dirty: A live ``CloudPath`` object has local modifications that have not yet
            been uploaded, so removing the file would lose uncommitted data.
    """

    idle = "idle"
    borrowed = "borrowed"
    dirty = "dirty"


@dataclass
class CacheCandidate:
    """One cached file entity and everything known about its current use.

    Attributes:
        local_path: Path of the file inside the client's cache directory.
        cloud_path: String form of the cloud object this file caches, or ``None`` when
            it cannot be associated with a cloud object.
        status: Current lifecycle state of the cached file.
        reasons: Human-readable explanations backing ``status`` (one per observing
            ``CloudPath`` where relevant).
    """

    local_path: Path
    status: CacheEntryStatus
    cloud_path: Optional[str] = None
    reasons: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_reclaimable(self) -> bool:
        """Whether selective cleanup is allowed to remove this candidate right now."""
        return self.status is CacheEntryStatus.idle


@dataclass
class CacheCleanupReport:
    """Outcome of a selective cache cleanup pass.

    The report is populated incrementally, so if an I/O error happens partway through a
    pass, the candidates decided before the failure are still recorded here.

    Attributes:
        removed: Candidates whose cached files were actually deleted.
        skipped: Candidates that looked reclaimable in an earlier preview but were
            re-checked as :attr:`CacheEntryStatus.borrowed` or
            :attr:`CacheEntryStatus.dirty` at cleanup time, plus anything not present on
            disk anymore.
        errors: ``(candidate, error)`` pairs for files that could not be removed, for
            example a Windows sharing violation on a file another process holds open.
        dry_run: Whether the pass only reported what it would do without deleting.
    """

    removed: List[CacheCandidate] = field(default_factory=list)
    skipped: List[CacheCandidate] = field(default_factory=list)
    errors: List[Tuple[CacheCandidate, OSError]] = field(default_factory=list)
    dry_run: bool = False

    @property
    def candidates(self) -> List[CacheCandidate]:
        """Every candidate the pass reached a conclusion for."""
        return [*self.removed, *self.skipped, *(candidate for candidate, _ in self.errors)]
