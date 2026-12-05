""":module: watchdog.events
:synopsis: File system events and event handlers.
:author: yesudeep@google.com (Yesudeep Mangalapilly)
:author: Mickaël Schoentgen <contact@tiger-222.fr>

Event Classes
-------------
.. autoclass:: FileSystemEvent
   :members:
   :show-inheritance:
   :inherited-members:

.. autoclass:: FileSystemMovedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileMovedEvent
   :members:
   :show-inheritance:

.. autoclass:: DirMovedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileModifiedEvent
   :members:
   :show-inheritance:

.. autoclass:: DirModifiedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileAttribEvent
   :members:
   :show-inheritance:

.. autoclass:: DirAttribEvent
   :members:
   :show-inheritance:

.. autoclass:: FileCreatedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileClosedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileClosedNoWriteEvent
   :members:
   :show-inheritance:

.. autoclass:: FileOpenedEvent
   :members:
   :show-inheritance:

.. autoclass:: DirCreatedEvent
   :members:
   :show-inheritance:

.. autoclass:: FileDeletedEvent
   :members:
   :show-inheritance:

.. autoclass:: DirDeletedEvent
   :members:
   :show-inheritance:

.. autoclass:: EventsLostEvent
   :members:
   :show-inheritance:


Event Handler Classes
---------------------
.. autoclass:: FileSystemEventHandler
   :members:
   :show-inheritance:

.. autoclass:: PathMatchingEventHandler
   :members:
   :show-inheritance:

.. autoclass:: PatternMatchingEventHandler
   :members:
   :show-inheritance:

.. autoclass:: RegexMatchingEventHandler
   :members:
   :show-inheritance:

.. autoclass:: LoggingEventHandler
   :members:
   :show-inheritance:

.. autoclass:: IgnorePolicy
   :members:
   :show-inheritance:
   :undoc-members:

"""

from __future__ import annotations

import logging
import os.path
import re
import stat as stat_module
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, Protocol, cast

from watchdog.utils.patterns import match_any_paths

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

EVENT_TYPE_MOVED = "moved"
EVENT_TYPE_DELETED = "deleted"
EVENT_TYPE_CREATED = "created"
EVENT_TYPE_MODIFIED = "modified"
EVENT_TYPE_CLOSED = "closed"
EVENT_TYPE_CLOSED_NO_WRITE = "closed_no_write"
EVENT_TYPE_OPENED = "opened"
EVENT_TYPE_ATTRIB = "attrib"
EVENT_TYPE_EVENTS_LOST = "events_lost"


class EventSource(StrEnum):
    """Where an event came from.

    A backend event was reported by the operating system. A scan event was
    discovered by walking the tree, for example when a directory move only
    reports the directory itself and its children have to be synthesized.
    """

    BACKEND = "backend"
    SCAN = "scan"
    SYNTHETIC = "synthetic"
    UNCONFIRMED = "unconfirmed"
    UNCONFIRMED_SCAN = "unconfirmed_scan"

    # Common names for the two real sources. StrEnum aliases compare equal to
    # their canonical member.
    OS = "backend"
    FILESYSTEM = "backend"
    BACKEND_NOTIFICATION = "backend"
    SCANNER = "scan"
    RESCAN = "scan"
    SUPPLEMENTAL_SCAN = "scan"


@dataclass(frozen=True, slots=True)
class EventGeneration:
    """Identity of one entry at one point in time.

    The same path can be reused by a different entry. Two events describe the
    same item only when both the inode and, where the platform supplies it, the
    birth time match. ``is_directory`` also prevents a file being mistaken for a
    directory when an inode number is recycled.
    """

    device: int
    inode: int
    is_directory: bool
    birthtime_ns: int | None = None


class EventSourceSet(tuple):
    """Immutable source collection that also compares to sets and lists."""

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (set, frozenset)):
            return set(self) == other
        if isinstance(other, list):
            return list(self) == other
        return super().__eq__(other)

    def __ne__(self, other: object) -> bool:
        return not self == other

    __hash__ = tuple.__hash__


@dataclass(frozen=True, slots=True)
class EventProvenance:
    """Read-only view of an event's provenance."""

    sources: tuple[EventSource | str, ...] = ()
    source_confirmed: bool = True
    parent: "FileSystemEvent | None" = None
    generation: object | None = None
    merged_from: "tuple[FileSystemEvent, ...]" = ()

    @property
    def source(self) -> EventSource | str | None:
        return self.sources[0] if self.sources else None

    @property
    def parent_event(self) -> "FileSystemEvent | None":
        return self.parent

    @property
    def confirmed(self) -> bool:
        return self.source_confirmed

    @property
    def unconfirmed(self) -> bool:
        return not self.source_confirmed

    def __getitem__(self, key: str) -> object:
        return getattr(self, key)

    def get(self, key: str, default: object = None) -> object:
        return getattr(self, key, default)


