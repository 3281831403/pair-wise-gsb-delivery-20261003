#
# This file is part of LiteDRAM.
#
# Copyright (c) 2015 Sebastien Bourdeauducq <sb@m-labs.hk>
# Copyright (c) 2016-2019 Florent Kermarrec <florent@enjoy-digital.fr>
# Copyright (c) 2018 John Sully <john@csquare.ca>
# SPDX-License-Identifier: BSD-2-Clause

"""LiteDRAM Multiplexer."""

import math
from functools import reduce
from operator import or_, and_

from migen import *
from migen.genlib.roundrobin import *
from migen.genlib.coding import Decoder

from litex.soc.interconnect import stream
from litex.soc.interconnect.csr import AutoCSR, CSRStorage, CSRField

from litedram.common import *
from litedram.core.bandwidth import Bandwidth

# _CommandChooser ----------------------------------------------------------------------------------

class _CommandChooser(Module):
    """Arbitrates between requests, filtering them based on their type

    Uses RoundRobin to choose current request, filters requests based on
    `want_*` signals.

    Parameters
    ----------
    requests : [Endpoint(cmd_request_rw_layout), ...]
        Request streams to consider for arbitration

    Attributes
    ----------
    want_reads : Signal, in
        Consider read requests
    want_writes : Signal, in
        Consider write requests
    want_cmds : Signal, in
        Consider command requests (without ACT)
    want_activates : Signal, in
        Also consider ACT commands
    cmd : Endpoint(cmd_request_rw_layout)
        Currently selected request stream (when ~cmd.valid, cas/ras/we are 0)
    """
    def __init__(self, requests):
        self.want_reads     = Signal()
        self.want_writes    = Signal()
        self.want_cmds      = Signal()
        self.want_activates = Signal()

        a  = len(requests[0].a)
        ba = len(requests[0].ba)

        # cas/ras/we are 0 when valid is inactive
        self.cmd = cmd = stream.Endpoint(cmd_request_rw_layout(a, ba))

        # # #

        n = len(requests)

        valids = Signal(n)
        for i, request in enumerate(requests):
            is_act_cmd = request.ras & ~request.cas & ~request.we
            command    = request.is_cmd   & self.want_cmds & (~is_act_cmd | self.want_activates)
            read       = request.is_read  & self.want_reads
            write      = request.is_write & self.want_writes
            self.comb += valids[i].eq(request.valid & (command | read | write))


        self.arbiter = arbiter = RoundRobin(n, SP_CE)
        self.submodules += arbiter
        choices = Array(valids[i] for i in range(n))
        self.comb += [
            arbiter.request.eq(valids),
            cmd.valid.eq(choices[arbiter.grant])
        ]

        for name in ["a", "ba", "is_read", "is_write", "is_cmd", "timed", "time_left"]:
            choices = Array(getattr(req, name) for req in requests)
            self.comb += getattr(cmd, name).eq(choices[arbiter.grant])

        for name in ["cas", "ras", "we"]:
            # we should only assert those signals when valid is 1
            choices = Array(getattr(req, name) for req in requests)
            self.comb += \
                If(cmd.valid,
                    getattr(cmd, name).eq(choices[arbiter.grant])
                )

        for i, request in enumerate(requests):
            self.comb += \
                If(cmd.valid & cmd.ready & (arbiter.grant == i),
                    request.ready.eq(1)
                )
        # Arbitrate if a command is being accepted or if the command is not valid to ensure a valid
        # command is selected when cmd.ready goes high.
        self.comb += arbiter.ce.eq(cmd.ready | ~cmd.valid)

    # helpers
    def accept(self):
        return self.cmd.valid & self.cmd.ready

    def activate(self):
        return self.cmd.ras & ~self.cmd.cas & ~self.cmd.we

    def write(self):
        return self.cmd.is_write

    def read(self):
        return self.cmd.is_read

# _Steerer -----------------------------------------------------------------------------------------

(STEER_NOP, STEER_CMD, STEER_REQ, STEER_REFRESH) = range(4)

