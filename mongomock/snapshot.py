"""Explicit point-in-time snapshots for a mongomock collection."""

import copy
import itertools
import weakref
from collections.abc import Mapping

import mongomock
from mongomock import OperationFailure
from mongomock import filtering
from mongomock.filtering import filter_applies


_snapshot_sequence = itertools.count(1)


class SnapshotError(OperationFailure):
    """Base class for failures caused by an explicit snapshot read."""

    def __init__(self, message, *, snapshot_id=None, reason=None, code=None):
        details = {'snapshot_id': snapshot_id, 'reason': reason}
        super().__init__(message, code, details)
        self.snapshot_id = snapshot_id
        self.reason = reason


class SnapshotClosed(SnapshotError):
    """Raised when a read attempts to use an explicitly ended snapshot."""

    def __init__(self, snapshot):
        reason = snapshot.close_reason or 'snapshot was closed explicitly'
        message = (
            f'Snapshot {snapshot.snapshot_id} of {snapshot.full_name} is no '
            f'longer available: {reason}'
        )
        super().__init__(
            message,
            snapshot_id=snapshot.snapshot_id,
            reason=reason,
        )


SnapshotClosedError = SnapshotClosed


def iterate_dataset(source, spec, sort, fields, as_class):
    """Run filter, sort and projection over a live collection or snapshot."""
    dataset = source._iter_documents(spec)
    if sort:
        if isinstance(sort, dict):
            sort = sort.items()
        sort_items = list(sort)
        for sort_key, sort_direction in reversed(sort_items):
            if sort_key == '$natural':
                if sort_direction < 0:
                    dataset = iter(reversed(list(dataset)))
                continue
            if sort_key.startswith('$'):
                raise NotImplementedError(
                    f'Sorting by {sort_key} is not implemented in mongomock yet'
                )
            dataset = iter(
                sorted(
                    dataset,
                    key=lambda document: filtering.resolve_sort_key(sort_key, document),
                    reverse=sort_direction < 0,
                )
            )
    for document in dataset:
        yield source._copy_only_fields(document, fields, as_class)


class Snapshot:
    """An immutable, explicitly locked view of one collection generation."""

    def __init__(self, collection, name=None, locked_at=None):
        self._collection = collection
        self._name = name
        self._version = next(_snapshot_sequence)
        self._snapshot_id = f'snapshot-{self._version:06d}'
        self._locked_at = locked_at if locked_at is not None else mongomock.utcnow()
        self._closed = False
        self._close_reason = None
        self._closed_at = None
        self._cursors = weakref.WeakSet()
        # Deep-copy while the store read lock is held by the documents iterator.
        # Later writes and direct in-memory edits cannot reach this generation.
        self._documents = [
            copy.deepcopy(document) for document in collection._store.documents
        ]
        self._document_count = len(self._documents)

    def __repr__(self):
        return (
            f'Snapshot({self.full_name}, id={self._snapshot_id}, '
            f'status={self.status})'
        )

    @property
    def snapshot_id(self):
        return self._snapshot_id

    @property
    def id(self):
        return self._snapshot_id

    @property
    def version(self):
        return self._version

    @property
    def generation(self):
        return self._version

    @property
    def revision(self):
        return self._version

    @property
    def name(self):
        return self._name

    @property
    def collection(self):
        return self._collection

    @property
    def full_name(self):
        return self._collection.full_name

    @property
    def locked_at(self):
        return self._locked_at

    @property
    def locked_at_isoformat(self):
        locked_at = self._locked_at
        if hasattr(locked_at, 'isoformat'):
            return locked_at.isoformat()
        return str(locked_at)

    locked_at_iso = locked_at_isoformat
    locked_at_string = locked_at_isoformat
    created_at = locked_at
    captured_at = locked_at

    @property
    def document_count(self):
        return self._document_count

    @property
    def closed(self):
        return self._closed

    @property
    def is_closed(self):
        return self._closed

    @property
    def active(self):
        return not self._closed

    @property
    def status(self):
        return 'closed' if self._closed else 'active'

    @property
    def state(self):
        return self.status

    @property
    def close_reason(self):
        return self._close_reason

    @property
    def reason(self):
        return self._close_reason

    @property
    def closed_at(self):
        return self._closed_at

    def _ensure_active(self):
        if self._closed:
            raise SnapshotClosed(self)

    def _register_cursor(self, cursor):
        self._cursors.add(cursor)

    @property
    def cursors(self):
        return list(self._cursors)

    def _iter_documents(self, spec):
        self._ensure_active()
        if not self._documents:
            # Preserve filter validation for an empty locked collection.
            filter_applies(spec, {})
        return (
            document
            for document in self._documents
            if filter_applies(spec, document)
        )

    def _copy_only_fields(self, document, fields, container):
        return self._collection._copy_only_fields(document, fields, container)

    def _get_dataset(self, spec, sort, fields, as_class):
        return iterate_dataset(self, spec, sort, fields, as_class)

    def find(self, *args, **kwargs):
        """Return an independent cursor reading only this locked generation."""
        self._ensure_active()
        kwargs.pop('snapshot', None)
        return self._collection.find(*args, snapshot=self, **kwargs)

    def find_one(self, filter=None, *args, **kwargs):
        """Return the first matching locked document, or ``None``."""
        if filter is None:
            filter = {}
        if not isinstance(filter, Mapping):
            filter = {'_id': filter}
        try:
            return next(self.find(filter, *args, **kwargs))
        except StopIteration:
            return None

    def close(self, reason=None):
        """End this snapshot version while retaining its report data."""
        if not self._closed:
            self._closed = True
            self._close_reason = reason or 'snapshot ended explicitly'
            self._closed_at = mongomock.utcnow()
        return self

    def end(self, reason=None):
        return self.close(reason)

    def release(self, reason=None):
        return self.close(reason)

    def report(self):
        """Return provenance and lock metadata for this snapshot generation."""
        cursors = [
            {
                'snapshot_id': self._snapshot_id,
                'position': getattr(cursor, '_emitted', 0),
                'skip': cursor._skip,
                'limit': cursor._limit,
                'sort': cursor._sort,
                'projection': cursor._projection,
            }
            for cursor in list(self._cursors)
        ]
        return {
            'snapshot_id': self._snapshot_id,
            'id': self._snapshot_id,
            'version': self._version,
            'generation': self._version,
            'revision': self._version,
            'name': self._name,
            'collection': self.full_name,
            'database': self._collection.database.name,
            'locked_at': self._locked_at,
            'locked_at_isoformat': self.locked_at_isoformat,
            'locked_at_iso': self.locked_at_isoformat,
            'locked_at_string': self.locked_at_isoformat,
            'created_at': self._locked_at,
            'document_count': self._document_count,
            'status': self.status,
            'state': self.status,
            'active': self.active,
            'closed': self._closed,
            'is_closed': self._closed,
            'close_reason': self._close_reason,
            'reason': self._close_reason,
            'closed_at': self._closed_at,
            'cursor_count': len(self._cursors),
            'cursors': cursors,
        }

    def info(self):
        return self.report()

    def metadata(self):
        return self.report()

    def describe(self):
        return self.report()

    def to_dict(self):
        return self.report()

    def as_dict(self):
        return self.report()

    def summary(self):
        return self.report()

    def __enter__(self):
        self._ensure_active()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close(reason='snapshot context exited')
        return False