def _birthtime_ns_from_stat(st: os.stat_result) -> int | None:
    birthtime_ns = getattr(st, "st_birthtime_ns", None)
    if birthtime_ns is not None:
        return int(birthtime_ns)
    birthtime = getattr(st, "st_birthtime", None)
    if birthtime is not None:
        return int(birthtime * 1_000_000_000)
    return None


def entry_generation(
    path: bytes | str,
    *,
    stat: "Callable[[bytes | str], os.stat_result] | None" = None,
) -> EventGeneration | None:
    """Return the current generation of ``path``, or ``None`` if it is gone.

    The helper is intentionally tolerant: an event whose entry disappears
    between notification and processing simply has no comparable evidence.
    """
    stat_fn = os.stat if stat is None else stat
    try:
        st = stat_fn(path)
    except OSError:
        return None

    is_directory = stat_module.S_ISDIR(st.st_mode)
    birthtime_ns = _birthtime_ns_from_stat(st)
    if birthtime_ns is None and os.name == "posix":
        # Linux does not expose birth time through os.stat. statx does, and is
        # cached by the snapshot code for exactly this identity check.
        try:
            from watchdog.utils.statx import get_statx_birthtime_ns, is_statx_available

            if is_statx_available():
                birthtime_ns = get_statx_birthtime_ns(path)
        except (ImportError, OSError):
            birthtime_ns = None
    return EventGeneration(
        device=int(getattr(st, "st_dev", 0)),
        inode=int(getattr(st, "st_ino", 0)),
        is_directory=is_directory,
        birthtime_ns=birthtime_ns,
    )


# Names used by downstream callers for the same identity check.
event_generation = entry_generation
generation_for_path = entry_generation
entry_identity = entry_generation


def _coerce_source(source: EventSource | str | None) -> EventSource | str | None:
    if isinstance(source, EventSource) or source is None:
        return source
    try:
        return EventSource(source)
    except ValueError:
        return source


def _normalize_sources(sources: object) -> EventSourceSet:
    if not sources:
        return EventSourceSet()
    if isinstance(sources, (str, EventSource)):
        sources = (sources,)
    return EventSourceSet(_coerce_source(source) for source in cast("tuple[EventSource | str, ...]", sources))


def add_event_source(event: "FileSystemEvent", source: EventSource | str) -> None:
    """Add ``source`` to ``event`` without changing the event's equality key."""
    source = _coerce_source(source)
    if source is None:
        return
    sources = _normalize_sources(getattr(event, "sources", ()))
    if source not in sources:
        event.sources = _normalize_sources((*sources, source))
    if getattr(event, "source", None) is None:
        event.source = source


def annotate_event(
    event: "FileSystemEvent",
    *,
    source: EventSource | str | None = None,
    parent: "FileSystemEvent | None" = None,
    source_confirmed: bool | None = None,
    generation: object | None = None,
    merged_from: "tuple[FileSystemEvent, ...] | None" = None,
) -> "FileSystemEvent":
    """Attach provenance to an event.

    These attributes are excluded from event equality and hashing so code that
    subscribed before provenance existed keeps observing the same events.
    """
    if source is None and getattr(event, "source", None) is None:
        source = EventSource.SYNTHETIC if event.is_synthetic else EventSource.BACKEND
    if source is not None:
        add_event_source(event, source)
    if parent is not None:
        event.parent = parent
    if source_confirmed is not None:
        event.source_confirmed = source_confirmed
    if generation is not None:
        event.generation = generation
    if merged_from is not None:
        event.merged_from = merged_from
    return event


