"""Paired dual-lane response channel for a short butterfly segment.

A radix-2 butterfly produces two related complex results from one accepted
input group.  The two lanes are kept as independent handshaked streams while
sharing one monotonic pair identifier.  Consuming one lane only advances that
lane's completion counter; the pair is complete only when both lanes have
actually completed a handshake.

The storage depth is fixed at elaboration time.  Runtime length therefore does
not increase the number of outstanding state slots.  The implementation uses
only clocked storage and fully assigned combinational output muxes.
"""

from __future__ import annotations

from amaranth import Array, Mux, Module, Signal
from amaranth.hdl import Elaboratable

from ..pipelined import PipelinedComponent

__all__ = [
    "PairLaneFIFO",
    "DualButterflyPairResponder",
    "ButterflyPairChannel",
    "DualResponsePairTracker",
    "PairedButterflyResponder",
    "PairButterflyTracker",
]


class PairLaneFIFO(Elaboratable):
    """Small circular FIFO carrying one tagged butterfly response lane."""

    def __init__(
        self,
        width: int,
        depth: int = 4,
        id_width: int = 32,
        scale_width: int = 4,
        time_width: int = 32,
        name: str = "lane",
    ) -> None:
        if depth < 1:
            raise ValueError("depth must be at least one")
        if width < 1 or id_width < 1 or scale_width < 1 or time_width < 1:
            raise ValueError("all signal widths must be positive")

        self.width = width
        self.depth = depth
        self.id_width = id_width
        self.scale_width = scale_width
        self.time_width = time_width
        self.name = name

        self.reset = Signal(name=f"{name}_reset")

        self.push_valid = Signal(name=f"{name}_push_valid")
        self.push_ready = Signal(name=f"{name}_push_ready")
        self.push = self.push_valid

        self.read_ready = Signal(name=f"{name}_read_ready")
        self.valid = Signal(name=f"{name}_valid")
        self.count = Signal(range(depth + 1), name=f"{name}_count")

        self.in_re = Signal(width, name=f"{name}_in_re")
        self.in_im = Signal(width, name=f"{name}_in_im")
        self.in_scale = Signal(scale_width, name=f"{name}_in_scale")
        self.in_pair_id = Signal(id_width, name=f"{name}_in_pair_id")
        self.in_accept_time = Signal(time_width, name=f"{name}_in_accept_time")

        self.out_re = Signal(width, name=f"{name}_out_re")
        self.out_im = Signal(width, name=f"{name}_out_im")
        self.out_scale = Signal(scale_width, name=f"{name}_out_scale")
        self.out_pair_id = Signal(id_width, name=f"{name}_out_pair_id")
        self.out_accept_time = Signal(time_width, name=f"{name}_out_accept_time")

        # Common protocol aliases.  They are the same signals, not separate
        # storage, so callers using either naming convention observe identical
        # handshakes and payloads.
        self.ready = self.read_ready
        self.data_re = self.out_re
        self.data_im = self.out_im
        self.scale = self.out_scale
        self.pair_id = self.out_pair_id
        self.accept_time = self.out_accept_time
        self.occupancy = self.count

    def elaborate(self, platform) -> Module:
        m = Module()
        name = self.name

        re_storage = [Signal(self.width, name=f"{name}_re_slot_{index}") for index in range(self.depth)]
        im_storage = [Signal(self.width, name=f"{name}_im_slot_{index}") for index in range(self.depth)]
        scale_storage = [
            Signal(self.scale_width, name=f"{name}_scale_slot_{index}")
            for index in range(self.depth)
        ]
        id_storage = [
            Signal(self.id_width, name=f"{name}_id_slot_{index}")
            for index in range(self.depth)
        ]
        time_storage = [
            Signal(self.time_width, name=f"{name}_time_slot_{index}")
            for index in range(self.depth)
        ]

        write_ptr = Signal(range(self.depth), name=f"{name}_write_ptr")
        read_ptr = Signal(range(self.depth), name=f"{name}_read_ptr")

        pop = self.valid & self.read_ready
        can_push = (self.count < self.depth) | pop
        push = self.push_valid & self.push_ready

        m.d.comb += [
            self.push_ready.eq(can_push),
            self.valid.eq(self.count != 0),
            self.out_re.eq(Array(re_storage)[read_ptr]),
            self.out_im.eq(Array(im_storage)[read_ptr]),
            self.out_scale.eq(Array(scale_storage)[read_ptr]),
            self.out_pair_id.eq(Array(id_storage)[read_ptr]),
            self.out_accept_time.eq(Array(time_storage)[read_ptr]),
        ]

        next_count = self.count + Mux(push, 1, 0) - Mux(pop, 1, 0)
        m.d.sync += self.count.eq(Mux(self.reset, 0, next_count))

        with m.If(self.reset):
            m.d.sync += [write_ptr.eq(0), read_ptr.eq(0)]
        with m.Else():
            with m.If(push):
                m.d.sync += write_ptr.eq(
                    Mux(write_ptr + 1 == self.depth, 0, write_ptr + 1)
                )
                with m.Switch(write_ptr):
                    for index in range(self.depth):
                        with m.Case(index):
                            m.d.sync += [
                                re_storage[index].eq(self.in_re),
                                im_storage[index].eq(self.in_im),
                                scale_storage[index].eq(self.in_scale),
                                id_storage[index].eq(self.in_pair_id),
                                time_storage[index].eq(self.in_accept_time),
                            ]
            with m.If(pop):
                m.d.sync += read_ptr.eq(
                    Mux(read_ptr + 1 == self.depth, 0, read_ptr + 1)
                )

        return m


