import threading
from unittest import TestCase

import mongomock
from mongomock.group_commit import DEFAULT_JOURNAL_COLLECTION
from mongomock.group_commit import get_group_commit_manager

from pymongo.operations import DeleteOne
from pymongo.operations import InsertOne
from pymongo.operations import UpdateOne


class GroupCommitTestCase(TestCase):
    def setUp(self):
        super().setUp()
        self.client = mongomock.MongoClient()
        self.db = self.client['group_commit_db']
        self.collection = self.db['orders']
        self.collection.drop()
        self.collection.create_index([('code', 1)], unique=True, name='uniq_code')
        # A second, independent collection sharing the same unique index semantics.
        self.ledger = self.db['ledger']
        self.ledger.drop()
        self.ledger.create_index([('code', 1)], unique=True, name='uniq_code')

    def _failing_groups(self):
        # Group R: first write succeeds, second one hits the unique index (code=2 is
        # already owned by the seed document), third one would otherwise be valid.
        return [
            (
                'R',
                [
                    InsertOne({'_id': 'r1', 'code': 1, 'counter': 1}),
                    InsertOne({'_id': 'r2', 'code': 2}),
                    InsertOne({'_id': 'r3', 'code': 3, 'counter': 3}),
                ],
            ),
            (
                'S',
                [
                    InsertOne({'_id': 's1', 'code': 10, 'counter': 1}),
                    # Non-idempotent increment: applying it twice would give 10.
                    UpdateOne({'_id': 'seed'}, {'$inc': {'counter': 5}}),
                ],
            ),
        ]

    def _fixed_groups(self):
        return [
            (
                'R',
                [
                    InsertOne({'_id': 'r1', 'code': 1, 'counter': 1}),
                    InsertOne({'_id': 'r2', 'code': 20}),
                    InsertOne({'_id': 'r3', 'code': 3, 'counter': 3}),
                ],
            ),
            (
                'S',
                [
                    InsertOne({'_id': 's1', 'code': 10, 'counter': 1}),
                    UpdateOne({'_id': 'seed'}, {'$inc': {'counter': 5}}),
                ],
            ),
        ]

    def test__failed_group_rolls_back_while_other_group_commits(self):
        self.collection.insert_one({'_id': 'seed', 'code': 2, 'counter': 0})

        with self.assertRaises(mongomock.GroupCommitError) as context:
            self.collection.commit_groups(self._failing_groups())

        # Every document of R is back to its original state: none of its writes survived.
        self.assertEqual(
            sorted(doc['_id'] for doc in self.collection.find()),
            ['s1', 'seed'],
        )
        # S completed fully, including its non-idempotent increment.
        self.assertEqual(self.collection.find_one({'_id': 'seed'})['counter'], 5)
        self.assertIsNotNone(self.collection.find_one({'_id': 's1'}))

        error = context.exception.details
        write_error = error['writeErrors'][0]
        self.assertEqual(write_error['group'], 'R')
        # The conflict points both at the request inside R and at the original index.
        self.assertEqual(write_error['groupIndex'], 1)
        self.assertEqual(write_error['index'], 1)
        self.assertEqual(write_error['code'], 11000)

        statuses = {group['group']: group['status'] for group in error['groupResults']}
        self.assertEqual(statuses, {'R': 'aborted', 'S': 'committed'})

    def test__partially_applied_group_is_restored_to_original_state(self):
        # The first write of R lands, an update then hits the unique index. The inserted
        # document of that same group must be undone by the rollback.
        self.collection.insert_many(
            [
                {'_id': 'a', 'code': 1, 'v': 0},
                {'_id': 'b', 'code': 2, 'v': 0},
            ]
        )
        groups = [
            (
                'P',
                [
                    InsertOne({'_id': 'new', 'code': 30}),
                    UpdateOne({'_id': 'a'}, {'$set': {'code': 2}}),
                ],
            )
        ]
        with self.assertRaises(mongomock.GroupCommitError) as context:
            self.collection.commit_groups(groups)

        self.assertIsNone(self.collection.find_one({'_id': 'new'}))
        self.assertEqual(self.collection.find_one({'_id': 'a'})['code'], 1)
        self.assertEqual(self.collection.find_one({'_id': 'b'})['code'], 2)
        failure = context.exception.details['writeErrors'][0]
        self.assertEqual(failure['groupIndex'], 1)
        self.assertEqual(failure['index'], 1)

    def test__error_index_is_relative_to_the_full_request_order(self):
        self.collection.insert_one({'_id': 'seed', 'code': 2, 'counter': 0})
        groups = [
            ('A', [InsertOne({'_id': 'a1', 'code': 1}), InsertOne({'_id': 'a2', 'code': 2})]),
            ('B', [InsertOne({'_id': 'b1', 'code': 3})]),
        ]
        with self.assertRaises(mongomock.GroupCommitError) as context:
            self.collection.commit_groups(groups)
        failure = context.exception.details['writeErrors'][0]
        self.assertEqual(failure['group'], 'A')
        # Second request inside A -> index 1 locally, but index 1 in the flattened payload
        # (A owns positions 0 and 1; B would start at position 2).
        self.assertEqual(failure['groupIndex'], 1)
        self.assertEqual(failure['index'], 1)

    def test__journal_is_an_independent_collection_with_unique_group_index(self):
        self.collection.insert_one({'_id': 'seed', 'code': 2, 'counter': 0})
        with self.assertRaises(mongomock.GroupCommitError):
            self.collection.commit_groups(self._failing_groups())

        journal = self.db[DEFAULT_JOURNAL_COLLECTION]
        self.assertNotIn(DEFAULT_JOURNAL_COLLECTION, ('orders',))
        index_info = journal.index_information()
        self.assertTrue(index_info['uniq_group_commit_collection_group']['unique'])
        self.assertEqual(
            index_info['uniq_group_commit_collection_group']['key'],
            [('collection', 1), ('group', 1)],
        )

        records = {doc['group']: doc for doc in journal.find()}
        self.assertEqual(records['R']['status'], 'aborted')
        self.assertEqual(records['S']['status'], 'committed')

        # The same journal mechanism works independently on another collection.
        self.ledger.insert_one({'_id': 'seed', 'code': 2, 'counter': 0})
        with self.assertRaises(mongomock.GroupCommitError):
            self.ledger.commit_groups(self._failing_groups())
        self.assertEqual(
            sorted(doc['_id'] for doc in self.ledger.find()),
            ['s1', 'seed'],
        )
        # The two target collections do not share their data.
        self.assertEqual(self.collection.count_documents({}), 2)
        self.assertEqual(self.ledger.count_documents({}), 2)
        # Both collections keep their own, independent journal records.
        journal_docs = list(journal.find())
        self.assertEqual(
            sorted(doc['collection'] for doc in journal_docs),
            [
                'group_commit_db.ledger',
                'group_commit_db.ledger',
                'group_commit_db.orders',
                'group_commit_db.orders',
            ],
        )

    def test__retry_does_not_reapply_successful_group(self):
        self.collection.insert_one({'_id': 'seed', 'code': 2, 'counter': 0})
        with self.assertRaises(mongomock.GroupCommitError):
            self.collection.commit_groups(self._failing_groups())

        result = self.collection.commit_groups(self._fixed_groups())
        statuses = {group['group']: group['status'] for group in result.group_results}
        self.assertEqual(statuses, {'R': 'committed', 'S': 'skipped'})

        # R is now fully applied.
        self.assertEqual(
            sorted(doc['_id'] for doc in self.collection.find()),
            ['r1', 'r2', 'r3', 's1', 'seed'],
        )
        # S's original change happened exactly once: the increment is still 5, not 10,
        # and s1 was not inserted twice.
        self.assertEqual(self.collection.find_one({'_id': 'seed'})['counter'], 5)
        self.assertEqual(self.collection.count_documents({'_id': 's1'}), 1)

        # A further retry skips every group and changes nothing.
        again = self.collection.commit_groups(self._fixed_groups())
        self.assertTrue(all(group['status'] == 'skipped' for group in again.group_results))
        self.assertEqual(self.collection.find_one({'_id': 'seed'})['counter'], 5)

    def test__credential_is_stable_and_generation_records_the_reason(self):
        self.collection.insert_one({'_id': 'seed', 'code': 2, 'counter': 0})
        with self.assertRaises(mongomock.GroupCommitError) as context:
            self.collection.commit_groups(self._failing_groups())

        aborted_results = context.exception.details['groupResults']
        aborted_credential = next(
            group for group in aborted_results if group['group'] == 'R'
        )['credential']

        result = self.collection.commit_groups(self._fixed_groups())
        committed_r = result.group('R')
        self.assertEqual(committed_r['credential'], aborted_credential)
        self.assertEqual(committed_r['generation'], 2)
        self.assertIn('retry after aborted attempt', committed_r['reason'])
        self.assertIn('request payload changed', committed_r['reason'])

        # The committed journal record keeps the same stable credential.
        journal_r = self.db[DEFAULT_JOURNAL_COLLECTION].find_one(
            {'collection': self.collection.full_name, 'group': 'R'}
        )
        self.assertEqual(journal_r['credential'], aborted_credential)
        self.assertEqual(journal_r['generation'], 2)

        # Retrying with identical payload keeps generation stable and explains the skip.
        skipped = self.collection.commit_groups(self._fixed_groups()).group('R')
        self.assertEqual(skipped['status'], 'skipped')
        self.assertEqual(skipped['generation'], 2)
        self.assertEqual(skipped['credential'], aborted_credential)

    def test__non_idempotent_increment_on_independent_collection(self):
        self.ledger.insert_one({'_id': 'seed', 'code': 2, 'counter': 0})
        groups = [
            (
                'G',
                [
                    InsertOne({'_id': 'g1', 'code': 9}),
                    UpdateOne({'_id': 'seed'}, {'$inc': {'counter': 7}}),
                ],
            )
        ]
        result = self.ledger.commit_groups(groups)
        self.assertEqual(result.group('G')['status'], 'committed')
        self.assertEqual(self.ledger.find_one({'_id': 'seed'})['counter'], 7)

        # Retrying the exact same commit must not increment a second time.
        retry = self.ledger.commit_groups(groups)
        self.assertEqual(retry.group('G')['status'], 'skipped')
        self.assertEqual(self.ledger.find_one({'_id': 'seed'})['counter'], 7)

    def test__interleaved_commits_are_observable_in_commit_order(self):
        self.collection.insert_one({'_id': 'seed', 'code': 100, 'counter': 0})
        manager = get_group_commit_manager(self.collection)
        barrier = threading.Barrier(2)
        observed = []

        def intercept(group_result):
            if group_result['status'] == 'committed':
                observed.append((group_result['group'], group_result['seq']))
                barrier.wait(timeout=5)

        manager.on_group_applied = intercept

        first = [('A', [InsertOne({'_id': 'a', 'code': 1})])]
        second = [('B', [InsertOne({'_id': 'b', 'code': 2})])]
        errors = []

        def run(groups):
            try:
                self.collection.commit_groups(groups)
            except Exception as error:  # pragma: no cover - surfaced through the test
                errors.append(error)

        thread_a = threading.Thread(target=run, args=(first,))
        thread_b = threading.Thread(target=run, args=(second,))
        thread_a.start()
        thread_b.start()
        thread_a.join()
        thread_b.join()

        self.assertEqual(errors, [])
        # Both groups ended up committed and their effective order is fully visible
        # through monotonically increasing seq values.
        self.assertEqual({group for group, _seq in observed}, {'A', 'B'})
        seqs = sorted(seq for _group, seq in observed)
        self.assertEqual(seqs, [0, 1])
        journal = list(self.db[DEFAULT_JOURNAL_COLLECTION].find({'status': 'committed'}))
        self.assertEqual(sorted(doc['seq'] for doc in journal), [0, 1])
        self.assertEqual(
            sorted(doc['_id'] for doc in self.collection.find()),
            ['a', 'b', 'seed'],
        )

    def test__ordered_commit_stops_at_first_aborted_group(self):
        self.collection.insert_one({'_id': 'seed', 'code': 2, 'counter': 0})
        groups = [
            ('R', [InsertOne({'_id': 'r1', 'code': 2})]),
            ('T', [InsertOne({'_id': 't1', 'code': 30})]),
        ]
        with self.assertRaises(mongomock.GroupCommitError) as context:
            self.collection.commit_groups(groups, ordered=True)
        self.assertEqual(
            [group['group'] for group in context.exception.details['groupResults']],
            ['R'],
        )
        # T never ran because ordered mode stops at the first aborted group.
        self.assertIsNone(self.collection.find_one({'_id': 't1'}))

    def test__mapping_input_and_deletes_are_supported(self):
        self.collection.insert_many(
            [
                {'_id': 'd1', 'code': 50},
                {'_id': 'd2', 'code': 51},
            ]
        )
        groups = {
            'D': [DeleteOne({'_id': 'd1'}), UpdateOne({'_id': 'd2'}, {'$set': {'code': 52}})]
        }
        result = self.collection.commit_groups(groups)
        self.assertEqual(result.group('D')['status'], 'committed')
        self.assertIsNone(self.collection.find_one({'_id': 'd1'}))
        self.assertEqual(self.collection.find_one({'_id': 'd2'})['code'], 52)

    def test__standard_bulk_write_behavior_is_unchanged(self):
        self.collection.insert_one({'_id': 'seed', 'code': 2, 'counter': 0})
        # Unordered bulk_write still applies the surviving writes on a unique conflict.
        with self.assertRaises(mongomock.BulkWriteError):
            self.collection.bulk_write(
                [
                    InsertOne({'_id': 'ok1', 'code': 70}),
                    InsertOne({'_id': 'dup', 'code': 2}),
                    InsertOne({'_id': 'ok2', 'code': 71}),
                ],
                ordered=False,
            )
        self.assertEqual(
            sorted(doc['_id'] for doc in self.collection.find()),
            ['ok1', 'ok2', 'seed'],
        )

    def test__invalid_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            self.collection.commit_groups([])
        with self.assertRaises(ValueError):
            self.collection.commit_groups([('G', [])])
        with self.assertRaises(TypeError):
            self.collection.commit_groups([('G',)])
        with self.assertRaises(TypeError):
            self.collection.commit_groups([(1, [InsertOne({'code': 1})])])
        with self.assertRaises(ValueError):
            self.collection.commit_groups(
                [('G', [InsertOne({'code': 1})]), ('G', [InsertOne({'code': 2})])]
            )
        with self.assertRaises(TypeError):
            self.collection.commit_groups(
                [('G', [InsertOne({'code': 1})])], journal_collection=''
            )
        with self.assertRaises(ValueError):
            self.collection.commit_groups(
                [('G', [InsertOne({'code': 1})])], journal_collection=self.collection.name
            )

    def test__concurrent_commit_of_same_group_applies_it_once(self):
        self.collection.insert_one({'_id': 'seed', 'code': 100, 'counter': 0})
        groups = [('G', [UpdateOne({'_id': 'seed'}, {'$inc': {'counter': 1}})])]
        barrier = threading.Barrier(2)
        manager = get_group_commit_manager(self.collection)
        manager.on_group_applied = lambda _result: barrier.wait(timeout=5)

        outcomes = []

        def run():
            result = self.collection.commit_groups(groups)
            outcomes.append(result.group('G')['status'])

        thread_a = threading.Thread(target=run)
        thread_b = threading.Thread(target=run)
        thread_a.start()
        thread_b.start()
        thread_a.join()
        thread_b.join()

        self.assertEqual(sorted(outcomes), ['committed', 'skipped'])
        # The non-idempotent increment was executed only once.
        self.assertEqual(self.collection.find_one({'_id': 'seed'})['counter'], 1)

    def test__custom_journal_collection_is_supported(self):
        self.collection.insert_one({'_id': 'seed', 'code': 2, 'counter': 0})
        with self.assertRaises(mongomock.GroupCommitError):
            self.collection.commit_groups(
                self._failing_groups(), journal_collection='my_audit_log'
            )
        self.assertIn('my_audit_log', self.db.list_collection_names())
        self.assertNotIn(DEFAULT_JOURNAL_COLLECTION, self.db.list_collection_names())
