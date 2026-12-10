#
# This file is part of LiteSDCard.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litex.gen import LiteXModule

from litesdcard.common import (
    SD_PHY_SPEED_1X,
    SDCARD_STREAM_STATUS_CRCERROR,
    SDCARD_STREAM_STATUS_OK,
    SDCARD_STREAM_STATUS_TIMEOUT,
)
from litesdcard.phy import SDPHYDATAR, _sdpads_layout
from litesdcard.read_diagnostics import (
    READ_DIAGNOSTIC_CAPACITY,
    READ_DIAG_STATUS_NONE,
    ReadDiagnostics,
    ReadReplay,
)


class TestReadReplay(unittest.TestCase):
    def test_four_slots_keep_latest_independent_records(self):
        replay = ReadReplay()

        for sequence in range(1, 6):
            record = replay.begin(start_cycle=sequence * 100, block_length=4)
            record.card_wait_cycles = sequence * 3
            record.downstream_wait_cycles = sequence * 7
            for value in (sequence, sequence + 1, sequence + 2, sequence + 3):
                replay.add_data(value)
            replay.finish(end_cycle=sequence * 100 + 40, status=SDCARD_STREAM_STATUS_OK)

        self.assertEqual(len(replay), READ_DIAGNOSTIC_CAPACITY)
        self.assertTrue(replay.full)
        self.assertEqual([record.sequence for record in replay], [2, 3, 4, 5])
        self.assertEqual(list(replay.latest.data), [5, 6, 7, 8])
        self.assertEqual(replay[0].card_wait_cycles, 6)
        self.assertEqual(replay[3].downstream_wait_cycles, 35)

        summary = replay.summary()
        self.assertEqual(summary["count"], 4)
        self.assertTrue(summary["full"])
        self.assertEqual(summary["successful"], 4)
        self.assertEqual(summary["accepted_bytes"], 16)
        self.assertEqual(summary["card_wait_cycles"], 6 + 9 + 12 + 15)
        self.assertEqual(summary["downstream_wait_cycles"], 14 + 21 + 28 + 35)

    def test_missing_status_does_not_reuse_previous_completion(self):
        replay = ReadReplay()

        first = replay.begin(start_cycle=0, block_length=2)
        replay.add_data(0x12)
        replay.add_data(0x34)
        first.card_wait_cycles = 11
        replay.finish(end_cycle=20, status=SDCARD_STREAM_STATUS_OK)

        second = replay.begin(start_cycle=100, block_length=2)
        second.downstream_wait_cycles = 17
        replay.finish(
            end_cycle=140,
            status=READ_DIAG_STATUS_NONE,
            status_valid=False,
            aborted=True,
        )

        self.assertEqual(len(replay), 2)
        self.assertTrue(replay[0].status_valid)
        self.assertTrue(replay[0].complete)
        self.assertEqual(replay[0].status, SDCARD_STREAM_STATUS_OK)
        self.assertFalse(replay[1].status_valid)
        self.assertFalse(replay[1].complete)
        self.assertTrue(replay[1].aborted)
        self.assertEqual(replay[1].status, READ_DIAG_STATUS_NONE)
        self.assertEqual(replay.summary()["missing_status"], 1)
        self.assertEqual(replay.summary()["successful"], 1)

    def test_clear_and_live_summary(self):
        replay = ReadReplay()
        replay.begin()
        replay.finish(status=SDCARD_STREAM_STATUS_TIMEOUT, timeout=True)
        self.assertEqual(replay.summary()["timeout"], 1)

        replay.clear()
        self.assertEqual(len(replay), 0)
        self.assertFalse(replay.full)
        self.assertIsNone(replay.current)
        self.assertEqual(replay.summary()["count"], 0)


class _DiagnosticReadDUT(LiteXModule):
    def __init__(self, timeout=100e-3):
        data_width = Signal(2, reset=SD_PHY_SPEED_1X)
        self.datar = SDPHYDATAR(_sdpads_layout(4), data_width, 1_000_000, timeout)
        self.diag = ReadDiagnostics(monitor=self.datar.read_diag)


def _crc16_ccitt(data):
    crc = 0
    for byte in data:
        for index in range(7, -1, -1):
            feedback = ((byte >> index) & 1) ^ ((crc >> 15) & 1)
            crc = ((crc << 1) & 0xFFFF)
            if feedback:
                crc ^= 0x1021
    return crc


