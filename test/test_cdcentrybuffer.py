#
# Functional tests for the cross-clock entry buffer.
#
# The legacy amlib test harness depends on ``amaranth.compat`` which was removed
# in Amaranth 0.5, so this module drives the modern simulator directly while
# following the same generator-based, two-domain style.

import unittest

from amaranth.sim import Simulator

from amlib.utils.cdcentrybuffer import (
    CrossClockEntryBuffer,
    ENTRY_UNASSIGNED,
    ENTRY_PENDING,
    ENTRY_VALID,
    ENTRY_EMPTY,
)


WRITE_PERIOD = 1 / 100e6
READ_PERIOD  = 1 / 37e6   # deliberately unrelated, slower read domain


def _make_sim(dut):
    sim = Simulator(dut)
    sim.add_clock(WRITE_PERIOD, domain=dut.w_domain)
    sim.add_clock(READ_PERIOD,  domain=dut.r_domain)
    return sim


def sample(signals):
    """Read a list of current-value signals from a generator testbench."""
    values = []
    for signal in signals:
        values.append((yield signal))
    return values


class CrossClockEntryBufferTest(unittest.TestCase):
    def run_dut(self, dut, writer, reader, *, duration=6e-6):
        sim = _make_sim(dut)
        sim.add_sync_process(writer, domain=dut.w_domain)
        sim.add_sync_process(reader, domain=dut.r_domain)
        sim.run_until(duration)

    def test_initial_status_is_unassigned(self):
        dut = CrossClockEntryBuffer(width=8, entries=4)
        observed = {}

        def empty_writer():
            for _ in range(3):
                yield

        def reader():
            for _ in range(8):
                yield
            observed["status"] = (yield from sample(dut.entry_status))
            observed["head_valid"] = yield dut.head_valid

        self.run_dut(dut, empty_writer, reader)
        self.assertEqual(observed["status"], [ENTRY_UNASSIGNED] * 4)
        self.assertEqual(observed["head_valid"], 0)

    def test_single_record_roundtrip_and_status(self):
        dut = CrossClockEntryBuffer(width=8, entries=4)
        port = dut.producer[0]
        result = {}

        def writer():
            yield port.payload.eq(0xA5)
            yield port.null.eq(0)
            yield port.paired.eq(0)
            yield port.valid.eq(1)
            yield
            while not (yield port.ready):
                yield
            yield port.valid.eq(0)
            yield

        def reader():
            for _ in range(12):
                yield
            while not (yield dut.head_valid):
                yield
            head = yield dut.head
            result["payload"] = yield dut.head_payload
            result["empty"] = yield dut.head_empty
            result["paired"] = yield dut.head_paired
            result["source"] = yield dut.entry_source[head]
            result["status"] = (yield from sample(dut.entry_status))

            yield dut.consume.eq(1)
            yield
            yield dut.consume.eq(0)
            for _ in range(12):
                yield
            result["after"] = (yield from sample(dut.entry_status))
            result["head_valid_after"] = yield dut.head_valid

        self.run_dut(dut, writer, reader)
        self.assertEqual(result["payload"], 0xA5)
        self.assertEqual(result["empty"], 0)
        self.assertEqual(result["paired"], 0)
        self.assertEqual(result["source"], 0)
        self.assertIn(ENTRY_VALID, result["status"])
        self.assertEqual(set(result["after"]), {ENTRY_UNASSIGNED})
        self.assertEqual(result["head_valid_after"], 0)

    def test_explicit_empty_value_is_distinguishable(self):
        dut = CrossClockEntryBuffer(width=8, entries=4)
        port = dut.producer[0]
        result = {}

        def writer():
            yield port.null.eq(1)
            yield port.payload.eq(0)
            yield port.valid.eq(1)
            yield
            while not (yield port.ready):
                yield
            yield port.valid.eq(0)

        def reader():
            for _ in range(10):
                yield
            while not (yield dut.head_valid):
                yield
            result["empty"] = yield dut.head_empty
            result["status"] = (yield from sample(dut.entry_status))

        self.run_dut(dut, writer, reader)
        self.assertEqual(result["empty"], 1)
        self.assertIn(ENTRY_EMPTY, result["status"])

    def test_combined_record_waits_for_both_fragments(self):
        dut = CrossClockEntryBuffer(width=8, entries=4)
        port = dut.producer[0]
        result = {}

        def writer():
            yield port.paired.eq(1)
            yield port.null.eq(0)
            yield port.payload.eq(0x11)
            yield port.valid.eq(1)
            yield
            while not (yield port.ready):
                yield
            yield port.valid.eq(0)
            yield port.paired.eq(0)

            for _ in range(6):
                yield

            yield port.payload.eq(0x22)
            yield port.valid.eq(1)
            yield
            while not (yield port.ready):
                yield
            yield port.valid.eq(0)

        def reader():
            saw_pending = False
            for _ in range(20):
                yield
                statuses = yield from sample(dut.entry_status)
                if ENTRY_PENDING in statuses:
                    saw_pending = True
            result["saw_pending"] = saw_pending

            while not (yield dut.head_valid):
                yield
            result["first"] = yield dut.head_payload
            result["paired"] = yield dut.head_paired

            # First fragment.
            yield dut.consume.eq(1)
            yield
            yield dut.consume.eq(0)

            # The second fragment becomes readable once it completes; consume it
            # separately, preserving its own (non-paired) identity.
            for _ in range(4):
                yield
            while not (yield dut.head_valid):
                yield
            result["second"] = yield dut.head_payload
            result["second_paired"] = yield dut.head_paired
            yield dut.consume.eq(1)
            yield
            yield dut.consume.eq(0)
            for _ in range(14):
                yield
            result["after"] = (yield from sample(dut.entry_status))

        self.run_dut(dut, writer, reader)
        self.assertTrue(result["saw_pending"])
        self.assertEqual(result["first"], 0x11)
        self.assertEqual(result["paired"], 1)
        self.assertEqual(result["second"], 0x22)
        self.assertEqual(result["second_paired"], 0)
        self.assertEqual(set(result["after"]), {ENTRY_UNASSIGNED})

    def test_identical_values_keep_distinct_identity(self):
        dut = CrossClockEntryBuffer(width=8, entries=4)
        port = dut.producer[0]
        drained = []

        def writer():
            for _ in range(2):
                yield port.paired.eq(0)
                yield port.null.eq(0)
                yield port.payload.eq(0x77)
                yield port.valid.eq(1)
                yield
                while not (yield port.ready):
                    yield
                yield port.valid.eq(0)
                yield

        def reader():
            got = 0
            while got < 2:
                for _ in range(20):
                    yield
                    if (yield dut.head_valid):
                        drained.append((yield dut.head_payload))
                        yield dut.consume.eq(1)
                        yield
                        yield dut.consume.eq(0)
                        got += 1
                        break

        self.run_dut(dut, writer, reader)
        self.assertEqual(drained, [0x77, 0x77])

    def test_two_ports_preserve_ownership(self):
        dut = CrossClockEntryBuffer(width=8, entries=4, ports=2)
        sources = {}

        def make_writer(port, value):
            def writer():
                yield port.paired.eq(0)
                yield port.null.eq(0)
                yield port.payload.eq(value)
                yield port.valid.eq(1)
                yield
                while not (yield port.ready):
                    yield
                yield port.valid.eq(0)
            return writer

        def reader():
            seen = []
            while len(seen) < 2:
                for _ in range(25):
                    yield
                    if (yield dut.head_valid):
                        head = yield dut.head
                        seen.append((
                            (yield dut.head_payload),
                            (yield dut.entry_source[head]),
                        ))
                        yield dut.consume.eq(1)
                        yield
                        yield dut.consume.eq(0)
                        break
            sources["seen"] = seen

        sim = _make_sim(dut)
        sim.add_sync_process(make_writer(dut.producer[0], 0x0A),
                             domain=dut.w_domain)
        sim.add_sync_process(make_writer(dut.producer[1], 0x0B),
                             domain=dut.w_domain)
        sim.add_sync_process(reader, domain=dut.r_domain)
        sim.run_until(8e-6)

        by_value = {value: source for value, source in sources["seen"]}
        self.assertEqual(by_value[0x0A], 0)
        self.assertEqual(by_value[0x0B], 1)

    def test_backpressure_only_touches_unassigned_slots(self):
        dut = CrossClockEntryBuffer(width=8, entries=4)
        port = dut.producer[0]
        probe = {}

        def writer():
            for value in (0x01, 0x02, 0x03, 0x04):
                yield port.paired.eq(0)
                yield port.null.eq(0)
                yield port.payload.eq(value)
                yield port.valid.eq(1)
                yield
                while not (yield port.ready):
                    yield
                yield port.valid.eq(0)
                yield
            yield port.payload.eq(0x99)
            yield port.valid.eq(1)
            refused = True
            for _ in range(8):
                yield
                if (yield port.ready):
                    refused = False
            probe["refused_while_full"] = refused
            yield port.valid.eq(0)

        def reader():
            for _ in range(40):
                yield
            probe["status_while_stalled"] = yield from sample(dut.entry_status)
            drained = []
            while len(drained) < 4:
                for _ in range(20):
                    yield
                    if (yield dut.head_valid):
                        drained.append((yield dut.head_payload))
                        yield dut.consume.eq(1)
                        yield
                        yield dut.consume.eq(0)
                        break
            probe["drained"] = drained

        self.run_dut(dut, writer, reader, duration=12e-6)
        self.assertTrue(probe["refused_while_full"])
        self.assertTrue(all(s in (ENTRY_VALID, ENTRY_EMPTY)
                            for s in probe["status_while_stalled"]))
        self.assertEqual(probe["drained"], [0x01, 0x02, 0x03, 0x04])

    def test_cross_domain_latency_is_bounded(self):
        # A newly published value must become visible to the slower read domain
        # within a small fixed number of read beats, independent of table size.
        dut = CrossClockEntryBuffer(width=8, entries=4, sync_stages=2)
        port = dut.producer[0]
        latency = {}
        published = {"flag": False}

        def writer():
            yield
            yield port.paired.eq(0)
            yield port.null.eq(0)
            yield port.payload.eq(0x3C)
            yield port.valid.eq(1)
            yield
            while not (yield port.ready):
                yield
            yield port.valid.eq(0)
            for _ in range(2):
                yield
            published["flag"] = True

        def reader():
            while not published["flag"]:
                yield
            beats = 0
            while not (yield dut.head_valid):
                yield
                beats += 1
                self.assertLessEqual(beats, 3, "cross-domain wait exceeds bound")
            latency["beats"] = beats

        self.run_dut(dut, writer, reader)
        self.assertLessEqual(latency["beats"], 3)

    def test_fifo_ordering_over_many_records(self):
        dut = CrossClockEntryBuffer(width=16, entries=4)
        port = dut.producer[0]
        total = 24
        drained = []

        def writer():
            for value in range(total):
                yield port.paired.eq(0)
                yield port.null.eq(0)
                yield port.payload.eq(value)
                yield port.valid.eq(1)
                yield
                while not (yield port.ready):
                    yield
                yield port.valid.eq(0)
                yield

        def reader():
            while len(drained) < total:
                for _ in range(30):
                    yield
                    if (yield dut.head_valid):
                        drained.append((yield dut.head_payload))
                        yield dut.consume.eq(1)
                        yield
                        yield dut.consume.eq(0)
                        break

        self.run_dut(dut, writer, reader, duration=30e-6)
        self.assertEqual(drained, list(range(total)))

    def test_mixed_single_and_combined_stay_separate(self):
        # A standalone record must never be absorbed into an adjacent combined
        # record, even back to back.
        dut = CrossClockEntryBuffer(width=8, entries=6)
        port = dut.producer[0]
        drained = []

        def writer():
            # standalone
            yield port.paired.eq(0); yield port.null.eq(0)
            yield port.payload.eq(0xAA); yield port.valid.eq(1)
            yield
            while not (yield port.ready):
                yield
            yield port.valid.eq(0); yield
            # combined pair start
            yield port.paired.eq(1); yield port.payload.eq(0xB1)
            yield port.valid.eq(1); yield
            while not (yield port.ready):
                yield
            yield port.valid.eq(0); yield port.paired.eq(0); yield
            for _ in range(4):
                yield
            # combined pair completion
            yield port.payload.eq(0xB2); yield port.valid.eq(1)
            yield
            yield port.valid.eq(0)

        def reader():
            while len(drained) < 3:
                for _ in range(30):
                    yield
                    if (yield dut.head_valid):
                        drained.append(
                            ((yield dut.head_payload), (yield dut.head_paired)))
                        yield dut.consume.eq(1)
                        yield
                        yield dut.consume.eq(0)
                        break

        self.run_dut(dut, writer, reader, duration=20e-6)
        self.assertEqual(drained, [(0xAA, 0), (0xB1, 1), (0xB2, 0)])


if __name__ == "__main__":
    unittest.main()

