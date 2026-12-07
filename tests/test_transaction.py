import pytest
from botocore.exceptions import ReadTimeoutError
from pynamodb.attributes import NumberAttribute, UnicodeAttribute, VersionAttribute

from pynamodb.connection import Connection
from pynamodb.connection.base import MetaTable
from pynamodb.constants import ITEM, TABLE_KEY
from pynamodb.transactions import SettlementStatus, Transaction, TransactGet, TransactWrite
from pynamodb.models import Model
from tests.test_base_connection import PATCH_METHOD

from unittest.mock import patch


class MockModel(Model):
    class Meta:
        table_name = 'mock'

    mock_hash = NumberAttribute(hash_key=True)
    mock_range = NumberAttribute(range_key=True)
    mock_toot = UnicodeAttribute(null=True)
    mock_version = VersionAttribute()


MOCK_TABLE_DESCRIPTOR = {
    "Table": {
        "TableName": "mock",
        "KeySchema": [
            {
                "AttributeName": "mock_hash",
                "KeyType": "HASH"
            },
            {
                "AttributeName": "mock_range",
                "KeyType": "RANGE"
            }
        ],
        "AttributeDefinitions": [
            {
                "AttributeName": "mock_hash",
                "AttributeType": "N"
            },
            {
                "AttributeName": "mock_range",
                "AttributeType": "N"
            }
        ]
    }
}


class TestTransaction:

    def test_commit__not_implemented(self):
        t = Transaction(connection=Connection())
        with pytest.raises(NotImplementedError):
            t._commit()


class TestTransactGet:

    def test_commit(self, mocker):
        connection = Connection()
        connection.add_meta_table(MetaTable(MOCK_TABLE_DESCRIPTOR[TABLE_KEY]))

        mock_connection_transact_get = mocker.patch.object(connection, 'transact_get_items')

        with TransactGet(connection=connection) as t:
            t.get(MockModel, 1, 2)

        mock_connection_transact_get.assert_called_once_with(
            get_items=[{'Key': {'mock_hash': {'N': '1'}, 'mock_range': {'N': '2'}}, 'TableName': 'mock'}],
            return_consumed_capacity=None
        )


class TestTransactWrite:

    def test_condition_check__no_condition(self):
        with pytest.raises(TypeError):
            with TransactWrite(connection=Connection()) as transaction:
                transaction.condition_check(MockModel, hash_key=1, condition=None)

    def test_commit(self, mocker):
        connection = Connection()
        mock_connection_transact_write = mocker.patch.object(connection, 'transact_write_items')
        with TransactWrite(connection=connection) as t:
            t.condition_check(MockModel, 1, 3, condition=(MockModel.mock_hash.does_not_exist()))
            t.delete(MockModel(2, 4))
            t.save(MockModel(3, 5))
            t.update(MockModel(4, 6), actions=[MockModel.mock_toot.set('hello')], return_values='ALL_OLD')

        expected_condition_checks = [{
            'ConditionExpression': 'attribute_not_exists (#0)',
            'ExpressionAttributeNames': {'#0': 'mock_hash'},
            'Key': {'mock_hash': {'N': '1'}, 'mock_range': {'N': '3'}},
            'TableName': 'mock'}
        ]
        expected_deletes = [{
            'ConditionExpression': 'attribute_not_exists (#0)',
            'ExpressionAttributeNames': {'#0': 'mock_version'},
            'Key': {'mock_hash': {'N': '2'}, 'mock_range': {'N': '4'}},
            'TableName': 'mock'
        }]
        expected_puts = [{
            'ConditionExpression': 'attribute_not_exists (#0)',
            'ExpressionAttributeNames': {'#0': 'mock_version'},
            'Item': {'mock_hash': {'N': '3'}, 'mock_range': {'N': '5'}, 'mock_version': {'N': '1'}},
            'TableName': 'mock'
        }]
        expected_updates = [{
            'ConditionExpression': 'attribute_not_exists (#0)',
            'TableName': 'mock',
            'Key': {'mock_hash': {'N': '4'}, 'mock_range': {'N': '6'}},
            'ReturnValuesOnConditionCheckFailure': 'ALL_OLD',
            'UpdateExpression': 'SET #1 = :0, #0 = :1',
            'ExpressionAttributeNames': {'#0': 'mock_version', '#1': 'mock_toot'},
            'ExpressionAttributeValues': {':0': {'S': 'hello'}, ':1': {'N': '1'}}
        }]
        mock_connection_transact_write.assert_called_once_with(
            condition_check_items=expected_condition_checks,
            delete_items=expected_deletes,
            put_items=expected_puts,
            update_items=expected_updates,
            client_request_token=None,
            return_consumed_capacity=None,
            return_item_collection_metrics=None
        )


