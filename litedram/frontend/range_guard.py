#
# This file is part of LiteDRAM.
#
# Copyright (c) 2026 LiteDRAM contributors
# SPDX-License-Identifier: BSD-2-Clause

"""Range-checked DDR transaction guard with per-item receipts.

The guard sits in front of a DDR-facing beat port and enforces a *provided*
legal mapping window ``[range_base, range_end)``.  Unlike a power-of-two
decode mask, ``range_end`` is an arbitrary exclusive boundary: the legal
interval does not have to be aligned to (or sized as) a power of two.

Every transfer item is described by a start address and a beat count.  Its
truly reachable interval is ``[addr, addr + length * address_stride)``.  The
guard classifies the item deterministically at request acceptance, before the
data phase:

* ``CODE_OK``       - the whole reachable interval is inside the window;
* ``CODE_PARTIAL``  - only the overlapping prefix/range is valid (``partial``
                      policy; the in-range beats are forwarded, the rest is
                      absorbed and byte-masked at the boundary);
* ``CODE_REJECTED`` - the item is not accepted (``reject`` policy for any
                      non-contained item, or no overlap under ``partial``).

The verdict is pushed into a fixed-depth, tagged status record queue one
cycle after the request handshake (within the required two cycles).  Records
carry the item id, the requested/reachable endpoints and the accepted beat
count, so an out-of-range transaction stays observable even when a later
legal write happens to contain the same data as the old memory contents.

The queue storage is a fixed register file: waiting for the reader does not
allocate records and the record size never grows with the dwell time.  Each
item gets exactly one record and responses are ordered by item id, so a
rejected item can never terminate or mis-route a later independent access.

The external address ports keep ``address_width`` bits and the normal
address mapping; only internal endpoint arithmetic is widened.  All state is
clocked and every combinational output is fully assigned, so the generated
circuit contains no latches.
"""

from functools import reduce
from operator import add

from migen import *


# Verdict codes written into status records.
CODE_OK       = 0  # Fully contained in the legal window.
CODE_PARTIAL  = 1  # Partially overlapping; only accepted beats are valid.
CODE_REJECTED = 2  # Not accepted; no downstream access for the item.

# Reason mask bits (record ``reason``).
REASON_HEAD_BELOW = 1 << 0  # Start address is below range_base.
REASON_TAIL_ABOVE = 1 << 1  # Reachable end is above range_end (the tail case).

POLICY_REJECT  = "reject"   # Any non-fully-contained item is rejected wholesale.
POLICY_PARTIAL = "partial"  # Forward the overlapping part, report PARTIAL.


def _wrap_increment(signal, modulo):
    """Increment ``signal`` modulo ``modulo`` (works for non power-of-two)."""
    if modulo == 2 ** len(signal):
        return signal.eq(signal + 1)
    return If(signal == modulo - 1,
        signal.eq(0)
    ).Else(
        signal.eq(signal + 1)
    )


