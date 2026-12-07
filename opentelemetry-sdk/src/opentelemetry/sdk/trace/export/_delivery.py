# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import collections
import enum
import logging
import os
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar, runtime_checkable

from opentelemetry.context import (
    _SUPPRESS_INSTRUMENTATION_KEY,
    attach,
    detach,
    set_value,
)
from opentelemetry.sdk._shared_internal import BatchExportStrategy, BatchProcessor

_logger = logging.getLogger(__name__)

Telemetry = TypeVar("Telemetry")


class DeliveryState(enum.Enum):
    """Current lifecycle state of one admitted telemetry record."""

    QUEUED = "queued"
    IN_FLIGHT = "in_flight"
    ACCEPTED = "accepted"
    RETRYABLE = "retryable"
    REJECTED = "rejected"
    UNCERTAIN = "uncertain"
    FAILED = "failed"
    DROPPED = "dropped"


class ItemDeliveryStatus(enum.Enum):
    """Per-item verdict returned by an item-aware exporter."""

    ACCEPTED = "accepted"
    RETRY_LATER = "retry_later"
    PERMANENTLY_REJECTED = "permanently_rejected"


@dataclass(frozen=True)
class ItemDelivery:
    """The per-item verdict for one position of an exported batch."""

    status: ItemDeliveryStatus
    reason: str | None = None

    @classmethod
    def accepted(cls) -> ItemDelivery:
        return cls(ItemDeliveryStatus.ACCEPTED)

    @classmethod
    def retry_later(cls, reason: str | None = None) -> ItemDelivery:
        return cls(ItemDeliveryStatus.RETRY_LATER, reason)

    @classmethod
    def permanently_rejected(cls, reason: str | None = None) -> ItemDelivery:
        return cls(ItemDeliveryStatus.PERMANENTLY_REJECTED, reason)


def _coerce_item_delivery(
    value: ItemDelivery | ItemDeliveryStatus,
) -> ItemDelivery:
    if isinstance(value, ItemDelivery):
        return value
    if isinstance(value, ItemDeliveryStatus):
        return ItemDelivery(value)
    raise TypeError(
        "Per-item export results must be ItemDelivery or ItemDeliveryStatus "
        f"values, got {type(value)!r}"
    )


class DeliveryResult(Generic[Telemetry]):
    """Positional per-item results returned by an item-aware exporter."""

    def __init__(
        self,
        items: Sequence[ItemDelivery | ItemDeliveryStatus],
    ) -> None:
        self._items: tuple[ItemDelivery, ...] = tuple(
            _coerce_item_delivery(item) for item in items
        )

    @property
    def items(self) -> tuple[ItemDelivery, ...]:
        return self._items

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self):
        return iter(self._items)

    def __getitem__(self, index: int) -> ItemDelivery:
        return self._items[index]


@dataclass
class TrackedRecord(Generic[Telemetry]):
    """Internal envelope whose identity follows one record across retries."""

    record_id: int
    item: Telemetry
    state: DeliveryState = DeliveryState.QUEUED
    attempts: int = 0
    reason: str | None = None
    last_outcome: ItemDeliveryStatus | None = None

    def view(self) -> DeliveryRecordView[Telemetry]:
        return DeliveryRecordView(
            record_id=self.record_id,
            item=self.item,
            state=self.state,
            attempts=self.attempts,
            reason=self.reason,
            last_outcome=self.last_outcome,
        )


@dataclass(frozen=True)
class DeliveryRecordView(Generic[Telemetry]):
    """Immutable snapshot of one tracked record's delivery lifecycle."""

    record_id: int
    item: Telemetry
    state: DeliveryState
    attempts: int
    reason: str | None
    last_outcome: ItemDeliveryStatus | None