class _Steerer(Module):
    """Connects selected request to DFI interface

    cas/ras/we/is_write/is_read are connected only when `cmd.valid & cmd.ready`.
    Rank bits are decoded and used to drive cs_n in multi-rank systems,
    STEER_REFRESH always enables all ranks.

    Parameters
    ----------
    commands : [Endpoint(cmd_request_rw_layout), ...]
        Command streams to choose from. Must be of len=4 in the order:
            NOP, CMD, REQ, REFRESH
        NOP can be of type Record(cmd_request_rw_layout) instead, so that it is
        always considered invalid (because of lack of the `valid` attribute).
    dfi : dfi.Interface
        DFI interface connected to PHY
    odt_hold : int or None
        None: ODT statically asserted on all the ranks. Otherwise (single rank): ODT asserted with
        each WRITE command and held for odt_hold DRAM clocks (ODTH8), deasserted otherwise.

    Attributes
    ----------
    sel : [Signal(max=len(commands)), ...], in
        Signals for selecting which request gets connected to the corresponding
        DFI phase. The signals should take one of the values from STEER_* to
        select given source.
    """
    def __init__(self, commands, dfi, odt_hold=None):
        ncmd = len(commands)
        nph  = len(dfi.phases)
        self.sel = [Signal(max=ncmd) for i in range(nph)]

        # # #

        def valid_and(cmd, attr):
            if not hasattr(cmd, "valid"):
                return 0
            else:
                return cmd.valid & cmd.ready & getattr(cmd, attr)

        for i, (phase, sel) in enumerate(zip(dfi.phases, self.sel)):
            nranks   = len(phase.cs_n)
            rankbits = log2_int(nranks)
            if hasattr(phase, "reset_n"):
                self.comb += phase.reset_n.eq(1)
            self.comb += phase.cke.eq(Replicate(Signal(reset=1), nranks))
            if hasattr(phase, "odt") and odt_hold is None:
                # FIXME: add dynamic drive for multi-rank (will be needed for high frequencies)
                self.comb += phase.odt.eq(Replicate(Signal(reset=1), nranks))
            # Bank and address registers are reset-less: at reset the command (cs_n, ras_n, cas_n,
            # we_n) is a NOP/deselect, so the DRAM/PHY does not use them.
            bank    = Signal(len(phase.bank),    reset_less=True)
            address = Signal(len(phase.address), reset_less=True)
            self.comb += [
                phase.bank.eq(bank),
                phase.address.eq(address),
            ]
            if rankbits:
                rank_decoder = Decoder(nranks)
                self.submodules += rank_decoder
                self.comb += rank_decoder.i.eq((Array(cmd.ba[-rankbits:] for cmd in commands)[sel]))
                if i == 0: # Select all ranks on refresh.
                    self.sync += If(sel == STEER_REFRESH, phase.cs_n.eq(0)).Else(phase.cs_n.eq(~rank_decoder.o))
                else:
                    self.sync += phase.cs_n.eq(~rank_decoder.o)
                self.sync += bank.eq(Array(cmd.ba[:-rankbits] for cmd in commands)[sel])
            else:
                self.sync += phase.cs_n.eq(0)
                self.sync += bank.eq(Array(cmd.ba[:] for cmd in commands)[sel])

            self.sync += [
                address.eq(Array(cmd.a for cmd in commands)[sel]),
                phase.cas_n.eq(~Array(valid_and(cmd, "cas") for cmd in commands)[sel]),
                phase.ras_n.eq(~Array(valid_and(cmd, "ras") for cmd in commands)[sel]),
                phase.we_n.eq(~Array(valid_and(cmd, "we") for cmd in commands)[sel])
            ]

            rddata_ens = Array(valid_and(cmd, "is_read") for cmd in commands)
            wrdata_ens = Array(valid_and(cmd, "is_write") for cmd in commands)
            self.sync += [
                phase.rddata_en.eq(rddata_ens[sel]),
                phase.wrdata_en.eq(wrdata_ens[sel])
            ]

        # Dynamic ODT ------------------------------------------------------------------------------
        # ODT asserted with each WRITE command (on its DFI phase, so with the command's latency
        # through the PHY) and held for odt_hold DRAM clocks, then deasserted: the DRAM applies
        # RTT_WR (or RTT_NOM) ODTLon = CWL-2 clocks later for the write burst and its termination
        # is off for the reads, as required when RTT_NOM/RTT_WR are enabled (the DRAM cannot
        # terminate and drive at the same time). The controller's WRITE to READ (tWTR) and READ
        # to WRITE (get_read_to_write_cycles) distances keep RTT off from before the READ preamble
        # to after the READ postamble.
        if hasattr(dfi.phases[0], "odt") and odt_hold is not None:
            assert len(dfi.phases[0].cs_n) == 1, "Dynamic ODT only supports nranks=1."
            # WRITE commands on the (registered) DFI phases.
            writes = [~p.cs_n & p.ras_n & ~p.cas_n & ~p.we_n for p in dfi.phases]
            # ODT DRAM clocks still to assert after the current sys_clk cycle.
            remaining = Signal(max=odt_hold + 1)
            for i, phase in enumerate(dfi.phases):
                odt = (remaining > i)
                for j in range(max(0, i - odt_hold + 1), i + 1):
                    odt = odt | writes[j]
                self.comb += phase.odt.eq(odt)
            # Next cycle: the longest of the current hold and of the holds started this cycle.
            candidates = [Mux(remaining > nph, remaining - nph, 0)]
            for j in range(nph):
                if j + odt_hold - nph > 0:
                    candidates.append(Mux(writes[j], j + odt_hold - nph, 0))
            remaining_next = candidates[0]
            for c in candidates[1:]:
                remaining_next = Mux(c > remaining_next, c, remaining_next)
            self.sync += remaining.eq(remaining_next)

