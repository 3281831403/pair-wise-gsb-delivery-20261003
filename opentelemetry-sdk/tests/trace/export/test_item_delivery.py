# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

import time
import unittest
from threading import Event
from unittest import mock

from opentelemetry.sdk import trace
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SpanDeliveryResult,
    SpanDeliveryState,
    SpanExportResult,
    SpanItemDelivery,
    SpanItemDeliveryStatus,
)


class ScriptedItemSpanExporter:
    """Record exact received spans and return scripted delivery results."""

    def __init__(self, behavior=None):
        self.behavior = behavior
        self.received_batches = []
        self.shutdown_calls = 0

    def export(self, spans):
        batch = list(spans)
        self.received_batches.append(batch)
        call_index = len(self.received_batches) - 1
        if self.behavior is None:
            return SpanDeliveryResult(
                [SpanItemDelivery.accepted() for _ in batch]
            )
        return self.behavior(batch, call_index)

    def shutdown(self):
        self.shutdown_calls += 1

    @property
    def received_names(self):
        return [[span.name for span in batch] for batch in self.received_batches]


class TestBatchSpanProcessorItemDelivery(unittest.TestCase):
    def _make_processor(
        self,
        exporter,
        *,
        max_queue_size=8,
        max_export_batch_size=8,
        schedule_delay_millis=10**9,
    ):
        processor = BatchSpanProcessor(
            exporter,
            max_queue_size=max_queue_size,
            max_export_batch_size=max_export_batch_size,
            schedule_delay_millis=schedule_delay_millis,
        )
        self.addCleanup(processor.shutdown)
        return processor

    @staticmethod
    def _tracer(processor, name="item-delivery-test"):
        tracer_provider = trace.TracerProvider()
        tracer_provider.add_span_processor(processor)
        return tracer_provider.get_tracer(name)

    @staticmethod
    def _emit(tracer, *names):
        for name in names:
            with tracer.start_as_current_span(name):
                pass

    def test_ack_retry_reject_and_new_span_share_capacity_scope(self):
        def first_behavior(batch, _call_index):
            verdicts = {
                "A": SpanItemDelivery.accepted(),
                "B": SpanItemDelivery.retry_later("temporary backlog"),
                "C": SpanItemDelivery.permanently_rejected("cannot import schema v9"),
            }
            return SpanDeliveryResult([verdicts[span.name] for span in batch])

        def second_behavior(batch, _call_index):
            verdicts = {
                "B": SpanItemDelivery.accepted(),
                "D": SpanItemDelivery.accepted(),
            }
            return SpanDeliveryResult([verdicts[span.name] for span in batch])

        behaviors = [first_behavior, second_behavior]
        exporter = ScriptedItemSpanExporter(
            lambda batch, call_index: behaviors[
                min(call_index, len(behaviors) - 1)
            ](batch, call_index)
        )
        processor = self._make_processor(
            exporter, max_queue_size=4, max_export_batch_size=4
        )
        tracer = self._tracer(processor)

        self._emit(tracer, "A", "B", "C")
        report_one = processor.force_flush_report()
        self.assertIsNotNone(report_one)
        self.assertEqual(exporter.received_names[0], ["A", "B", "C"])
        self.assertEqual(
            [record.item.name for record in report_one.records],
            ["A", "B", "C"],
        )
        self.assertEqual(
            report_one.covered_record_ids,
            tuple(record.record_id for record in report_one.records),
        )
        states_one = {
            record.item.name: record.state for record in report_one.records
        }
        self.assertIs(states_one["A"], SpanDeliveryState.ACCEPTED)
        self.assertIs(states_one["B"], SpanDeliveryState.RETRYABLE)
        self.assertIs(states_one["C"], SpanDeliveryState.REJECTED)
        self.assertIs(
            report_one.batches[0].verdicts[1].status,
            SpanItemDeliveryStatus.RETRY_LATER,
        )

        snapshot_one = processor.delivery_snapshot()
        queued_one = {record.item.name: record for record in snapshot_one.queued}
        self.assertEqual(set(queued_one), {"B"})
        b_record_id = queued_one["B"].record_id
        self.assertEqual(queued_one["B"].attempts, 1)

        conclusion_c = next(
            record
            for record in snapshot_one.conclusions
            if record.item.name == "C"
        )
        self.assertIs(conclusion_c.state, SpanDeliveryState.REJECTED)
        self.assertIn("cannot import schema v9", conclusion_c.reason)
        conclusion_a = next(
            record
            for record in snapshot_one.conclusions
            if record.item.name == "A"
        )
        self.assertIs(conclusion_a.state, SpanDeliveryState.ACCEPTED)

        self._emit(tracer, "D")
        report_two = processor.force_flush_report()
        self.assertIsNotNone(report_two)
        self.assertEqual(exporter.received_names[1], ["B", "D"])
        self.assertEqual(
            [record.item.name for record in report_two.records],
            ["B", "D"],
        )

        b_first = exporter.received_batches[0][1]
        b_second = exporter.received_batches[1][0]
        self.assertIs(b_second, b_first)
        self.assertEqual(
            b_second.context.span_id, b_first.context.span_id
        )

        snapshot_two = processor.delivery_snapshot()
        b_final = next(
            record
            for record in snapshot_two.conclusions
            if record.item.name == "B"
        )
        self.assertEqual(b_final.record_id, b_record_id)
        self.assertEqual(b_final.attempts, 2)
        self.assertIs(b_final.state, SpanDeliveryState.ACCEPTED)
        self.assertEqual([record.item.name for record in snapshot_two.queued], [])
        self.assertEqual(snapshot_two.confirmed_count, 3)
        self.assertEqual(snapshot_two.rejected_count, 1)

        flattened = [
            name for batch in exporter.received_names for name in batch
        ]
        self.assertEqual(flattened, ["A", "B", "C", "B", "D"])

    def test_retry_keeps_same_identity_across_multiple_attempts(self):
        attempts = {"count": 0}

        def behavior(batch, _call_index):
            attempts["count"] += 1
            if attempts["count"] < 3:
                return SpanDeliveryResult(
                    [SpanItemDelivery.retry_later(f"attempt {attempts['count']}")]
                )
            return SpanDeliveryResult([SpanItemDelivery.accepted()])

        exporter = ScriptedItemSpanExporter(behavior)
        processor = self._make_processor(
            exporter, max_queue_size=4, max_export_batch_size=4
        )
        tracer = self._tracer(processor)
        self._emit(tracer, "R")

        for expected_attempt in range(1, 4):
            report = processor.force_flush_report()
            self.assertEqual(exporter.received_names[-1], ["R"])
            self.assertEqual(report.records[0].attempts, expected_attempt)

        first_object = exporter.received_batches[0][0]
        for batch in exporter.received_batches:
            self.assertIs(batch[0], first_object)
            self.assertEqual(
                batch[0].context.span_id, first_object.context.span_id
            )

        snapshot = processor.delivery_snapshot()
        final_r = next(
            record for record in snapshot.conclusions if record.item.name == "R"
        )
        self.assertEqual(final_r.record_id, 1)
        self.assertEqual(final_r.attempts, 3)
        self.assertIs(final_r.state, SpanDeliveryState.ACCEPTED)
        self.assertEqual(snapshot.confirmed_count, 1)

    def test_legacy_whole_batch_results_keep_original_behavior(self):
        legacy_returns = [
            SpanExportResult.SUCCESS,
            SpanExportResult.FAILURE,
            None,
            mock.Mock(),
        ]
        for legacy_result in legacy_returns:
            exporter = ScriptedItemSpanExporter(
                lambda _batch, _index, result=legacy_result: result
            )
            processor = self._make_processor(
                exporter, max_queue_size=4, max_export_batch_size=4
            )
            tracer = self._tracer(
                processor, f"legacy-{type(legacy_result).__name__}"
            )
            self._emit(tracer, "L1", "L2")

            self.assertTrue(processor.force_flush())
            self.assertEqual(exporter.received_names, [["L1", "L2"]])
            self.assertTrue(processor.force_flush())
            self.assertEqual(len(exporter.received_batches), 1)

            snapshot = processor.delivery_snapshot()
            if legacy_result is SpanExportResult.FAILURE:
                self.assertEqual(
                    snapshot.totals.get(SpanDeliveryState.FAILED.value), 2
                )
                self.assertEqual(snapshot.confirmed_count, 0)
            else:
                self.assertEqual(snapshot.confirmed_count, 2)
                self.assertNotIn(SpanDeliveryState.FAILED.value, snapshot.totals)
            processor.shutdown()

    def test_missing_verdict_is_uncertain_and_continues_in_original_scope(self):
        class MissingVerdictExporter(ScriptedItemSpanExporter):
            def export(self, spans):
                batch = list(spans)
                self.received_batches.append(batch)
                if len(self.received_batches) == 1:
                    return SpanDeliveryResult(
                        [SpanItemDelivery.accepted()]
                    )
                return SpanDeliveryResult(
                    [SpanItemDelivery.accepted() for _ in batch]
                )

        exporter = MissingVerdictExporter()
        processor = self._make_processor(
            exporter, max_queue_size=4, max_export_batch_size=4
        )
        tracer = self._tracer(processor)
        self._emit(tracer, "E", "F")

        report = processor.force_flush_report()
        self.assertEqual(exporter.received_names[0], ["E", "F"])
        states = {record.item.name: record.state for record in report.records}
        self.assertIs(states["E"], SpanDeliveryState.ACCEPTED)
        self.assertIs(states["F"], SpanDeliveryState.UNCERTAIN)

        snapshot = processor.delivery_snapshot()
        f_queued = next(
            record for record in snapshot.queued if record.item.name == "F"
        )
        self.assertIs(f_queued.state, SpanDeliveryState.UNCERTAIN)
        self.assertEqual(snapshot.confirmed_count, 1)
        self.assertEqual(snapshot.unconfirmed_count, 1)
        f_record_id = f_queued.record_id
        f_span_id = exporter.received_batches[0][1].context.span_id

        report_two = processor.force_flush_report()
        self.assertEqual(exporter.received_names[1], ["F"])
        self.assertEqual(
            [record.item.name for record in report_two.records], ["F"]
        )
        self.assertEqual(
            exporter.received_batches[1][0].context.span_id, f_span_id
        )

        snapshot_two = processor.delivery_snapshot()
        f_final = next(
            record
            for record in snapshot_two.conclusions
            if record.item.name == "F"
        )
        self.assertEqual(f_final.record_id, f_record_id)
        self.assertIs(f_final.state, SpanDeliveryState.ACCEPTED)
        self.assertEqual(snapshot_two.confirmed_count, 2)
        self.assertEqual(snapshot_two.unconfirmed_count, 0)

    def test_over_capacity_records_receive_truthful_drop_conclusions(self):
        first_started = Event()
        release_first = Event()

        class GatedExporter:
            def __init__(self):
                self.received_batches = []

            def export(self, spans):
                batch = list(spans)
                self.received_batches.append(batch)
                if len(self.received_batches) == 1:
                    first_started.set()
                    if not release_first.wait(5):
                        raise RuntimeError("timed out waiting to release export")
                return SpanDeliveryResult(
                    [SpanItemDelivery.accepted() for _ in batch]
                )

            def shutdown(self):
                release_first.set()

        exporter = GatedExporter()
        processor = self._make_processor(
            exporter, max_queue_size=3, max_export_batch_size=3
        )
        tracer = self._tracer(processor)

        self._emit(tracer, "S1", "S2", "S3")
        self.assertTrue(first_started.wait(5))
        self._emit(tracer, "S4", "S5", "S6", "S7", "S8")

        snapshot = processor.delivery_snapshot()
        dropped = sorted(
            record.item.name
            for record in snapshot.conclusions
            if record.state is SpanDeliveryState.DROPPED
        )
        self.assertEqual(dropped, ["S4", "S5"])
        for record in snapshot.conclusions:
            if record.state is SpanDeliveryState.DROPPED:
                self.assertIn("max_queue_size", record.reason)

        release_first.set()
        deadline = time.time() + 5
        while time.time() < deadline and len(exporter.received_batches) < 2:
            time.sleep(0.02)
        processor.force_flush()

        received = [
            span.name for batch in exporter.received_batches for span in batch
        ]
        self.assertEqual(received, ["S1", "S2", "S3", "S6", "S7", "S8"])
        self.assertNotIn("S4", received)
        self.assertNotIn("S5", received)

    def test_observer_cancellation_and_errors_never_drop_enqueued_spans(self):
        exporter = ScriptedItemSpanExporter()
        processor = self._make_processor(
            exporter, max_queue_size=8, max_export_batch_size=8
        )
        tracer = self._tracer(processor)

        reports = []
        concluded = []

        class RecordingObserver:
            def on_batch_report(self, report):
                reports.append(report)

            def on_record_concluded(self, record):
                concluded.append((record.item.name, record.state))

        observer = RecordingObserver()
        processor.add_delivery_observer(observer)
        self._emit(tracer, "O1")
        processor.remove_delivery_observer(observer)
        self._emit(tracer, "O2")
        processor.force_flush_report()
        self.assertEqual(exporter.received_names, [["O1", "O2"]])
        self.assertEqual(reports, [])
        self.assertEqual(concluded, [])

        class CancelledObserver:
            def __init__(self):
                self.cancelled = False

            def on_batch_report(self, report):
                if not self.cancelled:
                    reports.append(report)

            def on_record_concluded(self, record):
                if not self.cancelled:
                    concluded.append(record.item.name)

        cancelled_observer = CancelledObserver()
        processor.add_delivery_observer(cancelled_observer)
        cancelled_observer.cancelled = True

        class RaisingObserver:
            def on_batch_report(self, report):
                raise RuntimeError("observer report boom")

            def on_record_concluded(self, record):
                raise RuntimeError("observer conclusion boom")

        processor.add_delivery_observer(RaisingObserver())
        self._emit(tracer, "O3")
        self.assertTrue(processor.force_flush())
        self.assertEqual(
            exporter.received_names, [["O1", "O2"], ["O3"]]
        )
        self.assertEqual(reports, [])

        live_observer = RecordingObserver()
        processor.add_delivery_observer(live_observer)
        self._emit(tracer, "O4")
        processor.force_flush()
        self.assertEqual(exporter.received_names[-1], ["O4"])
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0].covered_items[0].name, "O4")
        self.assertIn(("O4", SpanDeliveryState.ACCEPTED), concluded)

    def test_shutdown_without_reply_keeps_genuine_uncertainty(self):
        release_export = Event()

        class ShutdownItemExporter:
            def __init__(self):
                self.received_batches = []
                self.shutdown_calls = 0

            def export(self, spans):
                batch = list(spans)
                self.received_batches.append(batch)
                if len(self.received_batches) == 1:
                    return SpanDeliveryResult(
                        [SpanItemDelivery.accepted() for _ in batch]
                    )
                release_export.wait(5)
                raise RuntimeError("export interrupted before any per-item reply")

            def shutdown(self):
                self.shutdown_calls += 1
                release_export.set()

        exporter = ShutdownItemExporter()
        processor = BatchSpanProcessor(
            exporter,
            max_queue_size=4,
            max_export_batch_size=4,
            schedule_delay_millis=10**9,
        )
        self.addCleanup(processor.shutdown)
        tracer = self._tracer(processor)

        self._emit(tracer, "U0")
        processor.force_flush()
        self.assertEqual(
            [
                [span.name for span in batch]
                for batch in exporter.received_batches
            ],
            [["U0"]],
        )

        self._emit(tracer, "U1")
        processor._batch_processor.shutdown(timeout_millis=2000)
        processor._batch_processor._worker_thread.join(timeout=5)
        self.assertGreaterEqual(exporter.shutdown_calls, 1)

        snapshot = processor.delivery_snapshot()
        u1_queued = next(
            record for record in snapshot.queued if record.item.name == "U1"
        )
        self.assertIs(u1_queued.state, SpanDeliveryState.UNCERTAIN)
        self.assertEqual(snapshot.confirmed_count, 1)
        self.assertEqual(snapshot.rejected_count, 0)

        last_report = processor.last_delivery_report
        self.assertIsNotNone(last_report)
        u1_report = next(
            record
            for record in last_report.records
            if record.item.name == "U1"
        )
        self.assertIs(u1_report.state, SpanDeliveryState.UNCERTAIN)


if __name__ == "__main__":
    unittest.main()