class RangeGuard(Module):
    """Range check + deterministic receipts + bounded item status records.

    Parameters
    ----------
    address_width : int
        Width of the legacy physical address ports (preserved unchanged).
    data_width : int
        Beat data width in bits (multiple of 8).
    range_base, range_end : int
        Legal mapping window in address units (same units as ``req.addr`` and
        ``address_stride``).  ``range_end`` is exclusive and may be arbitrary.
    range_size : int, optional
        Alternative to ``range_end``: ``range_end = range_base + range_size``.
    address_stride : int
        Address increment between consecutive beats.  Use ``1`` for a
        word-addressed NativePort-style bus, or ``data_width // 8`` for a
        byte-addressed bus whose beat is one data word.
    max_length : int
        Maximum number of beats per item (sets the length field width and the
        combinational overlap evaluation bound).
    status_depth : int
        Number of retained status records (fixed storage, must be >= 1).
    id_width : int
        Width of the monotonic item id.
    counter_width : int
        Width of the aggregate event counters.
    policy : str
        ``POLICY_REJECT`` (default) or ``POLICY_PARTIAL``.
    """

    def __init__(self,
                 address_width=32,
                 data_width=32,
                 range_base=0,
                 range_end=None,
                 range_size=None,
                 address_stride=1,
                 max_length=32,
                 status_depth=8,
                 id_width=16,
                 counter_width=32,
                 policy=POLICY_REJECT):
        assert data_width % 8 == 0
        assert address_stride >= 1
        assert max_length >= 1
        assert status_depth >= 1
        assert policy in (POLICY_REJECT, POLICY_PARTIAL)
        if range_end is None:
            if range_size is None:
                range_end = range_base + (1 << address_width)
            else:
                range_end = range_base + range_size
        assert range_end > range_base

        self.address_width  = address_width
        self.data_width     = data_width
        self.address_stride = address_stride
        self.max_length     = max_length
        self.status_depth   = status_depth
        self.policy         = policy

        byte_lanes   = data_width // 8
        length_width = bits_for(max_length)
        queue_width  = bits_for(status_depth - 1) if status_depth > 1 else 1
        # Wide internal endpoint arithmetic; external ports stay address_width.
        ext_width    = address_width + bits_for(max_length * address_stride) + 1

        # Public configuration/status of the provided legal mapping.
        self.range_base = Signal(ext_width, reset=range_base)
        self.range_end  = Signal(ext_width, reset=range_end)

        # Upstream transfer-item request (one handshake per item).
        self.req = req = Record([
            ("valid",  1,            DIR_M_TO_S),
            ("ready",  1,            DIR_S_TO_M),
            ("we",     1,            DIR_M_TO_S),  # 1: write, 0: read
            ("addr",   address_width, DIR_M_TO_S),
            ("length", length_width, DIR_M_TO_S),  # beat count (>= 1)
        ])

        # Upstream write data beats.
        self.wdata = wdata = Record([
            ("valid", 1,            DIR_M_TO_S),
            ("ready", 1,            DIR_S_TO_M),
            ("data",  data_width,    DIR_M_TO_S),
            ("we",    byte_lanes,   DIR_M_TO_S),  # per-byte write enables
        ])

        # Upstream read data beats (guard -> reader).  A zero word is a valid
        # result: presence is signalled by ``valid``, never by the data value.
        self.rdata = rdata = Record([
            ("valid", 1,         DIR_S_TO_M),
            ("ready", 1,         DIR_M_TO_S),
            ("data",  data_width, DIR_S_TO_M),
        ])

        # Downstream DDR-facing beat command channel (one handshake per beat).
        self.mem_cmd = mem_cmd = Record([
            ("valid", 1,            DIR_M_TO_S),
            ("ready", 1,            DIR_S_TO_M),
            ("we",    1,            DIR_M_TO_S),
            ("addr",  address_width, DIR_M_TO_S),  # unchanged physical width/map
            ("data",  data_width,    DIR_M_TO_S),
            ("be",    byte_lanes,   DIR_M_TO_S),
        ])

        # Downstream read responses.
        self.mem_rdata = mem_rdata = Record([
            ("valid", 1,         DIR_S_TO_M),
            ("ready", 1,         DIR_M_TO_S),
            ("data",  data_width, DIR_S_TO_M),
        ])

        # Public status/result reader: head record of the fixed tagged queue.
        self.status = status = Record([
            ("valid",    1,          DIR_S_TO_M),  # record available (!empty)
            ("ready",    1,          DIR_M_TO_S),  # pop the head record
            ("id",       id_width,   DIR_S_TO_M),
            ("code",     2,          DIR_S_TO_M),
            ("reason",   2,          DIR_S_TO_M),
            ("we",       1,          DIR_S_TO_M),
            ("addr",     address_width, DIR_S_TO_M),
            ("reach_end", ext_width,  DIR_S_TO_M),
            ("base",     ext_width,  DIR_S_TO_M),
            ("limit",    ext_width,  DIR_S_TO_M),
            ("total",    length_width, DIR_S_TO_M),
            ("accepted", length_width, DIR_S_TO_M),
            ("complete", 1,          DIR_S_TO_M),  # data phase finished
            ("value",    data_width, DIR_S_TO_M),  # last result/write word
        ])

        # Aggregate, fixed-width observability counters (data readback cannot
        # prove an OOB event when values coincide; these can).
        self.cnt_items     = Signal(counter_width)
        self.cnt_ok        = Signal(counter_width)
        self.cnt_partial   = Signal(counter_width)
        self.cnt_rejected  = Signal(counter_width)
        self.status_count  = Signal(max=status_depth + 1)
        self.status_empty  = Signal()

        # ------------------------------------------------------------------
        # Verdict combinational classification of the requested item.
        # ------------------------------------------------------------------
        req_start = Signal(ext_width)
        req_span  = Signal(ext_width)
        req_end   = Signal(ext_width)
        self.comb += [
            req_start.eq(req.addr),
            req_span.eq(req.length * address_stride),
            req_end.eq(req_start + req_span),
        ]

        fully_inside = Signal()
        overlaps     = Signal()
        reason_mask  = Signal(2)
        self.comb += [
            fully_inside.eq((req_start >= self.range_base) &
                            (req_end   <= self.range_end)),
            overlaps.eq((req_start <  self.range_end) &
                        (req_end   >  self.range_base)),
            reason_mask.eq(Cat(
                (req_start < self.range_base),   # bit 0: head below base
                (req_end   > self.range_end))),  # bit 1: tail above limit
        ]

        # Number of beats touching the window (combinational bound over the
        # maximum supported burst length; no variable-index division).
        overlap_terms = []
        for beat in range(max_length):
            beat_start = req_start + beat * address_stride
            beat_present = req.length > beat
            beat_touches = (beat_start < self.range_end) & \
                           (beat_start + address_stride > self.range_base)
            overlap_terms.append(beat_present & beat_touches)
        accepted_beats = Signal(length_width)
        self.comb += accepted_beats.eq(reduce(add, overlap_terms))

        verdict_code     = Signal(2)
        verdict_accepted = Signal(length_width)
        if policy == POLICY_REJECT:
            self.comb += [
                If(fully_inside,
                    verdict_code.eq(CODE_OK),
                    verdict_accepted.eq(req.length)
                ).Else(
                    verdict_code.eq(CODE_REJECTED),
                    verdict_accepted.eq(0)
                )
            ]
        else:
            self.comb += [
                If(fully_inside,
                    verdict_code.eq(CODE_OK),
                    verdict_accepted.eq(req.length)
                ).Elif(overlaps,
                    verdict_code.eq(CODE_PARTIAL),
                    verdict_accepted.eq(accepted_beats)
                ).Else(
                    verdict_code.eq(CODE_REJECTED),
                    verdict_accepted.eq(0)
                )
            ]

        # ------------------------------------------------------------------
        # Fixed-depth tagged status record store (register file, no growth).
        # ------------------------------------------------------------------
        q_id       = Array([Signal(id_width)          for _ in range(status_depth)])
        q_code     = Array([Signal(2)                 for _ in range(status_depth)])
        q_reason   = Array([Signal(2)                 for _ in range(status_depth)])
        q_we       = Array([Signal()                   for _ in range(status_depth)])
        q_addr     = Array([Signal(address_width)      for _ in range(status_depth)])
        q_end      = Array([Signal(ext_width)          for _ in range(status_depth)])
        q_total    = Array([Signal(length_width)      for _ in range(status_depth)])
        q_accepted  = Array([Signal(length_width)      for _ in range(status_depth)])
        q_complete = Array([Signal()                   for _ in range(status_depth)])
        q_value    = Array([Signal(data_width)        for _ in range(status_depth)])
        # Exposed for inspection/tests; the store itself is the fixed queue.
        self.q_id = q_id
        self.q_code = q_code
        self.q_accepted = q_accepted

        q_head = Signal(queue_width)
        q_tail = Signal(queue_width)
        id_cnt = Signal(id_width)

        pop        = status.valid & status.ready
        req_accept = req.valid & req.ready
        enqueue    = req_accept

        self.comb += [
            status.valid.eq(self.status_count > 0),
            self.status_empty.eq(self.status_count == 0),
            status.id.eq(q_id[q_head]),
            status.code.eq(q_code[q_head]),
            status.reason.eq(q_reason[q_head]),
            status.we.eq(q_we[q_head]),
            status.addr.eq(q_addr[q_head]),
            status.reach_end.eq(q_end[q_head]),
            status.base.eq(self.range_base),
            status.limit.eq(self.range_end),
            status.total.eq(q_total[q_head]),
            status.accepted.eq(q_accepted[q_head]),
            status.complete.eq(q_complete[q_head]),
            status.value.eq(q_value[q_head]),
        ]

        # ------------------------------------------------------------------
        # Item execution FSM.  One item at a time keeps ids/records ordered
        # and makes every response unambiguously belong to its item.
        # ------------------------------------------------------------------
        STATE_IDLE = 0
        STATE_RUN  = 1
        state      = Signal(reset=STATE_IDLE)
        self.state = state

        cur_we      = Signal()
        cur_addr    = Signal(address_width)
        cur_length  = Signal(length_width)
        cur_code    = Signal(2)
        cur_qslot   = Signal(queue_width)
        beat_idx    = Signal(length_width)
        self.beat_idx = beat_idx
        rd_phase    = Signal()  # read: 0 = issue command, 1 = wait/return data

        # req.ready: accept in IDLE while the fixed record queue has room.
        self.comb += req.ready.eq((state == STATE_IDLE) &
                                  (self.status_count < status_depth))

        # Per-beat reachability against the legal window.
        beat_start = Signal(ext_width)
        beat_end   = Signal(ext_width)
        cov_lo     = Signal(ext_width)
        cov_hi     = Signal(ext_width)
        beat_cov   = Signal()
        self.comb += [
            beat_start.eq(cur_addr + beat_idx * address_stride),
            beat_end.eq(beat_start + address_stride),
            cov_lo.eq(Mux(beat_start > self.range_base, beat_start, self.range_base)),
            cov_hi.eq(Mux(beat_end   < self.range_end,  beat_end,   self.range_end)),
            beat_cov.eq(cov_hi > cov_lo),
        ]
        beat_fwd = Signal()
        self.comb += beat_fwd.eq(
            (cur_code == CODE_OK) |
            ((cur_code == CODE_PARTIAL) & beat_cov)
        )

        w_hs       = wdata.valid & wdata.ready
        mem_cmd_hs = mem_cmd.valid & mem_cmd.ready
        r_hs       = rdata.valid & rdata.ready

        # Byte-accurate lane mask for byte-addressed word beats whose boundary
        # cuts through a word.  Word-addressed buses treat beats atomically.
        if address_stride == byte_lanes:
            lane_legal = Cat([
                wdata.we[lane] &
                (beat_start + lane >= self.range_base) &
                (beat_start + lane <  self.range_end)
                for lane in range(byte_lanes)
            ])
            forwarded_be = Mux(cur_code == CODE_OK, wdata.we, lane_legal)
        else:
            forwarded_be = wdata.we

        # ----------------------------- comb datapath ----------------------
        self.comb += [
            # Write data channel -> downstream / absorption.
            mem_cmd.valid.eq(0),
            mem_cmd.we.eq(1),
            mem_cmd.addr.eq(beat_start[0:address_width]),
            mem_cmd.data.eq(wdata.data),
            mem_cmd.be.eq(0),
            wdata.ready.eq(0),

            # Read channel defaults.
            rdata.valid.eq(0),
            rdata.data.eq(0),
            mem_rdata.ready.eq(0),
        ]

        self.comb += If(state == STATE_RUN,
            If(cur_we,
                # WRITE: forward covered beats, absorb the rest at full rate.
                If(beat_idx < cur_length,
                    mem_cmd.valid.eq(wdata.valid & beat_fwd),
                    mem_cmd.be.eq(Mux(beat_fwd, forwarded_be, 0)),
                    wdata.ready.eq(Mux(beat_fwd, mem_cmd.ready, 1))
                )
            ).Else(
                # READ: issue/return per beat; uncovered beats read as zero.
                If(beat_idx < cur_length,
                    If(beat_fwd,
                        If(rd_phase == 0,
                            mem_cmd.valid.eq(1),
                            mem_cmd.we.eq(0),
                            mem_cmd.addr.eq(beat_start[0:address_width]),
                            mem_cmd.data.eq(0),
                            mem_cmd.be.eq(0),
                        ).Else(
                            rdata.valid.eq(mem_rdata.valid),
                            rdata.data.eq(mem_rdata.data),
                            mem_rdata.ready.eq(rdata.ready)
                        )
                    ).Else(
                        rdata.valid.eq(1),
                        rdata.data.eq(0)
                    )
                )
            )
        )

        # ----------------------------- sequential -------------------------
        last_beat = (beat_idx + 1 == cur_length)
        sync_stmts = []

        # Status queue maintenance: one record per accepted item, fixed slots.
        sync_stmts += [
            If(enqueue,
                q_id[q_tail].eq(id_cnt),
                q_code[q_tail].eq(verdict_code),
                q_reason[q_tail].eq(reason_mask),
                q_we[q_tail].eq(req.we),
                q_addr[q_tail].eq(req.addr),
                q_end[q_tail].eq(req_end),
                q_total[q_tail].eq(req.length),
                q_accepted[q_tail].eq(verdict_accepted),
                q_complete[q_tail].eq(0),
                q_value[q_tail].eq(0),
                _wrap_increment(q_tail, status_depth),
                id_cnt.eq(id_cnt + 1),
                self.cnt_items.eq(self.cnt_items + 1),
                If(verdict_code == CODE_OK,
                    self.cnt_ok.eq(self.cnt_ok + 1)
                ).Elif(verdict_code == CODE_PARTIAL,
                    self.cnt_partial.eq(self.cnt_partial + 1)
                ).Else(
                    self.cnt_rejected.eq(self.cnt_rejected + 1)
                )
            ),
            If(pop,
                _wrap_increment(q_head, status_depth)
            ),
            self.status_count.eq(self.status_count +
                                 Mux(enqueue, 1, 0) -
                                 Mux(pop, 1, 0)),
        ]

        # Execution FSM.
        sync_stmts += [
            If(state == STATE_IDLE,
                If(req_accept,
                    cur_we.eq(req.we),
                    cur_addr.eq(req.addr),
                    cur_length.eq(req.length),
                    cur_code.eq(verdict_code),
                    cur_qslot.eq(q_tail),
                    beat_idx.eq(0),
                    rd_phase.eq(0),
                    state.eq(STATE_RUN)
                )
            ).Elif(state == STATE_RUN,
                If(cur_we,
                    If(w_hs & (beat_idx < cur_length),
                        If(last_beat,
                            q_complete[cur_qslot].eq(1),
                            q_value[cur_qslot].eq(wdata.data),
                            state.eq(STATE_IDLE)
                        ).Else(
                            beat_idx.eq(beat_idx + 1)
                        )
                    )
                ).Else(
                    If(beat_idx < cur_length,
                        If(beat_fwd,
                            If(rd_phase == 0,
                                If(mem_cmd_hs, rd_phase.eq(1))
                            ).Else(
                                If(r_hs,
                                    If(last_beat,
                                        q_complete[cur_qslot].eq(1),
                                        q_value[cur_qslot].eq(mem_rdata.data),
                                        state.eq(STATE_IDLE),
                                        rd_phase.eq(0)
                                    ).Else(
                                        beat_idx.eq(beat_idx + 1),
                                        rd_phase.eq(0)
                                    )
                                )
                            )
                        ).Else(
                            If(r_hs,
                                If(last_beat,
                                    q_complete[cur_qslot].eq(1),
                                    q_value[cur_qslot].eq(0),
                                    state.eq(STATE_IDLE)
                                ).Else(
                                    beat_idx.eq(beat_idx + 1)
                                )
                            )
                        )
                    )
                )
            )
        ]
        self.sync += sync_stmts