class DualButterflyPairResponder(PipelinedComponent):
    """Butterfly plus two independent, pair-tagged response read ports.

    The input is one complex butterfly group ``(a, b)``.  The short W=1
    butterfly computes::

        lane 0: a + b
        lane 1: a - b

    Each lane has its own valid/ready read port and fixed-depth FIFO.  A common
    monotonic pair identifier and acceptance timestamp travel with both lane
    payloads.  Thus equal numeric values from repeated groups remain
    attributable through their acceptance/completion order.

    When both read ports are ready, one new group is accepted and one result
    is completed on each lane every cycle after the first registered storage
    stage.  A stalled lane only fills its own bounded FIFO; it does not block
    handshakes on the other lane.
    """

    def __init__(
        self,
        width: int = 16,
        depth: int = 4,
        scale_width: int = 4,
        counter_width: int = 32,
        time_width: int = 32,
    ) -> None:
        super().__init__()
        self.width = width
        self.depth = depth
        self.scale_width = scale_width
        self.counter_width = counter_width
        self.time_width = time_width
        self.latency = 1

        self.reset = Signal(name="reset")
        self.enable = Signal(init=1, name="enable")

        self.in_valid = Signal(name="in_valid")
        self.in_ready = Signal(name="in_ready")
        self.a_re = Signal(width, name="a_re")
        self.a_im = Signal(width, name="a_im")
        self.b_re = Signal(width, name="b_re")
        self.b_im = Signal(width, name="b_im")
        self.scale_in0 = Signal(scale_width, name="scale_in0")
        self.scale_in1 = Signal(scale_width, name="scale_in1")

        self.out0_valid = Signal(name="out0_valid")
        self.out0_ready = Signal(name="out0_ready")
        self.out0_re = Signal(width, name="out0_re")
        self.out0_im = Signal(width, name="out0_im")
        self.out0_scale = Signal(scale_width, name="out0_scale")
        self.out0_pair_id = Signal(counter_width, name="out0_pair_id")
        self.out0_accept_cycle = Signal(time_width, name="out0_accept_cycle")
        self.out0_handshake = Signal(name="out0_handshake")
        self.out0_occupancy = Signal(range(depth + 1), name="out0_occupancy")

        self.out1_valid = Signal(name="out1_valid")
        self.out1_ready = Signal(name="out1_ready")
        self.out1_re = Signal(width, name="out1_re")
        self.out1_im = Signal(width, name="out1_im")
        self.out1_scale = Signal(scale_width, name="out1_scale")
        self.out1_pair_id = Signal(counter_width, name="out1_pair_id")
        self.out1_accept_cycle = Signal(time_width, name="out1_accept_cycle")
        self.out1_handshake = Signal(name="out1_handshake")
        self.out1_occupancy = Signal(range(depth + 1), name="out1_occupancy")

        self.accept_count = Signal(counter_width, name="accept_count")
        self.completed_count0 = Signal(counter_width, name="completed_count0")
        self.completed_count1 = Signal(counter_width, name="completed_count1")
        self.pair_completed_count = Signal(counter_width, name="pair_completed_count")
        self.outstanding_pairs = Signal(counter_width, name="outstanding_pairs")
        self.cycle_count = Signal(time_width, name="cycle_count")

        self.last_accept_id = Signal(counter_width, name="last_accept_id")
        self.last_completed_id0 = Signal(counter_width, name="last_completed_id0")
        self.last_completed_id1 = Signal(counter_width, name="last_completed_id1")
        self.last_completed_cycle0 = Signal(time_width, name="last_completed_cycle0")
        self.last_completed_cycle1 = Signal(time_width, name="last_completed_cycle1")

        self.diagnostic_event0 = Signal(name="diagnostic_event0")
        self.diagnostic_event1 = Signal(name="diagnostic_event1")

        self._add_port_aliases()

    def _add_port_aliases(self) -> None:
        aliases = {
            "sink_valid": self.in_valid,
            "request_valid": self.in_valid,
            "valid_in": self.in_valid,
            "sink_ready": self.in_ready,
            "request_ready": self.in_ready,
            "ready_in": self.in_ready,
            "input_valid": self.in_valid,
            "input_ready": self.in_ready,
            "read0_enable": self.out0_ready,
            "read0_grant": self.out0_ready,
            "read0_ready": self.out0_ready,
            "lane0_ready": self.out0_ready,
            "grant0": self.out0_ready,
            "rd0_en": self.out0_ready,
            "read1_enable": self.out1_ready,
            "read1_grant": self.out1_ready,
            "read1_ready": self.out1_ready,
            "lane1_ready": self.out1_ready,
            "grant1": self.out1_ready,
            "rd1_en": self.out1_ready,
            "lane0_valid": self.out0_valid,
            "valid0": self.out0_valid,
            "response0_valid": self.out0_valid,
            "lane0_re": self.out0_re,
            "lane0_im": self.out0_im,
            "result0_re": self.out0_re,
            "result0_im": self.out0_im,
            "data0_re": self.out0_re,
            "data0_im": self.out0_im,
            "scale0": self.out0_scale,
            "pair_id0": self.out0_pair_id,
            "sequence0": self.out0_pair_id,
            "lane0_pair_id": self.out0_pair_id,
            "accept_cycle0": self.out0_accept_cycle,
            "lane1_valid": self.out1_valid,
            "valid1": self.out1_valid,
            "response1_valid": self.out1_valid,
            "lane1_re": self.out1_re,
            "lane1_im": self.out1_im,
            "result1_re": self.out1_re,
            "result1_im": self.out1_im,
            "data1_re": self.out1_re,
            "data1_im": self.out1_im,
            "scale1": self.out1_scale,
            "pair_id1": self.out1_pair_id,
            "sequence1": self.out1_pair_id,
            "lane1_pair_id": self.out1_pair_id,
            "accept_cycle1": self.out1_accept_cycle,
            "accepted_count": self.accept_count,
            "accepts": self.accept_count,
            "completed0_count": self.completed_count0,
            "complete_count0": self.completed_count0,
            "completions0": self.completed_count0,
            "completed1_count": self.completed_count1,
            "complete_count1": self.completed_count1,
            "completions1": self.completed_count1,
            "pair_complete_count": self.pair_completed_count,
            "completed_pairs": self.pair_completed_count,
            "in_flight": self.outstanding_pairs,
            "inflight_pairs": self.outstanding_pairs,
        }
        for alias_name, signal in aliases.items():
            setattr(self, alias_name, signal)

    def elaborate(self, platform) -> Module:
        m = Module()

        lane0 = PairLaneFIFO(
            width=self.width,
            depth=self.depth,
            id_width=self.counter_width,
            scale_width=self.scale_width,
            time_width=self.time_width,
            name="lane0",
        )
        lane1 = PairLaneFIFO(
            width=self.width,
            depth=self.depth,
            id_width=self.counter_width,
            scale_width=self.scale_width,
            time_width=self.time_width,
            name="lane1",
        )
        m.submodules.lane0 = lane0
        m.submodules.lane1 = lane1

        sum_re = self.a_re + self.b_re
        sum_im = self.a_im + self.b_im
        diff_re = self.a_re - self.b_re
        diff_im = self.a_im - self.b_im

        m.d.comb += [
            lane0.reset.eq(self.reset),
            lane1.reset.eq(self.reset),

            lane0.in_re.eq(sum_re),
            lane0.in_im.eq(sum_im),
            lane0.in_scale.eq(self.scale_in0),
            lane0.in_pair_id.eq(self.accept_count),
            lane0.in_accept_time.eq(self.cycle_count),

            lane1.in_re.eq(diff_re),
            lane1.in_im.eq(diff_im),
            lane1.in_scale.eq(self.scale_in1),
            lane1.in_pair_id.eq(self.accept_count),
            lane1.in_accept_time.eq(self.cycle_count),

            lane0.read_ready.eq(self.out0_ready),
            lane1.read_ready.eq(self.out1_ready),
        ]

        pair_push_ready = lane0.push_ready & lane1.push_ready
        accepted = self.in_valid & self.enable & ~self.reset & pair_push_ready

        m.d.comb += [
            self.in_ready.eq(self.enable & ~self.reset & pair_push_ready),
            lane0.push_valid.eq(accepted),
            lane1.push_valid.eq(accepted),

            self.out0_valid.eq(lane0.valid),
            self.out0_re.eq(lane0.out_re),
            self.out0_im.eq(lane0.out_im),
            self.out0_scale.eq(lane0.out_scale),
            self.out0_pair_id.eq(lane0.out_pair_id),
            self.out0_accept_cycle.eq(lane0.out_accept_time),
            self.out0_occupancy.eq(lane0.count),
            self.out0_handshake.eq(lane0.valid & self.out0_ready),

            self.out1_valid.eq(lane1.valid),
            self.out1_re.eq(lane1.out_re),
            self.out1_im.eq(lane1.out_im),
            self.out1_scale.eq(lane1.out_scale),
            self.out1_pair_id.eq(lane1.out_pair_id),
            self.out1_accept_cycle.eq(lane1.out_accept_time),
            self.out1_occupancy.eq(lane1.count),
            self.out1_handshake.eq(lane1.valid & self.out1_ready),

            self.pair_completed_count.eq(
                Mux(
                    self.completed_count0 < self.completed_count1,
                    self.completed_count0,
                    self.completed_count1,
                )
            ),
            self.outstanding_pairs.eq(self.accept_count - self.pair_completed_count),
        ]

        handshake0 = self.out0_handshake
        handshake1 = self.out1_handshake

        m.d.sync += [
            self.cycle_count.eq(Mux(self.reset, 0, self.cycle_count + 1)),
            self.accept_count.eq(
                Mux(self.reset, 0, self.accept_count + Mux(accepted, 1, 0))
            ),
            self.completed_count0.eq(
                Mux(
                    self.reset,
                    0,
                    self.completed_count0 + Mux(handshake0, 1, 0),
                )
            ),
            self.completed_count1.eq(
                Mux(
                    self.reset,
                    0,
                    self.completed_count1 + Mux(handshake1, 1, 0),
                )
            ),
            self.last_accept_id.eq(
                Mux(self.reset, 0, Mux(accepted, self.accept_count, self.last_accept_id))
            ),
            self.last_completed_id0.eq(
                Mux(self.reset, 0, Mux(handshake0, lane0.out_pair_id, self.last_completed_id0))
            ),
            self.last_completed_id1.eq(
                Mux(self.reset, 0, Mux(handshake1, lane1.out_pair_id, self.last_completed_id1))
            ),
            self.last_completed_cycle0.eq(
                Mux(
                    self.reset,
                    0,
                    Mux(handshake0, self.cycle_count, self.last_completed_cycle0),
                )
            ),
            self.last_completed_cycle1.eq(
                Mux(
                    self.reset,
                    0,
                    Mux(handshake1, self.cycle_count, self.last_completed_cycle1),
                )
            ),
            self.diagnostic_event0.eq(Mux(self.reset, 0, handshake0)),
            self.diagnostic_event1.eq(Mux(self.reset, 0, handshake1)),
        ]

        return m


ButterflyPairChannel = DualButterflyPairResponder
DualResponsePairTracker = DualButterflyPairResponder
PairedButterflyResponder = DualButterflyPairResponder
PairButterflyTracker = DualButterflyPairResponder
