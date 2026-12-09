#
# This file is part of LiteDRAM.
#
# Copyright (c) 2016-2019 Florent Kermarrec <florent@enjoy-digital.fr>
# Copyright (c) 2015 Sebastien Bourdeauducq <sb@m-labs.hk>
# SPDX-License-Identifier: BSD-2-Clause

"""LiteDRAM Refresher."""

from migen import *

from litex.gen.genlib.misc import timeline

from litex.soc.interconnect import stream

from litedram.core.multiplexer import *

# RefreshExecuter ----------------------------------------------------------------------------------

class RefreshExecuter(Module):
    """Refresh Executer

    Execute the refresh sequence to the DRAM:
    - Send a "Precharge All" command
    - Wait tRP
    - Send an "Auto Refresh" command
    - Wait tRFC
    """
    def __init__(self, cmd, trp, trfc):
        self.start = Signal()
        self.done  = Signal()

        # # #

        self.sync += [
            cmd.a.eq(  0),
            cmd.ba.eq( 0),
            cmd.cas.eq(0),
            cmd.ras.eq(0),
            cmd.we.eq( 0),
            self.done.eq(0),
            # Wait start
            timeline(self.start, [
                # Precharge All
                (0, [
                    cmd.a.eq(  2**10),
                    cmd.ba.eq( 0),
                    cmd.cas.eq(0),
                    cmd.ras.eq(1),
                    cmd.we.eq( 1)
                ]),
                # Auto Refresh after tRP
                (trp, [
                    cmd.a.eq(  2**10),  # all banks in LPDDR4/DDR5, ignored in other memories
                    cmd.ba.eq( 0),
                    cmd.cas.eq(1),
                    cmd.ras.eq(1),
                    cmd.we.eq( 0),
                ]),
                # Done after tRP + tRFC
                (trp + trfc, [
                    cmd.a.eq(  0),
                    cmd.ba.eq( 0),
                    cmd.cas.eq(0),
                    cmd.ras.eq(0),
                    cmd.we.eq( 0),
                    self.done.eq(1),
                ]),
            ])
        ]

# RefreshSequencer ---------------------------------------------------------------------------------

class RefreshSequencer(Module):
    """Refresh Sequencer

    Sequence N refreshs to the DRAM.

    The number of refreshes of a sequence is sampled from ``count_i`` when the sequence starts.
    It defaults to ``postponing`` refreshes so that the module can also be used standalone.
    """
    def __init__(self, cmd, trp, trfc, postponing=1):
        self.start = Signal()
        self.done  = Signal()
        self.count_i = count_i = Signal(bits_for(postponing), reset=postponing - 1)

        # Number of refreshes completed in the current sequence (one-cycle pulse).
        self.completed = completed = Signal()

        # # #

        executer = RefreshExecuter(cmd, trp, trfc)
        self.submodules += executer

        # Do not start a sequence at reset: the initial count is loaded from count_i on start.
        count = Signal(bits_for(postponing), reset=0)
        self.count = count
        self.sync += [
            If(self.start,
                count.eq(count_i)
            ).Elif(executer.done,
                If(count != 0,
                    count.eq(count - 1)
                )
            )
        ]
        self.comb += executer.start.eq(self.start | (count != 0))
        self.comb += self.done.eq(executer.done & (count == 0))
        self.comb += completed.eq(executer.done)

# RefreshTimer -------------------------------------------------------------------------------------

class RefreshTimer(Module):
    """Refresh Timer

    Generate periodic pulses (tREFI period) to trigger DRAM refresh.
    """
    def __init__(self, trefi):
        self.wait  = Signal()
        self.done  = Signal()
        self.count = Signal(bits_for(trefi))

        # # #

        done  = Signal()
        count = Signal(bits_for(trefi), reset=trefi-1)

        self.sync += [
            If(self.wait & ~self.done,
                count.eq(count - 1)
            ).Else(
                count.eq(count.reset)
            )
        ]
        self.comb += [
            done.eq(count == 0),
            self.done.eq(done),
            self.count.eq(count)
        ]

# RefreshPostponer -------------------------------------------------------------------------------