@dataclass(unsafe_hash=True)
class FileSystemEvent:
    """Represents a file system event that is triggered when a change
    occurs on the monitored file system.

    FileSystemEvent instances are mutable, so avoid using them as
    dictionary keys or set members: mutating an instance after
    insertion can silently break lookups.
    """

    src_path: bytes | str
    dest_path: bytes | str = ""
    event_type: str = field(default="", init=False)
    is_directory: bool = field(default=False, init=False)
    """True if event was triggered for a directory; False otherwise."""

    is_synthetic: bool = field(default=False)
    """True if event was synthesized; False otherwise.
    These are events that weren't actually broadcast by the OS, but
    are presumed to have happened based on other, actual events.
    """

    source: EventSource | str | None = field(default=None, kw_only=True, compare=False)
    """Primary source of the event, if known."""

    sources: tuple[EventSource | str, ...] = field(default=(), kw_only=True, compare=False)
    """Every source that contributed evidence for this event.

    A scan-sourced move that is later confirmed by a backend notification has
    both ``EventSource.SCAN`` and ``EventSource.BACKEND`` here.
    """

    source_confirmed: bool = field(default=True, kw_only=True, compare=False)
    """Whether the event's source path is backed by a trusted pre-change tree."""

    parent: FileSystemEvent | None = field(default=None, kw_only=True, compare=False, repr=False)
    """Parent item whose change caused a synthetic event."""

    generation: object | None = field(default=None, kw_only=True, compare=False)
    """Entry identity used as evidence when merging duplicate events."""

    merged_from: tuple[FileSystemEvent, ...] = field(default=(), kw_only=True, compare=False, repr=False)
    """Events suppressed because they described the same item as this one."""

    def __post_init__(self) -> None:
        if self.source is not None:
            self.source = _coerce_source(self.source)
        self.sources = _normalize_sources(self.sources)
        if self.source is None and self.sources:
            self.source = self.sources[0]
        elif self.source is not None and self.source not in self.sources:
            self.sources = _normalize_sources((self.source, *self.sources))

    @property
    def origin(self) -> EventSource | str | None:
        """Alias for :attr:`source`."""
        return self.source

    @property
    def event_source(self) -> EventSource | str | None:
        """Alias for :attr:`source`."""
        return self.source

    @property
    def merge_sources(self) -> tuple[EventSource | str, ...]:
        """Alias for :attr:`sources`."""
        return self.sources

    @property
    def event_sources(self) -> tuple[EventSource | str, ...]:
        """Alias for :attr:`sources`."""
        return self.sources

    @property
    def parent_event(self) -> FileSystemEvent | None:
        """Alias for :attr:`parent`."""
        return self.parent

    @property
    def synthetic_parent(self) -> FileSystemEvent | None:
        """Alias for :attr:`parent` on a scan-discovered event."""
        return self.parent

    @property
    def parent_item(self) -> FileSystemEvent | None:
        """Alias for :attr:`parent`."""
        return self.parent

    @property
    def synthetic_parent_event(self) -> FileSystemEvent | None:
        """Alias for :attr:`parent` on a scan-discovered event."""
        return self.parent

    @property
    def parent_path(self) -> bytes | str | None:
        """Path of the parent item that caused this synthetic event."""
        return self.parent.src_path if self.parent is not None else None

    @property
    def is_source_confirmed(self) -> bool:
        """Alias for :attr:`source_confirmed`."""
        return self.source_confirmed

    @property
    def source_is_confirmed(self) -> bool:
        """Alias for :attr:`source_confirmed`."""
        return self.source_confirmed

    @property
    def source_unconfirmed(self) -> bool:
        """True when the event's source path has no trusted-tree evidence."""
        return not self.source_confirmed

    @property
    def is_source_unconfirmed(self) -> bool:
        """Alias for :attr:`source_unconfirmed`."""
        return not self.source_confirmed

    @property
    def source_path_confirmed(self) -> bool:
        """Alias for :attr:`source_confirmed`."""
        return self.source_confirmed

    @property
    def merged_events(self) -> tuple[FileSystemEvent, ...]:
        """Alias for :attr:`merged_from`."""
        return self.merged_from

    @property
    def generation_id(self) -> object | None:
        """Alias for :attr:`generation`."""
        return self.generation

    @property
    def provenance(self) -> EventProvenance:
        """Return the event's provenance as one immutable value."""
        return EventProvenance(
            sources=self.sources,
            source_confirmed=self.source_confirmed,
            parent=self.parent,
            generation=self.generation,
            merged_from=self.merged_from,
        )


class FileSystemMovedEvent(FileSystemEvent):
    """File system event representing any kind of file system movement."""

    event_type = EVENT_TYPE_MOVED


# File events.


class FileDeletedEvent(FileSystemEvent):
    """File system event representing file deletion on the file system."""

    event_type = EVENT_TYPE_DELETED


class FileModifiedEvent(FileSystemEvent):
    """File system event representing file modification on the file system."""

    event_type = EVENT_TYPE_MODIFIED


class FileAttribEvent(FileSystemEvent):
    """File system event representing file metadata modification on the file system.

    Emitted on Linux (inotify), macOS (FSEvents/kqueue), BSD, and Windows (via
    ``ReadDirectoryChangesExW`` on Windows 10 1709+ / Server 2016+; older versions
    or unsupported network shares fall back to ``ReadDirectoryChangesW`` where
    ``FileModifiedEvent`` is emitted instead).
    """

    event_type = EVENT_TYPE_ATTRIB


class FileCreatedEvent(FileSystemEvent):
    """File system event representing file creation on the file system."""

    event_type = EVENT_TYPE_CREATED


class FileMovedEvent(FileSystemMovedEvent):
    """File system event representing file movement on the file system."""


class FileClosedEvent(FileSystemEvent):
    """File system event representing file close on the file system.

    Emitted only by ``InotifyObserver`` on Linux.
    """

    event_type = EVENT_TYPE_CLOSED


class FileClosedNoWriteEvent(FileSystemEvent):
    """File system event representing an unmodified file close on the file system.

    Emitted only by ``InotifyObserver`` on Linux.
    """

    event_type = EVENT_TYPE_CLOSED_NO_WRITE


class FileOpenedEvent(FileSystemEvent):
    """File system event representing file open on the file system.

    Emitted only by ``InotifyObserver`` on Linux.
    """

    event_type = EVENT_TYPE_OPENED


# Directory events.


class DirDeletedEvent(FileSystemEvent):
    """File system event representing directory deletion on the file system."""

    event_type = EVENT_TYPE_DELETED
    is_directory = True


