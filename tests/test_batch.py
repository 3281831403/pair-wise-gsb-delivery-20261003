"""
Tests for resumable batch writes (pynamodb.batch).
"""
from typing import Any
from typing import Dict
from typing import List
from typing import Optional
from unittest import TestCase
from unittest.mock import patch

from pynamodb.attributes import UnicodeAttribute
from pynamodb.batch import (
    BatchWriteOperation,
    BatchOperationStatus,
    BatchWriteState,
    ResumableBatchWrite,
    TableConnectionBatchWriteExecutor,
)
from pynamodb.constants import UNPROCESSED_ITEMS
from pynamodb.models import Model

PATCH_METHOD = 'pynamodb.connection.Connection._make_api_call'


class BatchItemModel(Model):
    class Meta:
        table_name = 'BatchItemModel'
        host = 'http://localhost:8000'

    user_name = UnicodeAttribute(hash_key=True)
    user_id = UnicodeAttribute(range_key=True, null=True)


class RecordingExecutor:
    """
    Deterministic executor: returns queued responses (or raises queued errors)
    and records the exact payloads it was asked to send.
    """

    def __init__(self, responses: Optional[List[Any]] = None) -> None:
        self.responses = list(responses or [])
        self.calls: List[Any] = []

    def send(
        self,
        put_items: List[Dict[str, Any]],
        delete_items: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        self.calls.append((list(put_items), list(delete_items)))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class ResumableBatchWriteTest(TestCase):
    def _items(self, count: int, prefix: str = 'item') -> List[BatchItemModel]:
        return [BatchItemModel(prefix, f'{idx}') for idx in range(count)]

    def test_commit_confirms_all_items(self):
        items = self._items(3)
        executor = RecordingExecutor([{}])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        for item in items:
            batch.save(item)

        state = batch.commit()

        self.assertTrue(state.is_settled)
        self.assertEqual(3, len(state.confirmed_operations))
        self.assertEqual([], state.pending_operations)
        self.assertEqual([], state.in_flight_operations)
        self.assertEqual([], state.unprocessed_operations)
        self.assertEqual(1, len(executor.calls))
        put_items, delete_items = executor.calls[0]
        self.assertEqual(3, len(put_items))
        self.assertEqual([], delete_items)

    def test_empty_commit_is_a_noop(self):
        executor = RecordingExecutor([])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        state = batch.commit()
        self.assertTrue(state.is_settled)
        self.assertEqual([], executor.calls)

    def test_none_response_leaves_operations_in_flight(self):
        executor = RecordingExecutor([None])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        batch.save(BatchItemModel('a', '1'))

        state = batch.commit()

        self.assertEqual(1, len(state.in_flight_operations))
        self.assertFalse(state.is_settled)

    def test_unprocessed_items_keep_raw_evidence_and_are_not_confirmed(self):
        item_a = BatchItemModel('daniel', '0')
        item_b = BatchItemModel('daniel', '1')
        raw_unprocessed = {'PutRequest': {'Item': item_b.serialize()}}
        executor = RecordingExecutor([
            {UNPROCESSED_ITEMS: {'BatchItemModel': [raw_unprocessed]}},
        ])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        batch.save(item_a)
        batch.save(item_b)

        state = batch.commit()

        self.assertEqual(
            [op.item for op in state.confirmed_operations], [item_a],
        )
        self.assertEqual(
            [op.item for op in state.unprocessed_operations], [item_b],
        )
        self.assertFalse(state.is_settled)
        # The exact evidence returned by DynamoDB is retained, not regenerated.
        self.assertEqual(1, len(state.unprocessed_items))
        self.assertIs(state.unprocessed_items[0].raw_item, raw_unprocessed)
        self.assertIs(state.unprocessed_items[0].operation.item, item_b)

    def test_resubmit_sends_only_unprocessed_and_never_confirmed(self):
        item_a = BatchItemModel('daniel', '0')
        item_b = BatchItemModel('daniel', '1')
        raw_unprocessed = {'PutRequest': {'Item': item_b.serialize()}}
        first = RecordingExecutor([
            {UNPROCESSED_ITEMS: {'BatchItemModel': [raw_unprocessed]}},
        ])
        batch = ResumableBatchWrite(BatchItemModel, executor=first)
        batch.save(item_a)
        batch.save(item_b)
        state = batch.commit()

        second = RecordingExecutor([{}])
        continued = ResumableBatchWrite.from_state(BatchItemModel, state, executor=second)
        continued.resubmit()

        self.assertTrue(state.is_settled)
        # The continuation sent exactly one put (item B); A was not resent.
        self.assertEqual(1, len(second.calls))
        put_items, delete_items = second.calls[0]
        self.assertEqual([item_b.serialize()], put_items)
        self.assertEqual([], delete_items)
        self.assertEqual(
            sorted(op.item.user_id for op in state.confirmed_operations),
            ['0', '1'],
        )

    def test_read_interruption_preserves_confirmed_and_marks_b_in_flight(self):
        # First write: A confirmed, B explicitly unprocessed.
        item_a = BatchItemModel('daniel', '0')
        item_b = BatchItemModel('daniel', '1')
        raw_unprocessed = {'PutRequest': {'Item': item_b.serialize()}}
        first = RecordingExecutor([
            {UNPROCESSED_ITEMS: {'BatchItemModel': [raw_unprocessed]}},
        ])
        batch = ResumableBatchWrite(BatchItemModel, executor=first)
        batch.save(item_a)
        batch.save(item_b)
        state = batch.commit()

        # Resending B, the response cannot be read.
        interrupted = RecordingExecutor([ConnectionError('read interrupted')])
        continued = ResumableBatchWrite.from_state(BatchItemModel, state, executor=interrupted)
        with self.assertRaises(ConnectionError):
            continued.resubmit()

        # A keeps its confirmed outcome; B is provably in flight.
        self.assertEqual(
            [op.item for op in state.confirmed_operations], [item_a],
        )
        self.assertEqual(
            [op.item for op in state.in_flight_operations], [item_b],
        )
        self.assertEqual([], state.unprocessed_operations)
        self.assertEqual([], state.unprocessed_items)
        # Local record proves only B was actually dispatched.
        put_items, delete_items = interrupted.calls[0]
        self.assertEqual([item_b.serialize()], put_items)
        self.assertEqual([], delete_items)

        # A later successful read settles B within the same logical submission.
        settling = RecordingExecutor([{}])
        ResumableBatchWrite.from_state(BatchItemModel, state, executor=settling).resubmit()
        self.assertTrue(state.is_settled)
        self.assertEqual(
            sorted(op.item.user_id for op in state.operations), ['0', '1'],
        )
        self.assertTrue(
            all(op.status == BatchOperationStatus.CONFIRMED for op in state.operations)
        )

    def test_failure_before_send_can_be_recommitted(self):
        executor = RecordingExecutor([RuntimeError('failed before send')])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        batch.save(BatchItemModel('a', '1'))

        with self.assertRaises(RuntimeError):
            batch.commit()

        # The operation is known to have been dispatched; nothing stays pending.
        self.assertEqual([], batch.state.pending_operations)
        self.assertEqual(1, len(batch.state.in_flight_operations))

        recovery = RecordingExecutor([{}])
        ResumableBatchWrite.from_state(
            BatchItemModel, batch.state, executor=recovery,
        ).commit()
        self.assertTrue(batch.state.is_settled)

    def test_status_only_moves_forward(self):
        item_a = BatchItemModel('daniel', '0')
        item_b = BatchItemModel('daniel', '1')
        raw_unprocessed = {'PutRequest': {'Item': item_b.serialize()}}
        executor = RecordingExecutor([
            {UNPROCESSED_ITEMS: {'BatchItemModel': [raw_unprocessed]}},
            ConnectionError('interrupted'),
            {},
        ])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        batch.save(item_a)
        batch.save(item_b)
        batch.commit()

        op_a = next(op for op in batch.state.operations if op.item is item_a)
        op_b = next(op for op in batch.state.operations if op.item is item_b)
        self.assertEqual(BatchOperationStatus.CONFIRMED, op_a.status)
        self.assertEqual(BatchOperationStatus.UNPROCESSED, op_b.status)

        with self.assertRaises(ConnectionError):
            batch.resubmit()
        self.assertEqual(BatchOperationStatus.CONFIRMED, op_a.status)
        self.assertEqual(BatchOperationStatus.IN_FLIGHT, op_b.status)

        batch.resubmit()
        self.assertEqual(BatchOperationStatus.CONFIRMED, op_a.status)
        self.assertEqual(BatchOperationStatus.CONFIRMED, op_b.status)

    def test_auto_commit_paginates_at_25_operations(self):
        executor = RecordingExecutor([{}, {}])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        for item in self._items(30):
            batch.save(item)

        state = batch.commit()
        self.assertEqual(2, len(executor.calls))
        self.assertEqual(25, len(executor.calls[0][0]))
        self.assertEqual(5, len(executor.calls[1][0]))
        self.assertTrue(state.is_settled)

    def test_auto_commit_false_raises_at_limit_without_sending(self):
        executor = RecordingExecutor([])
        batch = ResumableBatchWrite(
            BatchItemModel, executor=executor, auto_commit=False,
        )
        for item in self._items(25):
            batch.save(item)

        with self.assertRaises(ValueError):
            batch.save(BatchItemModel('overflow', '99'))
        self.assertEqual([], executor.calls)
        self.assertEqual(25, len(batch.state.pending_operations))

    def test_manual_commit_respects_page_limit(self):
        executor = RecordingExecutor([{}, {}])
        batch = ResumableBatchWrite(
            BatchItemModel, executor=executor, auto_commit=False,
        )
        for item in self._items(25):
            batch.save(item)
        for item in self._items(5, prefix='more'):
            batch.state.operations.append(BatchWriteOperation('PUT', item))

        batch.commit()
        self.assertEqual(2, len(executor.calls))
        self.assertEqual(25, len(executor.calls[0][0]))
        self.assertEqual(5, len(executor.calls[1][0]))

    def test_delete_operations_use_key_payloads(self):
        item = BatchItemModel('daniel', '7')
        executor = RecordingExecutor([{}])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        batch.delete(item)
        batch.commit()

        put_items, delete_items = executor.calls[0]
        self.assertEqual([], put_items)
        self.assertEqual([item._get_keys()], delete_items)
        self.assertTrue(batch.state.is_settled)

    def test_mixed_put_and_delete_matching(self):
        put_item = BatchItemModel('daniel', '1')
        delete_item = BatchItemModel('daniel', '2')
        delete_key = {
            name: value for name, value in delete_item.serialize().items()
            if name in (BatchItemModel._hash_keyname, BatchItemModel._range_keyname)
        }
        raw_unprocessed = {
            'DeleteRequest': {'Key': delete_key},
        }
        executor = RecordingExecutor([
            {UNPROCESSED_ITEMS: {'BatchItemModel': [raw_unprocessed]}},
            {},
        ])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        batch.save(put_item)
        batch.delete(delete_item)
        state = batch.commit()

        self.assertEqual(
            [op.item for op in state.confirmed_operations], [put_item],
        )
        self.assertEqual(
            [op.item for op in state.unprocessed_operations], [delete_item],
        )
        batch.resubmit()
        self.assertTrue(state.is_settled)

    def test_from_state_rejects_foreign_table(self):
        state = BatchWriteState('SomeOtherTable')
        with self.assertRaises(ValueError):
            ResumableBatchWrite.from_state(BatchItemModel, state)

    def test_settled_state_is_readable_and_fresh_batch_is_isolated(self):
        executor = RecordingExecutor([{}])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        batch.save(BatchItemModel('a', '1'))
        settled_state = batch.commit()
        self.assertTrue(settled_state.is_settled)

        # A brand new batch shares neither the old limits state nor credentials.
        fresh = ResumableBatchWrite(BatchItemModel, executor=RecordingExecutor([]))
        self.assertTrue(fresh.state.is_settled)
        self.assertEqual([], fresh.state.operations)
        self.assertEqual([], fresh.state.unprocessed_items)

    def test_unrecognized_unprocessed_evidence_is_retained(self):
        unknown = {'PutRequest': {'Item': {'user_name': {'S': 'ghost'}}}}
        executor = RecordingExecutor([
            {UNPROCESSED_ITEMS: {'BatchItemModel': [unknown]}},
        ])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        batch.save(BatchItemModel('a', '1'))
        state = batch.commit()

        self.assertEqual(1, len(state.unprocessed_items))
        self.assertIsNone(state.unprocessed_items[0].operation)
        self.assertIs(state.unprocessed_items[0].raw_item, unknown)

    def test_repeated_unprocessed_rounds_keep_fresh_evidence_without_regeneration(self):
        item = BatchItemModel('daniel', '1')
        first_evidence = {'PutRequest': {'Item': item.serialize()}}
        second_evidence = {'PutRequest': {'Item': item.serialize()}}
        executor = RecordingExecutor([
            {UNPROCESSED_ITEMS: {'BatchItemModel': [first_evidence]}},
            {UNPROCESSED_ITEMS: {'BatchItemModel': [second_evidence]}},
            {},
        ])
        batch = ResumableBatchWrite(BatchItemModel, executor=executor)
        batch.save(item)
        state = batch.commit()

        # Reading the first response only records the evidence it returned.
        self.assertIs(state.unprocessed_items[0].raw_item, first_evidence)
        batch.resubmit()
        self.assertIs(state.unprocessed_items[0].raw_item, second_evidence)

        # Each resubmission re-serializes the single original operation; it does
        # not create a new operation or re-queue confirmed work.
        self.assertEqual(1, len(state.operations))
        for put_items, _delete_items in executor.calls:
            self.assertEqual([item.serialize()], put_items)

        batch.resubmit()
        self.assertTrue(state.is_settled)
        self.assertEqual(3, len(executor.calls))

    def test_context_manager_commits_on_clean_exit(self):
        executor = RecordingExecutor([{}])
        with ResumableBatchWrite(BatchItemModel, executor=executor) as batch:
            batch.save(BatchItemModel('a', '1'))
        self.assertTrue(batch.state.is_settled)
        self.assertEqual(1, len(executor.calls))

    def test_context_manager_does_not_commit_on_exception(self):
        executor = RecordingExecutor([])
        with self.assertRaises(RuntimeError):
            with ResumableBatchWrite(BatchItemModel, executor=executor) as batch:
                batch.save(BatchItemModel('a', '1'))
                raise RuntimeError('boom')
        self.assertEqual([], executor.calls)
        self.assertEqual(1, len(batch.state.pending_operations))


class TableConnectionExecutorTest(TestCase):
    def test_records_requests_and_dispatches_through_connection(self):
        items = [BatchItemModel('daniel', f'{idx}') for idx in range(2)]
        with patch(PATCH_METHOD) as req:
            req.return_value = {}
            batch = BatchItemModel.resumable_batch_write()
            self.assertIsInstance(batch.executor, TableConnectionBatchWriteExecutor)
            for item in items:
                batch.save(item)
            state = batch.commit()

            self.assertTrue(state.is_settled)
            self.assertEqual(1, len(batch.executor.sent_requests))
            recorded = batch.executor.sent_requests[0]
            self.assertEqual(2, len(recorded.put_items))
            self.assertEqual([], recorded.delete_items)
            self.assertEqual(2, len(recorded.operations))
            self.assertEqual(1, len(req.mock_calls))

    def test_resumable_batch_write_factory_resumes_saved_state(self):
        item = BatchItemModel('daniel', '1')
        raw_unprocessed = {'PutRequest': {'Item': item.serialize()}}
        with patch(PATCH_METHOD) as req:
            req.side_effect = [
                {UNPROCESSED_ITEMS: {'BatchItemModel': [raw_unprocessed]}},
                {},
            ]
            first = BatchItemModel.resumable_batch_write()
            first.save(item)
            saved_state = first.commit()
            self.assertFalse(saved_state.is_settled)

            continued = BatchItemModel.resumable_batch_write(state=saved_state)
            continued.resubmit()
            self.assertTrue(saved_state.is_settled)
            self.assertEqual(2, len(req.mock_calls))
