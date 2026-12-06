import collections
import copy
import hashlib
import threading

from collections.abc import Mapping

import mongomock
from mongomock import BulkWriteError


DEFAULT_JOURNAL_COLLECTION = '_group_commit_journal'

_AGGREGATE_RESULT_TEMPLATE = {
    'nModified': 0,
    'nUpserted': 0,
    'nMatched': 0,
    'writeErrors': [],
    'upserted': [],
    'writeConcernErrors': [],
    'nRemoved': 0,
    'nInserted': 0,
}


class GroupCommitError(Exception):
    """Raised when at least one group could not be applied atomically.

    The ``details`` mapping holds the per-group outcome of the commit, including the
    index (both local to the failing group and global to the full request) of the
    write that forced the rollback.
    """

    def __init__(self, message, details):
        super().__init__(message)
        self._details = details

    @property
    def details(self):
        return self._details


class GroupCommitResult:
    """Outcome of a :meth:`Collection.commit_groups` call.

    Every group from the request is represented exactly once, in the order it was
    processed. Groups that had already been committed during a previous attempt are
    reported as ``skipped`` and their writes are never applied twice.
    """

    def __init__(self, collection_name, journal_name, group_results, aggregate_result):
        self._collection_name = collection_name
        self._journal_name = journal_name
        self._group_results = group_results
        self._aggregate_result = aggregate_result

    @property
    def collection_name(self):
        return self._collection_name

    @property
    def journal_name(self):
        return self._journal_name

    @property
    def group_results(self):
        return self._group_results

    @property
    def bulk_api_result(self):
        """Aggregate counters over the groups actually applied during this call."""
        return self._aggregate_result

    @property
    def committed_groups(self):
        return [group for group in self._group_results if group['status'] == 'committed']

    @property
    def skipped_groups(self):
        return [group for group in self._group_results if group['status'] == 'skipped']

    @property
    def aborted_groups(self):
        return [group for group in self._group_results if group['status'] == 'aborted']

    @property
    def acknowledged(self):
        return True

    def group(self, group_id):
        for group_result in self._group_results:
            if group_result['group'] == group_id:
                return group_result
        raise KeyError(group_id)


class _GroupCommitManager:
    """Holds the durable commit bookkeeping for one target collection."""

    def __init__(self, collection, journal_name):
        self._collection = collection
        self._target_store = collection._store
        self._journal_name = journal_name
        self._journal = collection.database[journal_name]
        self._group_locks = collections.defaultdict(threading.Lock)
        self._group_locks_guard = threading.Lock()
        self._seq_lock = threading.Lock()
        self._next_seq = self._recover_next_seq()
        self._journal.create_index(
            [('collection', 1), ('group', 1)],
            unique=True,
            name='uniq_group_commit_collection_group',
        )
        # Test-only interception point, fired after every group is journalized.
        self.on_group_applied = None

    def _recover_next_seq(self):
        existing_seqs = [
            doc['seq']
            for doc in self._journal.find({'seq': {'$exists': True}})
            if isinstance(doc.get('seq'), int)
        ]
        return max(existing_seqs, default=-1) + 1

    def _lock_for_group(self, group_id):
        with self._group_locks_guard:
            return self._group_locks[group_id]

    def commit(self, groups, ordered=False):
        normalized_groups, global_indices = _normalize_groups(groups)
        aggregate_result = copy.deepcopy(_AGGREGATE_RESULT_TEMPLATE)
        group_results = []

        for (group_id, requests), global_index in zip(normalized_groups, global_indices):
            group_result = self._commit_one_group(
                group_id, requests, global_index, aggregate_result
            )
            group_results.append(group_result)
            if ordered and group_result['status'] == 'aborted':
                break

        if any(group['status'] == 'aborted' for group in group_results):
            aborted = [group for group in group_results if group['status'] == 'aborted']
            aborted_ids = ', '.join(group['group'] for group in aborted)
            raise GroupCommitError(
                f'Group commit failed for group(s): {aborted_ids}',
                {
                    'collection': self._collection.full_name,
                    'journal': self._journal_name,
                    'writeErrors': [
                        error
                        for group in aborted
                        for error in group['writeErrors']
                    ],
                    'groupResults': group_results,
                },
            )

        return GroupCommitResult(
            self._collection.full_name, self._journal_name, group_results, aggregate_result
        )

    def _commit_one_group(self, group_id, requests, global_index, aggregate_result):
        with self._lock_for_group(group_id):
            group_result = self._apply_group(group_id, requests, global_index, aggregate_result)
        if self.on_group_applied is not None:
            self.on_group_applied(group_result)
        return group_result

    def _apply_group(self, group_id, requests, global_index, aggregate_result):
        record = self._journal.find_one({'_id': self._record_id(group_id)})
        if record is not None and record['status'] == 'committed':
            return {
                'group': group_id,
                'status': 'skipped',
                'credential': record['credential'],
                'generation': record['generation'],
                'seq': record['seq'],
                'requestCount': record['requestCount'],
                'reason': 'already committed in a previous attempt',
            }

        fingerprint = _fingerprint_requests(requests)
        generation = 1
        reason = 'first attempt'
        if record is not None:
            generation = record['generation'] + 1
            reason = (
                'retry after aborted attempt'
                if record['status'] == 'aborted'
                else 'retry of an incomplete attempt'
            )
            if record.get('fingerprint') != fingerprint:
                reason += '; request payload changed'

        snapshot = copy.deepcopy(self._target_store._documents)
        try:
            bulk_result = self._collection.bulk_write(requests, ordered=True).bulk_api_result
        except BulkWriteError as error:
            # Roll back every write performed by this group.
            self._target_store._documents = snapshot
            write_errors = error.details.get('writeErrors', [])
            first_error = write_errors[0] if write_errors else {'index': 0}
            local_index = first_error.get('index', 0)
            failure = {
                'group': group_id,
                'groupIndex': local_index,
                'index': global_index + local_index,
                'code': first_error.get('code'),
                'errmsg': first_error.get('errmsg'),
            }
            aborted_record = {
                '_id': self._record_id(group_id),
                'collection': self._collection.full_name,
                'group': group_id,
                'status': 'aborted',
                'generation': generation,
                'reason': reason,
                'credential': _credential(self._collection.full_name, group_id),
                'fingerprint': fingerprint,
                'requestCount': len(requests),
                'writeErrors': [failure],
                'attemptedAt': mongomock.utcnow(),
            }
            self._upsert_journal_record(aborted_record)
            return {
                'group': group_id,
                'status': 'aborted',
                'generation': generation,
                'reason': reason,
                'credential': aborted_record['credential'],
                'requestCount': len(requests),
                'writeErrors': [failure],
            }

        with self._seq_lock:
            seq = self._next_seq
            self._next_seq += 1

        committed_record = {
            '_id': self._record_id(group_id),
            'collection': self._collection.full_name,
            'group': group_id,
            'status': 'committed',
            'generation': generation,
            'reason': reason,
            'credential': _credential(self._collection.full_name, group_id),
            'fingerprint': fingerprint,
            'requestCount': len(requests),
            'seq': seq,
            'committedAt': mongomock.utcnow(),
        }
        self._upsert_journal_record(committed_record)

        for key, value in bulk_result.items():
            if key in ('writeErrors', 'upserted', 'writeConcernErrors'):
                aggregate_result[key].extend(value)
            else:
                aggregate_result[key] += value

        return {
            'group': group_id,
            'status': 'committed',
            'generation': generation,
            'reason': reason,
            'credential': committed_record['credential'],
            'requestCount': len(requests),
            'seq': seq,
        }

    def _upsert_journal_record(self, record):
        self._journal.replace_one({'_id': record['_id']}, record, upsert=True)

    def _record_id(self, group_id):
        return f'{self._collection.full_name}\x1f{group_id}'


