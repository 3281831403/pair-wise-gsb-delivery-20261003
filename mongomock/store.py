import collections
import contextlib
import datetime
import functools
import itertools
import threading

import mongomock
from mongomock.read_time import normalize_read_time
from mongomock.thread import RWLock


TTLIndexCleanupReceipt = collections.namedtuple(
    'TTLIndexCleanupReceipt',
    (
        'sequence',
        'index_name',
        'cleanup_at',
        'declared_expired_ids',
        'deleted_ids',
        'already_removed_ids',
        'committed',
        'phase',
    ),
)

TTLReadObservation = collections.namedtuple(
    'TTLReadObservation',
    ('sequence', 'read_time', 'scope_id', 'expired_by_index'),
)


class TTLReadLease:
    """A tracked logical read lease.

    Leases are observational credentials for an in-flight snapshot read.  They
    never pin documents and never block physical TTL cleanup: a canceled or
    closed lease is simply removed from the active registry.
    """

    def __init__(self, store, lease_id, read_time):
        self._store = store
        self.lease_id = lease_id
        self.read_time = read_time
        self.cancelled = False
        self.closed = False

    def cancel(self):
        self.cancelled = True
        self._store.discard_read_lease(self.lease_id)

    def close(self):
        if not self.closed:
            self.closed = True
            self._store.discard_read_lease(self.lease_id)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


class ServerStore:
    """Object holding the data for a whole server (many databases)."""

    def __init__(self):
        self._databases = {}

    def __getitem__(self, db_name):
        try:
            return self._databases[db_name]
        except KeyError:
            db = self._databases[db_name] = DatabaseStore()
            return db

    def __contains__(self, db_name):
        return self[db_name].is_created

    def list_created_database_names(self):
        return [name for name, db in self._databases.items() if db.is_created]

    def cleanup_expired(self, now=None, *, phase='automatic'):
        """Run physical TTL cleanup across every database and collection."""
        return {
            database_name: database.cleanup_expired(now, phase=phase)
            for database_name, database in self._databases.items()
        }


class DatabaseStore:
    """Object holding the data for a database (many collections)."""

    def __init__(self):
        self._collections = {}

    def __getitem__(self, col_name):
        try:
            return self._collections[col_name]
        except KeyError:
            col = self._collections[col_name] = CollectionStore(col_name)
            return col

    def __contains__(self, col_name):
        return self[col_name].is_created

    def list_created_collection_names(self):
        return [name for name, col in self._collections.items() if col.is_created]

    def cleanup_expired(self, now=None, *, phase='automatic'):
        return {
            collection_name: collection.cleanup_expired(now, phase=phase)
            for collection_name, collection in self._collections.items()
        }

    def create_collection(self, name):
        col = self[name]
        col.create()
        return col

    def rename(self, name, new_name):
        col = self._collections.pop(name, CollectionStore(new_name))
        col.name = new_name
        self._collections[new_name] = col

    @property
    def is_created(self):
        return any(col.is_created for col in self._collections.values())