class RefreshPostponer(Module):
    """Refresh Postponer

    Account for refresh requests and postpone them up to a maximum.

    Every pulse on ``req_i`` is a refresh interval that has expired. ``pending`` is the number of
    expired refreshes that have not completed yet. It is decremented by ``done_i`` (one refresh
    completed) and not by ``ack_i``: a refresh is still due until it has actually been executed.

    A request is raised when ``postponing`` refreshes are pending, and stays raised until all the
    pending refreshes are completed. This is important when the grant is delayed or when only a
    part of the backlog can be serviced: a later timer pulse must not replace the previous request.
    A service burst executes at most ``postponing`` refreshes, so the regular traffic keeps a
    bounded maximum wait between two bursts.

    ``max_postponing`` is the maximum number of refreshes that can be pending at once. When it is
    reached, ``warning`` is asserted and an additional expired refresh is counted in
    ``dropped``/``overflow`` instead of growing the backlog.
    """
    def __init__(self, postponing=1, max_postponing=8):
        assert 1 <= postponing <= max_postponing <= 8
        self.req_i = Signal()
        self.req_o = Signal()
        self.ack_i = Signal() # A refresh burst has been granted.
        self.done_i = Signal() # One refresh has completed.

        # # #

        pending = Signal(bits_for(max_postponing), reset=0)
        pending_next = Signal(bits_for(max_postponing + 1))
        requested = Signal()
        warning   = Signal()
        overflow  = Signal()

        # Public counters. They count refreshes, not bursts, and are wide enough to run for the
        # lifetime of the controller without wrapping in normal use.
        self.pending   = pending
        self.count     = pending
        self.debt      = pending
        self.outstanding = pending
        self.pending_count = pending
        self.expired    = Signal(32)
        self.granted    = Signal(32)
        self.completed  = Signal(32)
        self.dropped    = Signal(32)
        self.overflow_count = self.dropped
        self.grants     = Signal(32)
        self.expired_count   = self.expired
        self.granted_count   = self.granted
        self.completed_count = self.completed
        self.dropped_count   = self.dropped
        self.expired_refreshes   = self.expired
        self.granted_refreshes   = self.granted
        self.completed_refreshes = self.completed
        self.granted_bursts      = self.grants
        self.grants_count        = self.grants
        self.refresh_expired     = self.expired
        self.refresh_granted     = self.granted
        self.refresh_completed   = self.completed
        self.refresh_pending     = pending
        self.refresh_warning     = warning
        self.refresh_overflow    = overflow
        unserved = Signal(32)
        self.unserved   = unserved
        self.true_debt  = unserved
        self.n          = Signal(bits_for(postponing), reset=0)
        self.n_o        = self.n
        self.warning    = warning
        self.warn       = warning
        self.saturated  = warning
        self.overflow   = overflow
        self.request    = requested
        self.postponing     = postponing
        self.max_postponing = max_postponing
        self.max_burst      = postponing
        self.max_debt       = max_postponing

        # One-cycle event records (the counters above accumulate them).
        self.expired_event   = self.req_i
        self.granted_event   = self.ack_i
        self.completed_event = self.done_i

        self.comb += [
            self.req_o.eq(requested),
            warning.eq(pending == max_postponing),
            unserved.eq(self.expired - self.completed),
            # A burst is bounded, the remaining backlog is handled by a following request.
            self.n.eq(Mux(pending < postponing, pending, postponing)),
            # Avoid underflow when a completion is seen without a pending refresh (the REF
            # sequence cannot complete more refreshes than were requested).
            pending_next.eq(Mux(self.done_i & (pending == 0),
                self.req_i,
                pending + self.req_i - self.done_i
            )),
        ]

        self.sync += [
            overflow.eq(0),
            If(self.req_i,
                If(self.expired != 0xffffffff,
                    self.expired.eq(self.expired + 1)
                )
            ),
            If(self.done_i,
                If(self.completed != 0xffffffff,
                    self.completed.eq(self.completed + 1)
                )
            ),
            If(self.ack_i,
                If(self.grants != 0xffffffff,
                    self.grants.eq(self.grants + 1)
                ),
                If(self.granted != 0xffffffff,
                    self.granted.eq(self.granted + self.n)
                )
            ),
            If(self.req_i,
                If(self.done_i,
                    pending.eq(pending)
                ).Elif(pending == max_postponing,
                    overflow.eq(1),
                    If(self.dropped != 0xffffffff,
                        self.dropped.eq(self.dropped + 1)
                    )
                ).Else(
                    pending.eq(pending + 1)
                )
            ).Elif(self.done_i,
                If(pending != 0,
                    pending.eq(pending - 1)
                )
            ),
            # Keep the request asserted while a backlog remains, even if a burst reduced it below
            # the normal postponing threshold. This makes a partially serviced backlog visible to
            # the next grant instead of waiting for another full postponing period.
            If(pending_next == 0,
                requested.eq(0)
            ).Elif(pending_next >= postponing,
                requested.eq(1)
            )
        ]