# Read to Write turnaround -------------------------------------------------------------------------

def get_read_to_write_cycles(phy):
    """Minimum READ to WRITE command distance (sys_clk cycles) for the DRAM bus turnaround.

    The WRITE data, preceded by the DQS preamble that the PHYs drive one sys_clk cycle before it,
    must not reach the bus before the last READ data burst has left it: in DRAM clocks, READ to
    WRITE >= RL + BL/2 + 2 - WL (JEDEC) + nphases (PHY preamble), plus nphases - 1 for the worst
    alignment of the READ and WRITE phases. Memories without that model keep the PHY read latency.
    """
    if phy.memtype not in ["DDR2", "DDR3", "DDR4"]:
        return phy.read_latency
    nphases = phy.nphases
    rtw     = phy.cl + burst_lengths[phy.memtype]//2 + 2 - phy.cwl + nphases + (nphases - 1)
    return max(math.ceil(rtw/nphases), 1)

# Multiplexer --------------------------------------------------------------------------------------

class Multiplexer(Module, AutoCSR):
    """Multiplexes requests from BankMachines to DFI

    This module multiplexes requests from BankMachines (and Refresher) and
    connects them to DFI. Refresh commands are coordinated between the Refresher
    and BankMachines to ensure there are no conflicts. Enforces required timings
    between commands (some timings are enforced by BankMachines).

    Parameters
    ----------
    settings : ControllerSettings
        Controller settings (with .phy, .geom and .timing settings)
    bank_machines : [BankMachine, ...]
        Bank machines that generate command requests to the Multiplexer
    refresher : Refresher
        Generates REFRESH command requests
    dfi : dfi.Interface
        DFI connected to the PHY
    interface : LiteDRAMInterface
        Data interface connected directly to LiteDRAMCrossbar
    """
    def __init__(self,
            settings,
            bank_machines,
            refresher,
            dfi,
            interface):
        assert(settings.phy.nphases == len(dfi.phases))

        ras_allowed = Signal(reset=1)
        cas_allowed = Signal(reset=1)

        # Read/Write Cmd/Dat phases ----------------------------------------------------------------
        nphases = settings.phy.nphases
        rdphase = settings.phy.rdphase
        wrphase = settings.phy.wrphase
        if isinstance(rdphase, Signal):
            rdcmdphase = Signal.like(rdphase)
            self.comb += rdcmdphase.eq(rdphase - 1) # Implicit %nphases.
        else:
            rdcmdphase = (rdphase - 1)%nphases
        if isinstance(wrphase, Signal):
            wrcmdphase = Signal.like(wrphase)
            self.comb += wrcmdphase.eq(wrphase - 1) # Implicit %nphases.
        else:
            wrcmdphase = (wrphase - 1)%nphases

        # Command choosing -------------------------------------------------------------------------
        requests = [bm.cmd for bm in bank_machines]
        self.submodules.choose_cmd = choose_cmd = _CommandChooser(requests)
        self.submodules.choose_req = choose_req = _CommandChooser(requests)
        # RPC DRAM takes one Request Packet at a time (commands and data share DB): a single
        # command stream is used, as with 1 phase, and the commands are spaced (see tPPD below).
        rpc        = (settings.phy.memtype == "RPC")
        single_cmd = (settings.phy.nphases == 1) or rpc
        # Streaming (settings.read_streaming/write_streaming): consecutive reads/writes of the same
        # type are issued back to back in the slot the memory gives for it, instead of waiting tCCD.
        # RPC (Address Streaming): the slot is exactly 2 sys_clk (8 tCK) after the previous
        # read/write; the PHY sends the command as a Serial Packet and the data directly follow the
        # previous ones (see litedram.phy.rpc.basephy). A command that misses the slot waits for tCCD.
        stream_slot = Signal() # A read/write can be issued in this cycle whatever tCCD/tPPD.
        stream_hold = Signal() # No other command: they would end the stream.
        if single_cmd:
            # When only 1 phase, use choose_req for all requests
            choose_cmd = choose_req
            self.comb += choose_req.want_cmds.eq(~stream_hold)
            self.comb += choose_req.want_activates.eq(ras_allowed)

        # Command steering -------------------------------------------------------------------------
        nop = Record(cmd_request_layout(settings.geom.addressbits, len(requests[0].ba)))
        # nop must be 1st
        commands = [nop, choose_cmd.cmd, choose_req.cmd, refresher.cmd]
        odt_hold = None
        if getattr(settings, "with_dynamic_odt", False):
            if (settings.phy.memtype != "DDR3") or (settings.phy.nranks != 1):
                raise NotImplementedError("Dynamic ODT only supports DDR3 with nranks=1.")
            odt_hold = 6 # ODTH8: ODT high time with WRITE commands (BL8), in DRAM clocks.
        steerer = _Steerer(commands, dfi, odt_hold=odt_hold)
        self.submodules += steerer

        # tRRD timing (Row to Row delay) -----------------------------------------------------------
        self.submodules.trrdcon = trrdcon = tXXDController(settings.timing.tRRD)
        self.comb += trrdcon.valid.eq(choose_cmd.accept() & choose_cmd.activate())

        # tFAW timing (Four Activate Window) -------------------------------------------------------
        self.submodules.tfawcon = tfawcon = tFAWController(settings.timing.tFAW)
        self.comb += tfawcon.valid.eq(choose_cmd.accept() & choose_cmd.activate())

        # RAS control ------------------------------------------------------------------------------
        self.comb += ras_allowed.eq(trrdcon.ready & tfawcon.ready)

        # tCCD timing (Column to Column delay) -----------------------------------------------------
        self.submodules.tccdcon = tccdcon = tXXDController(settings.timing.tCCD)
        self.comb += tccdcon.valid.eq(choose_req.accept() & (choose_req.write() | choose_req.read()))

        # tPPD timing (Request Packet to Request Packet delay, RPC) -------------------------------
        # A Request Packet is followed by a Serial Packet of 8 tCK: the next Request Packet has to
        # come after it, whatever the phases of the two commands. After a read/write, tCCD (which
        # covers the latency, the burst and tBESL for RPC) applies to all the commands.
        if rpc:
            tppd = math.ceil((8 + nphases - 1)/nphases)
            self.submodules.tppdcon = tppdcon = tXXDController(tppd)
            self.comb += tppdcon.valid.eq(choose_req.accept())

        # CAS control ------------------------------------------------------------------------------
        if rpc:
            self.comb += cas_allowed.eq(tccdcon.ready & tppdcon.ready)
        else:
            self.comb += cas_allowed.eq(tccdcon.ready)

        # tWTR timing (Write to Read delay) --------------------------------------------------------
        write_latency = math.ceil(settings.phy.cwl / settings.phy.nphases)
        self.submodules.twtrcon = twtrcon = tXXDController(
            settings.timing.tWTR + write_latency +
            # tCCD must be added since tWTR begins after the transfer is complete
            (settings.timing.tCCD if settings.timing.tCCD is not None else 0))
        self.comb += twtrcon.valid.eq(choose_req.accept() & choose_req.write())

        # Read/write turnaround --------------------------------------------------------------------
        read_available = Signal()
        write_available = Signal()
        reads = [req.valid & req.is_read for req in requests]
        writes = [req.valid & req.is_write for req in requests]
        self.comb += [
            read_available.eq(reduce(or_, reads)),
            write_available.eq(reduce(or_, writes))
        ]

        # Bounded-service (deadline) requests ------------------------------------------------------
        # Each bank machine command stream can mark its current read/write with `timed` and a
        # remaining service budget `time_left` (in sys_clk cycles). The budget is latched when the
        # request first appears and counted down on every cycle it is still waiting: a request that
        # is issued leaves the stream, an untimed request (timed=0) is not tracked. A request whose
        # budget reaches 0 before it is issued expires: timed_expired is pulsed so software/tests
        # have a deterministic observation of an over-commitment, while the direction switch logic
        # below guarantees every request that can still be served meets its deadline.
        deadline_bits = getattr(settings, "deadline_bits", 0)
        self.timed_expired = Signal()
        # Per-direction minimum remaining budget over the timed requests currently waiting.
        self.read_time_left  = Signal(deadline_bits) if deadline_bits else Signal()
        self.write_time_left = Signal(deadline_bits) if deadline_bits else Signal()
        # A timed request of the given direction is about to miss its deadline if it is present and
        # its remaining budget cannot cover the direction switch that has to happen first.
        read_urgent  = Signal()
        write_urgent = Signal()
        if deadline_bits:
            read_budgets  = []
            write_budgets = []
            expired       = []
            for req in requests:
                # The budget is meaningful only while the request is present and marked timed.
                active = req.valid & req.timed & (req.is_read | req.is_write)
                # A request accepted on this cycle is being served: it must not be reported expired.
                waiting = active & ~req.ready
                budget = Signal(deadline_bits, reset_less=True)
                armed  = Signal()
                prev_budget = Signal(deadline_bits, reset_less=True)
                self.sync += [
                    If(~waiting,
                        armed.eq(0)
                    ).Else(
                        armed.eq(1),
                        If(~armed,
                            budget.eq(req.time_left)
                        ).Elif(budget != 0,
                            budget.eq(budget - 1)
                        )
                    ),
                    # Previous budget for the 1 -> 0 expiration edge (updated after budget).
                    prev_budget.eq(budget),
                ]
                # Combinatorial budget for the current cycle: the input budget on the cycle the
                # request first appears (before the register is loaded), the registered one after.
                cur_budget = Signal(deadline_bits)
                self.comb += cur_budget.eq(Mux(armed, budget, req.time_left))
                # Expires once, on the cycle the countdown first reaches zero (prev > 0, now 0).
                expired.append(armed & waiting & (budget == 0) & (prev_budget != 0))
                # Index 0 (request not of this direction) contributes the maximum so it does not
                # lower the minimum; index 1 contributes the request's own budget.
                read_budgets.append(Array([2**deadline_bits - 1, cur_budget])[req.is_read])
                write_budgets.append(Array([2**deadline_bits - 1, cur_budget])[req.is_write])

            def min_reduce(values):
                result = values[0]
                for value in values[1:]:
                    result = Mux(value < result, value, result)
                return result

            # Minimum over the requests of that direction only: requests of the other direction
            # contribute the maximum value, so they never lower the minimum.
            read_min  = min_reduce(read_budgets)
            write_min = min_reduce(write_budgets)
            timed_reads  = [req.valid & req.timed & req.is_read  for req in requests]
            timed_writes = [req.valid & req.timed & req.is_write for req in requests]
            any_timed_read  = reduce(or_, timed_reads)
            any_timed_write = reduce(or_, timed_writes)
            self.comb += [
                self.read_time_left.eq(read_min),
                self.write_time_left.eq(write_min),
                self.timed_expired.eq(reduce(or_, expired)),
            ]
            # Cycles needed to reach the other direction: the WRITE state is entered
            # get_read_to_write_cycles() after the last READ, the READ state after tWTR (+ write
            # latency + tCCD) after the last WRITE. From the cycle the switch starts, the opposite
            # request is accepted `distance + 1` cycles later (the switch cycle itself counts), so a
            # request whose remaining budget is at or below that can no longer be served in time and
            # the switch must start on this cycle; a budget strictly larger is always met.
            rtw_cycles = get_read_to_write_cycles(settings.phy)
            wtr_cycles = settings.timing.tWTR + write_latency + \
                (settings.timing.tCCD if settings.timing.tCCD is not None else 0)
            self.comb += [
                write_urgent.eq(any_timed_write & (write_min <= rtw_cycles + 1)),
                read_urgent.eq(any_timed_read & (read_min <= wtr_cycles + 1)),
            ]
        # When the deadline logic is disabled the signals stay at their reset value (0).

        # Streaming (RPC: Address Streaming) -------------------------------------------------------
        if rpc:
            # Defaults from the settings, changeable by software (ex: writes streamed only while
            # the software knows that full WORDs are written).
            self._streaming = CSRStorage(fields=[
                CSRField("reads",  size=1, reset=int(getattr(settings, "read_streaming",  True)),
                    description="Stream the reads."),
                CSRField("writes", size=1, reset=int(getattr(settings, "write_streaming", False)),
                    description="Stream the writes (RPC: full WORDs only)."),
            ], description="Streaming of consecutive reads/writes (RPC Address Streaming).")
            stream_reads  = self._streaming.fields.reads
            stream_writes = self._streaming.fields.writes
            # Read/write accepted in this cycle, without the chooser's valid (which depends on
            # want_cmds): request selected by the arbiter and of the type that is wanted.
            rw_requests = Array(
                req.valid & ((req.is_read & choose_req.want_reads) | (req.is_write & choose_req.want_writes))
                for req in requests)
            rw_accept   = Signal()
            rw_accept_d = Signal(2)
            last_write  = Signal()
            # A stream stays on its rank (each rank has its STB for the Serial Packets).
            rankbits  = log2_int(settings.phy.nranks)
            same_rank = Signal(reset=1)
            if rankbits:
                rank      = choose_req.arbiter.grant[-rankbits:] # One request per rank*bank.
                last_rank = Signal(rankbits)
                self.sync += If(rw_accept, last_rank.eq(rank))
                self.comb += same_rank.eq(rank == last_rank)
            self.comb += rw_accept.eq(rw_requests[choose_req.arbiter.grant] & (cas_allowed | stream_slot))
            self.sync += [
                rw_accept_d.eq(Cat(rw_accept, rw_accept_d[0])),
                If(rw_accept, last_write.eq(choose_req.want_writes)),
            ]
            stream_en = Signal()
            self.comb += [
                If(last_write,
                    stream_en.eq(stream_writes & choose_req.want_writes),
                ).Else(
                    stream_en.eq(stream_reads & choose_req.want_reads),
                ),
                stream_slot.eq(rw_accept_d[1] & stream_en & same_rank),
                # Between the read/write and its slot: only a read/write of the same type (from
                # registers only: the command paths of the bank machines are long enough).
                stream_hold.eq((rw_accept_d[0] | rw_accept_d[1]) & stream_en),
            ]

        # Anti Starvation --------------------------------------------------------------------------

        def anti_starvation(timeout):
            en = Signal()
            max_time = Signal()
            if timeout:
                t = timeout - 1
                # Start loaded with the window so max_time is only raised after `timeout` cycles in
                # the direction, not from the reset value 0 (which would trip the timeout at once).
                time = Signal(max=t+1, reset=t)
                self.comb += max_time.eq(time == 0)
                self.sync += If(~en,
                        time.eq(t)
                    ).Elif(~max_time,
                        time.eq(time - 1)
                    )
            else:
                self.comb += max_time.eq(0)
            return en, max_time

        read_time_en,   max_read_time = anti_starvation(settings.read_time)
        write_time_en, max_write_time = anti_starvation(settings.write_time)

        # Refresh ----------------------------------------------------------------------------------
        self.comb += [bm.refresh_req.eq(refresher.cmd.valid) for bm in bank_machines]
        go_to_refresh = Signal()
        bm_refresh_gnts = [bm.refresh_gnt for bm in bank_machines]
        self.comb += go_to_refresh.eq(reduce(and_, bm_refresh_gnts))
        if rpc:
            # The refresh sequence is a Request Packet too: wait for the last command/burst.
            go_to_refresh_d = go_to_refresh
            go_to_refresh   = Signal()
            self.comb += go_to_refresh.eq(go_to_refresh_d & cas_allowed)

        # Datapath ---------------------------------------------------------------------------------
        all_rddata = [p.rddata for p in dfi.phases]
        all_wrdata = [p.wrdata for p in dfi.phases]
        all_wrdata_mask = [p.wrdata_mask for p in dfi.phases]
        self.comb += [
            interface.rdata.eq(Cat(*all_rddata)),
            Cat(*all_wrdata).eq(interface.wdata),
            Cat(*all_wrdata_mask).eq(~interface.wdata_we)
        ]

        def steerer_sel(steerer, access):
            assert access in ["read", "write"]
            r = []
            for i in range(nphases):
                r.append(steerer.sel[i].eq(STEER_NOP))
                # With a single command stream on several phases, all the commands go on the
                # read/write phase.
                with_cmd_phase = (not single_cmd) or (nphases == 1)
                if access == "read":
                    r.append(If(i == rdphase,    steerer.sel[i].eq(STEER_REQ)))
                    if with_cmd_phase:
                        r.append(If(i == rdcmdphase, steerer.sel[i].eq(STEER_CMD)))
                if access == "write":
                    r.append(If(i == wrphase,    steerer.sel[i].eq(STEER_REQ)))
                    if with_cmd_phase:
                        r.append(If(i == wrcmdphase, steerer.sel[i].eq(STEER_CMD)))
            return r

        # Control FSM ------------------------------------------------------------------------------
        self.submodules.fsm = fsm = FSM()
        fsm.act("READ",
            read_time_en.eq(1),
            choose_req.want_reads.eq(1),
            If(single_cmd,
                choose_req.cmd.ready.eq((cas_allowed | stream_slot) & (~choose_req.activate() | ras_allowed))
            ).Else(
                choose_cmd.want_cmds.eq(1),
                choose_cmd.want_activates.eq(ras_allowed),
                choose_cmd.cmd.ready.eq(~choose_cmd.activate() | ras_allowed),
                choose_req.cmd.ready.eq(cas_allowed)
            ),
            steerer_sel(steerer, access="read"),
            If(write_available,
                # Leave the read group when reads run out, the read anti-starvation window elapses,
                # or a timed write can no longer absorb the read-to-write turnaround. Staying on
                # reads while only writes are pending is avoided, so a single direction never spins.
                If(~read_available | max_read_time | write_urgent,
                    NextState("RTW")
                )
            ),
            If(go_to_refresh,
                NextState("REFRESH")
            )
        )
        fsm.act("WRITE",
            write_time_en.eq(1),
            choose_req.want_writes.eq(1),
            If(single_cmd,
                choose_req.cmd.ready.eq((cas_allowed | stream_slot) & (~choose_req.activate() | ras_allowed))
            ).Else(
                choose_cmd.want_cmds.eq(1),
                choose_cmd.want_activates.eq(ras_allowed),
                choose_cmd.cmd.ready.eq(~choose_cmd.activate() | ras_allowed),
                choose_req.cmd.ready.eq(cas_allowed),
            ),
            steerer_sel(steerer, access="write"),
            If(read_available,
                # Symmetric to READ: switch on an empty write group, the write anti-starvation
                # window, or a timed read whose budget cannot cover the write-to-read turnaround.
                If(~write_available | max_write_time | read_urgent,
                    NextState("WTR")
                )
            ),
            If(go_to_refresh,
                NextState("REFRESH")
            )
        )
        fsm.act("REFRESH",
            steerer.sel[0].eq(STEER_REFRESH),
            refresher.cmd.ready.eq(1),
            If(refresher.cmd.last,
                # Resume in the direction of the pending requests: the refresh sequence (tRFC) is
                # longer than any read/write turnaround, so WRITE can be entered directly instead
                # of going through READ and the RTW delay.
                If(write_available & ~read_available,
                    NextState("WRITE")
                ).Else(
                    NextState("READ")
                )
            )
        )
        fsm.act("WTR",
            If(twtrcon.ready,
                NextState("READ")
            )
        )
        # WRITE is entered get_read_to_write_cycles() cycles after the last READ cycle.
        fsm.delayed_enter("RTW", "WRITE", get_read_to_write_cycles(settings.phy) - 1)

        if settings.with_bandwidth:
            data_width = settings.phy.dfi_databits*settings.phy.nphases
            self.submodules.bandwidth = Bandwidth(self.choose_req.cmd, data_width)