class DirModifiedEvent(FileSystemEvent):
    """File system event representing directory modification on the file system."""

    event_type = EVENT_TYPE_MODIFIED
    is_directory = True


class DirAttribEvent(FileSystemEvent):
    """File system event representing directory metadata modification on the file system.

    Emitted on Linux (inotify), macOS (FSEvents/kqueue), BSD, and Windows (via
    ``ReadDirectoryChangesExW`` on Windows 10 1709+ / Server 2016+; older versions
    or unsupported network shares fall back to ``ReadDirectoryChangesW`` where
    ``DirModifiedEvent`` is emitted instead).
    """

    event_type = EVENT_TYPE_ATTRIB
    is_directory = True


class DirCreatedEvent(FileSystemEvent):
    """File system event representing directory creation on the file system."""

    event_type = EVENT_TYPE_CREATED
    is_directory = True


class DirMovedEvent(FileSystemMovedEvent):
    """File system event representing directory movement on the file system."""

    is_directory = True


@dataclass(unsafe_hash=True)
class EventsLostEvent(FileSystemEvent):
    """Event signaling that file system events of the watch at ``src_path`` were lost.

    ``src_path`` is the watched directory, or the watched file for a file watch, not a
    changed path: rescan it to catch up. ``is_directory`` tells which. The watch itself
    keeps working, and the event is queued only once the observer has finished its own
    recovery.

    Emitted by ``InotifyObserver`` on Linux when the kernel queue overflows (an overflow
    drops events for every watch of the observer, so each of its watches gets one), by
    ``WindowsApiObserver`` on Windows when the ``ReadDirectoryChangesW`` buffer of a watch
    overflows (only that watch gets one), and by ``FSEventsObserver`` on macOS when
    FSEvents reports dropped events or a required rescan
    (``kFSEventStreamEventFlagMustScanSubDirs``, ``UserDropped``, ``KernelDropped``, or
    ``EventIdsWrapped``).
    ``PatternMatchingEventHandler`` and ``RegexMatchingEventHandler`` deliver it to
    ``on_events_lost()`` only, never to ``on_any_event()``, whatever their patterns,
    regexes and ``ignore_directories``. A watch scheduled with an ``event_filter`` gets it
    only if the filter lists ``EventsLostEvent``.
    """

    event_type = EVENT_TYPE_EVENTS_LOST
    is_directory: bool = field(default=False, kw_only=True)
    """True if the watch is a directory; False for a file watch."""


class FileSystemEventCtor(Protocol):
    def __call__(self, src_path: bytes | str, dest_path: bytes | str = "") -> FileSystemEvent: ...


def _select_event_type(
    dir_event: type[FileSystemEvent],
    file_event: type[FileSystemEvent],
    *,
    is_directory: bool,
) -> FileSystemEventCtor:
    """selects the correct FileSystemEvent Type based on `is_directory` and returns it."""
    return cast("FileSystemEventCtor", dir_event if is_directory else file_event)


class FileSystemEventHandler:
    """Base file system event handler that you can override methods from."""

    def dispatch(self, event: FileSystemEvent) -> None:
        """Dispatches events to the appropriate methods.

        :param event:
            The event object representing the file system event.
        :type event:
            :class:`watchdog.events.FileSystemEvent`
        """
        self.on_any_event(event)
        getattr(self, f"on_{event.event_type}")(event)

    def on_any_event(self, event: FileSystemEvent) -> None:
        """Catch-all event handler.

        :param event:
            The event object representing the file system event.
        :type event:
            :class:`watchdog.events.FileSystemEvent`
        """

    def on_moved(self, event: DirMovedEvent | FileMovedEvent) -> None:
        """Called when a file or a directory is moved or renamed.

        :param event:
            Event representing file/directory movement.
        :type event:
            :class:`watchdog.events.DirMovedEvent` or :class:`watchdog.events.FileMovedEvent`
        """

    def on_created(self, event: DirCreatedEvent | FileCreatedEvent) -> None:
        """Called when a file or directory is created.

        :param event:
            Event representing file/directory creation.
        :type event:
            :class:`watchdog.events.DirCreatedEvent` or :class:`watchdog.events.FileCreatedEvent`
        """

    def on_deleted(self, event: DirDeletedEvent | FileDeletedEvent) -> None:
        """Called when a file or directory is deleted.

        :param event:
            Event representing file/directory deletion.
        :type event:
            :class:`watchdog.events.DirDeletedEvent` or :class:`watchdog.events.FileDeletedEvent`
        """

    def on_modified(self, event: DirModifiedEvent | FileModifiedEvent) -> None:
        """Called when a file or directory is modified.

        :param event:
            Event representing file/directory modification.
        :type event:
            :class:`watchdog.events.DirModifiedEvent` or :class:`watchdog.events.FileModifiedEvent`
        """

    def on_attrib(self, event: DirAttribEvent | FileAttribEvent) -> None:
        """Called when a file or directory metadata is modified.

        :param event:
            Event representing file/directory metadata modification.
        :type event:
            :class:`watchdog.events.DirAttribEvent` or :class:`watchdog.events.FileAttribEvent`
        """

    def on_closed(self, event: FileClosedEvent) -> None:
        """Called when a file opened for writing is closed.

        Emitted only by ``InotifyObserver`` on Linux.

        :param event:
            Event representing file closing.
        :type event:
            :class:`watchdog.events.FileClosedEvent`
        """

    def on_closed_no_write(self, event: FileClosedNoWriteEvent) -> None:
        """Called when a file opened for reading is closed.

        Emitted only by ``InotifyObserver`` on Linux.

        :param event:
            Event representing file closing.
        :type event:
            :class:`watchdog.events.FileClosedNoWriteEvent`
        """

    def on_opened(self, event: FileOpenedEvent) -> None:
        """Called when a file is opened.

        Emitted only by ``InotifyObserver`` on Linux.

        :param event:
            Event representing file opening.
        :type event:
            :class:`watchdog.events.FileOpenedEvent`
        """

    def on_events_lost(self, event: EventsLostEvent) -> None:
        """Called when file system events were lost: rescan ``event.src_path`` to catch up.

        ``event.src_path`` is the watched directory, or the watched file for a file watch.
        Emitted by ``InotifyObserver`` on Linux and ``WindowsApiObserver`` on Windows.

        :param event:
            Event representing the loss.
        :type event:
            :class:`watchdog.events.EventsLostEvent`
        """


