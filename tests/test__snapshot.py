import datetime

import pytest

import mongomock
from mongomock.collection import Snapshot
from mongomock.collection import SnapshotClosed
from mongomock.collection import SnapshotError


def _ids(cursor):
    return [document['_id'] for document in cursor]


def _records():
    return mongomock.MongoClient()['migrator']['records']


def test_decisive_scenario_keeps_both_branches_on_old_generation():
    collection = _records()
    collection.insert_many([
        {'_id': 0, 'seq': 2, 'label': 'old-zero'},
        {'_id': 1, 'seq': 0, 'label': 'old-one'},
    ])

    snapshot = collection.snapshot(name='migration-reconcile')
    old_cursor = snapshot.find({}, sort=[('seq', 1)])
    assert next(old_cursor)['_id'] == 1

    collection.insert_one({'_id': 2, 'seq': 1, 'label': 'new-two'})
    collection.update_one({'_id': 0}, {'$set': {'label': 'edited-live'}})

    old_cursor.rewind()
    assert _ids(old_cursor) == [1, 0]
    assert old_cursor._results[0]['label'] == 'old-one'
    assert old_cursor._results[1]['label'] == 'old-zero'

    reverse_branch = old_cursor.clone().sort([('seq', -1)]).limit(2)
    assert _ids(reverse_branch) == [0, 1]

    assert _ids(collection.find({}, sort=[('seq', 1)])) == [1, 2, 0]
    assert old_cursor.provenance()['mode'] == 'snapshot'
    assert old_cursor.provenance()['snapshot_id'] == snapshot.snapshot_id
    assert reverse_branch.provenance()['snapshot_id'] == snapshot.snapshot_id
    assert reverse_branch.provenance()['locked_at'] == snapshot.locked_at
    live_provenance = collection.find().provenance()
    assert live_provenance['mode'] == 'live'
    assert live_provenance['snapshot_id'] is None


def test_report_records_lock_time_and_cursor_provenance():
    collection = _records()
    collection.insert_one({'_id': 1})
    before = datetime.datetime.utcnow()
    snapshot = collection.snapshot(name='report')
    after = datetime.datetime.utcnow()

    cursor = snapshot.find({}, sort=[('_id', 1)])
    list(cursor)
    report = snapshot.report()

    assert isinstance(snapshot, Snapshot)
    assert report['snapshot_id'] == snapshot.snapshot_id
    assert report['version'] == snapshot.version
    assert report['collection'] == 'migrator.records'
    assert report['document_count'] == 1
    assert report['status'] == 'active'
    assert isinstance(report['locked_at'], datetime.datetime)
    assert before <= report['locked_at'] <= after
    assert report['locked_at_isoformat'] == snapshot.locked_at_isoformat
    assert 'T' in report['locked_at_isoformat']
    assert snapshot.info() == report
    assert snapshot.metadata()['snapshot_id'] == snapshot.snapshot_id
    assert snapshot.describe()['status'] == 'active'
    assert snapshot.to_dict()['document_count'] == 1
    assert report['cursor_count'] >= 1
    assert any(item['sort'] == [('_id', 1)] for item in report['cursors'])
    assert cursor.snapshot is snapshot
    assert cursor.snapshot_info()['snapshot_id'] == snapshot.snapshot_id
    assert cursor.clone().provenance()['mode'] == 'snapshot'
    assert collection.find().snapshot is None


def test_empty_collection_completes_snapshot_and_later_write_stays_live():
    collection = mongomock.MongoClient()['empty_db']['records']
    snapshot = collection.snapshot()

    assert snapshot.report()['document_count'] == 0
    assert list(snapshot.find()) == []
    assert list(snapshot.find(sort=[('missing', 1)], skip=0, limit=10)) == []
    assert snapshot.find_one() is None
    assert list(snapshot.find({'missing': {'$gt': 1}})) == []

    collection.insert_one({'_id': 1})
    assert list(snapshot.find()) == []
    assert _ids(collection.find()) == [1]


def test_closed_snapshot_reports_clear_reason_to_new_and_existing_cursors():
    collection = _records()
    collection.insert_many([{'_id': 1}, {'_id': 2}])
    snapshot = collection.snapshot()
    unstarted_cursor = snapshot.find()
    exhausted_cursor = snapshot.find()
    list(exhausted_cursor)

    reason = 'version superseded by new migration run'
    snapshot.close(reason=reason)

    assert snapshot.closed is True
    assert snapshot.is_closed is True
    assert snapshot.status == 'closed'
    assert snapshot.close_reason == reason
    assert snapshot.reason == reason
    assert snapshot.report()['status'] == 'closed'
    assert snapshot.report()['close_reason'] == reason

    with pytest.raises(SnapshotClosed) as exc_info:
        list(snapshot.find())
    error = exc_info.value
    assert isinstance(error, SnapshotError)
    assert isinstance(error, mongomock.OperationFailure)
    assert snapshot.snapshot_id in str(error)
    assert reason in str(error)
    assert error.reason == reason
    assert error.snapshot_id == snapshot.snapshot_id

    with pytest.raises(SnapshotClosed):
        list(unstarted_cursor)
    with pytest.raises(SnapshotClosed):
        next(exhausted_cursor)

    snapshot.close(reason='different reason')
    assert snapshot.close_reason == reason
    snapshot.end()
    snapshot.release()


