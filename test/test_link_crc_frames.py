#
# This file is part of LiteSATA.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest

from migen import *

from litex.soc.interconnect import stream

from litesata.common import *
from litesata.core.link import LiteSATACRCChecker, LiteSATALinkRX

from test.model.common import sata_crc, scrambler_values

# Helpers ------------------------------------------------------------------------------------------

class CRCCheckerDUT(Module):
    def __init__(self):
        self.sink   = stream.Endpoint(link_description(32))
        self.source = stream.Endpoint(link_description(32))
        self.submodules.checker = LiteSATACRCChecker(link_description(32))
        self.comb += [
            self.sink.connect(self.checker.sink),
            self.checker.source.connect(self.source),
        ]

def send_packet(dut, data, last=None, abort=False):
    for i, dword in enumerate(data):
        yield dut.sink.valid.eq(1)
        yield dut.sink.data.eq(dword)
        yield dut.sink.last.eq(i == last)
        yield dut.checker.abort.eq(1 if abort and i == len(data) - 1 else 0)
        yield
        while not (yield dut.sink.ready):
            yield
    yield dut.sink.valid.eq(0)
    yield dut.sink.last.eq(0)
    yield dut.checker.abort.eq(0)

class LinkRXDUT(Module):
    def __init__(self):
        self.phy = stream.Endpoint(phy_description(32))
        self.submodules.rx = LiteSATALinkRX()
        self.comb += self.phy.connect(self.rx.sink)
        self.source = self.rx.source

# Test ---------------------------------------------------------------------------------------------

class TestLinkCRCFrames(unittest.TestCase):
    def test_aborted_frame_does_not_merge_with_next_frame(self):
        # Two packets carry the same dwords. The first and last have their CRC, the middle one stops
        # after its last data dword. The middle packet must close as failed, and the last one must be
        # checked with its own CRC instead of continuing the aborted packet.
        dut    = CRCCheckerDUT()
        data   = [0x11111111, 0x22222222]
        packet = data + [sata_crc(data)]
        beats  = []

        def generator():
            for dwords, last, abort in [
                    (packet, 2, False),
                    (data,   None, True),
                    (packet, 2, False),
                ]:
                yield from send_packet(dut, dwords, last, abort)
            for _ in range(8):
                yield
            self.assertEqual((yield dut.checker.busy), 0)

        @passive
        def checker():
            yield dut.source.ready.eq(1)
            while True:
                if (yield dut.source.valid):
                    beats.append((
                        (yield dut.source.data),
                        (yield dut.source.last),
                        (yield dut.source.error),
                    ))
                yield

        run_simulation(dut, [generator(), checker()])
        self.assertEqual(beats, [
            (0x11111111, 0, 0), (0x22222222, 1, 0),
            (0x11111111, 0, 0), (0x22222222, 1, 1),
            (0x11111111, 0, 0), (0x22222222, 1, 0),
        ])

    def test_link_sync_aborts_frame(self):
        # A SYNC in the middle of a frame ends it. The RX half must not stay in COPY, and the next
        # frame, with the same dwords, must be received normally.
        dut      = LinkRXDUT()
        data     = [0x11111111, 0x22222222]
        packet   = data + [sata_crc(data)]
        scrambled = scrambler_values(256)
        beats    = []
        aborted  = []
        crc_error = []

        def primitive(name):
            yield dut.phy.charisk.eq(0b0001)
            yield dut.phy.data.eq(primitives[name])
            yield dut.phy.valid.eq(1)
            yield
            while not (yield dut.phy.ready):
                yield

        def dwords(values):
            for i, dword in enumerate(values):
                yield dut.phy.charisk.eq(0)
                yield dut.phy.data.eq(dword ^ scrambled[i])
                yield dut.phy.valid.eq(1)
                yield
                while not (yield dut.phy.ready):
                    yield

        def frame(values, complete):
            yield from primitive("X_RDY")
            yield from primitive("SOF")
            yield from dwords(values)
            if complete:
                yield from primitive("EOF")
                yield from primitive("R_OK")
            yield from primitive("SYNC")
            for _ in range(2):
                yield
            yield dut.phy.valid.eq(0)
            yield dut.phy.charisk.eq(0)
            yield dut.phy.data.eq(0)

        def generator():
            yield from frame(packet, complete=True)
            yield from frame(data,   complete=False)
            yield from frame(packet, complete=True)
            for _ in range(16):
                yield

        @passive
        def checker():
            yield dut.source.ready.eq(1)
            while True:
                aborted.append((yield dut.rx.aborted))
                crc_error.append((yield dut.rx.crc_error))
                if (yield dut.source.valid):
                    beats.append((
                        (yield dut.source.data),
                        (yield dut.source.last),
                        (yield dut.source.error),
                    ))
                yield

        run_simulation(dut, [generator(), checker()])
        self.assertIn(1, aborted)
        self.assertNotIn(1, crc_error)
        self.assertEqual(beats, [
            (0x11111111, 0, 0), (0x22222222, 1, 0),
            (0x11111111, 0, 0), (0x22222222, 1, 1),
            (0x11111111, 0, 0), (0x22222222, 1, 0),
        ])


if __name__ == "__main__":
    unittest.main()