def _read_bits(data, valid_crc=True):
    bits = [1] * 4 + [0]
    if valid_crc:
        crc = _crc16_ccitt(data)
        crc_bytes = [(crc >> 8) & 0xFF, crc & 0xFF]
    else:
        crc_bytes = [0x00, 0x00]
    for byte in data + crc_bytes:
        bits += [(byte >> (7 - index)) & 1 for index in range(8)]
    bits += [1] * 32
    return bits


def _run_diagnostic_read(card_delay=0, stall_cycles=0, timeout=100e-3,
                         provide_card=True, valid_crc=True, data=None):
    data = data or [0xA5, 0x5A, 0x12, 0x34]
    bits = _read_bits(data, valid_crc)
    dut = _DiagnosticReadDUT(timeout=timeout)
    snapshots = []
    monitor = dut.datar.read_diag

    def sink_gen():
        yield dut.datar.pads_out.ready.eq(1)
        yield dut.datar.sink.block_length.eq(len(data))
        yield dut.datar.sink.last.eq(1)
        yield dut.datar.sink.valid.eq(1)
        for _ in range(4096):
            if (yield dut.datar.sink.ready):
                break
            yield
        yield dut.datar.sink.valid.eq(0)

    def card_gen():
        yield dut.datar.pads_in.data.i.eq(0b1111)
        for _ in range(8):
            yield
        for _ in range(card_delay):
            yield dut.datar.pads_in.valid.eq(0)
            yield dut.datar.pads_in.data.i.eq(0b1111)
            yield
        index = 0
        for _ in range(4096):
            stop = (yield dut.datar.stop)
            if provide_card:
                yield dut.datar.pads_in.valid.eq(~stop & 1)
                yield dut.datar.pads_in.data.i.eq(0b1110 | bits[min(index, len(bits) - 1)])
                if not stop:
                    index += 1
            else:
                yield dut.datar.pads_in.valid.eq(0)
                yield dut.datar.pads_in.data.i.eq(0b1111)
            yield
            if (yield monitor.completed):
                for _ in range(16):
                    yield
                break

    def source_gen():
        if stall_cycles:
            yield dut.datar.source.ready.eq(0)
            for _ in range(1024):
                if (yield dut.datar.source.valid):
                    break
                yield
            for _ in range(stall_cycles):
                yield
            yield dut.datar.source.ready.eq(1)
        else:
            yield dut.datar.source.ready.eq(1)
        for _ in range(2048):
            yield
            if (yield monitor.completed):
                for _ in range(16):
                    yield
                return

    def diagnostic_gen():
        for _ in range(8192):
            if (yield monitor.completed) == 1:
                yield
                snapshots.append({
                    "count":             (yield monitor.count),
                    "full":              (yield monitor.full),
                    "sequence":          (yield monitor.slot_sequence[0]),
                    "total":             (yield monitor.slot_total[0]),
                    "card_wait":         (yield monitor.slot_card_wait[0]),
                    "downstream_wait":   (yield monitor.slot_downstream_wait[0]),
                    "accepted":          (yield monitor.slot_accepted[0]),
                    "tail_index":        (yield monitor.slot_tail_index[0]),
                    "tail_data":         (yield monitor.slot_tail_data[0]),
                    "status":            (yield monitor.slot_status[0]),
                    "status_valid":      (yield monitor.slot_status_valid[0]),
                    "timeout":           (yield monitor.slot_timeout[0]),
                    "crc_error":         (yield monitor.slot_crc_error[0]),
                    "csr_count":         (yield dut.diag.status.fields.count),
                    "csr_valid":         (yield dut.diag.record_status.fields.valid),
                    "csr_status":        (yield dut.diag.record_status.fields.status),
                    "csr_tail_index":    (yield dut.diag.record_tail.fields.index),
                    "csr_tail_data":     (yield dut.diag.record_tail.fields.data),
                })
                return
            yield

    run_simulation(dut, [sink_gen(), card_gen(), source_gen(), diagnostic_gen()])
    return dut, snapshots[0] if snapshots else None


