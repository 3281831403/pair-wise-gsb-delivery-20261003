import os

import pytest

from tinydb import TinyDB, CachingMiddlewareConflictError
from tinydb.middlewares import CachingMiddleware
from tinydb.storages import MemoryStorage, JSONStorage

doc = {'none': [None, None], 'int': 42, 'float': 3.1415899999999999,
       'list': ['LITE', 'RES_ACID', 'SUS_DEXT'],
       'dict': {'hp': 13, 'sp': 5},
       'bool': [True, False, True, False]}


def test_caching(storage):
    # Write contents
    storage.write(doc)

    # Verify contents
    assert doc == storage.read()


def test_caching_read():
    db = TinyDB(storage=CachingMiddleware(MemoryStorage))
    assert db.all() == []


def test_caching_write_many(storage):
    storage.WRITE_CACHE_SIZE = 3

    # Storage should be still empty
    assert storage.memory is None

    # Write contents
    for x in range(2):
        storage.write(doc)
        assert storage.memory is None  # Still cached

    storage.write(doc)

    # Verify contents: Cache should be emptied and written to storage
    assert storage.memory


def test_caching_flush(storage):
    # Write contents
    for _ in range(CachingMiddleware.WRITE_CACHE_SIZE - 1):
        storage.write(doc)

    # Not yet flushed...
    assert storage.memory is None

    storage.write(doc)

    # Verify contents: Cache should be emptied and written to storage
    assert storage.memory


def test_caching_flush_manually(storage):
    # Write contents
    storage.write(doc)

    storage.flush()

    # Verify contents: Cache should be emptied and written to storage
    assert storage.memory


def test_caching_write(storage):
    # Write contents
    storage.write(doc)

    storage.close()

    # Verify contents: Cache should be emptied and written to storage
    assert storage.storage.memory


def test_nested():
    storage = CachingMiddleware(MemoryStorage)
    storage()  # Initialization

    # Write contents
    storage.write(doc)

    # Verify contents
    assert doc == storage.read()


def test_caching_json_write(tmpdir):
    path = str(tmpdir.join('test.db'))

    with TinyDB(path, storage=CachingMiddleware(JSONStorage)) as db:
        db.insert({'key': 'value'})

    # Verify database filesize
    statinfo = os.stat(path)
    assert statinfo.st_size != 0

    # Assert JSON file has been closed
    assert db._storage._handle.closed

    del db

    # Reopen database
    with TinyDB(path, storage=CachingMiddleware(JSONStorage)) as db:
        assert db.all() == [{'key': 'value'}]


def test_caching_rejects_use_after_close(tmpdir):
    path = str(tmpdir.join('closed.db'))
    db = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db.insert({'key': 'value'})
    db.close()

    with pytest.raises(ValueError, match='closed'):
        db.insert({'key': 'again'})

    with pytest.raises(ValueError, match='closed'):
        db.all()

    with TinyDB(path, storage=CachingMiddleware(JSONStorage)) as reopened:
        assert reopened.all() == [{'key': 'value'}]


def test_caching_flush_only_writes_dirty_tables(tmpdir):
    path = str(tmpdir.join('shared.db'))

    db_a = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_a.table('stats').insert({'name': 'init'})
    db_a.table('writes').insert({'id': 0})
    db_a.storage.flush()

    # A reads both tables into its cache and modifies only ``writes``.
    assert db_a.table('stats').all() == [{'name': 'init'}]
    assert db_a.table('writes').all() == [{'id': 0}]
    db_a.table('writes').insert({'id': 1})
    assert db_a.storage.dirty_tables == frozenset({'writes'})

    # B opens the same file and modifies ``stats``.
    db_b = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_b.table('stats').insert({'name': 'from_b'})
    db_b.storage.flush()
    db_b.close()

    # A's flush must only write back ``writes`` and keep B's stats update.
    db_a.storage.flush()
    assert db_a.storage._cache_modified_count == 0
    assert db_a.storage.dirty_tables == frozenset()

    with TinyDB(path, storage=JSONStorage) as reader:
        assert reader.table('writes').all() == [{'id': 0}, {'id': 1}]
        assert reader.table('stats').all() == [
            {'name': 'init'}, {'name': 'from_b'}
        ]

    # A's own cached view reflects both updates as well.
    assert db_a.table('writes').all() == [{'id': 0}, {'id': 1}]
    assert db_a.table('stats').all() == [
        {'name': 'init'}, {'name': 'from_b'}
    ]
    db_a.close()


