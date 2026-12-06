"""Tests for point-in-time (as-of revision) reads using a local message source.

No NATS server is required: an in-process, sequence-controlled stand-in models
the backing stream. Run with ``python -m unittest`` so no pytest-asyncio
plugin is needed.
"""

from __future__ import annotations

import asyncio
import unittest

from nats.client.message import Headers
from nats.key_value import (
    AsOfQuery,
    AsOfStatus,
    InvalidKeyError,
    KeyValue,
    KeyValueOp,
    run_as_of,
)
from nats.key_value.testing import InMemoryMessageSource, StoredMessage

BUCKET = "TEST"
PREFIX = f"$KV.{BUCKET}."

KV_OP = "KV-Operation"
KV_DEL = "DEL"
KV_PURGE = "PURGE"


def put(sequence: int, key: str, value: bytes) -> StoredMessage:
    return StoredMessage(sequence=sequence, subject=f"{PREFIX}{key}", data=value)


def delete_marker(sequence: int, key: str) -> StoredMessage:
    return StoredMessage(
        sequence=sequence,
        subject=f"{PREFIX}{key}",
        data=b"",
        headers=Headers({KV_OP: KV_DEL}),
    )


def purge_marker(sequence: int, key: str) -> StoredMessage:
    return StoredMessage(
        sequence=sequence,
        subject=f"{PREFIX}{key}",
        data=b"",
        headers=Headers({KV_OP: KV_PURGE, "Nats-Rollup": "sub"}),
    )


def run(coro):
    return asyncio.run(coro)


class ScenarioSource(InMemoryMessageSource):
    """A=10 (old), B=12 (delete), A=13 (new). Sequences 1-9, 11 are unrelated."""

    def __init__(self) -> None:
        messages = [
            put(10, "A", b"a-old"),
            delete_marker(12, "B"),
            put(13, "A", b"a-new"),
        ]
        super().__init__(messages, first_sequence=1)


class AsOfAlgorithmTests(unittest.TestCase):
    def test_point_in_time_a_b_c_at_bound_12(self) -> None:
        source = ScenarioSource()

        result = run(
            run_as_of(
                source,
                prefix=PREFIX,
                bucket=BUCKET,
                queries=[AsOfQuery("A", 12), AsOfQuery("B", 12), AsOfQuery("C", 12)],
            )
        )

        # The visible range is the full stream; the scan is capped at the bound.
        self.assertEqual(result.range.first_sequence, 1)
        self.assertEqual(result.range.last_sequence, 13)
        self.assertEqual(result.range.bound, 12)
        self.assertFalse(result.range.truncated)

        a_result, b_result, c_result = result.results

        # A at revision 12 is covered by the revision 10 PUT, never the 13 PUT.
        self.assertEqual(a_result.key, "A")
        self.assertEqual(a_result.status, AsOfStatus.VALUE)
        self.assertEqual(a_result.covering_revision, 10)
        self.assertEqual(a_result.bound, 12)
        self.assertIsNotNone(a_result.entry)
        self.assertEqual(a_result.entry.value, b"a-old")
        self.assertEqual(a_result.entry.operation, KeyValueOp.PUT)

        # B at revision 12 is covered by its own delete tombstone.
        self.assertEqual(b_result.key, "B")
        self.assertEqual(b_result.status, AsOfStatus.DELETED)
        self.assertEqual(b_result.covering_revision, 12)
        self.assertIsNone(b_result.entry)

        # C never appeared and full history is visible: absent, not filled in.
        self.assertEqual(c_result.key, "C")
        self.assertEqual(c_result.status, AsOfStatus.ABSENT)
        self.assertIsNone(c_result.covering_revision)
        self.assertIsNone(c_result.entry)

    def test_revision_13_is_not_used_to_fill_bound_12(self) -> None:
        source = ScenarioSource()

        result = run(
            run_as_of(
                source,
                prefix=PREFIX,
                bucket=BUCKET,
                queries=[AsOfQuery("A", 12)],
            )
        )

        self.assertEqual(result.results[0].covering_revision, 10)
        self.assertEqual(result.results[0].entry.value, b"a-old")
        self.assertEqual(result.range.bound, 12)

    def test_bound_13_picks_up_the_new_value(self) -> None:
        source = ScenarioSource()

        result = run(
            run_as_of(
                source,
                prefix=PREFIX,
                bucket=BUCKET,
                queries=[AsOfQuery("A", 13)],
            )
        )

        self.assertEqual(result.results[0].status, AsOfStatus.VALUE)
        self.assertEqual(result.results[0].covering_revision, 13)
        self.assertEqual(result.results[0].entry.value, b"a-new")

    def test_purge_tombstone_is_distinct_from_delete(self) -> None:
        source = InMemoryMessageSource(
            [put(5, "D", b"d"), purge_marker(8, "D")],
            first_sequence=1,
        )

        result = run(
            run_as_of(
                source,
                prefix=PREFIX,
                bucket=BUCKET,
                queries=[AsOfQuery("D", 8)],
            )
        )

        self.assertEqual(result.results[0].status, AsOfStatus.PURGED)
        self.assertEqual(result.results[0].covering_revision, 8)
        self.assertIsNone(result.results[0].entry)

    def test_duplicate_key_queries_are_delivered_separately(self) -> None:
        source = ScenarioSource()

        result = run(
            run_as_of(
                source,
                prefix=PREFIX,
                bucket=BUCKET,
                queries=[AsOfQuery("A", 10), AsOfQuery("A", 12)],
            )
        )

        self.assertEqual(len(result.results), 2)
        first, second = result.results
        self.assertEqual(first.key, "A")
        self.assertEqual(second.key, "A")
        self.assertEqual(first.bound, 10)
        self.assertEqual(second.bound, 12)
        self.assertEqual(first.covering_revision, 10)
        self.assertEqual(second.covering_revision, 10)
        self.assertEqual(first.entry.value, b"a-old")
        self.assertEqual(second.entry.value, b"a-old")

    def test_cleaned_history_makes_absence_uncertain(self) -> None:
        # Old records for an unseen key were purged; the stream now starts at 11.
        source = InMemoryMessageSource(
            [put(13, "A", b"a-new")],
            first_sequence=11,
        )

        result = run(
            run_as_of(
                source,
                prefix=PREFIX,
                bucket=BUCKET,
                queries=[AsOfQuery("C", 13)],
            )
        )

        self.assertTrue(result.range.truncated)
        self.assertEqual(result.results[0].status, AsOfStatus.UNKNOWN)
        self.assertIsNone(result.results[0].covering_revision)

    def test_bound_before_visible_window_is_unknown(self) -> None:
        source = InMemoryMessageSource(
            [put(10, "A", b"a-old"), put(13, "A", b"a-new")],
            first_sequence=10,
        )

        result = run(
            run_as_of(
                source,
                prefix=PREFIX,
                bucket=BUCKET,
                queries=[AsOfQuery("A", 9)],
            )
        )

        self.assertEqual(result.results[0].status, AsOfStatus.UNKNOWN)
        self.assertIsNone(result.results[0].covering_revision)

    def test_empty_stream_reports_unknown_without_filling(self) -> None:
        source = InMemoryMessageSource([], first_sequence=1)

        result = run(
            run_as_of(
                source,
                prefix=PREFIX,
                bucket=BUCKET,
                queries=[AsOfQuery("C", 5)],
            )
        )

        self.assertTrue(result.range.empty)
        self.assertEqual(result.results[0].status, AsOfStatus.UNKNOWN)
        self.assertIsNone(result.results[0].entry)

    def test_late_arrival_during_query_is_ignored(self) -> None:
        source = ScenarioSource()

        async def append_after_snapshot(snapshot) -> None:
            # Simulate the live stream receiving a later position mid-query.
            source.stored_messages.append(put(20, "C", b"late-c"))

        source._snapshot_hook = append_after_snapshot

        result = run(
            run_as_of(
                source,
                prefix=PREFIX,
                bucket=BUCKET,
                queries=[AsOfQuery("C", 20)],
            )
        )

        # The snapshot pinned last_sequence=13; the late revision 20 is excluded.
        self.assertEqual(result.range.last_sequence, 13)
        self.assertEqual(result.range.bound, 13)
        self.assertEqual(result.results[0].status, AsOfStatus.ABSENT)
        self.assertIsNone(result.results[0].covering_revision)

    def test_default_bound_uses_snapshot_end(self) -> None:
        source = ScenarioSource()

        result = run(
            run_as_of(
                source,
                prefix=PREFIX,
                bucket=BUCKET,
                queries=[AsOfQuery("A")],
            )
        )

        self.assertEqual(result.range.bound, 13)
        self.assertEqual(result.results[0].covering_revision, 13)
        self.assertEqual(result.results[0].entry.value, b"a-new")


