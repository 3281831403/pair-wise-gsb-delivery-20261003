import copy

from unittest import TestCase

import mongomock
from mongomock import BulkWriteError
from mongomock import DuplicateKeyError
from mongomock import StalePositionError
from mongomock.change_tracker import compute_changed_fields
from pymongo import DeleteOne
from pymongo import InsertOne
from pymongo import ReplaceOne
from pymongo import UpdateOne


class ChangeTrackerTest(TestCase):
    def setUp(self):
        super().setUp()
        self.client = mongomock.MongoClient()
        self.collection = self.client['somedb']['docs']
        self.collection.drop()
        self.tracker = self.collection.change_tracker

    def _positions(self, *args, **kwargs):
        return [event.position for event in self.collection.read_changes(*args, **kwargs)]

    def test__only_committed_changes_consume_gapless_positions(self):
        self.collection.create_index('name', unique=True, name='uniq_name')

        insert_result = self.collection.insert_one({'_id': 1, 'name': 'a', 'v': 1})
        good_update = self.collection.update_one({'_id': 1}, {'$set': {'v': 2}})
        noop_update = self.collection.update_one({'_id': 1}, {'$set': {'v': 2}})

        with self.assertRaises(DuplicateKeyError):
            self.collection.insert_one({'_id': 2, 'name': 'a'})
        self.collection.insert_one({'_id': 3, 'name': 'c'})
        with self.assertRaises(DuplicateKeyError):
            self.collection.update_one({'_id': 3}, {'$set': {'name': 'a'}})

        empty_delete = self.collection.delete_one({'_id': 99})

        self.assertEqual(insert_result.inserted_id, 1)
        self.assertEqual(good_update.modified_count, 1)
        self.assertEqual(noop_update.modified_count, 0)
        self.assertEqual(empty_delete.deleted_count, 0)

        events = self.collection.read_changes()
        self.assertEqual([event.position for event in events], [1, 2, 3])
        self.assertEqual(
            [event.operation_type for event in events], ['insert', 'update', 'insert']
        )
        self.assertEqual(self.tracker.latest_position, 3)

    def test__resume_after_confirmed_position_does_not_replay(self):
        self.collection.insert_one({'_id': 1, 'v': 1})
        self.collection.update_one({'_id': 1}, {'$set': {'v': 2}})
        self.collection.update_one({'_id': 1}, {'$set': {'v': 3}})

        self.assertEqual(self._positions(last_position=1), [2, 3])
        self.assertEqual(self._positions(last_position=2), [3])
        self.assertEqual(self._positions(last_position=3), [])
        # Re-reading with an already confirmed position stays idempotent.
        self.assertEqual(self._positions(last_position=2), [3])

    def test__same_update_request_rerun_and_unique_failure_tracked_once(self):
        self.collection.create_index('name', unique=True, name='uniq_name')
        request = {'$set': {'name': 'renamed', 'v': 2}}

        self.collection.insert_one({'_id': 1, 'name': 'original', 'v': 1})
        first = self.collection.update_one({'_id': 1}, request)
        self.assertEqual(first.modified_count, 1)

        # Re-running the identical request matches but changes nothing.
        second = self.collection.update_one({'_id': 1}, request)
        third = self.collection.update_one({'_id': 1}, request)
        self.assertEqual(second.modified_count, 0)
        self.assertEqual(third.modified_count, 0)

        self.collection.insert_one({'_id': 2, 'name': 'other'})
        with self.assertRaises(DuplicateKeyError):
            self.collection.update_one({'_id': 2}, {'$set': {'name': 'renamed'}})

        events = self.collection.read_changes()
        document_events = [event for event in events if event.document_key == 1]
        self.assertEqual(
            [(event.operation_type, event.revision) for event in document_events],
            [('insert', 1), ('update', 2)],
        )
        successful_update = document_events[1]
        self.assertEqual(successful_update.document_key, 1)
        self.assertEqual(successful_update.changed_fields, ['name', 'v'])

        # A follower resuming after the successful update never sees it again,
        # and the failed unique-index attempt took no position of its own.
        self.assertEqual(
            self._positions(last_position=successful_update.position),
            [event.position for event in events if event.position > successful_update.position],
        )
        self.assertEqual(
            [event.position for event in events],
            list(range(1, len(events) + 1)),
        )

    def test__upsert_is_tracked_as_a_single_committed_event(self):
        request = {'$set': {'name': 'renamed', 'v': 2}}
        first = self.collection.update_one({'_id': 1}, request, upsert=True)
        self.assertEqual(first.modified_count, 0)
        self.assertEqual(first.upserted_id, 1)
        events = self.collection.read_changes()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].operation_type, 'update')
        self.assertEqual(events[0].document_key, 1)
        self.assertEqual(events[0].full_document['name'], 'renamed')

    def test__delete_then_reinsert_same_id_are_distinct_facts(self):
        self.collection.insert_one({'_id': 7, 'v': 'first'})
        self.collection.delete_one({'_id': 7})
        self.collection.insert_one({'_id': 7, 'v': 'second'})

        events = self.collection.read_changes()
        self.assertEqual(
            [(event.operation_type, event.revision, event.position) for event in events],
            [('insert', 1, 1), ('delete', 2, 2), ('insert', 1, 3)],
        )

        tombstone = events[1]
        self.assertEqual(tombstone.operation_type, 'delete')
        self.assertIsNone(tombstone.full_document)
        reborn = self.tracker.get_change(3)
        self.assertEqual(reborn.full_document, {'_id': 7, 'v': 'second'})
        self.assertEqual(reborn.revision, 1)

    def test__bulk_write_attributes_every_change_to_its_step(self):
        result = self.collection.bulk_write([
            InsertOne({'_id': 1, 'v': 'a'}),
            InsertOne({'_id': 2, 'v': 'b'}),
            UpdateOne({'_id': 1}, {'$set': {'v': 'aa'}}),
            ReplaceOne({'_id': 2}, {'_id': 2, 'v': 'bb'}),
            DeleteOne({'_id': 2}),
            UpdateOne({'_id': 99}, {'$set': {'v': 'missing'}}),
        ])
        self.assertEqual((result.inserted_count, result.modified_count, result.deleted_count),
                         (2, 2, 1))

        events = self.collection.read_changes()
        self.assertEqual([event.position for event in events], [1, 2, 3, 4, 5])
        batch_ids = {event.batch_id for event in events}
        self.assertEqual(len(batch_ids), 1)
        self.assertEqual([event.batch_index for event in events], [0, 1, 2, 3, 4])
        self.assertEqual(
            [event.operation_type for event in events],
            ['insert', 'insert', 'update', 'replace', 'delete'],
        )
        self.assertEqual(events[2].changed_fields, ['v'])

        only_batch = self.collection.read_changes(batch_id=batch_ids.pop())
        self.assertEqual([event.position for event in only_batch], [1, 2, 3, 4, 5])

    def test__ordered_bulk_failure_stops_later_steps_and_tracks_nothing_for_failure(self):
        self.collection.create_index('name', unique=True, name='uniq_name')
        self.collection.insert_one({'_id': 1, 'name': 'taken'})

        with self.assertRaises(BulkWriteError):
            self.collection.bulk_write([
                InsertOne({'_id': 2, 'name': 'free'}),
                InsertOne({'_id': 3, 'name': 'taken'}),
                InsertOne({'_id': 4, 'name': 'never_reached'}),
            ])

        events = self.collection.read_changes()
        self.assertEqual(
            [(event.document_key, event.batch_index) for event in events],
            [(1, None), (2, 0)],
        )
        self.assertNotIn(4, [document['_id'] for document in self.collection.current_view()])

    def test__stale_position_reports_recovery_boundary(self):
        self.tracker.configure_history_window(3)
        for index in range(1, 7):
            self.collection.insert_one({'_id': index, 'v': index})

        self.assertEqual(self.tracker.earliest_position, 4)
        self.assertEqual(self.tracker.latest_position, 6)

        with self.assertRaises(StalePositionError) as context:
            self.collection.read_changes(last_position=1)
        error = context.exception
        self.assertEqual(error.requested_position, 1)
        self.assertEqual(error.earliest_position, 4)
        self.assertEqual(error.latest_position, 6)
        self.assertEqual(error.retained_count, 3)

        # The boundary still re-reads every committed result that remains.
        readable = self.collection.read_changes(last_position=3)
        self.assertEqual([event.position for event in readable], [4, 5, 6])
        # The current view contains every live document; history eviction only
        # ages out the change log, it never deletes the documents themselves.
        snapshot = self.collection.current_view()
        self.assertEqual([document['_id'] for document in snapshot], [1, 2, 3, 4, 5, 6])
        recovered = self.collection.read_changes(last_position=error.latest_position)
        self.assertEqual(recovered, [])

    def test__shrinking_window_drops_oldest_events_but_keeps_gapless_tail(self):
        for index in range(5):
            self.collection.insert_one({'_id': index})
        self.tracker.configure_history_window(2)
        self.assertEqual(self._positions(last_position=self.tracker.earliest_position - 1), [4, 5])
        with self.assertRaises(StalePositionError):
            self.collection.read_changes(last_position=2)

    def test__returned_documents_are_safe_deep_copies(self):
        self.collection.insert_one({'_id': 1, 'nested': {'value': 1}})
        event = self.collection.read_changes()[0]
        event.full_document['nested']['value'] = 99
        self.assertEqual(self.collection.find_one({'_id': 1})['nested'], {'value': 1})

        snapshot = self.collection.current_view()[0]
        snapshot['nested']['value'] = 99
        self.assertEqual(self.collection.find_one({'_id': 1})['nested'], {'value': 1})

    def test__drop_resets_tracker_state(self):
        self.collection.insert_one({'_id': 1})
        self.collection.drop()
        self.assertEqual(self.tracker.latest_position, 0)
        self.assertIsNone(self.tracker.earliest_position)
        self.assertEqual(self.collection.read_changes(), [])

    def test__namespace_identifies_database_and_collection(self):
        self.collection.insert_one({'_id': 1})
        self.assertEqual(self.collection.read_changes()[0].namespace, 'somedb.docs')

    def test__tracker_follows_collection_rename(self):
        self.collection.insert_one({'_id': 1})
        self.client['somedb'].rename_collection('docs', 'renamed')
        renamed = self.client['somedb']['renamed']
        renamed.insert_one({'_id': 2})
        events = renamed.read_changes()
        self.assertEqual(events[0].namespace, 'somedb.docs')
        self.assertEqual(events[1].namespace, 'somedb.renamed')
        self.assertEqual([event.position for event in events], [1, 2])

    def test__compute_changed_fields(self):
        before = {'_id': 1, 'a': 1, 'b': 2, 'gone': 3}
        after = {'_id': 1, 'a': 1, 'b': 20, 'added': 4}
        self.assertEqual(compute_changed_fields(before, after), ['added', 'b', 'gone'])

    def test__event_to_dict_round_trip(self):
        self.collection.insert_one({'_id': 1, 'v': 1})
        event = self.collection.read_changes()[0]
        payload = event.to_dict()
        self.assertEqual(payload['position'], 1)
        self.assertEqual(payload['operation_type'], 'insert')
        payload['full_document']['v'] = 42
        self.assertEqual(self.collection.read_changes()[0].full_document['v'], 1)

    def test__deep_copy_input_is_not_retained_by_reference(self):
        document = {'_id': 1, 'v': [1, 2]}
        self.collection.insert_one(document)
        document['v'].append(3)
        self.assertEqual(self.collection.read_changes()[0].full_document['v'], [1, 2])
        self.assertEqual(copy.deepcopy(self.collection.find_one({'_id': 1}))['v'], [1, 2])