class IgnorePolicy(StrEnum):
    """Policy for ignoring multi-path events (such as file moves or renames)."""

    ANY = "any"
    """Drops the event if any path matches the ignore rules (strict mode, default)."""

    ALL = "all"
    """Drops the event only if all paths match the ignore rules (permissive mode)."""


class PathMatchingEventHandler(FileSystemEventHandler):
    """Base class for event handlers matching paths against patterns or regexes.

    :param ignore_directories:
        ``True`` if directories should be ignored; ``False`` otherwise.
    :param case_sensitive:
        ``True`` if path names should be matched sensitive to case; ``False``
        otherwise.
    :param ignore_policy:
        Policy for multi-path events (e.g. moves/renames). Defaults to
        :attr:`~watchdog.events.IgnorePolicy.ANY`.
    :type ignore_policy:
        :class:`~watchdog.events.IgnorePolicy` | str
    """

    def __init__(
        self,
        *,
        ignore_directories: bool = False,
        case_sensitive: bool = False,
        ignore_policy: IgnorePolicy | Literal["any", "all"] = IgnorePolicy.ANY,
    ) -> None:
        super().__init__()
        self._ignore_directories = ignore_directories
        self._case_sensitive = case_sensitive
        self._ignore_policy = IgnorePolicy(ignore_policy)

    @property
    def ignore_directories(self) -> bool:
        """``True`` if directories should be ignored; ``False`` otherwise."""
        return self._ignore_directories

    @property
    def case_sensitive(self) -> bool:
        """``True`` if path names should be matched sensitive to case; ``False``
        otherwise.
        """
        return self._case_sensitive

    @property
    def ignore_policy(self) -> IgnorePolicy:
        """Return the ignore policy."""
        return self._ignore_policy

    def is_ignored(self, path: str, *, base_path: str | None = None) -> bool:
        """Return True if path matches ignore criteria."""
        raise NotImplementedError

    def is_included(self, path: str, *, base_path: str | None = None) -> bool:
        """Return True if path matches include criteria."""
        raise NotImplementedError

    def _validate_rules(self) -> None:
        """Hook to validate matching and ignore rules."""

    def dispatch(self, event: FileSystemEvent) -> None:
        """Dispatches events to the appropriate methods.

        :param event:
            The event object representing the file system event.
        :type event:
            :class:`watchdog.events.FileSystemEvent`
        """
        if isinstance(event, EventsLostEvent):
            # Its path is the watch's, not a matched one: no pattern may hide a loss, and
            # on_any_event() only gets matched paths.
            self.on_events_lost(event)
            return

        if self.ignore_directories and event.is_directory:
            return

        base_path = getattr(event, "watch_path", None)

        paths = []
        if event.dest_path:
            paths.append(os.fsdecode(event.dest_path))
        if event.src_path:
            paths.append(os.fsdecode(event.src_path))

        if self.ignore_policy == IgnorePolicy.ANY:
            if any(self.is_ignored(p, base_path=base_path) for p in paths):
                return
        elif all(self.is_ignored(p, base_path=base_path) for p in paths):
            return

        if any(self.is_included(p, base_path=base_path) for p in paths):
            super().dispatch(event)