def test_caching_flush_conflict_is_atomic(tmpdir):
    path = str(tmpdir.join('conflict.db'))

    db_a = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_a.table('stats').insert({'v': 1})
    db_a.table('writes').insert({'v': 1})
    db_a.storage.flush()

    # Round two: A modifies both tables before flushing.
    db_a.table('stats').update({'v': 2})
    db_a.table('writes').insert({'v': 2})
    assert db_a.storage.dirty_tables == frozenset({'stats', 'writes'})

    # B changes one of the tables A has pending changes for.
    db_b = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_b.table('stats').update({'v': 99})
    db_b.storage.flush()
    db_b.close()

    # The file on disk must not contain any of A's pending changes.
    with TinyDB(path, storage=JSONStorage) as reader:
        assert reader.table('stats').all() == [{'v': 99}]
        assert reader.table('writes').all() == [{'v': 1}]

    with pytest.raises(CachingMiddlewareConflictError) as exc_info:
        db_a.storage.flush()

    # Public error report identifies the conflicting table and both states.
    error = exc_info.value
    assert error.table_name == 'stats'
    assert error.conflicts == {
        'stats': {
            'local': {'1': {'v': 2}},
            'remote': {'1': {'v': 99}},
        }
    }
    assert error.local == {'1': {'v': 2}}
    assert error.remote == {'1': {'v': 99}}
    assert 'stats' in str(error)

    # Nothing was written: the non-conflicting table must not have been
    # written ahead of the failure either.
    with TinyDB(path, storage=JSONStorage) as reader:
        assert reader.table('stats').all() == [{'v': 99}]
        assert reader.table('writes').all() == [{'v': 1}]

    # A can still read all of its uncommitted local changes, and both tables
    # remain tracked as dirty for a retry.
    assert db_a.storage.cache['stats'] == {'1': {'v': 2}}
    assert db_a.storage.cache['writes'] == {
        '1': {'v': 1}, '2': {'v': 2}
    }
    assert db_a.table('stats').all() == [{'v': 2}]
    assert db_a.table('writes').all() == [{'v': 1}, {'v': 2}]
    assert db_a.storage.dirty_tables == frozenset({'stats', 'writes'})
    assert db_a.storage._cache_modified_count == 2

    db_a.storage.resolve_conflict('stats')
    db_a.close()


def test_caching_resolve_conflict_and_threshold_flush(tmpdir):
    path = str(tmpdir.join('resolve_threshold.db'))

    db_a = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_a.table('stats').insert({'v': 1})
    db_a.table('writes').insert({'v': 1})
    db_a.storage.flush()

    db_a.table('stats').update({'v': 2})
    db_a.table('writes').insert({'v': 2})

    db_b = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_b.table('stats').update({'v': 99})
    db_b.storage.flush()
    db_b.close()

    with pytest.raises(CachingMiddlewareConflictError):
        db_a.storage.flush()

    # Resolve by accepting the remote stats table; writes stays pending.
    db_a.storage.resolve_conflict('stats')
    assert db_a.storage.dirty_tables == frozenset({'writes'})
    assert db_a.table('stats').all() == [{'v': 99}]

    # Keep editing and let the write-cache threshold trigger the flush.
    db_a.storage.WRITE_CACHE_SIZE = 3
    db_a.table('writes').insert({'v': 3})
    assert db_a.storage._cache_modified_count == 0
    assert db_a.storage.dirty_tables == frozenset()

    with TinyDB(path, storage=JSONStorage) as reader:
        assert reader.table('stats').all() == [{'v': 99}]
        assert reader.table('writes').all() == [
            {'v': 1}, {'v': 2}, {'v': 3}
        ]

    db_a.close()


