from enum import Enum
from typing import Tuple, TypeVar, Type, Any, List, Optional, Dict, Union, Text, Generic

from pynamodb.connection import Connection
from pynamodb.constants import ITEM, RESPONSES
from pynamodb.expressions.condition import Condition
from pynamodb.expressions.update import Action
from pynamodb.models import Model, _ModelFuture, _KeyType

_M = TypeVar('_M', bound=Model)
_TTransaction = TypeVar('_TTransaction', bound='Transaction')


class Transaction:

    """
    Base class for a type of transaction operation
    """

    def __init__(self, connection: Connection, return_consumed_capacity: Optional[str] = None) -> None:
        self._connection = connection
        self._return_consumed_capacity = return_consumed_capacity

    def _commit(self):
        raise NotImplementedError()

    def __enter__(self: _TTransaction) -> _TTransaction:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None and exc_val is None and exc_tb is None:
            self._commit()


class SettlementStatus(Enum):
    """
    The outcome of settling a :py:class:`TransactWriteSettlement` receipt.
    """
    PENDING = 'pending'
    COMMITTED = 'committed'
    UNCOMMITTED = 'uncommitted'
    CONFLICT = 'conflict'
    STALE = 'stale'


class TransactWriteSettlement:

    """
    A re-checkable receipt for a :py:class:`TransactWrite` request whose response was never delivered
    (e.g. the request timed out), leaving the outcome of the transaction uncertain.

    The receipt is bound to the ``client_request_token`` of the original request and snapshots,
    for every model that was pending a local version attribute update, the version the model had
    when the request was sent. Settling the receipt performs consistent reads against the table
    to determine what actually happened, rather than guessing from the local objects:

    * ``SettlementStatus.COMMITTED`` -- the stored version matches the version the request would
      have written; the local version attributes are updated once, as if the request had succeeded.
    * ``SettlementStatus.UNCOMMITTED`` -- the stored version still matches the pre-request version;
      the transaction never committed and the local models are left untouched, so the caller is
      free to retry (or otherwise handle it) according to its own policy.
    * ``SettlementStatus.CONFLICT`` -- the local model was modified while the outcome was uncertain,
      so its state can no longer be reconciled with the receipt.
    * ``SettlementStatus.STALE`` -- the stored item has moved past the version the request would
      have written (e.g. another transaction has since updated it); the receipt is too late and
      its stale client-side values are not applied over the confirmed newer state.

    Settling is idempotent: once a receipt has been settled, subsequent calls to
    :py:meth:`settle` return the recorded status without reading or modifying anything.
    """

    def __init__(
        self,
        connection: Connection,
        client_request_token: Optional[str],
        models: List[Model],
    ) -> None:
        self._connection = connection
        self.client_request_token = client_request_token
        self._expected_versions: List[Tuple[Model, int]] = [
            (model, getattr(model, model._version_attribute_name, None) or 0)
            for model in models
            if model._version_attribute_name is not None
        ]
        self._status = SettlementStatus.PENDING

    @property
    def status(self) -> SettlementStatus:
        return self._status

    def settle(self) -> 'TransactWriteSettlement':
        """
        Verifies the outcome of the original request against the table and settles the receipt.

        :return: this receipt, with :py:attr:`status` and :py:attr:`client_request_token` set
        """
        if self._status is not SettlementStatus.PENDING:
            return self
        if not self._expected_versions:
            raise ValueError('Cannot settle a transaction without any version attributes to verify')
        statuses = [
            self._check_model(model, version_before)
            for model, version_before in self._expected_versions
        ]
        for status in (SettlementStatus.CONFLICT, SettlementStatus.STALE, SettlementStatus.UNCOMMITTED):
            if status in statuses:
                self._status = status
                return self
        self._status = SettlementStatus.COMMITTED
        for model, version_before in self._expected_versions:
            setattr(model, model._version_attribute_name, version_before + 1)
        return self

    def _check_model(self, model: Model, version_before: int) -> SettlementStatus:
        expected_after = version_before + 1
        stored_version = self._get_stored_version(model)
        if stored_version not in (version_before, expected_after):
            return SettlementStatus.STALE
        local_version = getattr(model, model._version_attribute_name, None) or 0
        if local_version not in (version_before, expected_after):
            return SettlementStatus.CONFLICT
        if stored_version == expected_after:
            return SettlementStatus.COMMITTED
        if local_version == version_before:
            return SettlementStatus.UNCOMMITTED
        return SettlementStatus.CONFLICT

    def _get_stored_version(self, model: Model) -> int:
        model_cls = type(model)
        hash_key, range_key = model._get_hash_range_key_serialized_values()
        data = self._connection.get_item(
            model_cls.Meta.table_name,
            hash_key,
            range_key=range_key,
            consistent_read=True,
        )
        item_data = data.get(ITEM) if data else None
        if not item_data:
            return 0
        stored_model = model_cls.from_raw_data(item_data)
        return getattr(stored_model, model._version_attribute_name, None) or 0


