#
# This file is part of LiteX
#
# Copyright (c) 2015 Sebastien Bourdeauducq <sb@m-labs.hk>
# Copyright (c) 2016-2021 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

from migen import *

from litex.gen import *

# Helpers ------------------------------------------------------------------------------------------

control_tokens = [0b1101010100, 0b0010101011, 0b0101010100, 0b1010101011]

# Number of cycles required to drain the pixel pipeline.  A runtime resync keeps sending control
# tokens during this interval; the first post-resync pixel is marked by `resync_done`.
resync_flush_cycles = 4

# TMDS Encoder -------------------------------------------------------------------------------------

class TMDSEncoder(LiteXModule):
    def __init__(self):
        self.d   = Signal(8)
        self.c   = Signal(2)
        self.de  = Signal()

        # Optional runtime resynchronization.  Assert `resync` for at least one cycle to flush the
        # pixels already in the encoding pipeline and restart the DC balance from zero.  The output
        # never stops: control tokens are emitted while the pipeline is flushed, and `resync_done`
        # pulses on the output cycle carrying the first pixel of the new stream.  Existing users
        # that only follow `de` can leave these signals unconnected.
        self.resync      = Signal()
        self.resync_busy = Signal()
        self.resync_done = Signal()

        self.out = Signal(10)

        # # #

        # Resync control.  `resync_flush` blocks pixel acceptance while all older pixels leave the
        # pipeline.  `resync_pending` stays set until the first new pixel reaches the output.
        resync_count   = Signal(max=resync_flush_cycles + 1)
        resync_flush   = Signal()
        resync_pending = Signal()
        self.comb += [
            resync_flush.eq(self.resync | (resync_count != 0)),
            self.resync_busy.eq(resync_flush | resync_pending),
        ]
        self.sync += [
            If(self.resync,
                resync_count.eq(resync_flush_cycles - 1),
                resync_pending.eq(1),
            ).Elif(resync_count != 0,
                resync_count.eq(resync_count - 1),
            )
        ]

        # Stage 1 - Count number of 1s in data.
        d   = Signal(8)
        n1d = Signal(max=9)
        self.sync += [
            n1d.eq(Reduce("ADD", [self.d[i] for i in range(8)])),
            d.eq(self.d)
        ]

        # Stage 2 - Add 9th bit.
        q_m    = Signal(9)
        q_m8_n = Signal()
        self.comb += q_m8_n.eq((n1d > 4) | ((n1d == 4) & ~d[0]))
        for i in range(8):
            if i:
                curval = curval ^ d[i] ^ q_m8_n
            else:
                curval = d[0]
            self.sync += q_m[i].eq(curval)
        self.sync += q_m[8].eq(~q_m8_n)

        # Stage 3 - Count number of 1s and 0s in q_m[:8].
        q_m_r = Signal(9)
        n0q_m = Signal(max=9)
        n1q_m = Signal(max=9)
        self.sync += [
            n0q_m.eq(Reduce("ADD", [~q_m[i] for i in range(8)])),
            n1q_m.eq(Reduce("ADD", [q_m[i] for i in range(8)])),
            q_m_r.eq(q_m)
        ]

        # Stage 4 - Final encoding.
        cnt = Signal((6, True))

        s_c  = self.c
        s_de = Mux(resync_flush, 0, self.de)
        for p in range(3):
            new_c = Signal(2)
            new_de = Signal()
            self.sync += new_c.eq(s_c), new_de.eq(s_de)
            s_c, s_de = new_c, new_de

        # During resync the control input is followed directly; normal blanking keeps the
        # existing c/de pipeline alignment.
        control_c = Signal(2)
        control_token = Signal(10)
        self.comb += [
            control_c.eq(Mux(resync_flush | resync_pending, self.c, s_c)),
            control_token.eq(Array(control_tokens)[control_c]),
        ]

        self.sync += [
            If(resync_flush,
                # Keep the link alive with a valid control symbol for every cycle in which an old
                # pixel could otherwise reach the output.
                self.out.eq(control_token),
                cnt.eq(0),
                self.resync_done.eq(0),
            ).Elif(s_de,
                If((cnt == 0) | (n1q_m == n0q_m),
                    self.out[9].eq(~q_m_r[8]),
                    self.out[8].eq(q_m_r[8]),
                    If(q_m_r[8],
                        self.out[:8].eq(q_m_r[:8]),
                        cnt.eq(cnt + n1q_m - n0q_m)
                    ).Else(
                        self.out[:8].eq(~q_m_r[:8]),
                        cnt.eq(cnt + n0q_m - n1q_m)
                    )
                ).Else(
                    If((~cnt[5] & (n1q_m > n0q_m)) | (cnt[5] & (n0q_m > n1q_m)),
                        self.out[9].eq(1),
                        self.out[8].eq(q_m_r[8]),
                        self.out[:8].eq(~q_m_r[:8]),
                        cnt.eq(cnt + Cat(0, q_m_r[8]) + n0q_m - n1q_m)
                    ).Else(
                        self.out[9].eq(0),
                        self.out[8].eq(q_m_r[8]),
                        self.out[:8].eq(q_m_r[:8]),
                        cnt.eq(cnt - Cat(0, ~q_m_r[8]) + n1q_m - n0q_m)
                    )
                ),
                If(resync_pending,
                    self.resync_done.eq(1),
                    resync_pending.eq(0),
                ).Else(
                    self.resync_done.eq(0),
                )
            ).Else(
                self.out.eq(control_token),
                cnt.eq(0),
                self.resync_done.eq(0),
            )
        ]