class CollectionStore:
    """Object holding the data for a collection."""

    def __init__(self, name):
        self._documents = collections.OrderedDict()
        self.indexes = {}
        self._is_force_created = False
        self.name = name
        self._ttl_indexes = {}

        # Credentials for logical observations (point-in-time reads) and for
        # physical TTL cleanup commits, kept separately on purpose.
        self._cleanup_receipts = {}
        self._cleanup_history = collections.deque(maxlen=256)
        self._read_receipt_history = collections.deque(maxlen=256)
        self._last_read_receipt = None
        self._last_expired_documents = {}
        self._read_leases = {}
        self._receipt_lock = threading.RLock()
        self._cleanup_sequence = itertools.count(1)
        self._read_sequence = itertools.count(1)
        self._lease_sequence = itertools.count(1)

        # 694 - Lock for safely iterating and mutating OrderedDicts
        self._rwlock = RWLock()

    def create(self):
        self._is_force_created = True

    @property
    def is_created(self):
        return self._documents or self.indexes or self._is_force_created

    @property
    def ttl_cleanup_receipts(self):
        return dict(self._cleanup_receipts)

    @property
    def ttl_cleanup_history(self):
        return tuple(self._cleanup_history)

    @property
    def ttl_read_receipts(self):
        return tuple(self._read_receipt_history)

    @property
    def last_ttl_read_receipt(self):
        return self._last_read_receipt

    @property
    def active_ttl_read_leases(self):
        return dict(self._read_leases)

    def discard_read_lease(self, lease_id):
        with self._receipt_lock:
            self._read_leases.pop(lease_id, None)

    @contextlib.contextmanager
    def read_lease(self, read_time=None):
        anchor = normalize_read_time(read_time)
        lease_id = next(self._lease_sequence)
        lease = TTLReadLease(self, lease_id, anchor)
        with self._receipt_lock:
            self._read_leases[lease_id] = lease
        try:
            yield lease
        except BaseException:
            lease.cancelled = True
            raise
        finally:
            lease.close()

    def drop(self):
        self._documents = collections.OrderedDict()
        self.indexes = {}
        self._ttl_indexes = {}
        self._is_force_created = False
        self._cleanup_receipts = {}
        self._cleanup_history.clear()
        self._read_receipt_history.clear()
        self._last_read_receipt = None
        self._last_expired_documents = {}
        self._read_leases.clear()

    def create_index(self, index_name, index_dict):
        self.indexes[index_name] = index_dict
        if index_dict.get('expireAfterSeconds') is not None:
            self._ttl_indexes[index_name] = index_dict

    def drop_index(self, index_name):
        self._remove_expired_documents()

        # The main index object should raise a KeyError, but the
        # TTL indexes have no meaning to the outside.
        del self.indexes[index_name]
        self._ttl_indexes.pop(index_name, None)
        self._cleanup_receipts.pop(index_name, None)
        self._last_expired_documents.pop(index_name, None)

    @property
    def is_empty(self):
        self._remove_expired_documents()
        return not self._documents

    def __contains__(self, key):
        self._remove_expired_documents()
        with self._rwlock.reader():
            return key in self._documents

    def __getitem__(self, key):
        self._remove_expired_documents()
        with self._rwlock.reader():
            return self._documents[key]

    def __setitem__(self, key, val):
        with self._rwlock.writer():
            self._documents[key] = val

    def __delitem__(self, key):
        with self._rwlock.writer():
            del self._documents[key]

    def __len__(self):
        self._remove_expired_documents()
        with self._rwlock.reader():
            return len(self._documents)

    @property
    def documents(self):
        self._remove_expired_documents()
        with self._rwlock.reader():
            yield from self._documents.values()

    def documents_at(self, read_time, *, scope_id=None):
        """Return the documents visible at ``read_time`` without deleting.

        Every TTL index is evaluated against the same anchor and a read
        observation receipt is recorded.  This is the logical-observation side
        of the split: it never mutates ``_documents`` and never runs physical
        cleanup.
        """
        anchor = normalize_read_time(read_time)
        with self._rwlock.reader():
            documents = list(self._documents.values())

        expired_by_index = {}
        for index_name, index in self._ttl_indexes.items():
            expired_ids = self._declared_expired_ids(index, documents, anchor)
            if expired_ids is not None:
                expired_by_index[index_name] = tuple(expired_ids)

        observation = TTLReadObservation(
            next(self._read_sequence),
            anchor,
            scope_id,
            dict(expired_by_index),
        )
        with self._receipt_lock:
            self._last_read_receipt = observation
            self._read_receipt_history.append(observation)

        expired_ids = set()
        for declared in expired_by_index.values():
            expired_ids.update(declared)
        if expired_ids:
            return [doc for doc in documents if doc['_id'] not in expired_ids]
        return documents

    def cleanup_expired(self, now=None, *, phase='automatic'):
        """Physically remove documents declared expired by each TTL index.

        Returns a mapping of index name to its committed
        :class:`TTLIndexCleanupReceipt`.  ``now`` defaults to the current
        mongomock clock, preserving the legacy trigger path.
        """
        if now is None:
            now = mongomock.utcnow()
        anchor = normalize_read_time(now)
        reports = {}
        for index_name, index in self._ttl_indexes.items():
            receipt = self._expire_documents(
                index, anchor, phase=phase, index_name=index_name
            )
            if receipt is not None:
                reports[index_name] = receipt
        return reports

    def _remove_expired_documents(self, ttl_now=None):
        # Legacy eager TTL trigger used by the read/len/contains paths.
        self.cleanup_expired(ttl_now)

    @staticmethod
    def _ttl_rule(index):
        # Ignore non-integer expireAfterSeconds values and compound keys,
        # matching the original TTL rules.
        try:
            expiry = int(index['expireAfterSeconds'])
        except (KeyError, TypeError, ValueError):
            return None
        if len(index['key']) > 1:
            return None
        ttl_field_name = next(iter(index['key']))[0]
        return expiry, ttl_field_name

    def _declared_expired_ids(self, index, documents, ttl_now):
        rule = self._ttl_rule(index)
        if rule is None:
            return None
        expiry, ttl_field_name = rule
        return [
            document['_id']
            for document in documents
            if self._value_meets_expiry(
                document.get(ttl_field_name), expiry, ttl_now
            )
        ]

    def _expire_documents(
        self, index, ttl_now=None, phase='automatic', index_name=None
    ):
        # TODO(juannyg): use a caching mechanism to avoid re-expiring the documents if
        # we just did and no document was added / updated
        rule = self._ttl_rule(index)
        if rule is None:
            return None

        if ttl_now is None:
            ttl_now = mongomock.utcnow()
        ttl_now = normalize_read_time(ttl_now)
        if index_name is None:
            index_name = next(
                (
                    name
                    for name, candidate in self._ttl_indexes.items()
                    if candidate is index
                ),
                'unknown',
            )

        with self._rwlock.reader():
            documents = list(self._documents.values())
        expired_ids = self._declared_expired_ids(index, documents, ttl_now)

        deleted_ids = []
        already_removed_ids = []
        for exp_id in expired_ids:
            try:
                del self[exp_id]
            except KeyError:
                already_removed_ids.append(exp_id)
            else:
                deleted_ids.append(exp_id)

        receipt = TTLIndexCleanupReceipt(
            next(self._cleanup_sequence),
            index_name,
            ttl_now,
            tuple(expired_ids),
            tuple(deleted_ids),
            tuple(already_removed_ids),
            True,
            phase,
        )
        with self._receipt_lock:
            self._cleanup_receipts[index_name] = receipt
            self._cleanup_history.append(receipt)
        self._last_expired_documents[index_name] = list(deleted_ids)
        return receipt

    def _value_meets_expiry(self, val, expiry, ttl_now):
        try:
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                elapsed_seconds = float(ttl_now) - float(val)
            else:
                val_to_compare = _get_min_datetime_from_value(val)
                if isinstance(ttl_now, (int, float)) and not isinstance(
                    ttl_now, bool
                ):
                    elapsed_seconds = float(ttl_now) - float(val_to_compare)
                elif isinstance(ttl_now, datetime.datetime) and isinstance(
                    val_to_compare, datetime.datetime
                ):
                    elapsed_seconds = (
                        ttl_now - val_to_compare
                    ).total_seconds()
                else:
                    return False
            return elapsed_seconds >= expiry
        except TypeError:
            return False


def _get_min_datetime_from_value(val):
    if not val:
        return datetime.datetime.max
    if isinstance(val, list):
        return functools.reduce(_min_dt, [datetime.datetime.max, *val])
    return val


def _min_dt(dt1, dt2):
    try:
        return dt1 if dt1 < dt2 else dt2
    except TypeError:
        return dt1