class RangeMemoryModel:
    """Python beat memory used by simulations of :class:`RangeGuard`.

    Implements the ``mem_cmd`` / ``mem_rdata`` protocol with optional latency
    and per-byte masks.  Addresses are in the same units as the guard.
    """

    def __init__(self, data_width=32, depth=4096, init=None, read_latency=0,
                 ready_random=0, rdata_random=0, seed=42):
        self.data_width = data_width
        self.byte_lanes = data_width // 8
        self.depth = depth
        self.mem = [0] * depth
        if init:
            for address, value in init.items():
                self.mem[address % depth] = value & ((1 << data_width) - 1)
        self.read_latency = read_latency
        self.ready_random = ready_random
        self.rdata_random = rdata_random
        self.seed = seed
        self.written = []   # (address, data, be) log
        self.reads = []    # addresses read
        self._prng = None

    def _random(self):
        import random
        if self._prng is None:
            self._prng = random.Random(self.seed)
        return self._prng

    def _write(self, address, data, be):
        address %= self.depth
        mask = 0
        for lane in range(self.byte_lanes):
            if be & (1 << lane):
                mask |= 0xFF << (8 * lane)
        data &= mask
        self.mem[address] = (self.mem[address] & ~mask) | data
        self.written.append((address, data, be))

    def _read(self, address):
        address %= self.depth
        self.reads.append(address)
        return self.mem[address]

    @passive
    def handler(self, dut):
        prng = self._random()
        yield dut.mem_cmd.ready.eq(0)
        yield dut.mem_rdata.valid.eq(0)
        pending_read = None
        latency_left = 0
        while True:
            # Return a pending read response.
            if pending_read is not None:
                if latency_left > 0:
                    latency_left -= 1
                    yield
                    continue
                while prng.randrange(100) < self.rdata_random:
                    yield
                yield dut.mem_rdata.valid.eq(1)
                yield dut.mem_rdata.data.eq(self._read(pending_read))
                yield
                while (yield dut.mem_rdata.ready) == 0:
                    yield
                yield dut.mem_rdata.valid.eq(0)
                yield dut.mem_rdata.data.eq(0)
                pending_read = None
            # Accept a beat command.
            elif (yield dut.mem_cmd.valid):
                while prng.randrange(100) < self.ready_random:
                    yield
                address = (yield dut.mem_cmd.addr)
                we      = (yield dut.mem_cmd.we)
                data    = (yield dut.mem_cmd.data)
                be      = (yield dut.mem_cmd.be)
                yield dut.mem_cmd.ready.eq(1)
                yield
                yield dut.mem_cmd.ready.eq(0)
                if we:
                    self._write(address, data, be)
                else:
                    pending_read = address
                    latency_left = self.read_latency
            yield