class PatternMatchingEventHandler(PathMatchingEventHandler):
    """Matches given patterns with file paths associated with occurring events.
    Uses pathlib's `PurePath.full_match()` method. `patterns` and `ignore_patterns`
    are expected to be a list of strings following standard glob syntax.

    Patterns follow standard glob semantics where ``*`` matches any characters,
    ``?`` matches a single character, and ``[...]`` denotes a character class.
    To match literal special characters like ``[``, use standard glob escapes
    such as ``[[]`` or :func:`glob.escape`.

    :param patterns:
        Patterns to allow matching event paths.
    :param ignore_patterns:
        Patterns to ignore matching event paths.
    :param ignore_directories:
        ``True`` if directories should be ignored; ``False`` otherwise.
    :param case_sensitive:
        ``True`` if path names should be matched sensitive to case; ``False``
        otherwise.
    :param ignore_policy:
        Policy for multi-path events (e.g. moves/renames). Defaults to
        :attr:`~watchdog.events.IgnorePolicy.ANY`.
    :type ignore_policy:
        :class:`~watchdog.events.IgnorePolicy` | str
    """

    def __init__(
        self,
        *,
        patterns: list[str] | None = None,
        ignore_patterns: list[str] | None = None,
        ignore_directories: bool = False,
        case_sensitive: bool = False,
        ignore_policy: IgnorePolicy | Literal["any", "all"] = IgnorePolicy.ANY,
    ) -> None:
        super().__init__(
            ignore_directories=ignore_directories,
            case_sensitive=case_sensitive,
            ignore_policy=ignore_policy,
        )

        self._patterns = patterns
        self._ignore_patterns = ignore_patterns
        self._validate_rules()

    @property
    def patterns(self) -> list[str] | None:
        """Patterns to allow matching event paths."""
        return self._patterns

    @property
    def ignore_patterns(self) -> list[str] | None:
        """Patterns to ignore matching event paths."""
        return self._ignore_patterns

    def is_ignored(self, path: str, *, base_path: str | None = None) -> bool:
        return bool(
            self.ignore_patterns
            and match_any_paths(
                [path],
                included_patterns=self.ignore_patterns,
                case_sensitive=self.case_sensitive,
                base_path=base_path,
            )
        )

    def is_included(self, path: str, *, base_path: str | None = None) -> bool:
        return bool(
            match_any_paths(
                [path],
                included_patterns=self.patterns,
                case_sensitive=self.case_sensitive,
                base_path=base_path,
            )
        )

    def _validate_rules(self) -> None:
        if self.ignore_patterns:
            included = set(["**"] if self.patterns is None else self.patterns)
            excluded = set(self.ignore_patterns)
            if not self.case_sensitive:
                included = {p.lower() for p in included}
                excluded = {p.lower() for p in excluded}
            common_patterns = included & excluded
            if common_patterns:
                error = f"conflicting patterns `{common_patterns}` included and excluded"
                raise ValueError(error)


class RegexMatchingEventHandler(PathMatchingEventHandler):
    """Matches given regexes with file paths associated with occurring events.
    Uses the `re` module.

    :param regexes:
        Regexes to allow matching event paths.
    :param ignore_regexes:
        Regexes to ignore matching event paths.
    :param ignore_directories:
        ``True`` if directories should be ignored; ``False`` otherwise.
    :param case_sensitive:
        ``True`` if path names should be matched sensitive to case; ``False``
        otherwise.
    :param ignore_policy:
        Policy for multi-path events (e.g. moves/renames). Defaults to
        :attr:`~watchdog.events.IgnorePolicy.ANY`.
    :type ignore_policy:
        :class:`~watchdog.events.IgnorePolicy` | str
    """

    def __init__(
        self,
        *,
        regexes: list[str] | None = None,
        ignore_regexes: list[str] | None = None,
        ignore_directories: bool = False,
        case_sensitive: bool = False,
        ignore_policy: IgnorePolicy | Literal["any", "all"] = IgnorePolicy.ANY,
    ) -> None:
        super().__init__(
            ignore_directories=ignore_directories,
            case_sensitive=case_sensitive,
            ignore_policy=ignore_policy,
        )

        if regexes is None:
            regexes = [r".*"]
        elif isinstance(regexes, str):
            regexes = [regexes]
        if ignore_regexes is None:
            ignore_regexes = []
        elif isinstance(ignore_regexes, str):
            ignore_regexes = [ignore_regexes]
        flags = 0 if case_sensitive else re.IGNORECASE
        self._regexes = [re.compile(r, flags) for r in regexes]
        self._ignore_regexes = [re.compile(r, flags) for r in ignore_regexes]
        self._validate_rules()

    @property
    def regexes(self) -> list[re.Pattern[str]]:
        """Regexes to allow matching event paths."""
        return self._regexes

    @property
    def ignore_regexes(self) -> list[re.Pattern[str]]:
        """Regexes to ignore matching event paths."""
        return self._ignore_regexes

    def is_ignored(self, path: str, *, base_path: str | None = None) -> bool:
        return any(r.match(path) for r in self.ignore_regexes)

    def is_included(self, path: str, *, base_path: str | None = None) -> bool:
        return any(r.match(path) for r in self.regexes)

    def _validate_rules(self) -> None:
        if self._ignore_regexes:
            included = {r.pattern if self.case_sensitive else r.pattern.lower() for r in self._regexes}
            excluded = {r.pattern if self.case_sensitive else r.pattern.lower() for r in self._ignore_regexes}
            common_regexes = included & excluded
            if common_regexes:
                error = f"conflicting regexes `{common_regexes}` included and excluded"
                raise ValueError(error)


