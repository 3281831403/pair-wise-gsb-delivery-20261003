#
# This file is part of LiteI2C.
#
# Copyright (c) 2026 LiteI2C Developers
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litei2c.monitor import *
from litei2c import LiteI2C

from i2c_target import I2CPads, I2CTarget, master_transfer


def i2c_controller(pads, addr=0x50, rw=0, data=(0x12,), ack_data=True,
        ack_addr=True, bits_before_stop=None):
    """Drive an independent controller on the monitor pads (SCL/SDA inputs)."""
    def half(scl, sda):
        yield pads.scl_i.eq(scl)
        yield pads.sda_i.eq(sda)
        yield

    def start():
        yield from half(1, 1)
        yield from half(1, 0)

    def stop():
        yield from half(0, 0)
        yield from half(1, 0)
        yield from half(1, 1)

    def byte(value, ack):
        for i in range(8):
            yield from half(0, 0)
            yield from half(0, (value >> (7 - i)) & 1)
            yield from half(1, (value >> (7 - i)) & 1)
        yield from half(0, 0)
        yield from half(0, 0 if ack else 1)
        yield from half(1, 0 if ack else 1)

    def gen():
        yield pads.scl_i.eq(1)
        yield pads.sda_i.eq(1)
        yield
        yield from start()
        yield from byte((addr << 1) | rw, ack_addr)
        if bits_before_stop is not None:
            for i in range(bits_before_stop):
                yield from half(0, 0)
                yield from half(0, (data[0] >> (7 - i)) & 1)
                yield from half(1, (data[0] >> (7 - i)) & 1)
        else:
            for value in data:
                yield from byte(value, ack_data)
        yield from stop()
        for _ in range(32):
            yield
    return gen()


def collect(monitor, records, final):
    def gen():
        for _ in range(4096):
            yield monitor.source.ready.eq(1)
            if (yield monitor.source.valid):
                records.append(dict(
                    type      = (yield monitor.source.type),
                    start     = (yield monitor.source.start),
                    stop      = (yield monitor.source.stop),
                    repeated  = (yield monitor.source.repeated),
                    addr      = (yield monitor.source.addr),
                    rw        = (yield monitor.source.rw),
                    data      = (yield monitor.source.data),
                    ack       = (yield monitor.source.ack),
                    nack      = (yield monitor.source.nack),
                    error     = (yield monitor.source.error),
                    missed    = (yield monitor.source.missed),
                    partial   = (yield monitor.source.partial),
                    truncated = (yield monitor.source.truncated),
                    seq       = (yield monitor.source.seq),
                    timestamp = (yield monitor.source.timestamp),
                ))
            yield
        final.update(
            state     = (yield monitor.state),
            busy      = (yield monitor.busy),
            idle      = (yield monitor.idle),
            error     = (yield monitor.error),
            missed    = (yield monitor.missed),
            partial   = (yield monitor.partial),
            truncated = (yield monitor.truncated),
            count     = (yield monitor.count),
            seq       = (yield monitor.seq),
        )
    return gen()


