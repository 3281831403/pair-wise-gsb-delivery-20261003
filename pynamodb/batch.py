"""
Resumable batch writes.

Unlike :class:`~pynamodb.models.BatchWrite`, which clears its pending queue
before every request and only remembers the last set of unprocessed items,
the classes in this module keep a durable record of what actually happened to
every operation:

* operations that DynamoDB has confirmed are never sent again;
* operations that were sent but whose response could not be read stay
  :class:`~pynamodb.batch.BatchOperationStatus.IN_FLIGHT`, so the caller can
  prove whether they were dispatched;
* operations that DynamoDB explicitly reported as unprocessed keep the raw
  unprocessed-item payload as evidence and can be resubmitted without
  regenerating the request data.

The legacy :class:`~pynamodb.models.BatchWrite` behavior, including automatic
commits and the retry/error semantics, is intentionally left untouched.
"""
import sys
from dataclasses import dataclass
from dataclasses import field
from enum import Enum
from typing import Any
from typing import Dict
from typing import Generic
from typing import List
from typing import Optional
from typing import TYPE_CHECKING
from typing import TypeVar

from pynamodb.constants import (
    BATCH_WRITE_PAGE_LIMIT,
    DELETE,
    DELETE_REQUEST,
    ITEM,
    KEY,
    PUT,
    PUT_REQUEST,
    UNPROCESSED_ITEMS,
)
from pynamodb.exceptions import InvalidStateError

if sys.version_info >= (3, 8):
    from typing import Protocol
else:  # pragma: no cover
    from typing_extensions import Protocol  # type: ignore[assignment]

if TYPE_CHECKING:  # pragma: no cover
    from pynamodb.models import Model

_T = TypeVar('_T', bound='Model')


class BatchOperationStatus(Enum):
    """
    The proven status of a single batch write operation.
    """

    PENDING = 'PENDING'
    """The operation has never been sent to DynamoDB."""

    IN_FLIGHT = 'IN_FLIGHT'
    """The operation was sent, but no response for it has been read yet."""

    CONFIRMED = 'CONFIRMED'
    """DynamoDB has confirmed that the operation was processed."""

    UNPROCESSED = 'UNPROCESSED'
    """DynamoDB explicitly reported that the operation was not processed."""


@dataclass
class BatchWriteOperation(Generic[_T]):
    """
    A single ``PutRequest`` or ``DeleteRequest`` together with its progress.
    """

    action: str
    item: _T
    status: BatchOperationStatus = BatchOperationStatus.PENDING

    def serialize_request(self) -> Dict[str, Any]:
        """
        Builds the wire-format request entry for this operation.

        The serialized payload is derived from the original model instance on
        demand; reading a response never regenerates or mutates it.
        """
        if self.action == PUT:
            return {PUT_REQUEST: {ITEM: self.item.serialize()}}
        if self.action == DELETE:
            return {DELETE_REQUEST: {KEY: self.item._get_keys()}}
        raise InvalidStateError(f"Unknown batch write action: {self.action}")


@dataclass
class UnprocessedItem:
    """
    An item that DynamoDB reported as unprocessed, with its original evidence.

    :ivar raw_item: the exact entry from the response's ``UnprocessedItems``
        list. It is preserved verbatim so it can be inspected or resubmitted
        without being rebuilt.
    :ivar operation: the local :class:`BatchWriteOperation` it corresponds to.
    """

    raw_item: Dict[str, Any]
    operation: Optional[BatchWriteOperation]


@dataclass
class BatchWriteRequest(Generic[_T]):
    """
    One physical ``BatchWriteItem`` request that was handed to the executor.

    :ivar put_items: serialized put payloads, in send order.
    :ivar delete_items: serialized primary key payloads, in send order.
    :ivar operations: the local operations represented by this request, in
        the same order as the combined wire request.
    """

    put_items: List[Dict[str, Any]]
    delete_items: List[Dict[str, Any]]
    operations: List[BatchWriteOperation]