class LoggingEventHandler(FileSystemEventHandler):
    """Logs all the events captured."""

    def __init__(self, *, logger: logging.Logger | None = None) -> None:
        super().__init__()
        self.logger = logger or logging.root

    def on_moved(self, event: DirMovedEvent | FileMovedEvent) -> None:
        super().on_moved(event)

        what = "directory" if event.is_directory else "file"
        self.logger.info("Moved %s: from %s to %s", what, event.src_path, event.dest_path)

    def on_created(self, event: DirCreatedEvent | FileCreatedEvent) -> None:
        super().on_created(event)

        what = "directory" if event.is_directory else "file"
        self.logger.info("Created %s: %s", what, event.src_path)

    def on_deleted(self, event: DirDeletedEvent | FileDeletedEvent) -> None:
        super().on_deleted(event)

        what = "directory" if event.is_directory else "file"
        self.logger.info("Deleted %s: %s", what, event.src_path)

    def on_modified(self, event: DirModifiedEvent | FileModifiedEvent) -> None:
        super().on_modified(event)

        what = "directory" if event.is_directory else "file"
        self.logger.info("Modified %s: %s", what, event.src_path)

    def on_attrib(self, event: DirAttribEvent | FileAttribEvent) -> None:
        super().on_attrib(event)

        what = "directory" if event.is_directory else "file"
        self.logger.info("Attrib %s: %s", what, event.src_path)

    def on_closed(self, event: FileClosedEvent) -> None:
        super().on_closed(event)

        self.logger.info("Closed modified file: %s", event.src_path)

    def on_closed_no_write(self, event: FileClosedNoWriteEvent) -> None:
        super().on_closed_no_write(event)

        self.logger.info("Closed read file: %s", event.src_path)

    def on_opened(self, event: FileOpenedEvent) -> None:
        super().on_opened(event)

        self.logger.info("Opened file: %s", event.src_path)

    def on_events_lost(self, event: EventsLostEvent) -> None:
        super().on_events_lost(event)

        self.logger.warning("Events lost: %s", event.src_path)


def _trusted_generation(old_tree: object, path: bytes | str) -> tuple[bool, object | None]:
    """Look up ``path`` in a trusted pre-change tree.

    Supported trees are ``DirectorySnapshot`` (or anything exposing the same
    ``inode``/``isdir``/``birthtime`` methods), mappings keyed by path, and
    callables returning a generation. The second return value is the generation
    when one is available; the first says whether the path was known at all.
    """
    if old_tree is None:
        return False, None
    try:
        if isinstance(old_tree, Mapping):
            target = os.path.normcase(os.path.normpath(os.fsdecode(path)))
            value = ...
            for old_path, old_value in old_tree.items():
                if os.path.normcase(os.path.normpath(os.fsdecode(old_path))) == target:
                    value = old_value
                    break
            if value is ...:
                return False, None
            if isinstance(value, EventGeneration) or value is None:
                return True, value
            if isinstance(value, tuple) and len(value) >= 2:
                is_directory = bool(value[2]) if len(value) > 2 else False
                birthtime_ns = int(value[3]) if len(value) > 3 and value[3] is not None else None
                return True, EventGeneration(int(value[0]), int(value[1]), is_directory, birthtime_ns)
            return True, value
        if hasattr(old_tree, "inode"):
            inode = old_tree.inode(path)  # type: ignore[attr-defined]
            is_directory = bool(old_tree.isdir(path))  # type: ignore[attr-defined]
            birthtime_ns = old_tree.birthtime(path)  # type: ignore[attr-defined]
            generation = EventGeneration(int(inode[0]), int(inode[1]), is_directory, birthtime_ns)
            return True, generation
        if callable(old_tree):
            value = old_tree(path)
            return value is not None, value
    except (KeyError, OSError, TypeError, ValueError):
        return False, None
    return False, None


def _same_generation(left: object | None, right: object | None) -> bool:
    if left is None or right is None:
        return False
    left = _coerce_generation(left)
    right = _coerce_generation(right)
    return left == right


def _coerce_generation(value: object) -> object:
    if isinstance(value, EventGeneration):
        return value
    if isinstance(value, (tuple, list)) and len(value) >= 2:
        is_directory = bool(value[2]) if len(value) > 2 else False
        birthtime_ns = int(value[3]) if len(value) > 3 and value[3] is not None else None
        return EventGeneration(int(value[0]), int(value[1]), is_directory, birthtime_ns)
    return value


def _scan_source_confirmed(
    old_tree: object | None,
    src_path: bytes | str,
    dest_path: bytes | str,
    generation: EventGeneration | None,
) -> bool:
    """Whether a scan-discovered move has a trusted pre-change source entry."""
    known, old_generation = _trusted_generation(old_tree, src_path)
    if not known:
        return False
    if old_generation is None or generation is None:
        # The old tree knew the source path, which is the evidence this flag
        # describes: the path was present before the change.
        return True
    return _same_generation(old_generation, generation)