def get_group_commit_manager(collection, journal_name=DEFAULT_JOURNAL_COLLECTION):
    """Return the cached manager for a target collection, creating it on first use."""
    db_store = collection._db_store
    managers = getattr(db_store, '_group_commit_managers', None)
    if managers is None:
        managers = db_store._group_commit_managers = {}
    key = (collection.name, journal_name)
    manager = managers.get(key)
    if manager is None:
        manager = managers[key] = _GroupCommitManager(collection, journal_name)
    return manager


def _normalize_groups(groups):
    if isinstance(groups, Mapping):
        iterable = groups.items()
    else:
        iterable = groups

    normalized = []
    global_indices = []
    seen = set()
    global_index = 0
    for item in iterable:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise TypeError('each group must be a (group_id, requests) pair or a mapping item')
        group_id, requests = item
        if not isinstance(group_id, str) or not group_id:
            raise TypeError('group ids must be non-empty strings')
        if group_id in seen:
            raise ValueError(f'duplicated group id: {group_id}')
        requests = list(requests)
        if not requests:
            raise ValueError(f'group {group_id} must contain at least one request')
        seen.add(group_id)
        global_indices.append(global_index)
        global_index += len(requests)
        normalized.append((group_id, requests))

    if not normalized:
        raise ValueError('commit_groups requires at least one group')
    return normalized, global_indices


def _credential(full_collection_name, group_id):
    digest = hashlib.sha256(
        f'{full_collection_name}\x1f{group_id}'.encode('utf-8')
    ).hexdigest()
    return f'gc_{digest[:32]}'


def _fingerprint_requests(requests):
    return hashlib.sha256(_json_safe(requests).encode('utf-8')).hexdigest()


def _json_safe(value):
    if isinstance(value, Mapping):
        return '{' + ','.join(
            f'{_json_safe(key)}:{_json_safe(item)}' for key, item in sorted(value.items())
        ) + '}'
    if isinstance(value, (list, tuple)):
        return '[' + ','.join(_json_safe(item) for item in value) + ']'
    object_dict = getattr(value, '__dict__', None)
    if object_dict:
        return f'{type(value).__name__}{_json_safe(object_dict)}'
    return repr(value)
