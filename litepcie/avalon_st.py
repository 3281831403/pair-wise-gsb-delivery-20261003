#
# This file is part of LitePCIe.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

"""Avalon-ST adapters, mirroring litex.soc.interconnect.avalon but with the simulator-safe FIFO.

Native LiteX streams have a zero-latency ready while Avalon-ST's ready has a latency: ready asserted
on cycle n accepts the beat of cycle n + latency. The RX adapter therefore has to keep the beats
arriving for ``latency`` cycles after ready deasserts.
"""

from migen import *

from litex.gen import *

from litex.soc.interconnect import stream

from litepcie.fifo import SyncFIFO

# Native -> Avalon-ST ------------------------------------------------------------------------------

class Native2AvalonST(Module):
    """Native LiteX stream to Avalon-ST stream (ready latency added on the data path)."""
    def __init__(self, layout, latency=2):
        self.sink   = sink   = stream.Endpoint(layout)
        self.source = source = stream.Endpoint(layout)

        # # #

        _from = sink
        for n in range(latency):
            _to = stream.Endpoint(layout)
            self.sync += _from.connect(_to, omit={"ready"})
            if n == 0:
                self.sync += _to.valid.eq(sink.valid & source.ready)
            _from = _to
        self.comb += _to.connect(source, omit={"ready"})
        self.comb += sink.ready.eq(source.ready)

# Avalon-ST -> Native ------------------------------------------------------------------------------

class AvalonST2Native(Module):
    """Avalon-ST stream to native LiteX stream (beats of the ready latency buffered)."""
    def __init__(self, layout, latency=2):
        self.sink   = sink   = stream.Endpoint(layout)
        self.source = source = stream.Endpoint(layout)

        # # #

        buf = SyncFIFO(layout, latency)
        self.submodules += buf
        self.comb += sink.connect(buf.sink, omit={"ready"})
        self.comb += sink.ready.eq(source.ready)
        self.comb += buf.source.connect(source)