class TestLiteI2CMonitor(unittest.TestCase):
    def run_monitor(self, controller, depth=32):
        pads    = I2CPads()
        dut     = LiteI2CMonitor(pads, depth=depth)
        records = []
        final   = {}
        run_simulation(dut, [controller(pads), collect(dut, records, final)])
        return dut, records, final

    def test_write_transaction(self):
        dut, records, final = self.run_monitor(
            lambda pads: i2c_controller(pads, addr=0x50, rw=0, data=(0x12,)))
        self.assertEqual([r["type"] for r in records], [
            MONITOR_TYPE_START, MONITOR_TYPE_ADDRESS, MONITOR_TYPE_DATA, MONITOR_TYPE_STOP])
        self.assertEqual([r["addr"] for r in records[1:3]], [0x50, 0x50])
        self.assertEqual(records[1]["rw"], 0)
        self.assertEqual(records[2]["data"], 0x12)
        self.assertEqual(records[1]["ack"], 1)
        self.assertEqual(records[2]["ack"], 1)
        self.assertEqual(final["state"], MONITOR_STATE_STOP)
        self.assertEqual(final["count"], 4)
        self.assertEqual([r["seq"] for r in records], [0, 1, 2, 3])

    def test_address_nack_is_not_error(self):
        dut, records, final = self.run_monitor(
            lambda pads: i2c_controller(pads, addr=0x51, ack_addr=False))
        address = [r for r in records if r["type"] == MONITOR_TYPE_ADDRESS][0]
        self.assertEqual(address["nack"], 1)
        self.assertEqual(address["ack"], 0)
        self.assertEqual(address["error"], 0)
        self.assertEqual(final["error"], 0)

    def test_transaction_stopping_after_address(self):
        dut, records, final = self.run_monitor(
            lambda pads: i2c_controller(pads, addr=0x50, data=()))
        self.assertEqual([r["type"] for r in records], [
            MONITOR_TYPE_START, MONITOR_TYPE_ADDRESS, MONITOR_TYPE_STOP])
        self.assertEqual(records[-1]["partial"], 0)
        self.assertEqual(records[-1]["missed"], 0)
        self.assertEqual(final["state"], MONITOR_STATE_STOP)

    def test_partial_data_is_evidence_loss(self):
        dut, records, final = self.run_monitor(
            lambda pads: i2c_controller(pads, addr=0x50, bits_before_stop=3))
        self.assertEqual([r["type"] for r in records], [
            MONITOR_TYPE_START, MONITOR_TYPE_ADDRESS, MONITOR_TYPE_STOP])
        self.assertEqual(records[-1]["partial"], 1)
        self.assertEqual(records[-1]["missed"], 1)
        self.assertEqual(final["partial"], 1)

    def test_stop_without_start_is_evidence_loss(self):
        pads    = I2CPads()
        dut     = LiteI2CMonitor(pads)
        records = []
        final   = {}

        def gen():
            yield pads.scl_i.eq(0)
            yield pads.sda_i.eq(0)
            yield
            yield pads.scl_i.eq(1)
            yield
            yield pads.sda_i.eq(1)
            for _ in range(16):
                yield

        run_simulation(dut, [gen(), collect(dut, records, final)])
        self.assertTrue(records)
        self.assertEqual(records[0]["missed"], 1)
        self.assertEqual(final["missed"], 1)

    def test_window_truncation(self):
        dut, records, final = self.run_monitor(
            lambda pads: i2c_controller(pads, addr=0x50, data=(0x12,)), depth=3)
        self.assertEqual(len(records), 3)
        self.assertEqual(final["truncated"], 1)
        self.assertEqual(final["count"], 3)

    def test_clear_rearms_window(self):
        pads    = I2CPads()
        dut     = LiteI2CMonitor(pads, depth=3)
        records = []
        final   = {}

        def gen():
            yield from i2c_controller(pads, addr=0x50, data=(0x12,))
            yield from i2c_controller(pads, addr=0x51, ack_addr=False)
            yield dut.clear.eq(1)
            yield
            yield dut.clear.eq(0)
            for _ in range(16):
                yield

        run_simulation(dut, [gen(), collect(dut, records, final)])
        self.assertEqual(final["count"], 0)
        self.assertEqual(final["seq"], 0)
        self.assertEqual(final["truncated"], 0)
        self.assertEqual(final["state"], MONITOR_STATE_IDLE)

    def test_result_latency(self):
        pads = I2CPads()
        dut  = LiteI2CMonitor(pads)
        seen = {}

        def gen():
            yield pads.scl_i.eq(1)
            yield pads.sda_i.eq(1)
            for _ in range(4):
                yield
            seen["start"] = None
            seen["valid"] = None
            yield pads.sda_i.eq(0)
            for cycle in range(1, 8):
                yield
                if seen["start"] is None and (yield dut.start):
                    seen["start"] = cycle
                if seen["valid"] is None and (yield dut.source.valid):
                    seen["valid"] = cycle

        run_simulation(dut, gen())
        self.assertIsNotNone(seen["start"])
        self.assertIsNotNone(seen["valid"])
        self.assertLessEqual(seen["start"], 3)
        self.assertLessEqual(seen["valid"], 3)

    def test_master_waveform_is_unchanged(self):
        def run(with_monitor):
            pads     = I2CPads()
            dut      = LiteI2C(4e6, pads=pads, with_monitor=with_monitor)
            target   = I2CTarget(pads)
            statuses = []
            elements = [dict(addr=0x50, data=0x021122, len_tx=3)]
            run_simulation(dut, [master_transfer(dut.master, elements, statuses), target.generator()])
            return target.trace, statuses

        trace0, status0 = run(False)
        trace1, status1 = run(True)
        self.assertEqual(trace0, trace1)
        self.assertEqual(status0, status1)


if __name__ == "__main__":
    unittest.main()