@dataclass(frozen=True)
class BatchDeliveryReport(Generic[Telemetry]):
    """The exact records covered by one exporter call and their dispositions."""

    batch_id: int
    trigger: str
    classification: str
    records: tuple[DeliveryRecordView[Telemetry], ...]
    verdicts: tuple[ItemDelivery | None, ...]
    error: str | None = None

    @property
    def covered_record_ids(self) -> tuple[int, ...]:
        return tuple(record.record_id for record in self.records)

    @property
    def covered_items(self) -> tuple[Telemetry, ...]:
        return tuple(record.item for record in self.records)

    def state_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for record in self.records:
            counts[record.state.value] = counts.get(record.state.value, 0) + 1
        return counts


@dataclass(frozen=True)
class FlushDeliveryReport(Generic[Telemetry]):
    """All exporter batches performed by one processor drain."""

    flush_id: int
    trigger: str
    batches: tuple[BatchDeliveryReport[Telemetry], ...]

    @property
    def records(self) -> tuple[DeliveryRecordView[Telemetry], ...]:
        return tuple(
            record
            for batch in self.batches
            for record in batch.records
        )

    @property
    def covered_record_ids(self) -> tuple[int, ...]:
        return tuple(record.record_id for record in self.records)

    @property
    def covered_items(self) -> tuple[Telemetry, ...]:
        return tuple(record.item for record in self.records)

    def state_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for record in self.records:
            counts[record.state.value] = counts.get(record.state.value, 0) + 1
        return counts


@dataclass(frozen=True)
class DeliverySnapshot(Generic[Telemetry]):
    """Point-in-time ledger view where undecided records are not successes."""

    queued: tuple[DeliveryRecordView[Telemetry], ...]
    in_flight: tuple[DeliveryRecordView[Telemetry], ...]
    conclusions: tuple[DeliveryRecordView[Telemetry], ...]
    totals: dict[str, int]

    @property
    def queue_size(self) -> int:
        return len(self.queued)

    @property
    def confirmed_count(self) -> int:
        return self.totals.get(DeliveryState.ACCEPTED.value, 0)

    @property
    def rejected_count(self) -> int:
        return self.totals.get(DeliveryState.REJECTED.value, 0)

    @property
    def dropped_count(self) -> int:
        return self.totals.get(DeliveryState.DROPPED.value, 0)

    @property
    def unconfirmed_count(self) -> int:
        return len(self.queued) + len(self.in_flight)

    def as_dict(self) -> dict[str, object]:
        return {
            "queue_size": self.queue_size,
            "confirmed_count": self.confirmed_count,
            "rejected_count": self.rejected_count,
            "dropped_count": self.dropped_count,
            "unconfirmed_count": self.unconfirmed_count,
            "totals": dict(self.totals),
            "queued": [
                {
                    "record_id": record.record_id,
                    "state": record.state.value,
                    "attempts": record.attempts,
                    "reason": record.reason,
                }
                for record in self.queued
            ],
            "in_flight": [
                {
                    "record_id": record.record_id,
                    "attempts": record.attempts,
                }
                for record in self.in_flight
            ],
            "conclusions": [
                {
                    "record_id": record.record_id,
                    "state": record.state.value,
                    "reason": record.reason,
                    "attempts": record.attempts,
                }
                for record in self.conclusions
            ],
        }


@runtime_checkable
class DeliveryObserver(Protocol[Telemetry]):
    """Notification-only observer for batch reports and conclusions."""

    def on_batch_report(
        self, report: BatchDeliveryReport[Telemetry]
    ) -> None: ...

    def on_record_concluded(
        self, record: DeliveryRecordView[Telemetry]
    ) -> None: ...