# ZQCSExecuter ----------------------------------------------------------------------------------

class ZQCSExecuter(Module):
    """ZQ Short Calibration Executer

    Execute the ZQCS sequence to the DRAM:
    - Send a "Precharge All" command
    - Wait tRP
    - Send an "ZQ Short Calibration" command
    - Wait tZQCS
    """
    def __init__(self, cmd, trp, tzqcs):
        self.start = Signal()
        self.done  = Signal()

        # # #

        self.sync += [
            # Note: Don't set cmd to 0 since already done in RefreshExecuter
            self.done.eq(0),
            # Wait start
            timeline(self.start, [
                # Precharge All
                (0, [
                    cmd.a.eq(  2**10),
                    cmd.ba.eq( 0),
                    cmd.cas.eq(0),
                    cmd.ras.eq(1),
                    cmd.we.eq( 1)
                ]),
                # ZQ Short Calibration after tRP
                (trp, [
                    cmd.a.eq(  0),
                    cmd.ba.eq( 0),
                    cmd.cas.eq(0),
                    cmd.ras.eq(0),
                    cmd.we.eq( 1),
                ]),
                # Done after tRP + tZQCS
                (trp + tzqcs, [
                    cmd.a.eq(  0),
                    cmd.ba.eq( 0),
                    cmd.cas.eq(0),
                    cmd.ras.eq(0),
                    cmd.we.eq( 0),
                    self.done.eq(1)
                ]),
            ])
        ]

# Refresher ----------------------------------------------------------------------------------------

