"""Point-in-time read anchors for TTL indexes across aggregate stages.

These tests replay the cross-collection aggregation race from the task: the
clock crosses a TTL expiry point while one logical aggregation is running, so
every stage must observe the same explicit read time.  Physical cleanup and
logical observation keep separate receipts, and the legacy default TTL
trigger path is unchanged.
"""

from datetime import datetime
from datetime import timedelta
from unittest import mock
from unittest import TestCase

import mongomock
from mongomock.read_time import read_time_scope


NOW = datetime(2026, 1, 1, 0, 0, 11)
DEADLINE = NOW + timedelta(seconds=1)
LATER = NOW + timedelta(seconds=2)
FUTURE = NOW + timedelta(seconds=100)


def lookup_pipeline():
    return [
        {
            '$lookup': {
                'from': 'right',
                'localField': 'key',
                'foreignField': 'key',
                'as': 'neighbors',
            }
        }
    ]


class TTLReadTimeTest(TestCase):
    def setUp(self):
        super().setUp()
        self.client = mongomock.MongoClient()
        self.db = self.client['ttl_read_time']
        for collection_name, identifier in (('left', 1), ('right', 2)):
            collection = self.db[collection_name]
            collection.create_index('expires', expireAfterSeconds=0)
            with mock.patch.object(mongomock, 'utcnow', return_value=NOW):
                collection.insert_one(
                    {
                        '_id': identifier,
                        'key': 'joined',
                        'expires': DEADLINE,
                    }
                )
            store = collection._store
            store._cleanup_receipts.clear()
            store._cleanup_history.clear()
            store._last_expired_documents.clear()

    def test_explicit_read_time_is_inherited_by_every_lookup_stage(self):
        clock = {'now': NOW}
        original_right_find = self.db.right.find

        def advance_clock_during_lookup(*args, **kwargs):
            clock['now'] = LATER
            return original_right_find(*args, **kwargs)

        with mock.patch.object(mongomock, 'utcnow', side_effect=lambda: clock['now']):
            with mock.patch.object(
                self.db.right, 'find', side_effect=advance_clock_during_lookup
            ):
                rows = list(
                    self.db.left.aggregate(lookup_pipeline(), read_at=NOW)
                )

        self.assertEqual(
            [(1, [2])],
            [
                (row['_id'], [doc['_id'] for doc in row['neighbors']])
                for row in rows
            ],
        )
        self.assertEqual(
            [1], [doc['_id'] for doc in self.db.left._store._documents.values()]
        )
        self.assertEqual(
            [2], [doc['_id'] for doc in self.db.right._store._documents.values()]
        )

        left_receipt = self.db.left._store.last_ttl_read_receipt
        right_receipt = self.db.right._store.last_ttl_read_receipt
        self.assertEqual(NOW, left_receipt.read_time)
        self.assertEqual(NOW, right_receipt.read_time)
        self.assertEqual({'expires_1': ()}, left_receipt.expired_by_index)
        self.assertEqual({'expires_1': ()}, right_receipt.expired_by_index)
        self.assertEqual({}, self.db.left._store.ttl_cleanup_receipts)
        self.assertEqual({}, self.db.right._store.ttl_cleanup_receipts)

        reports = self.client._store.cleanup_expired(LATER, phase='deferred')
        left_report = reports[self.db.name]['left']['expires_1']
        right_report = reports[self.db.name]['right']['expires_1']
        self.assertEqual((1,), left_report.declared_expired_ids)
        self.assertEqual((1,), left_report.deleted_ids)
        self.assertTrue(left_report.committed)
        self.assertEqual('deferred', left_report.phase)
        self.assertEqual((2,), right_report.declared_expired_ids)
        self.assertEqual((2,), right_report.deleted_ids)
        self.assertTrue(right_report.committed)
        self.assertEqual([], list(self.db.left.find()))
        self.assertEqual([], list(self.db.right.find()))

    def test_new_query_at_later_clock_does_not_see_expired_data(self):
        with mock.patch.object(mongomock, 'utcnow', return_value=LATER):
            rows = list(self.db.left.aggregate(lookup_pipeline()))
            self.assertEqual([], rows)
            self.assertEqual([], list(self.db.left.find()))
            self.assertEqual([], list(self.db.right.find()))

    def test_read_time_works_on_find_cursor_and_clone(self):
        with mock.patch.object(mongomock, 'utcnow', return_value=LATER):
            self.assertEqual(
                [1], [doc['_id'] for doc in self.db.left.find(read_time=NOW)]
            )
            cursor = self.db.left.find(read_at=NOW).sort('_id', 1)
            cloned = cursor.clone()
            self.assertEqual(NOW, cloned._read_time)
            self.assertEqual([1], [doc['_id'] for doc in cloned])
            self.assertEqual(1, self.db.left.find_one(read_at=NOW)['_id'])
            self.assertEqual(
                [1],
                [
                    doc['_id']
                    for doc in self.db.left.find(as_of=NOW)
                ],
            )

    def test_context_scope_anchors_default_aggregate(self):
        clock = {'now': NOW}
        with mock.patch.object(mongomock, 'utcnow', side_effect=lambda: clock['now']):
            with read_time_scope(NOW):
                rows = list(self.db.left.aggregate(lookup_pipeline()))
            self.assertEqual(
                [(1, [2])],
                [
                    (row['_id'], [doc['_id'] for doc in row['neighbors']])
                    for row in rows
                ],
            )
        # The scope is reset afterwards; a plain query uses the live clock.
        with mock.patch.object(mongomock, 'utcnow', return_value=LATER):
            self.assertEqual([], list(self.db.left.aggregate(lookup_pipeline())))

    def test_canceled_read_lease_does_not_block_later_cleanup(self):
        store = self.db.left._store
        try:
            with store.read_lease(NOW) as lease:
                self.assertIn(lease.lease_id, store.active_ttl_read_leases)
                raise RuntimeError('read request canceled')
        except RuntimeError:
            pass

        self.assertEqual({}, store.active_ttl_read_leases)
        reports = self.client._store.cleanup_expired(LATER)
        receipt = reports[self.db.name]['left']['expires_1']
        self.assertEqual((1,), receipt.deleted_ids)
        self.assertEqual({}, store.active_ttl_read_leases)

    def test_multiple_ttl_indexes_keep_independent_commit_receipts(self):
        collection = self.client['multi_ttl']['items']
        collection.create_index([('a', 1)], name='a_ttl', expireAfterSeconds=0)
        collection.create_index([('b', 1)], name='b_ttl', expireAfterSeconds=0)
        with mock.patch.object(mongomock, 'utcnow', return_value=NOW):
            collection.insert_many(
                [
                    {'_id': 1, 'a': DEADLINE, 'b': FUTURE},
                    {'_id': 2, 'a': FUTURE, 'b': DEADLINE},
                    {'_id': 3, 'a': DEADLINE, 'b': DEADLINE},
                ]
            )

        visible_at_now = collection._store.documents_at(NOW)
        self.assertEqual([1, 2, 3], [doc['_id'] for doc in visible_at_now])
        self.assertEqual(
            {'a_ttl': (), 'b_ttl': ()},
            collection._store.last_ttl_read_receipt.expired_by_index,
        )

        visible_at_later = collection._store.documents_at(LATER)
        self.assertEqual([], visible_at_later)
        read_receipt = collection._store.last_ttl_read_receipt
        self.assertEqual((1, 3), read_receipt.expired_by_index['a_ttl'])
        self.assertEqual((2, 3), read_receipt.expired_by_index['b_ttl'])

        reports = collection._store.cleanup_expired(LATER)
        self.assertEqual({'a_ttl', 'b_ttl'}, set(reports))
        self.assertEqual((1, 3), reports['a_ttl'].declared_expired_ids)
        self.assertEqual((1, 3), reports['a_ttl'].deleted_ids)
        self.assertEqual((2,), reports['b_ttl'].declared_expired_ids)
        self.assertEqual((2,), reports['b_ttl'].deleted_ids)
        self.assertEqual([], list(collection.find()))

    def test_snapshot_read_does_not_bypass_unique_index_on_write(self):
        collection = self.client['unique_ttl']['items']
        deadline = LATER + timedelta(seconds=1)
        collection.create_index('key', unique=True)
        collection.create_index('expires', expireAfterSeconds=0)
        with mock.patch.object(mongomock, 'utcnow', return_value=NOW):
            collection.insert_one(
                {'_id': 1, 'key': 'joined', 'expires': deadline}
            )

        with mock.patch.object(mongomock, 'utcnow', return_value=LATER):
            self.assertEqual(
                [1], [doc['_id'] for doc in collection.find(read_at=NOW)]
            )
            with self.assertRaises(mongomock.DuplicateKeyError):
                collection.insert_one(
                    {'_id': 2, 'key': 'joined', 'expires': deadline}
                )
            self.assertEqual([1], [doc['_id'] for doc in collection.find()])

        receipt = collection._store.ttl_cleanup_receipts['expires_1']
        self.assertEqual(LATER, receipt.cleanup_at)

    def test_numeric_simulated_clock_replays_eleven_twelve_thirteen(self):
        database = self.client['numeric_clock']
        clock = {'now': 11}

        def simulated_now():
            return clock['now']

        for collection_name, identifier in (('left', 1), ('right', 2)):
            collection = database[collection_name]
            collection.create_index('expires', expireAfterSeconds=0)
            with mock.patch.object(mongomock, 'utcnow', side_effect=simulated_now):
                collection.insert_one(
                    {'_id': identifier, 'key': 'joined', 'expires': 12}
                )

        with mock.patch.object(mongomock, 'utcnow', side_effect=simulated_now):
            self.assertEqual([1], [doc['_id'] for doc in database.left.find()])

            clock['now'] = 13
            rows = list(
                database.left.aggregate(lookup_pipeline(), read_time=11)
            )
            self.assertEqual(
                [(1, [2])],
                [
                    (row['_id'], [doc['_id'] for doc in row['neighbors']])
                    for row in rows
                ],
            )

            new_rows = list(database.left.aggregate(lookup_pipeline()))
            self.assertEqual([], new_rows)
            self.assertEqual([], list(database.left.find()))
            self.assertEqual([], list(database.right.find()))

    def test_default_ttl_trigger_path_still_expires_with_real_clock(self):
        collection = self.client['default_path']['items']
        collection.create_index('value', expireAfterSeconds=0)
        with mock.patch.object(
            mongomock,
            'utcnow',
            return_value=datetime(2026, 1, 1, 0, 0, 0),
        ):
            collection.insert_one({'_id': 1, 'value': datetime(2026, 1, 1, 0, 0, 0)})
        with mock.patch.object(
            mongomock,
            'utcnow',
            return_value=datetime(2026, 1, 1, 0, 0, 30),
        ):
            self.assertEqual([], list(collection.find()))
        # The physical deletion leaves a commit credential in the history even
        # though later no-op cleanup runs refresh the latest receipt.
        deletion_receipts = [
            receipt
            for receipt in collection._store.ttl_cleanup_history
            if receipt.index_name == 'value_1' and receipt.deleted_ids == (1,)
        ]
        self.assertEqual(1, len(deletion_receipts))
        self.assertEqual(True, deletion_receipts[0].committed)
        self.assertEqual(
            [], [doc['_id'] for doc in collection._store.documents]
        )