class DeliveryLedger(Generic[Telemetry]):
    """Thread-safe bookkeeping for tracked records and terminal outcomes."""

    def __init__(self, conclusion_limit: int = 4096) -> None:
        self._lock = threading.Lock()
        self._next_record_id = 0
        self._next_batch_id = 0
        self._next_flush_id = 0
        self._active: dict[int, TrackedRecord[Telemetry]] = {}
        self._conclusions: collections.deque[DeliveryRecordView[Telemetry]] = (
            collections.deque(maxlen=conclusion_limit)
        )
        self._totals: dict[str, int] = {}

    def admit(self, item: Telemetry) -> TrackedRecord[Telemetry]:
        with self._lock:
            self._next_record_id += 1
            record = TrackedRecord(record_id=self._next_record_id, item=item)
            self._active[record.record_id] = record
            return record

    def next_batch_id(self) -> int:
        with self._lock:
            self._next_batch_id += 1
            return self._next_batch_id

    def next_flush_id(self) -> int:
        with self._lock:
            self._next_flush_id += 1
            return self._next_flush_id

    def begin_attempt(self, records: Sequence[TrackedRecord[Telemetry]]) -> None:
        with self._lock:
            for record in records:
                record.state = DeliveryState.IN_FLIGHT
                record.attempts += 1

    def settle(
        self,
        record: TrackedRecord[Telemetry],
        state: DeliveryState,
        *,
        reason: str | None = None,
        outcome: ItemDeliveryStatus | None = None,
        terminal: bool = False,
    ) -> DeliveryRecordView[Telemetry]:
        with self._lock:
            record.state = state
            if reason is not None:
                record.reason = reason
            if outcome is not None:
                record.last_outcome = outcome
            view = record.view()
            if terminal:
                self._active.pop(record.record_id, None)
                self._conclusions.append(view)
                self._totals[state.value] = self._totals.get(state.value, 0) + 1
            return view

    def mark_capacity_evicted(
        self, record: TrackedRecord[Telemetry], reason: str
    ) -> DeliveryRecordView[Telemetry]:
        return self.settle(
            record,
            DeliveryState.DROPPED,
            reason=reason,
            terminal=True,
        )

    def reset(self) -> None:
        with self._lock:
            self._active.clear()
            self._conclusions.clear()
            self._totals.clear()
            self._next_record_id = 0

    def snapshot(
        self,
        queued: Sequence[TrackedRecord[Telemetry]],
    ) -> DeliverySnapshot[Telemetry]:
        with self._lock:
            queued_views = tuple(record.view() for record in queued)
            in_flight_views = tuple(
                record.view()
                for record in self._active.values()
                if record.state is DeliveryState.IN_FLIGHT
            )
            return DeliverySnapshot(
                queued=queued_views,
                in_flight=in_flight_views,
                conclusions=tuple(self._conclusions),
                totals=dict(self._totals),
            )