def _run_four_reads():
    dut = _DiagnosticReadDUT(timeout=100e-3)
    monitor = dut.datar.read_diag
    snapshots = []
    cleared = {}

    def source_gen():
        yield dut.datar.source.ready.eq(1)
        for _ in range(4096):
            yield
            if (yield monitor.completed) >= READ_DIAGNOSTIC_CAPACITY:
                for _ in range(16):
                    yield
                return

    def traffic_gen():
        yield dut.datar.pads_out.ready.eq(1)
        yield dut.datar.sink.block_length.eq(4)
        yield dut.datar.sink.last.eq(1)
        for index in range(READ_DIAGNOSTIC_CAPACITY):
            data = [0x10 + index, 0x20 + index, 0x30 + index, 0x40 + index]
            tail = data[-1]
            bits = _read_bits(data, valid_crc=True)
            yield dut.datar.sink.valid.eq(1)
            yield dut.datar.pads_in.valid.eq(1)
            yield dut.datar.pads_in.data.i.eq(0b1111)
            for _ in range(8):
                yield
            for bit in bits:
                yield dut.datar.pads_in.data.i.eq(0b1110 | bit)
                yield
            for _ in range(64):
                if (yield monitor.completed) >= index + 1:
                    break
                yield
            yield dut.datar.sink.valid.eq(0)
            for _ in range(24):
                yield
        yield dut.datar.pads_in.valid.eq(0)

    def collector_gen():
        for _ in range(8192):
            if (yield monitor.completed) >= READ_DIAGNOSTIC_CAPACITY:
                yield
                slots = []
                for index in range(READ_DIAGNOSTIC_CAPACITY):
                    slots.append({
                        "valid":        (yield monitor.slot_valid[index]),
                        "sequence":     (yield monitor.slot_sequence[index]),
                        "status":       (yield monitor.slot_status[index]),
                        "status_valid": (yield monitor.slot_status_valid[index]),
                        "accepted":     (yield monitor.slot_accepted[index]),
                        "tail_index":   (yield monitor.slot_tail_index[index]),
                        "tail_data":    (yield monitor.slot_tail_data[index]),
                    })
                snapshots.append({
                    "count":   (yield monitor.count),
                    "full":    (yield monitor.full),
                    "empty":   (yield monitor.empty),
                    "slots":   slots,
                })
                yield dut.diag.control.fields.enable.eq(1)
                yield dut.diag.control.fields.select.eq(3)
                yield
                snapshots[-1]["selected_sequence"] = (yield dut.diag.record_sequence.status)
                snapshots[-1]["selected_status"] = (yield dut.diag.record_status.fields.status)
                yield dut.diag.clear.wr_stb.eq(1)
                yield
                yield dut.diag.clear.wr_stb.eq(0)
                for _ in range(4):
                    yield
                cleared.update({
                    "count":       (yield monitor.count),
                    "full":        (yield monitor.full),
                    "empty":       (yield monitor.empty),
                    "slot0_valid": (yield monitor.slot_valid[0]),
                    "csr_count":   (yield dut.diag.status.fields.count),
                })
                return
            yield

    run_simulation(dut, [source_gen(), traffic_gen(), collector_gen()])
    return (snapshots[0] if snapshots else None), cleared


