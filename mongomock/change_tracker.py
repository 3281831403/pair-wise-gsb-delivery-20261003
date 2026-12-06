"""In-memory change tracker for mongomock collections.

The tracker records *committed* document changes only: an attempt that fails
(a duplicate key, a unique index violation, ...) or a write that does not
actually modify anything never consumes a position and never appears in the
history. Positions are therefore gapless integers: every position maps to one
real, committed fact, and resuming from the last confirmed position can never
replay or skip a committed change.

The history is intentionally bounded (a short window). When a saved position
falls out of the window, :class:`StalePositionError` is raised with the boundary
required to re-establish a current view, together with the positions that are
still readable.
"""

import copy
import threading
import uuid
from contextvars import ContextVar

try:
    from pymongo.errors import PyMongoError
except ImportError:

    class PyMongoError(Exception):
        pass


# Type of the tracked write operation, mirroring the change-stream vocabulary.
OPERATION_INSERT = 'insert'
OPERATION_UPDATE = 'update'
OPERATION_REPLACE = 'replace'
OPERATION_DELETE = 'delete'

DEFAULT_HISTORY_WINDOW = 100

# Holds the identifier of the bulk write currently executing (if any) and the
# index of the request being executed, so the tracker can attribute every
# committed change to the exact bulk step that produced it.
_bulk_context: ContextVar[dict] = ContextVar('mongomock_bulk_context', default=None)


class StalePositionError(PyMongoError):
    """Raised when a resume position is older than the retained history window.

    The error carries the boundary needed to re-establish a current view:

    * ``requested_position``: the position the caller tried to resume from.
    * ``earliest_position``: the oldest position still available. Resuming from
      it yields every committed result that can still be re-read.
    * ``latest_position``: the most recent committed position (the current
      "head" of the log). A caller that only needs the current state can take
      a fresh snapshot and resume from this value.
    * ``retained_count``: number of committed changes still readable, at
      positions ``earliest_position`` through ``latest_position``.
    """

    def __init__(self, requested_position, earliest_position, latest_position, retained_count):
        self.requested_position = requested_position
        self.earliest_position = earliest_position
        self.latest_position = latest_position
        self.retained_count = retained_count
        super().__init__(
            f'position {requested_position} is no longer retained; the oldest readable '
            f'position is {earliest_position} and the latest is {latest_position}. '
            f'{retained_count} committed change(s) remain readable. Rebuild the current '
            f'view and resume from position {latest_position}.'
        )


class ChangeEvent:
    """A single committed document change.

    Attributes:
        position: gapless, monotonically increasing log position.
        document_key: value of the changed document's ``_id`` (stable identity).
        revision: per-document, 1-based version. A delete followed by a new
            insert with the same ``_id`` restarts at revision 1 and is a new
            fact, distinguishable from the previous incarnation.
        operation_type: one of the ``OPERATION_*`` constants.
        changed_fields: sorted list of the top-level fields that differ
            (empty for inserts and deletes, which affect the whole document).
        full_document: deep copy of the document after the write, or ``None``
            for deletes. A ``None`` full document together with
            ``operation_type == 'delete'`` is the explicit tombstone telling
            readers when a document became unobtainable.
        batch_id: identifier shared by every change of one bulk write, or
            ``None`` for writes issued through the single-document APIs.
        batch_index: zero-based index of the request inside the bulk write, or
            ``None`` outside of a bulk write.
        namespace: ``'<database>.<collection>'`` the change belongs to.
    """

    __slots__ = (
        'position',
        'document_key',
        'revision',
        'operation_type',
        'changed_fields',
        'full_document',
        'batch_id',
        'batch_index',
        'namespace',
    )

    def __init__(
        self,
        position,
        document_key,
        revision,
        operation_type,
        changed_fields,
        full_document,
        batch_id,
        batch_index,
        namespace,
    ):
        self.position = position
        self.document_key = document_key
        self.revision = revision
        self.operation_type = operation_type
        self.changed_fields = changed_fields
        self.full_document = full_document
        self.batch_id = batch_id
        self.batch_index = batch_index
        self.namespace = namespace

    def __repr__(self):
        return (
            f'ChangeEvent(position={self.position}, document_key={self.document_key!r}, '
            f"revision={self.revision}, operation_type='{self.operation_type}', "
            f'batch_id={self.batch_id!r}, batch_index={self.batch_index})'
        )

    def __eq__(self, other):
        if not isinstance(other, ChangeEvent):
            return NotImplemented
        return self.position == other.position and self.namespace == other.namespace

    def __hash__(self):
        return hash((self.namespace, self.position))

    def to_dict(self):
        return {
            'position': self.position,
            'document_key': self.document_key,
            'revision': self.revision,
            'operation_type': self.operation_type,
            'changed_fields': list(self.changed_fields),
            'full_document': copy.deepcopy(self.full_document),
            'batch_id': self.batch_id,
            'batch_index': self.batch_index,
            'namespace': self.namespace,
        }