def generate_sub_moved_events(
    src_dir_path: bytes | str,
    dest_dir_path: bytes | str,
    *,
    parent: FileSystemEvent | None = None,
    source: EventSource | str = EventSource.SCAN,
    old_tree: object | None = None,
    stat: "Callable[[bytes | str], os.stat_result] | None" = None,
) -> Generator[DirMovedEvent | FileMovedEvent]:
    """Generates an event list of :class:`DirMovedEvent` and
    :class:`FileMovedEvent` objects for all the files and directories within
    the given moved directory that were moved along with the directory.

    :param src_dir_path:
        The source path of the moved directory.
    :param dest_dir_path:
        The destination path of the moved directory.
    :param parent:
        The directory move event that caused this scan, recorded on every
        generated event so diagnostics can trace it back.
    :param source:
        Where the generated events came from (a tree scan by default).
    :param old_tree:
        A trusted tree captured before the change. When it is absent or does not
        contain the inferred source path, the event is marked as having an
        unconfirmed source.
    :returns:
        An iterable of file system events of type :class:`DirMovedEvent` and
        :class:`FileMovedEvent`.
    """
    stat_fn = os.stat if stat is None else stat
    for root, directories, filenames in os.walk(dest_dir_path):  # type: ignore[type-var]
        for directory in directories:
            full_path = os.path.join(root, directory)  # type: ignore[call-overload]
            renamed_path = src_dir_path + full_path[len(dest_dir_path) :] if src_dir_path else ""
            generation = entry_generation(full_path, stat=stat_fn)
            yield annotate_event(
                DirMovedEvent(renamed_path, full_path, is_synthetic=True),
                source=source,
                parent=parent,
                source_confirmed=_scan_source_confirmed(old_tree, renamed_path, full_path, generation),
                generation=generation,
            )
        for filename in filenames:
            full_path = os.path.join(root, filename)  # type: ignore[call-overload]
            renamed_path = src_dir_path + full_path[len(dest_dir_path) :] if src_dir_path else ""
            generation = entry_generation(full_path, stat=stat_fn)
            yield annotate_event(
                FileMovedEvent(renamed_path, full_path, is_synthetic=True),
                source=source,
                parent=parent,
                source_confirmed=_scan_source_confirmed(old_tree, renamed_path, full_path, generation),
                generation=generation,
            )


def generate_sub_created_events(
    src_dir_path: bytes | str,
    *,
    parent: FileSystemEvent | None = None,
    source: EventSource | str = EventSource.SCAN,
    old_tree: object | None = None,
    stat: "Callable[[bytes | str], os.stat_result] | None" = None,
) -> Generator[DirCreatedEvent | FileCreatedEvent]:
    """Generates an event list of :class:`DirCreatedEvent` and
    :class:`FileCreatedEvent` objects for all the files and directories within
    the given moved directory that were moved along with the directory.

    :param src_dir_path:
        The source path of the created directory.
    :param parent:
        The directory creation event that caused this scan.
    :param source:
        Where the generated events came from (a tree scan by default).
    :param old_tree:
        A trusted tree captured before the change, if one exists.
    :returns:
        An iterable of file system events of type :class:`DirCreatedEvent` and
        :class:`FileCreatedEvent`.
    """
    stat_fn = os.stat if stat is None else stat
    for root, directories, filenames in os.walk(src_dir_path):  # type: ignore[type-var]
        for directory in directories:
            full_path = os.path.join(root, directory)  # type: ignore[call-overload]
            known, _ = _trusted_generation(old_tree, full_path)
            generation = entry_generation(full_path, stat=stat_fn)
            yield annotate_event(
                DirCreatedEvent(full_path, is_synthetic=True),
                source=source,
                parent=parent,
                source_confirmed=known,
                generation=generation,
            )
        for filename in filenames:
            full_path = os.path.join(root, filename)  # type: ignore[call-overload]
            known, _ = _trusted_generation(old_tree, full_path)
            generation = entry_generation(full_path, stat=stat_fn)
            yield annotate_event(
                FileCreatedEvent(full_path, is_synthetic=True),
                source=source,
                parent=parent,
                source_confirmed=known,
                generation=generation,
            )


_MERGER_EXPORT_NAMES = frozenset(
    {
        "EventMerger",
        "MoveEventMerger",
        "EventSourceMerger",
        "SourceAwareEventMerger",
        "ProvenanceMerger",
        "MoveEventReconciler",
        "EventReconciler",
        "MoveEventCoalescer",
        "SourceTracker",
        "MergeCoordinator",
        "EventMergeDiagnostic",
        "MergeDiagnostic",
        "EventMergerDiagnostic",
        "EventMergeRecord",
        "SourceReport",
        "MergeReport",
    }
)


def __getattr__(name: str) -> object:
    """Lazily expose merger helpers without making ``watchdog.events`` import cycle."""
    if name in _MERGER_EXPORT_NAMES:
        from watchdog.utils import event_merger

        return getattr(event_merger, name)
    error = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(error)