class TestReadDiagnosticSimulation(unittest.TestCase):
    def test_card_wait_and_downstream_wait_are_distinct(self):
        _, card_case = _run_diagnostic_read(card_delay=80, stall_cycles=0)
        _, downstream_case = _run_diagnostic_read(card_delay=0, stall_cycles=80)

        self.assertIsNotNone(card_case)
        self.assertIsNotNone(downstream_case)

        self.assertEqual(card_case["status"], SDCARD_STREAM_STATUS_OK)
        self.assertTrue(card_case["status_valid"])
        self.assertEqual(card_case["accepted"], 4)
        self.assertEqual(card_case["tail_index"], 3)
        self.assertEqual(card_case["tail_data"], 0x34)
        self.assertGreaterEqual(card_case["card_wait"], 70)
        self.assertEqual(card_case["downstream_wait"], 0)
        self.assertEqual(card_case["csr_status"], SDCARD_STREAM_STATUS_OK)
        self.assertEqual(card_case["csr_tail_data"], 0x34)

        self.assertEqual(downstream_case["status"], SDCARD_STREAM_STATUS_OK)
        self.assertTrue(downstream_case["status_valid"])
        self.assertEqual(downstream_case["accepted"], 4)
        self.assertEqual(downstream_case["tail_index"], 3)
        self.assertEqual(downstream_case["tail_data"], 0x34)
        self.assertGreaterEqual(downstream_case["downstream_wait"], 70)
        self.assertLess(downstream_case["card_wait"], card_case["card_wait"])

        self.assertGreater(downstream_case["total"], 0)

    def test_downstream_stall_does_not_become_card_timeout(self):
        _, case = _run_diagnostic_read(card_delay=0, stall_cycles=240, timeout=100e-6)
        self.assertIsNotNone(case)
        self.assertEqual(case["status"], SDCARD_STREAM_STATUS_OK)
        self.assertFalse(case["timeout"])
        self.assertEqual(case["accepted"], 4)
        self.assertGreaterEqual(case["downstream_wait"], 200)

    def test_missing_card_input_is_reported_as_card_timeout(self):
        _, case = _run_diagnostic_read(
            card_delay=0, stall_cycles=0, timeout=100e-6, provide_card=False)
        self.assertIsNotNone(case)
        self.assertEqual(case["status"], SDCARD_STREAM_STATUS_TIMEOUT)
        self.assertTrue(case["status_valid"])
        self.assertTrue(case["timeout"])
        self.assertEqual(case["accepted"], 0)
        self.assertEqual(case["downstream_wait"], 0)
        self.assertGreaterEqual(case["card_wait"], 80)
        self.assertEqual(case["csr_status"], SDCARD_STREAM_STATUS_TIMEOUT)

    def test_bad_crc_keeps_check_status_without_reusing_ok(self):
        _, case = _run_diagnostic_read(valid_crc=False)
        self.assertIsNotNone(case)
        self.assertEqual(case["status"], SDCARD_STREAM_STATUS_CRCERROR)
        self.assertTrue(case["status_valid"])
        self.assertTrue(case["crc_error"])
        self.assertFalse(case["timeout"])
        self.assertEqual(case["accepted"], 4)
        self.assertEqual(case["csr_status"], SDCARD_STREAM_STATUS_CRCERROR)

    def test_four_hardware_slots_full_and_clear(self):
        snapshot, cleared = _run_four_reads()
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["count"], 4)
        self.assertEqual(snapshot["full"], 1)
        self.assertEqual(snapshot["empty"], 0)
        self.assertEqual([slot["sequence"] for slot in snapshot["slots"]], [1, 2, 3, 4])
        self.assertTrue(all(slot["valid"] for slot in snapshot["slots"]))
        self.assertTrue(all(slot["status_valid"] for slot in snapshot["slots"]))
        self.assertEqual([slot["status"] for slot in snapshot["slots"]],
                         [SDCARD_STREAM_STATUS_OK] * 4)
        self.assertEqual([slot["accepted"] for slot in snapshot["slots"]], [4] * 4)
        self.assertEqual([slot["tail_data"] for slot in snapshot["slots"]],
                         [0x40, 0x41, 0x42, 0x43])
        self.assertEqual(snapshot["selected_sequence"], 4)
        self.assertEqual(snapshot["selected_status"], SDCARD_STREAM_STATUS_OK)
        self.assertEqual(cleared["count"], 0)
        self.assertEqual(cleared["full"], 0)
        self.assertEqual(cleared["empty"], 1)
        self.assertEqual(cleared["slot0_valid"], 0)
        self.assertEqual(cleared["csr_count"], 0)

    def test_abort_without_status_creates_independent_missing_record(self):
        dut = _DiagnosticReadDUT(timeout=100e-3)
        monitor = dut.datar.read_diag
        result = {}

        def driver_gen():
            yield dut.datar.pads_out.ready.eq(1)
            yield dut.datar.sink.block_length.eq(512)
            yield dut.datar.sink.last.eq(1)
            yield dut.datar.sink.valid.eq(1)
            yield dut.datar.pads_in.valid.eq(0)
            yield dut.datar.pads_in.data.i.eq(0b1111)
            for _ in range(16):
                yield
            yield dut.datar.abort.eq(1)
            yield
            yield dut.datar.abort.eq(0)
            yield dut.datar.sink.valid.eq(0)
            for _ in range(64):
                yield

        def checker_gen():
            for _ in range(1024):
                if (yield monitor.completed) == 1:
                    yield
                    result.update({
                        "status":         (yield monitor.slot_status[0]),
                        "status_valid":  (yield monitor.slot_status_valid[0]),
                        "aborted":        (yield monitor.slot_aborted[0]),
                        "missing_latest": (yield monitor.last_missing_status),
                        "csr_missing":    (yield dut.diag.record_status.fields.missing_status),
                    })
                    return
                yield

        run_simulation(dut, [driver_gen(), checker_gen()])
        self.assertEqual(result["status"], READ_DIAG_STATUS_NONE)
        self.assertEqual(result["status_valid"], 0)
        self.assertEqual(result["aborted"], 1)
        self.assertEqual(result["missing_latest"], 1)
        self.assertEqual(result["csr_missing"], 1)


if __name__ == "__main__":
    unittest.main()