def test_snapshot_context_manager_closes_with_reason():
    collection = _records()
    collection.insert_one({'_id': 1})
    with collection.snapshot() as snapshot:
        assert snapshot.status == 'active'
        assert _ids(snapshot.find()) == [1]

    assert snapshot.closed is True
    assert snapshot.close_reason == 'snapshot context exited'
    with pytest.raises(SnapshotClosed):
        list(snapshot.find())


def test_branches_have_independent_positions_pagination_and_projections():
    collection = _records()
    collection.insert_many([
        {'_id': index, 'seq': index, 'nested': {'value': index}}
        for index in range(5)
    ])
    snapshot = collection.snapshot()

    ascending = snapshot.find({}, projection={'seq': 1}).sort('seq', 1)
    assert next(ascending) == {'_id': 0, 'seq': 0}

    descending_page = list(
        snapshot.find({}, projection={'nested': 1})
        .sort('seq', -1)
        .skip(1)
        .limit(2)
    )
    assert [document['_id'] for document in descending_page] == [3, 2]
    assert set(descending_page[0]) == {'_id', 'nested'}
    assert descending_page[0]['nested'] == {'value': 3}

    assert _ids(ascending) == [1, 2, 3, 4]
    cloned = ascending.clone().sort('seq', -1).limit(2)
    assert _ids(cloned) == [4, 3]
    assert _ids(ascending) == []

    projected = snapshot.find().projection({'seq': 1}).sort('seq', 1).limit(1)
    assert list(projected) == [{'_id': 0, 'seq': 0}]

    paged = snapshot.find({}).skip(2).limit(2)
    assert _ids(paged) == [2, 3]
    assert _ids(snapshot.find({})) == [0, 1, 2, 3, 4]


def test_result_edits_and_direct_store_edits_do_not_cross_branches():
    collection = _records()
    collection.insert_one({
        '_id': 1,
        'tags': ['a', 'b'],
        'meta': {'score': 10},
        'values': [1, 2],
    })
    snapshot = collection.snapshot()

    collection.update_one({'_id': 1}, {'$set': {'meta.score': 99}})
    collection.insert_one({'_id': 2})
    collection._store[1]['meta']['score'] = 12345
    collection._store[1]['values'][0] = 777

    locked_document = next(snapshot.find({}))
    assert locked_document['meta'] == {'score': 10}
    assert locked_document['values'] == [1, 2]
    assert snapshot.document_count == 1
    assert _ids(collection.find()) == [1, 2]

    editing_branch = snapshot.find({})
    edited = next(editing_branch)
    edited['meta']['score'] = 0
    edited['tags'].append('mutated')
    edited['extra'] = True

    other_branch = next(snapshot.find({}))
    assert other_branch['meta'] == {'score': 10}
    assert other_branch['tags'] == ['a', 'b']
    assert 'extra' not in other_branch
    fresh = next(snapshot.find({}))
    assert fresh['meta'] == {'score': 10}
    assert fresh['tags'] == ['a', 'b']


def test_find_accepts_snapshot_object_but_keeps_legacy_option_contract():
    collection = _records()
    collection.insert_many([{'_id': index, 'seq': index} for index in range(3)])
    snapshot = collection.snapshot()

    bound = collection.find({}, sort=[('seq', 1)], snapshot=snapshot)
    assert bound.snapshot is snapshot
    assert _ids(bound) == [0, 1, 2]

    assert _ids(collection.find(snapshot=False)) == [0, 1, 2]
    with pytest.raises(mongomock.OperationFailure):
        collection.find(snapshot=True)
    with pytest.raises(mongomock.OperationFailure):
        collection.find(snapshot='not-a-snapshot')

    other = mongomock.MongoClient()['other']['records']
    with pytest.raises(ValueError):
        collection.find(snapshot=other.snapshot())

    assert isinstance(collection.create_snapshot(), Snapshot)
    assert isinstance(collection.start_snapshot(), Snapshot)
    assert isinstance(collection.begin_snapshot(), Snapshot)
    assert isinstance(collection.take_snapshot(), Snapshot)
    assert isinstance(mongomock.Collection.snapshot(collection), Snapshot)


def test_separate_snapshots_bind_different_generations():
    collection = _records()
    collection.insert_one({'_id': 1, 'version': 'old'})
    first = collection.snapshot()

    collection.update_one({'_id': 1}, {'$set': {'version': 'new'}})
    collection.insert_one({'_id': 2, 'version': 'new'})
    second = collection.snapshot()

    assert first.version < second.version
    assert first.snapshot_id != second.snapshot_id
    assert [document['version'] for document in first.find()] == ['old']
    assert [document['version'] for document in second.find(sort=[('_id', 1)])] == [
        'new',
        'new',
    ]
    assert [document['version'] for document in collection.find(sort=[('_id', 1)])] == [
        'new',
        'new',
    ]


def test_snapshot_find_one_uses_locked_view():
    collection = _records()
    collection.insert_many([
        {'_id': 1, 'name': 'old'},
        {'_id': 2, 'name': 'old-two'},
    ])
    snapshot = collection.snapshot()
    collection.update_one({'_id': 1}, {'$set': {'name': 'new'}})

    assert snapshot.find_one({'_id': 1})['name'] == 'old'
    assert snapshot.find_one(2)['name'] == 'old-two'
    assert snapshot.find_one({'_id': 99}) is None
    assert collection.find_one({'_id': 1})['name'] == 'new'