# LiteDRAM NativePort integration ----------------------------------------------------------------

class _NativePortBeatBridge(Module):
    """Bridge :class:`RangeGuard` beat channels to one ``LiteDRAMNativePort``.

    The NativePort adapter instantiates the guard with ``max_length=1``: each
    NativePort word beat is one range-checked item.  The bridge aligns the
    guard's single combined beat channel with the NativePort cmd/wdata/rdata
    streams and keeps the NativePort address width and mapping unchanged.
    """

    def __init__(self, guard, port):
        self.guard = guard
        self.port  = port

        IDLE, WRITE, READ_CMD, READ_DATA = range(4)
        state   = Signal(2, reset=IDLE)
        cmd_ack = Signal()
        wd_ack  = Signal()
        self.state = state

        cmd_hs = port.cmd.valid & port.cmd.ready
        wd_hs  = port.wdata.valid & port.wdata.ready
        rd_hs  = port.rdata.valid & port.rdata.ready

        self.comb += [
            guard.mem_cmd.ready.eq(0),
            port.cmd.valid.eq(0),
            port.cmd.we.eq(guard.mem_cmd.we),
            port.cmd.addr.eq(guard.mem_cmd.addr),
            port.wdata.valid.eq(0),
            port.wdata.data.eq(guard.mem_cmd.data),
            port.wdata.we.eq(guard.mem_cmd.be),
            guard.mem_rdata.valid.eq(port.rdata.valid),
            guard.mem_rdata.data.eq(port.rdata.data),
            port.rdata.ready.eq(guard.mem_rdata.ready),
        ]

        self.comb += [
            If(state == WRITE,
                port.cmd.valid.eq(~cmd_ack),
                port.wdata.valid.eq(~wd_ack),
                guard.mem_cmd.ready.eq(
                    (cmd_ack | cmd_hs) & (wd_ack | wd_hs)
                )
            ),
            If(state == READ_CMD,
                port.cmd.valid.eq(1),
                guard.mem_cmd.ready.eq(cmd_hs)
            ),
        ]

        self.sync += [
            If(state == IDLE,
                If(guard.mem_cmd.valid,
                    cmd_ack.eq(0),
                    wd_ack.eq(0),
                    state.eq(Mux(guard.mem_cmd.we, WRITE, READ_CMD))
                )
            ).Elif(state == WRITE,
                If(cmd_hs, cmd_ack.eq(1)),
                If(wd_hs,  wd_ack.eq(1)),
                If(guard.mem_cmd.ready, state.eq(IDLE))
            ).Elif(state == READ_CMD,
                If(cmd_hs, state.eq(READ_DATA))
            ).Elif(state == READ_DATA,
                If(rd_hs, state.eq(IDLE))
            )
        ]