class Refresher(Module):
    """Refresher

    Manage DRAM refresh.

    The DRAM needs to be periodically refreshed with a tREFI period to avoid data corruption. During
    a refresh, the controller sends a "Precharge All" command to close and precharge all rows and then
    sends an "Auto Refresh" command.

    Before executing the refresh, the Refresher advertises the Controller that a refresh should occur,
    this allows the Controller to finish the current transaction and block next transactions. Once all
    transactions are done, the Refresher can execute the refresh Sequence and release the Controller.

    """
    def __init__(self, settings, clk_freq, zqcs_freq=1e0, postponing=1, max_postponing=None):
        if max_postponing is None:
            max_postponing = getattr(settings, "refresh_max_postponing", 8)
        assert 1 <= postponing <= max_postponing <= 8
        abits  = settings.geom.addressbits
        babits = settings.geom.bankbits + log2_int(settings.phy.nranks)
        self.cmd = cmd = stream.Endpoint(cmd_request_rw_layout(a=abits, ba=babits))

        # # #

        wants_refresh = Signal()
        wants_zqcs    = Signal()

        # Refresh Timer ----------------------------------------------------------------------------
        if settings.timing.tREFI < 100: # FIXME: Reduce Margin.
            raise ValueError("Clk/tREFI ratio is too low, please increase Clk frequency or disable Refresh.")
        timer = RefreshTimer(settings.timing.tREFI)
        self.submodules.timer = timer
        self.comb += timer.wait.eq(~timer.done)

        # Refresh Postponer ------------------------------------------------------------------------
        postponer = RefreshPostponer(postponing, max_postponing)
        self.submodules.postponer = postponer
        if settings.with_refresh is None:
            refresh_enable = 0
        elif isinstance(settings.with_refresh, (bool, int)):
            refresh_enable = 1 if settings.with_refresh else 0
        else:
            refresh_enable = settings.with_refresh
        self.comb += postponer.req_i.eq(self.timer.done & refresh_enable)
        self.comb += wants_refresh.eq(postponer.req_o)

        # Refresh Sequencer ------------------------------------------------------------------------
        sequencer = RefreshSequencer(cmd, settings.timing.tRP, settings.timing.tRFC, postponing)
        self.submodules.sequencer = sequencer
        self.comb += sequencer.count_i.eq(Mux(postponer.n != 0, postponer.n - 1, 0))
        self.comb += postponer.done_i.eq(sequencer.completed)

        # Refresh records, exposed for tracing/verification. A refresh is expired when its tREFI
        # period has elapsed, granted when a burst containing it is accepted, and completed when
        # the corresponding REF command has been executed.
        self.pending   = postponer.pending
        self.debt      = postponer.pending
        self.pending_count = postponer.pending
        self.expired   = postponer.expired
        self.granted   = postponer.granted
        self.completed = postponer.completed
        self.dropped   = postponer.dropped
        self.overflow_count = postponer.dropped
        self.grants    = postponer.grants
        self.expired_count   = postponer.expired
        self.granted_count   = postponer.granted
        self.completed_count = postponer.completed
        self.dropped_count   = postponer.dropped
        self.expired_refreshes   = postponer.expired
        self.granted_refreshes   = postponer.granted
        self.completed_refreshes = postponer.completed
        self.granted_bursts      = postponer.grants
        self.grants_count        = postponer.grants
        self.refresh_expired     = postponer.expired
        self.refresh_granted     = postponer.granted
        self.refresh_completed   = postponer.completed
        self.refresh_pending     = postponer.pending
        self.refresh_warning     = postponer.warning
        self.refresh_overflow    = postponer.overflow
        self.unserved   = postponer.unserved
        self.true_debt  = postponer.unserved
        self.warning   = postponer.warning
        self.warn      = postponer.warning
        self.saturated = postponer.warning
        self.overflow  = postponer.overflow
        self.expired_event   = postponer.req_i
        self.granted_event   = postponer.ack_i
        self.completed_event = postponer.done_i
        self.postponing     = postponing
        self.max_postponing = max_postponing
        self.max_burst      = postponing
        self.max_debt       = max_postponing

        if settings.timing.tZQCS is not None:
            # ZQCS Timer ---------------------------------------------------------------------------
            zqcs_timer = RefreshTimer(int(clk_freq/zqcs_freq))
            self.submodules.zqcs_timer = zqcs_timer

            # ZQCS Executer ------------------------------------------------------------------------
            zqcs_executer = ZQCSExecuter(cmd, settings.timing.tRP, settings.timing.tZQCS)
            self.submodules.zqcs_executer = zqcs_executer
            self.comb += zqcs_timer.wait.eq(~zqcs_executer.done)

            # ZQCS Request -------------------------------------------------------------------------
            # The timer's done is a one-cycle pulse and the FSM only looks at the request when a
            # refresh sequence completes: remember it until the ZQCS sequence is started.
            self.sync += [
                If(zqcs_timer.done,
                    wants_zqcs.eq(1)
                ).Elif(zqcs_executer.start,
                    wants_zqcs.eq(0)
                )
            ]

        # Refresh FSM ------------------------------------------------------------------------------
        self.submodules.fsm = fsm = FSM()
        fsm.act("IDLE",
            If(settings.with_refresh,
                If(wants_refresh,
                    NextState("WAIT-BANK-MACHINES")
                )
            )
        )
        fsm.act("WAIT-BANK-MACHINES",
            cmd.valid.eq(1),
            If(cmd.ready,
                sequencer.start.eq(1),
                postponer.ack_i.eq(1),
                NextState("DO-REFRESH")
            )
        )
        if settings.timing.tZQCS is None:
            fsm.act("DO-REFRESH",
                cmd.valid.eq(1),
                If(sequencer.done,
                    cmd.valid.eq(0),
                    cmd.last.eq(1),
                    NextState("IDLE")
                )
            )
        else:
            fsm.act("DO-REFRESH",
                cmd.valid.eq(1),
                If(sequencer.done,
                    If(wants_zqcs,
                        zqcs_executer.start.eq(1),
                        NextState("DO-ZQCS")
                    ).Else(
                        cmd.valid.eq(0),
                        cmd.last.eq(1),
                        NextState("IDLE")
                    )
                )
            )
            fsm.act("DO-ZQCS",
                cmd.valid.eq(1),
                If(zqcs_executer.done,
                    cmd.valid.eq(0),
                    cmd.last.eq(1),
                    NextState("IDLE")
                )
            )