class DeliveryBatchProcessor(BatchProcessor[Telemetry]):
    """BatchProcessor with positional delivery verdicts and a delivery ledger."""

    def __init__(
        self,
        exporter,
        schedule_delay_millis: float,
        max_export_batch_size: int,
        export_timeout_millis: float,
        max_queue_size: int,
        exporting: str,
        metrics,
    ):
        self._retry_queue: collections.deque[TrackedRecord[Telemetry]] = (
            collections.deque()
        )
        self._ledger = DeliveryLedger[Telemetry]()
        self._observers: list[DeliveryObserver[Telemetry]] = []
        self._observers_lock = threading.Lock()
        self._queue_lock = threading.Lock()
        self._item_aware_exporter = False
        self._last_report: FlushDeliveryReport[Telemetry] | None = None
        super().__init__(
            exporter,
            schedule_delay_millis,
            max_export_batch_size,
            export_timeout_millis,
            max_queue_size,
            exporting,
            metrics,
        )
        # The base deque uses maxlen and would silently evict oldest records.
        # Replace it with an unbounded deque; capacity eviction is explicit
        # so every evicted identity receives a truthful DROPPED conclusion.
        self._queue = collections.deque()

    def _at_fork_reinit(self) -> None:
        super()._at_fork_reinit()
        self._queue_lock = threading.Lock()
        self._retry_queue.clear()
        self._ledger.reset()
        self._last_report = None
        self._item_aware_exporter = False

    def _export(
        self,
        batch_strategy: BatchExportStrategy,
        *,
        trigger: str = "schedule",
    ) -> FlushDeliveryReport[Telemetry]:
        batch_reports: list[BatchDeliveryReport[Telemetry]] = []
        with self._export_lock:
            self._promote_retry_queue()
            iteration = 0
            while self._should_export_batch(batch_strategy, iteration):
                iteration += 1
                report = self._export_one_batch(trigger)
                if report is not None:
                    batch_reports.append(report)

        flush_report = FlushDeliveryReport(
            flush_id=self._ledger.next_flush_id(),
            trigger=trigger,
            batches=tuple(batch_reports),
        )
        self._last_report = flush_report
        self._notify_reports(batch_reports)
        return flush_report

    def _export_one_batch(self, trigger: str) -> BatchDeliveryReport[Telemetry] | None:
        token = attach(set_value(_SUPPRESS_INSTRUMENTATION_KEY, True))
        try:
            with self._queue_lock:
                count = min(self._max_export_batch_size, len(self._queue))
                if count <= 0:
                    return None
                batch = [self._queue.pop() for _ in range(count)]

            self._metrics.finish_items(count)
            self._ledger.begin_attempt(batch)
            exported_batch = [record.item for record in batch]

            error: str | None = None
            result: object = None
            try:
                result = self._exporter.export(exported_batch)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                _logger.exception("Exception while exporting %s.", self._exporting)
                error = f"{type(exc).__name__}: {exc}"

            return self._settle_batch(batch, result, error, trigger)
        finally:
            detach(token)

    def _settle_batch(
        self,
        batch: list[TrackedRecord[Telemetry]],
        result: object,
        error: str | None,
        trigger: str,
    ) -> BatchDeliveryReport[Telemetry]:
        batch_id = self._ledger.next_batch_id()
        verdicts: list[ItemDelivery | None] = [None] * len(batch)
        retained: list[TrackedRecord[Telemetry]] = []
        item_result = result if isinstance(result, DeliveryResult) else None

        if item_result is not None:
            self._item_aware_exporter = True
            classification = "item_results"
            for index, record in enumerate(batch):
                verdict = item_result[index] if index < len(item_result) else None
                verdicts[index] = verdict
                if verdict is None:
                    self._ledger.settle(
                        record,
                        DeliveryState.UNCERTAIN,
                        reason="exporter returned no per-item result for this record",
                    )
                    retained.append(record)
                elif verdict.status is ItemDeliveryStatus.ACCEPTED:
                    self._ledger.settle(
                        record,
                        DeliveryState.ACCEPTED,
                        reason=verdict.reason,
                        outcome=verdict.status,
                        terminal=True,
                    )
                elif verdict.status is ItemDeliveryStatus.RETRY_LATER:
                    self._ledger.settle(
                        record,
                        DeliveryState.RETRYABLE,
                        reason=verdict.reason or "exporter requested a later retry",
                        outcome=verdict.status,
                    )
                    retained.append(record)
                else:
                    reason = verdict.reason or "exporter permanently rejected the record"
                    self._ledger.settle(
                        record,
                        DeliveryState.REJECTED,
                        reason=reason,
                        outcome=verdict.status,
                        terminal=True,
                    )
                    _logger.warning(
                        "%s record permanently rejected by exporter (id=%s): %s",
                        self._exporting,
                        record.record_id,
                        reason,
                    )
        elif error is not None and self._item_aware_exporter:
            classification = "export_exception_uncertain"
            for record in batch:
                self._ledger.settle(
                    record,
                    DeliveryState.UNCERTAIN,
                    reason=f"export attempt failed without a per-item reply: {error}",
                )
                retained.append(record)
        elif error is not None:
            classification = "export_exception"
            for record in batch:
                self._ledger.settle(
                    record,
                    DeliveryState.FAILED,
                    reason=f"export raised: {error}",
                    terminal=True,
                )
        elif isinstance(result, enum.Enum) and result.name == "FAILURE":
            classification = "batch_failure"
            for record in batch:
                self._ledger.settle(
                    record,
                    DeliveryState.FAILED,
                    reason="exporter reported a whole-batch failure",
                    terminal=True,
                )
        else:
            classification = "batch_success"
            for record in batch:
                self._ledger.settle(
                    record,
                    DeliveryState.ACCEPTED,
                    terminal=True,
                )

        if retained:
            self._move_to_retry_queue(retained)

        return BatchDeliveryReport(
            batch_id=batch_id,
            trigger=trigger,
            classification=classification,
            records=tuple(record.view() for record in batch),
            verdicts=tuple(verdicts),
            error=error,
        )

    def _move_to_retry_queue(
        self, retained: list[TrackedRecord[Telemetry]]
    ) -> None:
        for record in retained:
            self._retry_queue.append(record)

    def _promote_retry_queue(self) -> None:
        if not self._retry_queue:
            return
        pending = list(self._retry_queue)
        self._retry_queue.clear()
        with self._queue_lock:
            excess = len(self._queue) + len(pending) - self._max_queue_size
            while excess > 0 and self._queue:
                evicted = self._queue.pop()
                self._ledger.mark_capacity_evicted(
                    evicted,
                    reason="queue capacity reclaimed for a continuation record",
                )
                excess -= 1
            for record in reversed(pending):
                self._queue.append(record)

    def _notify_reports(
        self, batch_reports: list[BatchDeliveryReport[Telemetry]]
    ) -> None:
        with self._observers_lock:
            observers = list(self._observers)

        for observer in observers:
            report_callback = getattr(observer, "on_batch_report", None)
            conclusion_callback = getattr(observer, "on_record_concluded", None)
            for report in batch_reports:
                if callable(report_callback):
                    try:
                        report_callback(report)
                    except Exception:  # pylint: disable=broad-exception-caught
                        _logger.exception("Delivery observer on_batch_report failed.")
                if callable(conclusion_callback):
                    for record in report.records:
                        if record.state in (
                            DeliveryState.ACCEPTED,
                            DeliveryState.REJECTED,
                            DeliveryState.FAILED,
                            DeliveryState.DROPPED,
                        ):
                            try:
                                conclusion_callback(record)
                            except Exception:  # pylint: disable=broad-exception-caught
                                _logger.exception(
                                    "Delivery observer on_record_concluded failed."
                                )

    def add_delivery_observer(
        self, observer: DeliveryObserver[Telemetry]
    ) -> None:
        with self._observers_lock:
            self._observers.append(observer)

    def remove_delivery_observer(
        self, observer: DeliveryObserver[Telemetry]
    ) -> None:
        with self._observers_lock:
            try:
                self._observers.remove(observer)
            except ValueError:
                pass

    def delivery_snapshot(self) -> DeliverySnapshot[Telemetry]:
        with self._queue_lock:
            waiting = [*self._queue, *self._retry_queue]
        return self._ledger.snapshot(waiting)

    @property
    def last_report(self) -> FlushDeliveryReport[Telemetry] | None:
        return self._last_report

    def emit(self, data: Telemetry) -> None:
        if self._shutdown:
            _logger.info("Shutdown called, ignoring %s.", self._exporting)
            self._metrics.drop_items(1, "already_shutdown")
            return
        if self._pid != os.getpid():
            self._bsp_reset_once.do_once(self._at_fork_reinit)

        record = self._ledger.admit(data)
        with self._queue_lock:
            if len(self._queue) == self._max_queue_size:
                _logger.warning("Queue full, dropping %s.", self._exporting)
                self._metrics.drop_items(1)
                evicted = self._queue.pop()
                self._ledger.mark_capacity_evicted(
                    evicted,
                    reason="max_queue_size exceeded",
                )
            self._queue.appendleft(record)
            queue_length = len(self._queue)

        if (
            self._schedule_delay == 0
            or queue_length >= self._max_export_batch_size
        ) and not self._worker_awaken.is_set():
            self._worker_awaken.set()

    def force_flush_report(
        self, timeout_millis: int | None = None
    ) -> FlushDeliveryReport[Telemetry] | None:
        if self._shutdown:
            return None
        return self._export(
            BatchExportStrategy.EXPORT_ALL,
            trigger="force_flush",
        )