class StubConnection(Connection):
    """
    A Connection double that never touches the network. It simulates a service that
    loses the response to every request in `lost_tokens`, even though the requests in
    `accepted_tokens` were actually committed server-side.
    """

    def __init__(self, accepted_tokens=(), lost_tokens=()):
        super().__init__()
        self.add_meta_table(MetaTable(MOCK_TABLE_DESCRIPTOR[TABLE_KEY]))
        self._accepted_tokens = set(accepted_tokens)
        self._lost_tokens = set(lost_tokens)
        self._items = {}
        self.get_item_calls = 0

    @staticmethod
    def _key_of(item):
        return item['mock_hash']['N'], item['mock_range']['N']

    def transact_write_items(self, *, client_request_token=None, put_items=None, **kwargs):
        if client_request_token not in self._lost_tokens or client_request_token in self._accepted_tokens:
            for put in put_items or []:
                self._items[self._key_of(put[ITEM])] = put[ITEM]
        if client_request_token in self._lost_tokens:
            raise ReadTimeoutError(endpoint_url='https://dynamodb.mock')
        return {}

    def get_item(self, table_name, hash_key, range_key=None, **kwargs):
        self.get_item_calls += 1
        item = self._items.get((hash_key, range_key))
        return {ITEM: item} if item else {}


class TestTransactWriteSettlement:

    @staticmethod
    def _transact_with_lost_response(connection, token, model):
        transaction = TransactWrite(connection=connection, client_request_token=token)
        with pytest.raises(ReadTimeoutError):
            with transaction:
                transaction.save(model)
        return transaction

    def test_commit__success_keeps_existing_behavior(self, mocker):
        connection = Connection()
        mocker.patch.object(connection, 'transact_write_items', return_value={})
        model = MockModel(1, 2)
        transaction = TransactWrite(connection=connection)
        with transaction:
            transaction.save(model)
        assert model.mock_version == 1
        assert transaction.settlement is None

    def test_settle__committed_and_uncommitted_timeouts(self):
        connection = StubConnection(accepted_tokens={'token-a'}, lost_tokens={'token-a', 'token-b'})
        accepted_model = MockModel(1, 2)
        lost_model = MockModel(3, 4)

        # both legitimate transactions report the same timeout
        accepted_transaction = self._transact_with_lost_response(connection, 'token-a', accepted_model)
        lost_transaction = self._transact_with_lost_response(connection, 'token-b', lost_model)

        # neither local version was refreshed while the outcomes were uncertain
        assert accepted_model.mock_version is None
        assert lost_model.mock_version is None

        # the accepted transaction is confirmed, then its local version is updated once
        accepted_result = accepted_transaction.settlement.settle()
        assert accepted_result.client_request_token == 'token-a'
        assert accepted_result.status == SettlementStatus.COMMITTED
        assert accepted_model.mock_version == 1

        # the transaction that never committed keeps its existing version
        lost_result = lost_transaction.settlement.settle()
        assert lost_result.client_request_token == 'token-b'
        assert lost_result.status == SettlementStatus.UNCOMMITTED
        assert lost_model.mock_version is None

        # repeated reads of the completed receipts do not change the models or re-read the table
        get_item_calls = connection.get_item_calls
        assert accepted_transaction.settlement.settle().status == SettlementStatus.COMMITTED
        assert lost_transaction.settlement.settle().status == SettlementStatus.UNCOMMITTED
        assert accepted_model.mock_version == 1
        assert lost_model.mock_version is None
        assert connection.get_item_calls == get_item_calls

        # the uncommitted model remains usable under the caller's retry policy
        with TransactWrite(connection=connection, client_request_token='token-b-retry') as retry:
            retry.save(lost_model)
        assert lost_model.mock_version == 1

    def test_settle__local_model_modified_in_the_meantime(self):
        connection = StubConnection(accepted_tokens={'token-a'}, lost_tokens={'token-a'})
        model = MockModel(1, 2)
        transaction = self._transact_with_lost_response(connection, 'token-a', model)

        # the caller modified its local model while the outcome was uncertain
        model.mock_version = 5

        result = transaction.settlement.settle()
        assert result.client_request_token == 'token-a'
        assert result.status == SettlementStatus.CONFLICT
        assert model.mock_version == 5

    def test_settle__stale_receipt_does_not_overwrite_newer_state(self):
        connection = StubConnection(accepted_tokens={'token-a'}, lost_tokens={'token-a'})
        model = MockModel(1, 2)
        transaction = self._transact_with_lost_response(connection, 'token-a', model)

        # another transaction has since updated the same item and been confirmed
        reloaded = MockModel(1, 2, mock_version=1)
        with TransactWrite(connection=connection, client_request_token='token-c') as newer:
            newer.save(reloaded)
        assert reloaded.mock_version == 2

        # the old settlement is late: its stale client value must not replace the newer state
        result = transaction.settlement.settle()
        assert result.client_request_token == 'token-a'
        assert result.status == SettlementStatus.STALE
        assert model.mock_version is None
        assert reloaded.mock_version == 2