class AsOfKeyValueFacadeTests(unittest.TestCase):
    class _FakeStream:
        name = f"KV_{BUCKET}"

    def _build_kv(self) -> KeyValue:
        # KeyValue only needs its name/prefix and the injected source; no server.
        return KeyValue(BUCKET, stream=self._FakeStream(), js=None)  # type: ignore[arg-type]

    def test_string_keys_with_shared_revision(self) -> None:
        kv = self._build_kv()
        source = ScenarioSource()

        result = run(kv.get_as_of(["A", "B", "C"], revision=12, source=source))

        statuses = [r.status for r in result.results]
        self.assertEqual(
            statuses,
            [AsOfStatus.VALUE, AsOfStatus.DELETED, AsOfStatus.ABSENT],
        )
        self.assertEqual(result.results[0].entry.value, b"a-old")
        self.assertEqual(result.results[0].covering_revision, 10)
        self.assertEqual(result.results[1].covering_revision, 12)

    def test_single_string_query(self) -> None:
        kv = self._build_kv()
        source = ScenarioSource()

        result = run(kv.get_as_of("A", revision=12, source=source))

        self.assertEqual(len(result.results), 1)
        self.assertEqual(result.results[0].status, AsOfStatus.VALUE)

    def test_invalid_key_rejected(self) -> None:
        kv = self._build_kv()
        source = ScenarioSource()

        with self.assertRaises(InvalidKeyError):
            run(kv.get_as_of([".bad"], revision=12, source=source))

    def test_non_positive_revision_rejected(self) -> None:
        kv = self._build_kv()
        source = ScenarioSource()

        with self.assertRaises(ValueError):
            run(kv.get_as_of("A", revision=0, source=source))

    def test_empty_query_list_rejected(self) -> None:
        kv = self._build_kv()
        source = ScenarioSource()

        with self.assertRaises(ValueError):
            run(kv.get_as_of([], source=source))


if __name__ == "__main__":
    unittest.main()