class ChangeTracker:
    """Append-only, bounded log of committed changes for one collection."""

    def __init__(self, namespace, history_window=DEFAULT_HISTORY_WINDOW):
        self._namespace = namespace
        self._history = []
        self._history_window = history_window
        # Never reset, even when events leave the window: positions stay unique
        # and gapless over the whole lifetime of the tracker.
        self._next_position = 1
        self._revisions = {}
        self._lock = threading.RLock()

    @property
    def namespace(self):
        return self._namespace

    @property
    def history_window(self):
        return self._history_window

    @property
    def earliest_position(self):
        """Oldest position still readable, or ``None`` before any change."""
        with self._lock:
            return self._history[0].position if self._history else None

    @property
    def latest_position(self):
        """Most recent committed position, or 0 before any change."""
        with self._lock:
            return self._next_position - 1

    def configure_history_window(self, history_window):
        """Resize the retained window, immediately dropping overflowed events."""
        if history_window < 1:
            raise ValueError('history_window must be a positive integer')
        with self._lock:
            self._history_window = history_window
            if len(self._history) > history_window:
                del self._history[:-history_window]

    def record_change(self, operation_type, document_key, full_document, changed_fields=None):
        """Append a committed change and return its :class:`ChangeEvent`.

        Must be called *after* the write has been committed to the store.
        Failed or no-op writes must not call this method, so they cannot occupy
        a position.
        """
        with self._lock:
            position = self._next_position
            self._next_position += 1
            if operation_type == OPERATION_DELETE:
                revision = self._revisions.pop(document_key, 0) + 1
                stored_document = None
            else:
                revision = self._revisions.get(document_key, 0) + 1
                self._revisions[document_key] = revision
                stored_document = copy.deepcopy(full_document)
            bulk = _bulk_context.get()
            batch_id = bulk['batch_id'] if bulk else None
            batch_index = bulk['batch_index'] if bulk else None
            event = ChangeEvent(
                position=position,
                document_key=document_key,
                revision=revision,
                operation_type=operation_type,
                changed_fields=list(changed_fields or []),
                full_document=stored_document,
                batch_id=batch_id,
                batch_index=batch_index,
                namespace=self._namespace,
            )
            self._history.append(event)
            if len(self._history) > self._history_window:
                del self._history[:-self._history_window]
            return event

    def read_changes_after(self, last_position, batch_id=None):
        """Return committed events strictly after ``last_position``.

        ``last_position=0`` returns the full retained history. Raises
        :class:`StalePositionError` when the requested position has already
        left the retention window. Pass ``batch_id`` to restrict the result to
        a single bulk write.
        """
        with self._lock:
            self._assert_readable(last_position)
            events = [
                event
                for event in self._history
                if event.position > last_position
                and (batch_id is None or event.batch_id == batch_id)
            ]
            return copy.deepcopy(events)

    def get_change(self, position):
        """Return a single committed event at ``position`` (deep copy)."""
        with self._lock:
            self._assert_readable(position - 1)
            for event in self._history:
                if event.position == position:
                    return copy.deepcopy(event)
            raise StalePositionError(
                position,
                self.earliest_position,
                self.latest_position,
                len(self._history),
            )

    def _assert_readable(self, last_position):
        if last_position < 0:
            raise ValueError('last_position must be a non-negative integer')
        if self._history and last_position < self._history[0].position - 1:
            raise StalePositionError(
                requested_position=last_position,
                earliest_position=self._history[0].position,
                latest_position=self.latest_position,
                retained_count=len(self._history),
            )

    def _drop_state(self):
        """Reset every tracked state when the owning collection is dropped."""
        with self._lock:
            self._history = []
            self._revisions = {}
            self._next_position = 1


def new_batch_id():
    return uuid.uuid4().hex


def compute_changed_fields(before, after):
    """Sorted top-level field names that differ between two documents."""
    unchanged = {key for key in before if key in after and before.get(key) == after.get(key)}
    return sorted(set(before).union(after) - unchanged)


class _BulkWriteContext:
    """Context manager tagging every committed change of one bulk write."""

    def __init__(self, batch_id):
        self._batch_id = batch_id
        self._token = None

    def set_step(self, batch_index):
        _bulk_context.set({'batch_id': self._batch_id, 'batch_index': batch_index})

    def __enter__(self):
        self._token = _bulk_context.set({'batch_id': self._batch_id, 'batch_index': 0})
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        _bulk_context.reset(self._token)
        return False
