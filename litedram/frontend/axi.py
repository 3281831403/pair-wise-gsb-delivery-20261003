#
# This file is part of LiteDRAM.
#
# Copyright (c) 2018-2022 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

"""
AXI frontend for LiteDRAM

Converts AXI ports to Native ports.

Features:
- Write/Read arbitration.
- Write/Read data buffers (configurable depth).
- Burst support (FIXED/INCR, WRAP optional).
- ID support (configurable width).
- Optional Read-Modify-Write support (When only full words can be written on the DRAM, ex with ECC).

Limitations:
- Responses are OKAY except SLVERR for a burst type not in the capabilities (WRAP when with_wrap
  is disabled); such a burst is drained without any native access.
- No reordering.
"""

from migen import *
from migen.genlib.record import *
from migen.genlib.roundrobin import *

from litex.soc.interconnect import stream
from litex.soc.interconnect.axi import *

# LiteDRAMAXIPort ----------------------------------------------------------------------------------

class LiteDRAMAXIPort(AXIInterface): pass

# LiteDRAMAXI2NativeW ------------------------------------------------------------------------------

class LiteDRAMAXI2NativeW(Module):
    def __init__(self, axi, port, buffer_depth, base_address, with_read_modify_write=False, with_wrap=True):
        assert base_address < 2**axi.address_width
        assert axi.data_width    == port.data_width
        self.cmd_request = Signal()
        self.cmd_grant   = Signal()

        # # #

        can_write = Signal()

        ashift = log2_int(port.data_width//8)

        # Write Data Input -------------------------------------------------------------------------
        # With Read-Modify-Write, the write data goes through one register stage that also flags
        # partial beats (strobes not all set): the RMW decision then starts from a register
        # instead of a wide strobe compare.
        axi_w     = axi.w
        w_partial = Signal()
        if with_read_modify_write:
            w_pipe = stream.Buffer(stream.EndpointDescription(
                axi.w.description.payload_layout + [("partial", 1)],
                axi.w.description.param_layout))
            self.submodules.w_pipe = w_pipe
            self.comb += [
                axi.w.connect(w_pipe.sink),
                w_pipe.sink.partial.eq(axi.w.strb != (2**len(axi.w.strb) - 1)),
            ]
            axi_w = w_pipe.source
            self.comb += w_partial.eq(axi_w.partial)

        # Burst to Beat ----------------------------------------------------------------------------
        aw        =  AXIStreamInterface(layout=ax_description(axi.address_width), id_width=axi.id_width)
        aw_buffer = stream.Buffer(aw.description)
        self.submodules += aw_buffer
        self.comb += axi.aw.connect(aw_buffer.sink)
        # With WRAP supported the converter is fed directly. When WRAP can be rejected, a gate
        # endpoint (aw_gate) is the converter's input: in normal mode it mirrors the buffer output,
        # and while a burst is rejected the FSM isolates the converter (no beats/native commands)
        # and drains the descriptor straight from the buffer, whose ready stays under a single driver.
        aw_gate = None
        if not with_wrap:
            aw_gate    = AXIStreamInterface(layout=ax_description(axi.address_width), id_width=axi.id_width)
            aw_conv_in = aw_gate
        else:
            aw_conv_in = aw_buffer.source
        # with_wrap: WRAP bursts (cache line fills/evictions of cached CPUs) cost ~90 LUTs per
        # converter; masters issuing only FIXED/INCR bursts (most DMA engines, Wishbone-to-AXI
        # bridges) can drop them.
        capabilities  = {BURST_FIXED, BURST_INCR} | ({BURST_WRAP} if with_wrap else set())
        aw_burst2beat = AXIBurst2Beat(aw_conv_in, aw, capabilities=capabilities)
        self.submodules.aw_burst2beat = aw_burst2beat

        # Unsupported Burst detection (a burst type not in the capabilities, i.e. WRAP when
        # with_wrap is disabled). The burst descriptor sits at the buffer output, one per AXI
        # burst, so it stays valid until consumed and can be sampled directly.
        aw_unsupported = Signal()
        if not with_wrap:
            self.comb += aw_unsupported.eq(aw_buffer.source.valid &
                                           (aw_buffer.source.burst == BURST_WRAP))

        # Write Buffer -----------------------------------------------------------------------------
        w = AXIStreamInterface(layout=w_description(axi.data_width), id_width=axi.id_width)
        w_buffer = stream.SyncFIFO(w.description, depth=buffer_depth, buffered=True)
        self.submodules.w_buffer = w_buffer

        # Write ID Buffer & Response ---------------------------------------------------------------
        id_buffer   = stream.SyncFIFO([("id", axi.id_width)], buffer_depth)
        resp_buffer = stream.SyncFIFO([("id", axi.id_width), ("resp", 2)], buffer_depth)
        self.submodules += id_buffer, resp_buffer
        # Response reservation: incremented when the last write command of a burst (or a rejected
        # burst's SLVERR response) is queued, decremented when B is acknowledged. Keeps room in
        # resp_buffer so responses are never dropped when BREADY is held low.
        resp_queue   = Signal()
        resp_dequeue = Signal()
        resp_level   = Signal(max=buffer_depth + 1)
        can_resp     = Signal()
        # Unsupported burst rejection FSM (only present when WRAP can be rejected). It owns the
        # aw stream, the write buffer output and the response buffer while draining a rejected
        # burst: the beats and the write data are discarded, no native command is issued and one
        # SLVERR response carrying the request's ID terminates the burst.
        wr_error_active = Signal()
        wr_error_drain  = Signal()
        wr_error_resp   = Signal()
        wr_error_accept = Signal()
        wr_error_id     = Signal(axi.id_width)
        if not with_wrap:
            wr_error_beat_count = Signal(8)
            wr_error_drained    = Signal(8)
            wr_error_fsm = FSM(reset_state="IDLE")
            self.submodules.wr_error_fsm = wr_error_fsm
            wr_error_fsm.act("IDLE",
                If(aw_unsupported,
                    # One-cycle pulse: consume just this burst's descriptor from the buffer.
                    wr_error_accept.eq(1),
                    NextValue(wr_error_id, aw_buffer.source.id),
                    # Number of write beats to discard (AWLEN + 1).
                    NextValue(wr_error_beat_count, aw_buffer.source.len + 1),
                    NextValue(wr_error_drained, 0),
                    NextState("DRAIN")
                )
            )
            wr_error_fsm.act("DRAIN",
                wr_error_active.eq(1),
                # Discard exactly this burst's write data straight out of the write buffer. The
                # count comes from the burst length (not WLAST), so a following burst's data that
                # is already buffered cannot terminate the drain early.
                wr_error_drain.eq(w_buffer.source.valid),
                w_buffer.source.ready.eq(1),
                If(w_buffer.source.valid & (wr_error_drained == wr_error_beat_count - 1),
                    NextState("RESPOND")
                )
            )
            wr_error_fsm.act("RESPOND",
                wr_error_active.eq(1),
                wr_error_resp.eq(1),
                NextState("IDLE")
            )
            self.sync += If(wr_error_active & w_buffer.source.valid,
                wr_error_drained.eq(wr_error_drained + 1)
            )
            # Gate wiring: in normal mode the buffer output is passed straight through to the
            # converter. While rejecting a burst, the converter input is held invalid (it produces
            # no beats) and the FSM drains the descriptor directly from the buffer.
            self.comb += [
                aw_gate.valid.eq(aw_buffer.source.valid & ~wr_error_active),
                aw_gate.first.eq(aw_buffer.source.first),
                aw_gate.last.eq(aw_buffer.source.last),
                aw_gate.addr.eq(aw_buffer.source.addr),
                aw_gate.id.eq(aw_buffer.source.id),
                aw_gate.burst.eq(aw_buffer.source.burst),
                aw_gate.len.eq(aw_buffer.source.len),
                aw_gate.size.eq(aw_buffer.source.size),
                # Only the single accept pulse drains the rejected descriptor; the converter owns
                # the handshake at all other times, so a following legal burst is never consumed.
                aw_buffer.source.ready.eq(Mux(wr_error_accept, 1, aw_gate.ready)),
            ]
        self.comb += [
            id_buffer.sink.valid.eq(aw.valid & aw.first & aw.ready & ~wr_error_active),
            id_buffer.sink.id.eq(aw.id),
            If(wr_error_resp,
                # Rejected burst: terminate it with a SLVERR response carrying its ID.
                resp_buffer.sink.valid.eq(can_resp),
                resp_buffer.sink.resp.eq(RESP_SLVERR),
                resp_buffer.sink.id.eq(wr_error_id),
            ).Elif(w_buffer.source.valid &
               w_buffer.source.last &
               w_buffer.source.ready,
                resp_buffer.sink.valid.eq(1),
                resp_buffer.sink.resp.eq(RESP_OKAY),
                resp_buffer.sink.id.eq(id_buffer.source.id),
                id_buffer.source.ready.eq(1)
            ),
            resp_buffer.source.connect(axi.b, omit={"id"}), # FIXME: Avoid manual id connection.
            axi.b.id.eq(resp_buffer.source.id),             # FIXME: Avoid manual id connection.
        ]

        # Write Buffer reservation ------------------------------------------------------------------
        # - Incremented when data cmd is send
        # - Decremented when data is read
        w_buffer_queue   = Signal()
        w_buffer_dequeue = Signal()
        w_buffer_level   = Signal(max=buffer_depth + 1)
        self.comb += [
            w_buffer_queue.eq(port.cmd.valid & port.cmd.ready & port.cmd.we),
            w_buffer_dequeue.eq(w_buffer.source.valid & w_buffer.source.ready & ~wr_error_active)
        ]
        self.sync += [
            If(w_buffer_queue,
                If(~w_buffer_dequeue, w_buffer_level.eq(w_buffer_level + 1))
            ).Elif(w_buffer_dequeue,
                w_buffer_level.eq(w_buffer_level - 1)
            )
        ]
        # Write data not yet claimed by a command (written to the buffer, no command sent yet), as
        # its own register: can_write is then a flop, not a compare of two counters, on the
        # command's path into the controller's arbitration.
        w_unclaimed     = Signal(max=buffer_depth + 1)
        w_buffer_accept = Signal()
        self.comb += w_buffer_accept.eq(w_buffer.sink.valid & w_buffer.sink.ready)
        self.sync += [
            # Rejected burst data is drained straight out of the buffer: release its reservation.
            If(wr_error_drain,
                w_unclaimed.eq(w_unclaimed - 1)
            ).Elif(w_buffer_accept & ~w_buffer_queue,
                w_unclaimed.eq(w_unclaimed + 1)
            ).Elif(~w_buffer_accept & w_buffer_queue,
                w_unclaimed.eq(w_unclaimed - 1)
            )
        ]
        self.comb += can_write.eq((w_unclaimed != 0) & ~wr_error_active)

        # Write Response reservation ---------------------------------------------------------------
        # - Incremented when the last write cmd of a burst is sent
        # - Decremented when the write response is acknowledged
        # Ensures resp_buffer always has room for the responses of the issued bursts, so responses
        # are never dropped when the master holds BREADY low.
        self.comb += [
            resp_queue.eq(
                (port.cmd.valid & port.cmd.ready & port.cmd.we & port.cmd.last) |
                (wr_error_resp & can_resp)),
            resp_dequeue.eq(axi.b.valid & axi.b.ready)
        ]
        self.sync += [
            If(resp_queue,
                If(~resp_dequeue, resp_level.eq(resp_level + 1))
            ).Elif(resp_dequeue,
                resp_level.eq(resp_level - 1)
            )
        ]
        self.comb += can_resp.eq(resp_level != buffer_depth)

        # Command ----------------------------------------------------------------------------------
        # Accept and send command to the controller only if:
        # - Address & Data request are *both* valid.
        # - Data buffer is not empty.
        # - Write response buffer has room for the response.
        # - The burst is not a rejected (unsupported) one.
        self.comb += [
            self.cmd_request.eq(aw.valid & can_write & can_resp & ~wr_error_active),
            If(self.cmd_request & self.cmd_grant,
                port.cmd.valid.eq(1),
                port.cmd.last.eq(aw.last),
                port.cmd.we.eq(1),
                port.cmd.addr.eq((aw.addr - base_address) >> ashift),
                If(port.cmd.ready,
                    aw.ready.eq(1),
                )
            )
        ]

        # Write Data -------------------------------------------------------------------------------
        axi_w_connect = Signal(reset=1)
        w_buffer_send = Signal()
        self.comb += [
            # Only send write data after a matching write command has been
            # accepted. This keeps delayed native wdata_ready pulses from
            # consuming data ahead of the command stream.
            # The command is in the controller one cycle before the controller can ask for its
            # data (its write data ready comes write_latency registers after the bank machine
            # issues the write), so the registered level is enough: no path from the command's
            # ready to the write data.
            w_buffer_send.eq(w_buffer_level != 0),
            # Payload always from axi_w (the RMW WRITE state overrides it); only the handshake is
            # gated, so the partial-strobe detection does not select the data path.
            axi_w.connect(w_buffer.sink, omit={"valid", "ready", "partial"}),
            If(axi_w_connect,
                w_buffer.sink.valid.eq(axi_w.valid),
                axi_w.ready.eq(w_buffer.sink.ready),
            ),
            If(wr_error_active,
                # Rejected burst: no native write, the FSM drains the buffer output.
                port.wdata.valid.eq(0),
            ).Else(
                port.wdata.valid.eq(w_buffer.source.valid & w_buffer_send),
                port.wdata.data.eq(w_buffer.source.data),
                port.wdata.we.eq(w_buffer.source.strb),
                w_buffer.source.ready.eq(port.wdata.ready & w_buffer_send),
            ),
        ]

        # Read-Modify-Write ------------------------------------------------------------------------
        if with_read_modify_write:
            # RMW Request/Grant signals.
            self.rmw_request = Signal()
            self.rmw_rgrant  = Signal()
            self.rmw_wgrant  = Signal()

            # # #

            rmw_data      = Signal(port.data_width, reset_less=True) # Set in MODIFY.
            rmw_mask      = Signal(port.data_width)
            rmw_cmd_done  = Signal()
            rmw_data_done = Signal()
            rmw_w_partial = Signal()

            # Detect partial write data.
            self.comb += rmw_w_partial.eq(axi_w.valid & w_partial)

            # Grant write when write buffer is empty.
            self.comb += self.rmw_wgrant.eq(~w_buffer_queue & (w_buffer_level == 0))

            # Prevent new write on Read-Modify-Write request.
            self.comb += If(self.rmw_request,
                can_write.eq(0)
            )

            # Disconnect regular Datapath on partial data and on a Read-Modify-Write cycle (partial
            # data must wait for its address and never be buffered/written with partial strobes).
            # While rejecting an unsupported burst, keep the RMW input pipe flowing into the write
            # buffer so the rejected burst's data can be drained like the non-RMW path.
            self.comb += If((rmw_w_partial | self.rmw_request) & ~wr_error_active,
                axi_w_connect.eq(0),
            )

            # Read-Modify-Write FSM.
            self.submodules.rmw_fsm = rmw_fsm = FSM(reset_state="IDLE")
            rmw_fsm.act("IDLE",
                # Clear RMW Cmd/Data done signals.
                NextValue(rmw_cmd_done,  0),
                NextValue(rmw_data_done, 0),
                # Detect partial data and initiate a RMW access once:
                # - Its address is valid.
                # - Previous data has been written, so the address is the one of the partial data
                #   (AXI allows write data to be presented before its address).
                # - Write response buffer has room for the response.
                If(rmw_w_partial & aw.valid & (w_buffer.level == 0) & can_resp,
                    # Before issuing the RMW sequence, we must ensure that all pending writes/reads
                    # access have been done, so issue a request and wait for grant.
                    self.rmw_request.eq(1),
                    If(self.rmw_rgrant & self.rmw_wgrant,
                        NextState("READ")
                    )
                )
            )
            rmw_fsm.act("READ",
                self.rmw_request.eq(1),
                # Issue Read Cmd. Last, even in a burst: MODIFY waits for this read's data and no other
                # command follows it, an up-converter must not wait for more words to gather.
                port.cmd.valid.eq(1),
                port.cmd.last.eq(1),
                port.cmd.we.eq(0),
                port.cmd.addr.eq((aw.addr - base_address) >> ashift),
                If(port.cmd.ready,
                    NextState("MODIFY")
                )
            )
            rmw_fsm.act("MODIFY",
                self.rmw_request.eq(1),
                # Generate mask.
                *[rmw_mask[8*i:8*(i+1)].eq(Replicate(axi_w.strb[i], 8)) for i in range(port.data_width//8)],
                # Receive Read Data and modify it.
                port.rdata.ready.eq(1),
                If(port.rdata.valid,
                    # Keep previous unmasked data and replace masked data with new ones.
                    NextValue(rmw_data, (port.rdata.data & ~rmw_mask) | (axi_w.data & rmw_mask)),
                    NextState("WRITE")
                )
            )
            rmw_fsm.act("WRITE",
                self.rmw_request.eq(1),
                # Isssue Write Cmd.
                port.cmd.valid.eq(~rmw_cmd_done),
                port.cmd.last.eq(aw.last),
                port.cmd.we.eq(1),
                port.cmd.addr.eq((aw.addr - base_address) >> ashift),
                If(port.cmd.valid & port.cmd.ready,
                    aw.ready.eq(1),
                    NextValue(rmw_cmd_done, 1)
                ),
                # Issue Write Data.
                w_buffer.sink.valid.eq(~rmw_data_done),
                w_buffer.sink.last.eq(axi_w.last),
                w_buffer.sink.data.eq(rmw_data),
                w_buffer.sink.strb.eq(2**len(w_buffer.sink.strb) - 1),
                If(w_buffer.sink.valid & w_buffer.sink.ready,
                    axi_w.ready.eq(1),
                    NextValue(rmw_data_done, 1)
                ),
                # Return to Idle when both Cmd/Data are done.
                If((port.cmd.ready | rmw_cmd_done) & (w_buffer.sink.ready | rmw_data_done),
                    NextState("IDLE")
                )
            )

# LiteDRAMAXI2NativeR ------------------------------------------------------------------------------

class LiteDRAMAXI2NativeR(Module):
    def __init__(self, axi, port, buffer_depth, base_address, with_read_modify_write=False, with_wrap=True):
        assert base_address < 2**axi.address_width
        assert axi.data_width    == port.data_width
        self.cmd_request = Signal()
        self.cmd_grant   = Signal()

        # # #

        can_read = Signal()

        ashift = log2_int(port.data_width//8)

        # Burst to Beat ----------------------------------------------------------------------------
        ar        =  AXIStreamInterface(layout=ax_description(axi.address_width), id_width=axi.id_width)
        ar_buffer = stream.Buffer(ar.description)
        self.submodules += ar_buffer
        self.comb += axi.ar.connect(ar_buffer.sink)
        # Gate mirroring the write path: when WRAP can be rejected a gate endpoint is the
        # converter's input, isolated while a burst is rejected so no beats/native reads are made.
        ar_gate = None
        if not with_wrap:
            ar_gate    = AXIStreamInterface(layout=ax_description(axi.address_width), id_width=axi.id_width)
            ar_conv_in = ar_gate
        else:
            ar_conv_in = ar_buffer.source
        # with_wrap: see LiteDRAMAXI2NativeW.
        capabilities  = {BURST_FIXED, BURST_INCR} | ({BURST_WRAP} if with_wrap else set())
        ar_burst2beat = AXIBurst2Beat(ar_conv_in, ar, capabilities=capabilities)
        self.submodules.ar_burst2beat = ar_burst2beat

        # Unsupported Burst rejection ----------------------------------------------------------------
        # A burst whose type is not in the capabilities (WRAP when with_wrap is disabled) must not
        # reach the native port. Its beats are drained without issuing any native read, and the
        # burst is completed on the R channel with len+1 SLVERR beats carrying the request's ID, the
        # last one asserting RLAST. Pending normal reads ahead of it stay valid and keep their order.
        ar_unsupported = Signal()
        rd_error_active = Signal()
        rd_error_fifo   = None
        if not with_wrap:
            self.comb += ar_unsupported.eq(ar_buffer.source.valid &
                                           (ar_buffer.source.burst == BURST_WRAP))
            # Error response queue: one entry per rejected burst (id + beat count).
            rd_error_fifo = stream.SyncFIFO(
                [("id", axi.id_width), ("count", 8)], buffer_depth)
            self.submodules.rd_error_fifo = rd_error_fifo

            # Capture a rejected burst: drain its descriptor straight from the buffer and queue one
            # error descriptor (id + number of beats) for the R channel emitter below.
            rd_error_fsm = FSM(reset_state="IDLE")
            self.submodules.rd_error_fsm = rd_error_fsm
            rd_error_fsm.act("IDLE",
                If(ar_unsupported,
                    NextState("DRAIN")
                )
            )
            rd_error_fsm.act("DRAIN",
                rd_error_active.eq(1),
                rd_error_fifo.sink.valid.eq(ar_buffer.source.valid),
                rd_error_fifo.sink.id.eq(ar_buffer.source.id),
                rd_error_fifo.sink.count.eq(ar_buffer.source.len + 1),
                If(rd_error_fifo.sink.valid & rd_error_fifo.sink.ready,
                    NextState("IDLE")
                )
            )
            # Gate wiring: transparent in normal mode; the FSM owns the buffer handshake while
            # rejecting and isolates the converter.
            self.comb += [
                ar_gate.valid.eq(ar_buffer.source.valid & ~rd_error_active),
                ar_gate.first.eq(ar_buffer.source.first),
                ar_gate.last.eq(ar_buffer.source.last),
                ar_gate.addr.eq(ar_buffer.source.addr),
                ar_gate.id.eq(ar_buffer.source.id),
                ar_gate.burst.eq(ar_buffer.source.burst),
                ar_gate.len.eq(ar_buffer.source.len),
                ar_gate.size.eq(ar_buffer.source.size),
                ar_buffer.source.ready.eq(Mux(rd_error_active, rd_error_fifo.sink.ready,
                                               ar_gate.ready)),
            ]
        else:
            # No rejection path: keep the normal datapath unconditionally active.
            self.comb += rd_error_active.eq(0)

        # Read buffer ------------------------------------------------------------------------------
        r = AXIStreamInterface(layout=r_description(axi.data_width), id_width=axi.id_width)
        r_buffer = stream.SyncFIFO(r.description, depth=buffer_depth, buffered=True)
        self.submodules.r_buffer = r_buffer

        # Read Buffer reservation ------------------------------------------------------------------
        # - Incremented when data is planned to be queued
        # - Decremented when data is dequeued
        r_buffer_queue   = Signal()
        r_buffer_dequeue = Signal()
        r_buffer_level   = Signal(max=buffer_depth + 1)
        self.comb += [
            r_buffer_queue.eq(port.cmd.valid & port.cmd.ready & ~port.cmd.we & ~rd_error_active),
            r_buffer_dequeue.eq(r_buffer.source.valid & r_buffer.source.ready)
        ]
        self.sync += [
            If(r_buffer_queue,
                If(~r_buffer_dequeue, r_buffer_level.eq(r_buffer_level + 1))
            ).Elif(r_buffer_dequeue,
                r_buffer_level.eq(r_buffer_level - 1)
            )
        ]
        self.comb += can_read.eq(r_buffer_level != buffer_depth)

        # Read ID Buffer ---------------------------------------------------------------------------
        id_buffer = stream.SyncFIFO([("id", axi.id_width)], buffer_depth)
        self.submodules += id_buffer
        self.comb += [
            id_buffer.sink.valid.eq(ar.valid & ar.ready & ~rd_error_active),
            id_buffer.sink.last.eq(ar.last),
            id_buffer.sink.id.eq(ar.id),
        ]

        # Command ----------------------------------------------------------------------------------
        self.comb += [
            self.cmd_request.eq(ar.valid & can_read & ~rd_error_active),
            If(self.cmd_request & self.cmd_grant,
                port.cmd.valid.eq(1),
                port.cmd.last.eq(ar.last),
                port.cmd.we.eq(0),
                port.cmd.addr.eq((ar.addr - base_address) >> ashift),
                If(port.cmd.ready,
                    ar.ready.eq(1),
                )
            )
        ]

        # Read data --------------------------------------------------------------------------------
        if not with_wrap:
            # Emit each rejected burst's len+1 SLVERR beats on the R channel. The descriptor stays at
            # the FIFO head for the whole burst; the counter runs from len down to 0 and the final
            # beat asserts RLAST and pops the descriptor.
            rd_emit_fsm  = FSM(reset_state="IDLE")
            self.submodules.rd_emit_fsm = rd_emit_fsm
            rd_error_count = Signal(8)
            rd_error_valid = Signal()
            rd_error_last  = Signal()
            rd_error_tick  = Signal()
            self.comb += rd_error_tick.eq(rd_error_valid & axi.r.valid & axi.r.ready)
            rd_emit_fsm.act("IDLE",
                If(rd_error_fifo.source.valid,
                    NextValue(rd_error_count, rd_error_fifo.source.count - 1),
                    NextState("EMIT")
                )
            )
            rd_emit_fsm.act("EMIT",
                rd_error_valid.eq(1),
                rd_error_last.eq(rd_error_count == 0),
                # Pop the descriptor once the final beat is acknowledged.
                rd_error_fifo.source.ready.eq(rd_error_tick & (rd_error_count == 0)),
                If(rd_error_tick,
                    If(rd_error_count == 0,
                        NextState("IDLE")
                    ).Else(
                        NextValue(rd_error_count, rd_error_count - 1)
                    )
                )
            )
            self.comb += [
                # Normal reads feed the buffer; rejected bursts never touch the native port.
                port.rdata.connect(r_buffer.sink, omit={"bank"}),

                # R channel mux: error responses take the channel while an error descriptor is at the
                # head, otherwise the buffered normal read data flows unchanged and in order.
                If(rd_error_valid,
                    axi.r.valid.eq(1),
                    axi.r.last.eq(rd_error_last),
                    axi.r.id.eq(rd_error_fifo.source.id),
                    axi.r.resp.eq(RESP_SLVERR),
                    axi.r.data.eq(2**len(axi.r.data) - 1),
                    r_buffer.source.ready.eq(0),
                ).Else(
                    r_buffer.source.connect(axi.r, omit={"id", "last"}),
                    axi.r.last.eq(id_buffer.source.last),
                    axi.r.id.eq(id_buffer.source.id),
                    id_buffer.source.ready.eq(axi.r.valid & axi.r.ready),
                )
            ]
        else:
            self.comb += [
                port.rdata.connect(r_buffer.sink, omit={"bank"}),
                r_buffer.source.connect(axi.r, omit={"id", "last"}),
                axi.r.last.eq(id_buffer.source.last),
                axi.r.id.eq(id_buffer.source.id),
                id_buffer.source.ready.eq(axi.r.valid & axi.r.ready),
                axi.r.resp.eq(RESP_OKAY)
            ]

        # Read-Modify-Write ------------------------------------------------------------------------
        if with_read_modify_write:
            # RMW Request/Grant signals.
            self.rmw_request = Signal()
            self.rmw_rgrant  = Signal()

            # # #

            # Grant read when read buffer is empty.
            self.comb += self.rmw_rgrant.eq(~r_buffer_queue & (r_buffer_level == 0))

            # Prevent new read on Read-Modify-Write request.
            self.comb += If(self.rmw_request,
                r_buffer_queue.eq(0),
                can_read.eq(0)
            )

            # Disconnect regular Datapath on a Read-Modify-Write cycle.
            self.comb += If(self.rmw_request & self.rmw_rgrant,
                port.rdata.ready.eq(1),
                r_buffer.sink.valid.eq(0)
            )

# LiteDRAMAXI2Native -------------------------------------------------------------------------------

class LiteDRAMAXI2Native(Module):
    def __init__(self, axi, port, w_buffer_depth=16, r_buffer_depth=16, base_address=0x00000000, with_read_modify_write=False, with_wrap=True):

        # # #

        # Write path -------------------------------------------------------------------------------
        self.submodules.write = LiteDRAMAXI2NativeW(axi, port, w_buffer_depth, base_address, with_read_modify_write, with_wrap)

        # Read path --------------------------------------------------------------------------------
        self.submodules.read = LiteDRAMAXI2NativeR(axi, port, r_buffer_depth, base_address, with_read_modify_write, with_wrap)

        # Write / Read arbitration -----------------------------------------------------------------
        arbiter = RoundRobin(2, SP_CE)
        self.submodules += arbiter
        self.comb += arbiter.ce.eq(~port.cmd.valid | (port.cmd.ready & port.cmd.last))
        for i, master in enumerate([self.write, self.read]):
            self.comb += arbiter.request[i].eq(master.cmd_request)
            self.comb += master.cmd_grant.eq(arbiter.grant == i)

        # Read-Modify-Write ------------------------------------------------------------------------
        if with_read_modify_write:
            self.comb += [
                # Connect RMW-Request/Grant between Write and Read paths.
                self.read.rmw_request.eq(self.write.rmw_request),
                self.write.rmw_rgrant.eq(self.read.rmw_rgrant),
            ]
