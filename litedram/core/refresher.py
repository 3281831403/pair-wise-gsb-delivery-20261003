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

# Constants ----------------------------------------------------------------------------------------

# Maximum number of refreshes that can be postponed before the DRAM retention deadline is met.
REFRESH_POSTPONING_MAX = 8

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

    Sequence N refreshes to the DRAM.
    """
    def __init__(self, cmd, trp, trfc, postponing=1, batch_length=None):
        self.start = Signal()
        self.done  = Signal()
        self.refresh_done = Signal()

        # # #

        executer = RefreshExecuter(cmd, trp, trfc)
        self.submodules += executer
        self.executer = executer
        if batch_length is None:
            batch_length = postponing
        self.batch_length = batch_length

        # The counter starts empty: a batch is only armed by an explicit start.
        count = Signal(bits_for(postponing))
        self.sync += [
            If(self.start,
                count.eq(self.batch_length - 1)
            ).Elif(executer.done,
                If(count != 0,
                    count.eq(count - 1)
                )
            )
        ]
        self.comb += [
            executer.start.eq(self.start | (count != 0)),
            self.refresh_done.eq(executer.done),
        ]
        self.comb += self.done.eq(executer.done & (count == 0))

# RefreshDebtQueue ---------------------------------------------------------------------------------

class RefreshDebtQueue(Module):
    """Track refresh deadlines that are due but not yet completed.

    Each timer expiration pushes one record containing a monotonic identifier and its cycle.
    Completion of an actual refresh sequence pops the oldest record, so delayed intervals and
    short permission windows cannot overwrite earlier due items. The queue has the DRAM-supported
    maximum postponement capacity; an expiration arriving while it is full is rejected and latches
    the sticky ``overdue`` warning.
    """
    def __init__(self, capacity=REFRESH_POSTPONING_MAX):
        self.capacity = capacity

        self.due_i       = Signal()
        self.complete_i  = Signal()
        self.pending     = Signal(bits_for(capacity + 1))
        self.accepted    = Signal()
        self.dropped     = Signal()
        self.overdue     = Signal()

        self.cycle            = Signal(32)
        self.due_id           = Signal(32)
        self.due_cycle        = Signal(32)
        self.completed_id     = Signal(32)
        self.completed_cycle  = Signal(32)

        # # #

        due_ids     = Array(Signal(32) for _ in range(capacity))
        due_cycles  = Array(Signal(32) for _ in range(capacity))
        next_due_id = Signal(32, reset=1)
        head        = Signal(max=capacity)
        tail        = Signal(max=capacity)

        can_accept = (self.pending < capacity) | self.complete_i
        accept     = self.due_i & can_accept
        drop       = self.due_i & ~can_accept
        self.comb += [
            self.accepted.eq(accept),
            self.dropped.eq(drop),
        ]

        self.sync += [
            self.cycle.eq(self.cycle + 1),
            If(accept,
                due_ids[tail].eq(next_due_id),
                due_cycles[tail].eq(self.cycle),
                self.due_id.eq(next_due_id),
                self.due_cycle.eq(self.cycle),
                next_due_id.eq(next_due_id + 1),
                tail.eq(Mux(tail == capacity - 1, 0, tail + 1))
            ),
            If(self.complete_i,
                self.completed_id.eq(due_ids[head]),
                self.completed_cycle.eq(self.cycle),
                head.eq(Mux(head == capacity - 1, 0, head + 1))
            ),
            If(drop,
                self.overdue.eq(1)
            ),
            self.pending.eq(self.pending + accept - self.complete_i),
        ]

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

    Postpone N Refresh requests and generate a request when N is reached.
    """
    def __init__(self, postponing=1):
        self.req_i = Signal()
        self.req_o = Signal()

        # # #

        count = Signal(bits_for(postponing), reset=postponing-1)
        self.sync += [
            self.req_o.eq(0),
            If(self.req_i,
                count.eq(count - 1),
                If(count == 0,
                    count.eq(count.reset),
                    self.req_o.eq(1)
                )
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

    Every tREFI expiration is recorded as a due refresh in a small FIFO. Permission to run a
    sequence and completion of each refresh are counted separately. When permission is delayed, the
    FIFO keeps the individual due records in order; after recovery the Refresher runs the configured
    group and then drains any residual debt in groups no larger than ``postponing``. The queue holds
    at most ``REFRESH_POSTPONING_MAX`` due refreshes. A further expiration at that boundary is not
    silently merged or overwritten: it is counted as dropped and latches ``overdue`` while the already
    accepted debt is still serviced under the normal tRP/tRFC timing limits.

    """
    def __init__(self, settings, clk_freq, zqcs_freq=1e0, postponing=1):
        assert 1 <= postponing <= REFRESH_POSTPONING_MAX
        abits  = settings.geom.addressbits
        babits = settings.geom.bankbits + log2_int(settings.phy.nranks)
        self.cmd = cmd = stream.Endpoint(cmd_request_rw_layout(a=abits, ba=babits))

        # # #

        wants_refresh = Signal()
        wants_zqcs    = Signal()
        wait_active   = Signal()

        # The FSM is created before the accounting logic so that its entry pulse can latch the
        # batch size selected for the upcoming permission handshake.
        self.submodules.fsm = fsm = FSM()
        enter_wait = fsm.before_entering("WAIT-BANK-MACHINES")

        # Refresh Timer ----------------------------------------------------------------------------
        if settings.timing.tREFI < 100: # FIXME: Reduce Margin.
            raise ValueError("Clk/tREFI ratio is too low, please increase Clk frequency or disable Refresh.")
        timer = RefreshTimer(settings.timing.tREFI)
        self.submodules.timer = timer
        self.comb += timer.wait.eq(~timer.done)

        # Refresh Sequencer ------------------------------------------------------------------------
        self.batch_length = batch_length = Signal(
            bits_for(REFRESH_POSTPONING_MAX), reset=postponing)
        sequencer = RefreshSequencer(
            cmd, settings.timing.tRP, settings.timing.tRFC, postponing,
            batch_length=batch_length)
        self.submodules.sequencer = sequencer

        # Refresh Debt Queue -----------------------------------------------------------------------
        debt = RefreshDebtQueue(REFRESH_POSTPONING_MAX)
        self.submodules.debt = debt
        self.pending = debt.pending
        self.overdue = debt.overdue
        self.comb += [
            debt.due_i.eq(timer.done),
            debt.complete_i.eq(sequencer.refresh_done),
        ]

        # Refresh Accounting -----------------------------------------------------------------------
        # Independent monotonic records for due items, permission grants, issued REF commands and
        # completed refresh sequences. The 32-bit counters wrap like other hardware counters.
        self.due_count    = Signal(32)
        self.grant_count  = Signal(32)
        self.issued_count = Signal(32)
        self.done_count   = Signal(32)
        self.dropped_count = Signal(32)
        self.due_event    = Signal()
        self.grant_event  = Signal()
        self.done_event   = Signal()
        self.catchup_mode  = catchup_mode = Signal()

        grant_event       = wait_active & cmd.valid & cmd.ready
        refresh_cmd_event = cmd.valid & cmd.ready & cmd.cas & cmd.ras & ~cmd.we
        selected_batch    = Mux(
            catchup_mode,
            Mux(debt.pending >= postponing, postponing, debt.pending),
            postponing)
        self.comb += [
            self.due_event.eq(debt.accepted),
            self.grant_event.eq(grant_event),
            self.done_event.eq(sequencer.refresh_done),
        ]
        self.sync += [
            If(enter_wait,
                batch_length.eq(selected_batch)
            ),
            If(debt.accepted,
                self.due_count.eq(self.due_count + 1)
            ),
            If(debt.dropped,
                self.dropped_count.eq(self.dropped_count + 1)
            ),
            If(grant_event,
                self.grant_count.eq(self.grant_count + 1)
            ),
            If(refresh_cmd_event,
                self.issued_count.eq(self.issued_count + 1)
            ),
            If(sequencer.refresh_done,
                self.done_count.eq(self.done_count + 1)
            ),
            # At the final completion, pending still contains the record being completed. More
            # than one entry means an earlier permission stall left residual debt to drain.
            If(sequencer.done,
                catchup_mode.eq(debt.pending > 1)
            ),
        ]

        # Normal operation accumulates the configured number of tREFI records before one group.
        # A stalled permission window can leave residual debt after that group; catch-up mode drains
        # the FIFO in exact batches of at most ``postponing`` and then returns to normal grouping.
        group_request  = debt.pending >= postponing
        drain_request  = catchup_mode & (debt.pending != 0)
        self.comb += wants_refresh.eq(group_request | drain_request)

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

        # Refresh FSM (created above so accounting can observe its wait/grant boundary).
        fsm.act("IDLE",
            If(settings.with_refresh,
                If(wants_refresh,
                    NextState("WAIT-BANK-MACHINES")
                )
            )
        )
        fsm.act("WAIT-BANK-MACHINES",
            wait_active.eq(1),
            cmd.valid.eq(1),
            If(cmd.ready,
                sequencer.start.eq(1),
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