class BatchWriteExecutorProtocol(Protocol):
    """
    Transport used to send a single ``BatchWriteItem`` request.

    The executor is the only place that performs I/O, which keeps the state
    machine deterministic and easy to test. Implementations must return the
    raw DynamoDB response (or ``None`` when there is no response body).
    """

    def send(
        self,
        put_items: List[Dict[str, Any]],
        delete_items: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        ...


@dataclass
class BatchWriteState(Generic[_T]):
    """
    Mutable, inspectable record of the progress of one logical batch write.

    Operations move strictly forward through :class:`BatchOperationStatus`
    values. Confirmed operations are never moved back to any earlier state and
    are never sent again. The state is plain data, so it can be inspected,
    serialized, or used to build a new :class:`ResumableBatchWrite` later.
    """

    table_name: str
    operations: List[BatchWriteOperation] = field(default_factory=list)
    unprocessed_items: List[UnprocessedItem] = field(default_factory=list)

    @property
    def pending_operations(self) -> List[BatchWriteOperation]:
        """Operations that have never been sent."""
        return [op for op in self.operations if op.status == BatchOperationStatus.PENDING]

    @property
    def in_flight_operations(self) -> List[BatchWriteOperation]:
        """Operations that were sent but whose response is still unread."""
        return [op for op in self.operations if op.status == BatchOperationStatus.IN_FLIGHT]

    @property
    def confirmed_operations(self) -> List[BatchWriteOperation]:
        """Operations that DynamoDB has confirmed as processed."""
        return [op for op in self.operations if op.status == BatchOperationStatus.CONFIRMED]

    @property
    def unprocessed_operations(self) -> List[BatchWriteOperation]:
        """Operations backed by an explicit unprocessed-item response."""
        return [op for op in self.operations if op.status == BatchOperationStatus.UNPROCESSED]

    @property
    def is_settled(self) -> bool:
        """
        Whether nothing remains that may still need to be written.

        A batch is settled once no operation is pending or in flight and
        DynamoDB has not reported any unprocessed item.
        """
        return not (
            self.pending_operations
            or self.in_flight_operations
            or self.unprocessed_items
        )


class TableConnectionBatchWriteExecutor:
    """
    Executor that dispatches requests through a model's table connection.

    Every request that reaches :meth:`send` is recorded in
    :attr:`sent_requests`, which provides a local, audit-able record of the
    operations that were actually handed to DynamoDB.
    """

    def __init__(self, model: Any) -> None:
        self.model = model
        self.sent_requests: List[BatchWriteRequest] = []

    def send(
        self,
        put_items: List[Dict[str, Any]],
        delete_items: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        request = BatchWriteRequest(
            put_items=list(put_items),
            delete_items=list(delete_items),
            operations=[],
        )
        self.sent_requests.append(request)
        return self.model._get_connection().batch_write_item(
            put_items=put_items,
            delete_items=delete_items,
        )


class ResumableBatchWrite(Generic[_T]):
    """
    A batch write that retains the real progress of every operation.

    Typical usage::

        with Model.resumable_batch_write() as batch:
            batch.save(item_a)
            batch.save(item_b)

        if batch.state.in_flight_operations or batch.state.unprocessed_items:
            # Persist ``batch.state`` somewhere durable, then later:
            batch.resubmit()

    Confirmed operations are never resent. Only operations that are still
    pending, in flight, or explicitly unprocessed are eligible for another
    request, and unprocessed items reuse the exact evidence returned by
    DynamoDB instead of being regenerated.
    """

    def __init__(
        self,
        model: Any,
        *,
        auto_commit: bool = True,
        state: Optional[BatchWriteState] = None,
        executor: Optional[BatchWriteExecutorProtocol] = None,
        max_operations: int = BATCH_WRITE_PAGE_LIMIT,
    ) -> None:
        self.model = model
        self.auto_commit = auto_commit
        self.max_operations = max_operations
        self.state = state if state is not None else BatchWriteState(model.Meta.table_name)
        if self.state.table_name != model.Meta.table_name:
            raise ValueError(
                "Cannot resume a batch write for table "
                f"{self.state.table_name!r} using model for table "
                f"{model.Meta.table_name!r}"
            )
        self._executor = (
            executor if executor is not None else TableConnectionBatchWriteExecutor(model)
        )

    @classmethod
    def from_state(
        cls,
        model: Any,
        state: BatchWriteState,
        *,
        auto_commit: bool = True,
        executor: Optional[BatchWriteExecutorProtocol] = None,
    ) -> 'ResumableBatchWrite':
        """
        Rebuilds a resumable batch write around a previously saved state.

        The resulting writer continues exactly the logical batch represented
        by ``state``; confirmed items are not sent again.
        """
        return cls(model, auto_commit=auto_commit, state=state, executor=executor)

    @property
    def executor(self) -> BatchWriteExecutorProtocol:
        return self._executor

    def save(self, put_item: _T) -> None:
        """
        Queues a put operation, auto-committing the current queue at the limit.
        """
        self._accept(BatchWriteOperation(PUT, put_item))

    def delete(self, del_item: _T) -> None:
        """
        Queues a delete operation, auto-committing the current queue at the limit.
        """
        self._accept(BatchWriteOperation(DELETE, del_item))

    def _accept(self, operation: BatchWriteOperation) -> None:
        if len(self.state.pending_operations) >= self.max_operations:
            if not self.auto_commit:
                raise ValueError("DynamoDB allows a maximum of 25 batch operations")
            self.commit()
        self.state.operations.append(operation)

    def __enter__(self) -> 'ResumableBatchWrite':
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if exc_type is None:
            self.commit()

    def commit(self) -> BatchWriteState:
        """
        Sends every operation that has not yet been confirmed.

        Pending, in-flight, and explicitly unprocessed operations are sent
        together (respecting the 25-item request limit). Confirmed operations
        are left untouched. The updated state is returned so the caller can
        inspect or persist it.
        """
        ready = self._resendable_operations()
        while ready:
            page, ready = ready[:self.max_operations], ready[self.max_operations:]
            self._flush(page)
        return self.state

    def resubmit(self) -> BatchWriteState:
        """
        Resends only operations that still lack a confirmed outcome.

        This is an explicit continuation of the same logical batch. In-flight
        operations (whose previous response was unreadable) and unprocessed
        operations (with their original evidence) are eligible, alongside any
        pending operations. Confirmed operations are never included.
        """
        return self.commit()

    def _resendable_operations(self) -> List[BatchWriteOperation]:
        return [
            op for op in self.state.operations
            if op.status in (
                BatchOperationStatus.PENDING,
                BatchOperationStatus.IN_FLIGHT,
                BatchOperationStatus.UNPROCESSED,
            )
        ]

    def _flush(self, operations: List[BatchWriteOperation]) -> None:
        put_items: List[Dict[str, Any]] = []
        delete_items: List[Dict[str, Any]] = []
        for operation in operations:
            request_entry = operation.serialize_request()
            if operation.action == PUT:
                put_items.append(request_entry[PUT_REQUEST][ITEM])
            else:
                delete_items.append(request_entry[DELETE_REQUEST][KEY])

        for operation in operations:
            operation.status = BatchOperationStatus.IN_FLIGHT

        # Evidence from a previous round is stale once the operation is sent
        # again; fresh evidence is attached if the response asks for it.
        self.state.unprocessed_items = [
            item for item in self.state.unprocessed_items
            if item.operation not in operations
        ]

        try:
            response = self._executor.send(put_items, delete_items)
        finally:
            if isinstance(self._executor, TableConnectionBatchWriteExecutor):
                self._executor.sent_requests[-1].operations = list(operations)

        # If reading the response failed (the transport raised), every
        # operation remains IN_FLIGHT and can be continued later.
        if response is None:
            return
        self._process_response(operations, response)

    def _process_response(
        self,
        operations: List[BatchWriteOperation],
        response: Dict[str, Any],
    ) -> None:
        raw_unprocessed = (
            response.get(UNPROCESSED_ITEMS, {}).get(self.state.table_name) or []
        )

        # Multiple operations may share the same key (e.g. a put followed by a
        # delete, or two identical puts), so match each unprocessed entry to the
        # next still-available operation instead of keying on a unique value.
        available = list(operations)
        for raw_item in raw_unprocessed:
            operation = self._match_operation(available, raw_item)
            if operation is None:
                # Evidence for an operation this batch does not know about;
                # keep it rather than silently dropping it.
                self.state.unprocessed_items.append(UnprocessedItem(raw_item, None))
                continue
            available.remove(operation)
            operation.status = BatchOperationStatus.UNPROCESSED
            self.state.unprocessed_items.append(UnprocessedItem(raw_item, operation))

        for operation in operations:
            if operation.status == BatchOperationStatus.IN_FLIGHT:
                operation.status = BatchOperationStatus.CONFIRMED

    def _match_operation(
        self,
        operations: List[BatchWriteOperation],
        raw_item: Dict[str, Any],
    ) -> Optional[BatchWriteOperation]:
        requested_action = PUT if PUT_REQUEST in raw_item else DELETE
        candidate_key = self._request_entry_key(raw_item)
        for operation in operations:
            if operation.action != requested_action:
                continue
            if self._operation_key(operation) == candidate_key:
                return operation
        return None

    def _operation_key(self, operation: BatchWriteOperation) -> tuple:
        return operation.action, self._freeze(self._operation_key_attributes(operation))

    def _operation_key_attributes(self, operation: BatchWriteOperation) -> Dict[str, Any]:
        serialized = operation.item.serialize()
        return {
            name: value for name, value in serialized.items()
            if name in (self.model._hash_keyname, self.model._range_keyname)
        }

    def _request_entry_key(self, raw_item: Dict[str, Any]) -> tuple:
        if PUT_REQUEST in raw_item:
            attributes = raw_item[PUT_REQUEST][ITEM]
            action = PUT
        else:
            attributes = raw_item[DELETE_REQUEST][KEY]
            action = DELETE
        key_attributes = {
            name: value for name, value in attributes.items()
            if name in (self.model._hash_keyname, self.model._range_keyname)
        }
        return action, self._freeze(key_attributes)

    @staticmethod
    def _freeze(value: Any) -> Any:
        if isinstance(value, dict):
            return tuple(
                sorted((key, ResumableBatchWrite._freeze(val)) for key, val in value.items())
            )
        if isinstance(value, list):
            return tuple(ResumableBatchWrite._freeze(item) for item in value)
        if isinstance(value, set):
            return frozenset(ResumableBatchWrite._freeze(item) for item in value)
        return value