class TransactGet(Transaction):

    _results: Optional[List] = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._get_items: List[Dict] = []
        self._futures: List[_ModelFuture] = []
        super(TransactGet, self).__init__(*args, **kwargs)

    def get(self, model_cls: Type[_M], hash_key: _KeyType, range_key: Optional[_KeyType] = None) -> _ModelFuture[_M]:
        """
        Adds the operation arguments for an item to list of models to get
        returns a _ModelFuture object as a placeholder

        :param model_cls:
        :param hash_key:
        :param range_key:
        :return:
        """
        operation_kwargs = model_cls.get_operation_kwargs_from_class(hash_key, range_key=range_key)
        model_future = _ModelFuture(model_cls)
        self._futures.append(model_future)
        self._get_items.append(operation_kwargs)
        return model_future

    @staticmethod
    def _update_futures(futures: List[_ModelFuture], results: List) -> None:
        for model, data in zip(futures, results):
            model.update_with_raw_data(data.get(ITEM))

    def _commit(self) -> Any:
        response = self._connection.transact_get_items(
            get_items=self._get_items,
            return_consumed_capacity=self._return_consumed_capacity
        )

        results = response[RESPONSES]
        self._results = results
        self._update_futures(self._futures, results)
        return response


class TransactWrite(Transaction):

    def __init__(
        self,
        client_request_token: Optional[str] = None,
        return_item_collection_metrics: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        super(TransactWrite, self).__init__(**kwargs)
        self._client_request_token: Optional[str] = client_request_token
        self._return_item_collection_metrics = return_item_collection_metrics
        self._condition_check_items: List[Dict] = []
        self._delete_items: List[Dict] = []
        self._put_items: List[Dict] = []
        self._update_items: List[Dict] = []
        self._models_for_version_attribute_update: List[Any] = []
        self.settlement: Optional[TransactWriteSettlement] = None

    def condition_check(self, model_cls: Type[_M], hash_key: _KeyType, range_key: Optional[_KeyType] = None, condition: Optional[Condition] = None):
        if condition is None:
            raise TypeError('`condition` cannot be None')
        operation_kwargs = model_cls.get_operation_kwargs_from_class(
            hash_key,
            range_key=range_key,
            condition=condition
        )
        self._condition_check_items.append(operation_kwargs)

    def delete(self, model: _M, condition: Optional[Condition] = None, *, add_version_condition: bool = True) -> None:
        operation_kwargs = model.get_delete_kwargs_from_instance(
            condition=condition,
            add_version_condition=add_version_condition,
        )
        self._delete_items.append(operation_kwargs)

    def save(self, model: _M, condition: Optional[Condition] = None, return_values: Optional[str] = None) -> None:
        operation_kwargs = model.get_save_kwargs_from_instance(
            condition=condition,
            return_values_on_condition_failure=return_values
        )
        self._put_items.append(operation_kwargs)
        self._models_for_version_attribute_update.append(model)

    def update(self, model: _M, actions: List[Action], condition: Optional[Condition] = None,
               return_values: Optional[str] = None,
               *,
               add_version_condition: bool = True) -> None:
        operation_kwargs = model.get_update_kwargs_from_instance(
            actions=actions,
            condition=condition,
            return_values_on_condition_failure=return_values,
            add_version_condition=add_version_condition,
        )
        self._update_items.append(operation_kwargs)
        self._models_for_version_attribute_update.append(model)

    def _commit(self) -> Any:
        try:
            response = self._connection.transact_write_items(
                condition_check_items=self._condition_check_items,
                delete_items=self._delete_items,
                put_items=self._put_items,
                update_items=self._update_items,
                client_request_token=self._client_request_token,
                return_consumed_capacity=self._return_consumed_capacity,
                return_item_collection_metrics=self._return_item_collection_metrics,
            )
        except Exception:
            # The response was not delivered, so the outcome of the transaction is uncertain:
            # leave the local version attributes untouched and record a receipt that can be
            # settled later against the table under the same request identity.
            self.settlement = TransactWriteSettlement(
                connection=self._connection,
                client_request_token=self._client_request_token,
                models=self._models_for_version_attribute_update,
            )
            raise
        for model in self._models_for_version_attribute_update:
            model.update_local_version_attribute()
        return response