class LiteDRAMRangeGuard(Module):
    """Range guard inserted in front of a LiteDRAM NativePort controller.

    Exposes ``upstream`` (the port a master frontend drives) and
    ``downstream`` (the port connected to the LiteDRAM controller).  Every
    NativePort word beat is classified against ``[range_base, range_end)``
    in word-address units; out-of-range beats are not forwarded and a tagged
    verdict record is available on ``self.guard.status`` (also aliased as
    ``self.status``).  The physical address width and normal mapping are
    preserved.
    """

    def __init__(self,
                 address_width=32,
                 data_width=32,
                 range_base=0,
                 range_end=None,
                 range_size=None,
                 status_depth=8,
                 policy=POLICY_REJECT,
                 **guard_kwargs):
        from litedram.common import LiteDRAMNativePort

        self.upstream   = LiteDRAMNativePort("rw", address_width, data_width)
        self.downstream = LiteDRAMNativePort("rw", address_width, data_width)
        guard = RangeGuard(
            address_width   = address_width,
            data_width      = data_width,
            range_base      = range_base,
            range_end       = range_end,
            range_size      = range_size,
            address_stride  = 1,
            max_length      = 1,
            status_depth    = status_depth,
            policy          = policy,
            **guard_kwargs,
        )
        self.guard = guard
        self.submodules.guard = guard
        bridge = _NativePortBeatBridge(guard, self.downstream)
        self.bridge = bridge
        self.submodules.bridge = bridge

        up = self.upstream
        self.comb += [
            # Upstream command beat -> one length-1 guard item request.
            guard.req.valid.eq(up.cmd.valid),
            guard.req.we.eq(up.cmd.we),
            guard.req.addr.eq(up.cmd.addr),
            guard.req.length.eq(1),
            up.cmd.ready.eq(guard.req.ready),
            # Upstream write data -> guard write beat.
            guard.wdata.valid.eq(up.wdata.valid),
            guard.wdata.data.eq(up.wdata.data),
            guard.wdata.we.eq(up.wdata.we),
            up.wdata.ready.eq(guard.wdata.ready),
            # Guard read data -> upstream read channel.
            up.rdata.valid.eq(guard.rdata.valid),
            up.rdata.data.eq(guard.rdata.data),
            guard.rdata.ready.eq(up.rdata.ready),
        ]

        # Public status/counter shortcuts.
        self.status        = guard.status
        self.status_count  = guard.status_count
        self.status_empty  = guard.status_empty
        self.cnt_items     = guard.cnt_items
        self.cnt_ok        = guard.cnt_ok
        self.cnt_partial   = guard.cnt_partial
        self.cnt_rejected  = guard.cnt_rejected


# Descriptive aliases for the same canonical implementation.
RangeChecker         = RangeGuard
AddressRangeGuard    = RangeGuard
DDRRangeGuard        = RangeGuard
RangeWindowGuard     = RangeGuard
BoundedRangeGuard    = RangeGuard
MemoryRangeGuard     = RangeGuard
RangeGate            = RangeGuard
