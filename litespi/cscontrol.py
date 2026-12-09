#
# This file is part of LiteSPI
#
# Copyright (c) 2024 Fin Maaß <f.maass@vogl-electronic.com>
# SPDX-License-Identifier: BSD-2-Clause

from migen import *

from litex.gen import *
from litex.gen.genlib.misc import WaitTimer
from litex.build.io import SDROutput

class LiteSPICSControl(LiteXModule):
    def __init__(self, pads, cs, cs_delay=10, with_sdr_cs=True, **kwargs):
        self.enable = enable = Signal()
        cs_n = Signal().like(pads.cs_n)

        if len(pads.cs_n) > 1:
            # Track the CS-high delay independently for each line. A line that was not selected
            # is ready immediately, while a group waits for all of its members so that they
            # start on the same edge.
            line_active   = Signal(len(cs))
            line_active_d = Signal(len(cs))
            line_waiting  = Signal(len(cs))
            line_timers   = [WaitTimer(cs_delay + 1) for _ in range(len(cs))]
            self.timers   = line_timers
            self.submodules += line_timers

            line_done   = Cat(*[timer.done for timer in line_timers])
            line_ready  = Signal(len(cs))
            group_ready = Signal()
            self.comb += [
                line_ready.eq(~line_waiting | line_done),
                group_ready.eq((cs & ~line_ready) == 0),
                line_active.eq(cs & Replicate(enable, len(cs))),
            ]
            self.sync += line_active_d.eq(line_active)
            for i, timer in enumerate(line_timers):
                self.comb += timer.wait.eq(line_waiting[i])
                self.sync += [
                    If(line_active_d[i] & ~line_active[i],
                        line_waiting[i].eq(1),
                    ).Elif(timer.done,
                        line_waiting[i].eq(0),
                    ),
                ]

            enable_cond = group_ready
        else:
            last_cs = Signal()
            self.timer = timer = WaitTimer(cs_delay + 1) # Ensure cs_delay cycles between XFers.
            self.sync += last_cs.eq(cs != 0)

            # Reset wait on falling edge of CS.
            self.comb += timer.wait.eq(~((cs == 0) & last_cs))
            enable_cond = timer.done

        self.comb += enable.eq((cs != 0) & enable_cond)
        self.comb += cs_n.eq(~(Replicate(enable, len(pads.cs_n)) & cs))

        if with_sdr_cs:
            self.specials += SDROutput(
                i = cs_n,
                o = pads.cs_n
            )
        else:
            self.comb += pads.cs_n.eq(cs_n)