def test_caching_resolve_conflict_with_merged_value_and_close(tmpdir):
    path = str(tmpdir.join('resolve_close.db'))

    db_a = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_a.table('stats').insert({'v': 1})
    db_a.table('writes').insert({'v': 1})
    db_a.storage.flush()

    db_a.table('stats').update({'v': 2})

    db_b = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_b.table('stats').update({'v': 99})
    db_b.storage.flush()
    db_b.close()

    with pytest.raises(CachingMiddlewareConflictError):
        db_a.storage.flush()

    # Resolve with an explicit merged table state, then flush via close().
    db_a.storage.resolve_conflict('stats', {'1': {'v': 'merged'}})
    assert db_a.storage.dirty_tables == frozenset({'stats'})

    db_a.close()
    assert db_a.storage._closed is True

    with TinyDB(path, storage=JSONStorage) as reader:
        assert reader.table('stats').all() == [{'v': 'merged'}]
        assert reader.table('writes').all() == [{'v': 1}]


def test_caching_close_preserves_pending_state_on_conflict(tmpdir):
    path = str(tmpdir.join('close_conflict.db'))

    db_a = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_a.table('stats').insert({'v': 1})
    db_a.table('writes').insert({'v': 1})
    db_a.storage.flush()

    db_a.table('stats').update({'v': 2})
    db_a.table('writes').insert({'v': 2})

    db_b = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_b.table('stats').update({'v': 99})
    db_b.storage.flush()
    db_b.close()

    # An early close must surface the conflict instead of dropping the cache.
    with pytest.raises(CachingMiddlewareConflictError):
        db_a.close()

    assert db_a.storage._closed is False
    assert db_a.storage.dirty_tables == frozenset({'stats', 'writes'})
    assert db_a.storage._cache_modified_count == 2
    assert db_a.table('writes').all() == [{'v': 1}, {'v': 2}]

    # The storage is still usable: resolve and close cleanly.
    db_a.storage.resolve_conflict('stats')
    db_a.close()
    assert db_a.storage._closed is True

    with TinyDB(path, storage=JSONStorage) as reader:
        assert reader.table('stats').all() == [{'v': 99}]
        assert reader.table('writes').all() == [{'v': 1}, {'v': 2}]


def test_caching_flush_with_update_and_drop_in_one_batch(tmpdir):
    path = str(tmpdir.join('update_drop.db'))

    db_a = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_a.table('stats').insert({'v': 1})
    db_a.table('writes').insert({'v': 1})
    db_a.table('extra').insert({'v': 1})
    db_a.storage.flush()

    # Same uncommitted batch: update one table and drop another.
    db_a.table('writes').insert({'v': 2})
    db_a.drop_table('extra')
    assert db_a.storage.dirty_tables == frozenset({'writes', 'extra'})

    # B modifies a table that A does not touch in this batch.
    db_b = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_b.table('stats').insert({'v': 2})
    db_b.storage.flush()
    db_b.close()

    db_a.storage.flush()

    with TinyDB(path, storage=JSONStorage) as reader:
        assert reader.tables() == {'stats', 'writes'}
        assert reader.table('writes').all() == [{'v': 1}, {'v': 2}]
        assert reader.table('stats').all() == [{'v': 1}, {'v': 2}]

    db_a.close()


def test_caching_conflict_on_dropped_table(tmpdir):
    path = str(tmpdir.join('dropped_conflict.db'))

    db_a = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_a.table('stats').insert({'v': 1})
    db_a.table('writes').insert({'v': 1})
    db_a.storage.flush()

    # A drops stats while B inserts into it.
    db_a.drop_table('stats')
    assert db_a.storage.dirty_tables == frozenset({'stats'})

    db_b = TinyDB(path, storage=CachingMiddleware(JSONStorage))
    db_b.table('stats').insert({'v': 99})
    db_b.storage.flush()
    db_b.close()

    with pytest.raises(CachingMiddlewareConflictError) as exc_info:
        db_a.storage.flush()

    error = exc_info.value
    assert error.table_name == 'stats'
    assert error.local is None
    assert error.remote == {'1': {'v': 1}, '2': {'v': 99}}

    # The pending drop is preserved for the retry.
    assert 'stats' not in db_a.storage.cache
    assert db_a.storage.dirty_tables == frozenset({'stats'})

    # Accept the remote state and finish without a pending change.
    db_a.storage.resolve_conflict('stats')
    assert db_a.storage.dirty_tables == frozenset()
    db_a.close()
