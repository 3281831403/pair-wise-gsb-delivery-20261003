# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

import json
import unittest
import warnings

from opentelemetry._logs import LogRecord, SeverityNumber
from opentelemetry.attributes import BoundedAttributes
from opentelemetry.context import get_current
from opentelemetry.sdk._logs import (
    LogRecordDroppedAttributesWarning,
    LogRecordLimits,
    LogRecordProcessor,
    ReadableLogRecord,
    ReadWriteLogRecord,
    SynchronousMultiLogRecordProcessor,
)
from opentelemetry.sdk._logs.export import (
    InMemoryLogRecordExporter,
    SimpleLogRecordProcessor,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace.span import TraceFlags


class _SnapshotMutationProcessor(LogRecordProcessor):
    def __init__(self, *, update_existing: bool = True, add_later_field: bool = False) -> None:
        self.on_emit_count = 0
        self.update_existing = update_existing
        self.add_later_field = add_later_field

    def on_emit(self, log_record: ReadWriteLogRecord) -> None:
        self.on_emit_count += 1
        if self.update_existing:
            log_record.log_record.trace_flags = TraceFlags(1)
            log_record.log_record.body["payload"]["item"] = "updated"
            log_record.resource = log_record.resource.merge(
                Resource({"service.name": "later", "team": "logs"})
            )
        if self.add_later_field:
            log_record.log_record.body["added_after_first_export"] = {"value": "new"}
            log_record.log_record.attributes["later_attribute"] = "added"

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


class TestLogRecord(unittest.TestCase):
    def test_log_record_to_json(self):
        log_record = ReadableLogRecord(
            LogRecord(
                timestamp=0,
                observed_timestamp=0,
                body={"key": "logLine", "bytes": b"123"},
                attributes={
                    "mapping": {"key": "value"},
                    "none": None,
                    "sequence": [1, 2],
                    "str": "string",
                },
                event_name="a.event",
            ),
            resource=Resource({"service.name": "foo"}),
            instrumentation_scope=InstrumentationScope("first_name", "first_version"),
        )

        self.assertEqual(
            log_record.to_json(indent=None),
            '{"body": {"key": "logLine", "bytes": "MTIz"}, "severity_number": null, "severity_text": null, "attributes": {"mapping": {"key": "value"}, "none": null, "sequence": [1, 2], "str": "string"}, "dropped_attributes": 0, "timestamp": "1970-01-01T00:00:00.000000Z", "observed_timestamp": "1970-01-01T00:00:00.000000Z", "trace_id": "0x00000000000000000000000000000000", "span_id": "0x0000000000000000", "trace_flags": 0, "resource": {"attributes": {"service.name": "foo"}, "schema_url": ""}, "instrumentation_scope": {"name": "first_name", "version": "first_version", "schema_url": "", "attributes": null}, "event_name": "a.event"}',
        )

    def test_log_record_to_json_null_scope(self):
        record = LogRecord(timestamp=0, observed_timestamp=0, body="a log line")
        actual = ReadableLogRecord(
            record,
            resource=Resource({"service.name": "foo"}),
        )

        decoded = json.loads(actual.to_json())
        self.assertIsNone(decoded["instrumentation_scope"])

    def test_log_record_to_json_serializes_severity_number_as_int(self):
        actual = ReadableLogRecord(
            LogRecord(
                timestamp=0,
                severity_number=SeverityNumber.WARN,
                observed_timestamp=0,
                body="a log line",
            ),
            resource=Resource({"service.name": "foo"}),
        )

        decoded = json.loads(actual.to_json())
        self.assertEqual(SeverityNumber.WARN.value, decoded["severity_number"])

    def test_log_record_to_json_serializes_null_severity_number(self):
        actual = ReadableLogRecord(
            LogRecord(
                observed_timestamp=0,
                body="a log line",
            ),
            resource=Resource({"service.name": "foo"}),
        )

        decoded = json.loads(actual.to_json())
        self.assertEqual(None, decoded["timestamp"])

    def test_log_record_bounded_attributes(self):
        attr = {"key": "value"}

        result = ReadWriteLogRecord(LogRecord(timestamp=0, body="a log line", attributes=attr))

        self.assertTrue(isinstance(result.log_record.attributes, BoundedAttributes))

    def test_log_record_dropped_attributes_empty_limits(self):
        attr = {"key": "value"}

        result = ReadWriteLogRecord(LogRecord(timestamp=0, body="a log line", attributes=attr))

        self.assertTrue(result.dropped_attributes == 0)

    def test_log_record_dropped_attributes_set_limits_max_attribute(self):
        attr = {"key": "value", "key2": "value2"}
        limits = LogRecordLimits(
            max_attributes=1,
        )

        result = ReadWriteLogRecord(
            LogRecord(timestamp=0, body="a log line", attributes=attr),
            limits=limits,
        )
        self.assertTrue(result.dropped_attributes == 1)

    def test_log_record_dropped_attributes_set_limits_max_attribute_length(
        self,
    ):
        attr = {"key": "value", "key2": "value2"}
        expected = {"key": "v", "key2": "v"}
        limits = LogRecordLimits(
            max_attribute_length=1,
        )

        result = ReadWriteLogRecord(
            LogRecord(
                timestamp=0,
                body="a log line",
                attributes=attr,
            ),
            limits=limits,
        )
        self.assertTrue(result.dropped_attributes == 0)
        self.assertEqual(expected, result.log_record.attributes)

    def test_log_record_dropped_attributes_set_limits(self):
        attr = {"key": "value", "key2": "value2"}
        expected = {"key": "v"}
        limits = LogRecordLimits(
            max_attributes=1,
            max_attribute_length=1,
        )

        result = ReadWriteLogRecord(
            LogRecord(
                timestamp=0,
                body="a log line",
                attributes=attr,
            ),
            limits=limits,
        )
        self.assertTrue(result.dropped_attributes == 1)
        self.assertEqual(expected, result.log_record.attributes)

    def test_log_record_dropped_attributes_set_limits_warning_once(self):
        attr = {"key1": "value1", "key2": "value2"}
        limits = LogRecordLimits(
            max_attributes=1,
            max_attribute_length=1,
        )

        with warnings.catch_warnings(record=True) as cw:
            for _ in range(10):
                ReadWriteLogRecord(
                    LogRecord(
                        timestamp=0,
                        body="a log line",
                        attributes=attr,
                    ),
                    limits=limits,
                )

        # Check that at least one LogRecordDroppedAttributesWarning was emitted
        dropped_attributes_warnings = [w for w in cw if isinstance(w.message, LogRecordDroppedAttributesWarning)]
        self.assertEqual(
            len(dropped_attributes_warnings),
            1,
            "Expected exactly one LogRecordDroppedAttributesWarning due to simplefilter('once')",
        )

        # Check the message content of the LogRecordDroppedAttributesWarning
        warning_message = str(dropped_attributes_warnings[0].message)
        self.assertIn(
            "Log record attributes were dropped due to limits",
            warning_message,
        )

    def test_log_record_dropped_attributes_unset_limits(self):
        attr = {"key": "value", "key2": "value2"}
        limits = LogRecordLimits()

        result = ReadWriteLogRecord(
            LogRecord(
                timestamp=0,
                body="a log line",
                attributes=attr,
            ),
            limits=limits,
        )
        self.assertTrue(result.dropped_attributes == 0)
        self.assertEqual(attr, result.log_record.attributes)

    # pylint:disable=protected-access
    def test_log_record_from_api_log_record(self):
        api_log_record = LogRecord(
            timestamp=1,
            observed_timestamp=2,
            context=get_current(),
            severity_text="WARN",
            severity_number=SeverityNumber.WARN,
            body="a log line",
            attributes={"a": "b"},
            event_name="an.event",
        )

        resource = Resource.create({})
        record = ReadWriteLogRecord._from_api_log_record(record=api_log_record, resource=resource)

        self.assertEqual(record.log_record.timestamp, 1)
        self.assertEqual(record.log_record.observed_timestamp, 2)
        self.assertEqual(record.log_record.context, get_current())
        # trace_id, span_id, and trace_flags come from the context's span
        self.assertEqual(record.log_record.trace_id, 0)
        self.assertEqual(record.log_record.span_id, 0)
        self.assertEqual(record.log_record.trace_flags, TraceFlags(0x00))
        self.assertEqual(record.log_record.severity_text, "WARN")
        self.assertEqual(record.log_record.severity_number, SeverityNumber.WARN)
        self.assertEqual(record.log_record.body, "a log line")
        self.assertEqual(record.log_record.attributes, {"a": "b"})
        self.assertEqual(record.log_record.event_name, "an.event")
        self.assertEqual(record.resource, resource)

    def test_read_write_log_record_equality(self):
        log_record = LogRecord(body="a log line")
        resource = Resource.create({"service.name": "foo"})
        limits = LogRecordLimits()
        record = ReadWriteLogRecord(log_record=log_record, resource=resource, limits=limits)

        self.assertEqual(
            record,
            ReadWriteLogRecord(log_record=log_record, resource=resource, limits=limits),
        )
        self.assertNotEqual(
            record,
            ReadWriteLogRecord(log_record=LogRecord(body="other"), resource=resource, limits=limits),
        )
        self.assertNotEqual(record, object())


class TestReadableLogRecordSnapshot(unittest.TestCase):
    def _build_chain(self, mutation_processor: _SnapshotMutationProcessor):
        first_exporter = InMemoryLogRecordExporter()
        later_exporter = InMemoryLogRecordExporter()
        chain = SynchronousMultiLogRecordProcessor()
        chain.add_log_record_processor(SimpleLogRecordProcessor(first_exporter))
        chain.add_log_record_processor(mutation_processor)
        chain.add_log_record_processor(SimpleLogRecordProcessor(later_exporter))
        return first_exporter, later_exporter, chain

    def test_each_export_keeps_values_from_its_own_moment(self):
        mutation_processor = _SnapshotMutationProcessor()
        first_exporter, later_exporter, chain = self._build_chain(mutation_processor)

        payload = {
            "item": "old",
            "details": {"count": 1, "tags": ["stable"]},
        }
        writable_record = ReadWriteLogRecord(
            LogRecord(
                timestamp=1,
                observed_timestamp=2,
                trace_flags=TraceFlags(0),
                body={"payload": payload},
                attributes={"request": {"id": "req-1"}},
            ),
            resource=Resource({"service.name": "early", "region": "cn"}),
        )

        chain.on_emit(writable_record)

        # The mutable processing entry remains updated for later processors.
        self.assertEqual(writable_record.log_record.trace_flags, TraceFlags(1))
        self.assertEqual(writable_record.log_record.body["payload"]["item"], "updated")
        self.assertEqual(writable_record.resource.attributes["service.name"], "later")

        first_records = first_exporter.get_finished_logs()
        later_records = later_exporter.get_finished_logs()
        self.assertEqual(len(first_records), 1)
        self.assertEqual(len(later_records), 1)
        first_record = first_records[0]
        later_record = later_records[0]

        self.assertEqual(first_record.log_record.trace_flags, TraceFlags(0))
        self.assertEqual(first_record.log_record.body["payload"]["item"], "old")
        self.assertEqual(first_record.log_record.body["payload"]["details"], {"count": 1, "tags": ["stable"]})
        self.assertEqual(first_record.log_record.attributes["request"], {"id": "req-1"})
        self.assertEqual(first_record.resource.attributes["service.name"], "early")
        self.assertEqual(first_record.resource.attributes["region"], "cn")
        self.assertNotIn("team", first_record.resource.attributes)

        self.assertEqual(later_record.log_record.trace_flags, TraceFlags(1))
        self.assertEqual(later_record.log_record.body["payload"]["item"], "updated")
        self.assertEqual(later_record.log_record.body["payload"]["details"], {"count": 1, "tags": ["stable"]})
        self.assertEqual(later_record.resource.attributes["service.name"], "later")
        self.assertEqual(later_record.resource.attributes["team"], "logs")
        self.assertEqual(later_record.resource.attributes["region"], "cn")

        first_json = json.loads(first_record.to_json(indent=None))
        later_json = json.loads(later_record.to_json(indent=None))
        self.assertEqual(first_json["trace_flags"], 0)
        self.assertEqual(first_json["body"]["payload"]["item"], "old")
        self.assertEqual(first_json["resource"]["attributes"]["service.name"], "early")
        self.assertEqual(later_json["trace_flags"], 1)
        self.assertEqual(later_json["body"]["payload"]["item"], "updated")
        self.assertEqual(later_json["resource"]["attributes"]["service.name"], "later")

        first_serialized = first_record.to_json()
        for _ in range(3):
            self.assertIs(first_exporter.get_finished_logs()[0], first_record)
            self.assertEqual(first_record.to_json(), first_serialized)
            self.assertEqual(json.loads(first_record.to_json())["body"]["payload"]["item"], "old")
        self.assertEqual(mutation_processor.on_emit_count, 1)

    def test_later_added_fields_do_not_change_earlier_snapshot(self):
        mutation_processor = _SnapshotMutationProcessor(
            update_existing=False,
            add_later_field=True,
        )
        first_exporter, later_exporter, chain = self._build_chain(mutation_processor)

        stable_payload = {"stable": {"nested": ["unchanged"]}}
        writable_record = ReadWriteLogRecord(
            LogRecord(timestamp=1, observed_timestamp=2, body=stable_payload),
            resource=Resource({"service.name": "early"}),
        )

        chain.on_emit(writable_record)

        first_record = first_exporter.get_finished_logs()[0]
        later_record = later_exporter.get_finished_logs()[0]
        self.assertEqual(first_record.log_record.body, {"stable": {"nested": ["unchanged"]}})
        self.assertNotIn("added_after_first_export", first_record.log_record.body)
        self.assertNotIn("later_attribute", first_record.log_record.attributes)
        self.assertEqual(
            later_record.log_record.body,
            {
                "stable": {"nested": ["unchanged"]},
                "added_after_first_export": {"value": "new"},
            },
        )
        self.assertEqual(later_record.log_record.attributes["later_attribute"], "added")

        stable_resource = Resource({"service.name": "shared"})
        stable_scope = InstrumentationScope("shared-scope", "1.0")
        direct_record = LogRecord(body={"stable": {"value": 1}})
        readable_record = ReadableLogRecord(
            direct_record,
            resource=stable_resource,
            instrumentation_scope=stable_scope,
        )
        self.assertIs(readable_record.resource, stable_resource)
        self.assertIs(readable_record.instrumentation_scope, stable_scope)

        direct_record.body["stable"]["value"] = 2
        direct_record.body["new_field"] = {"added": True}
        self.assertEqual(readable_record.log_record.body["stable"]["value"], 1)
        self.assertNotIn("new_field", readable_record.log_record.body)
        self.assertIs(readable_record.resource, stable_resource)
        self.assertIs(readable_record.instrumentation_scope, stable_scope)

        next_readable_record = ReadableLogRecord(
            direct_record,
            resource=stable_resource,
            instrumentation_scope=stable_scope,
        )
        self.assertEqual(next_readable_record.log_record.body["stable"]["value"], 2)
        self.assertEqual(next_readable_record.log_record.body["new_field"], {"added": True})
        self.assertEqual(mutation_processor.on_emit_count, 1)
