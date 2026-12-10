#
# This file is part of LiteICLink.
#
# Copyright (c) 2017-2024 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

from migen import *
from migen.genlib.cdc import MultiReg, GrayCounter

from litex.gen import *

from litex.soc.interconnect.csr import *
from litex.soc.interconnect     import stream

# Clock Cycles -------------------------------------------------------------------------------------

class ClockCycles(LiteXModule):
    """Free-running cycles counter of the clock domain `cd`, readable in sys (`value`).

    The counter is Gray coded in `cd` (one bit changes per cycle) and resynchronized to sys, so
    that `value` is always a coherent count (lagging by the synchronization latency).
    """
    def __init__(self, cd, width=32):
        self.value = Signal(width)

        # # #

        # Gray Counter (cd).
        self.counter = counter = ClockDomainsRenamer(cd)(GrayCounter(width))
        self.comb += counter.ce.eq(1)

        # Resynchronization / Decoding (sys): binary bit n is the XOR of the Gray bits n and above.
        gray = Signal(width)
        self.specials += MultiReg(counter.q, gray)
        self.sync += [self.value[n].eq(Reduce("XOR", gray[n:])) for n in range(width)]

# Reference Clock Monitor --------------------------------------------------------------------------

class ReferenceClockMonitor(LiteXModule):
    """Monitor one or two reference clocks and publish source-attributed observations.

    Each reference clock is counted in its own clock domain (through ``ClockCycles``, so a
    stopped clock freezes its count instead of corrupting the sys side) and sampled in turn. An
    observation is emitted at every dwell boundary. It carries:

    - ``value``: reference edges during the dwell window,
    - ``source``: the reference that was measured,
    - ``locked``: the synchronized lock state of that reference at the sample,
    - ``active``: edges were seen during the window,
    - ``state``: one of ``LOST``, ``WAIT``, ``READY`` for that reference,
    - ``first``: first confirmed observation after loss or reference selection change,
    - ``sequence``: sample sequence (updated even if the reader is not ready).

    ``observations.valid`` is the reader's "new item" flag. A zero ``value`` is therefore a
    valid measurement, while no new item is represented by ``observations.valid == 0``.

    ``sel`` is the external reference selection. Changing it only puts the newly selected
    reference in ``WAIT``; the other reference keeps its counters and state. ``lock`` can be one
    signal for the selected reference or one signal per reference. With a single ``lock`` signal,
    the last confirmed lock state is retained per reference while another reference is selected.

    ``dwell`` is expressed in system clock cycles. Its value only changes the window length: the
    state is a fixed number of counters and flags per reference, independent of ``dwell``.
    """
    LOST  = 0b00
    WAIT  = 0b01
    READY = 0b10

    def __init__(self, refclks=None, sel=None, lock=None, dwell=256, width=32, seq_width=32,
        cd_prefix="refclk", locks=None, select=None, refclk0=None, refclk1=None):
        if locks is not None:
            assert lock is None
            lock = locks
        if select is not None:
            assert sel is None
            sel = select
        if refclks is None:
            refclks = [refclk for refclk in (refclk0, refclk1) if refclk is not None]
        else:
            assert refclk0 is None and refclk1 is None
        if not isinstance(refclks, (list, tuple)):
            refclks = [refclks]
        assert 1 <= len(refclks) <= 2
        assert dwell > 0
        assert width > 0
        assert seq_width > 0

        self.refclks    = list(refclks)
        self.dwell      = int(dwell)
        self.width      = int(width)
        self.seq_width  = int(seq_width)
        self.ref_width  = max(1, (len(self.refclks) - 1).bit_length())
        self.ref_count  = len(self.refclks)

        # Reference selection (external mux) and synchronized identity.
        self.sel       = Signal(max=max(2, self.ref_count)) if sel is None else sel
        self.reference = Signal(self.ref_width)
        if sel is None:
            self.comb += self.reference.eq(0)
        else:
            self.specials += MultiReg(self.sel, self.reference)

        # Current status (selected reference).
        self.valid     = Signal()
        self.locked    = Signal()
        self.current   = Signal(self.ref_width)
        self.state     = Signal(2)
        self.lost      = Signal()
        self.waiting   = Signal()
        self.ready     = Signal()
        self.status    = Signal(7 + self.ref_width)
        self.ref_states = Signal(2*self.ref_count)
        self.locks      = Signal(self.ref_count)

        # Observation output.
        observation_layout = [
            ("value",    self.width),
            ("source",   self.ref_width),
            ("locked",   1),
            ("active",   1),
            ("state",    2),
            ("initial",  1),
            ("sequence", self.seq_width),
        ]
        self.observations = stream.Endpoint(observation_layout)
        self.source       = self.observations
        self.observation  = self.observations
        self.count        = self.observations.value
        self.first        = self.observations.initial

        # Sample bookkeeping.
        self.sequence = Signal(self.seq_width)
        self.dropped  = Signal(self.seq_width)

        # # #

        # Reference counters: one clock domain and one Gray counter per reference.
        self.ref_counters = []
        for i, refclk in enumerate(self.refclks):
            cd_name = f"{cd_prefix}{i}"
            clock_domain = ClockDomain(cd_name, reset_less=True)
            self.clock_domains += clock_domain
            self.comb += clock_domain.clk.eq(refclk)
            counter = ClockCycles(cd_name, width=self.width)
            self.submodules += counter
            self.ref_counters.append(counter)

        # Lock synchronization (two CDC stages, visible in at most 3 sys clocks).
        per_reference_lock = isinstance(lock, (list, tuple)) or lock is None
        if lock is None:
            raw_locks = [Constant(1)]*self.ref_count
        elif per_reference_lock:
            assert len(lock) == self.ref_count
            raw_locks = list(lock)
        else:
            raw_locks = [lock]

        self.lock_visible = []
        for i, raw_lock in enumerate(raw_locks):
            lock_visible = Signal()
            self.specials += MultiReg(raw_lock, lock_visible)
            self.lock_visible.append(lock_visible)
        shared_lock_visible = Signal()
        if not per_reference_lock:
            shared_lock_visible = self.lock_visible[0]

        # Per-reference state, retained independently so a switch does not restart a stable
        # reference.
        state      = [Signal(2, reset=self.LOST) for _ in range(self.ref_count)]
        confirmed  = [Signal(reset=0) for _ in range(self.ref_count)]
        last_count = [Signal(self.width, reset=0) for _ in range(self.ref_count)]
        lock_known = [Signal(reset=0) for _ in range(self.ref_count)]

        reference_d = Signal(self.ref_width)
        self.sync += reference_d.eq(self.reference)
        state_cases = {}
        for i in range(self.ref_count):
            state_cases[i] = [
                state[i].eq(self.WAIT),
                confirmed[i].eq(0),
                lock_known[i].eq(0),
            ]
        # Dwell window: fixed-width timer, independent of the dwell value.
        timer       = Signal(32)
        sample_tick = Signal()
        self.comb += sample_tick.eq(timer == (self.dwell - 1))
        self.sync += If(sample_tick,
            timer.eq(0),
        ).Else(
            timer.eq(timer + 1),
        )

        # Round-robin sample selection.
        sample_ref = Signal(self.ref_width)
        sample_next = Signal(self.ref_width)
        if self.ref_count == 1:
            self.comb += sample_next.eq(0)
        else:
            self.comb += sample_next.eq(Mux(sample_ref == (self.ref_count - 1), 0, sample_ref + 1))
        self.sync += If(sample_tick, sample_ref.eq(sample_next))

        # Sample values (combinational muxes are fully assigned: no inferred latches).
        counts = Array([counter.value for counter in self.ref_counters])
        lasts  = Array(last_count)
        sample_value = Signal(self.width)
        self.comb += sample_value.eq(counts[sample_ref] - lasts[sample_ref])
        sample_active = Signal()
        self.comb += sample_active.eq(sample_value != 0)

        sample_locked = Signal()
        known         = Array(lock_known)
        visible       = Array(self.lock_visible)
        if per_reference_lock:
            self.comb += sample_locked.eq(visible[sample_ref])
        else:
            self.comb += sample_locked.eq(Mux(sample_ref == self.reference,
                shared_lock_visible,
                known[sample_ref]))

        sample_first = Signal()
        self.comb += sample_first.eq(sample_active & sample_locked & ~Array(confirmed)[sample_ref])

        sample_state = Signal(2)
        self.comb += If(~sample_active,
            sample_state.eq(self.LOST),
        ).Elif(~sample_locked,
            sample_state.eq(self.WAIT),
        ).Else(
            sample_state.eq(self.READY),
        )

        # Update the sampled reference. The fixed list of per-reference cases keeps the update
        # synthesizable and latch-free.
        update_cases = {}
        for i in range(self.ref_count):
            update_cases[i] = [
                last_count[i].eq(counts[i]),
                state[i].eq(sample_state),
                confirmed[i].eq(sample_active & sample_locked),
                If(per_reference_lock,
                    lock_known[i].eq(visible[i]),
                ).Elif(sample_ref == self.reference,
                    lock_known[i].eq(shared_lock_visible),
                ),
            ]
        self.sync += If(sample_tick, Case(sample_ref, update_cases))

        # Selection change: the selected reference needs a new confirmed observation. Others are
        # deliberately left untouched. This is written after the sample update so a simultaneous
        # switch cannot confirm the still-unconfirmed new selection.
        self.sync += If(self.reference != reference_d, Case(self.reference, state_cases))

        # Public selected-reference status.
        self.comb += [
            self.ref_states.eq(Cat(*state)),
            self.locks.eq(Cat(*self.lock_visible)),
            self.current.eq(self.reference),
            self.state.eq(Array(state)[self.reference]),
            self.valid.eq(Array(confirmed)[self.reference]),
            self.lost.eq(Array(state)[self.reference] == self.LOST),
            self.waiting.eq(Array(state)[self.reference] == self.WAIT),
            self.ready.eq(Array(state)[self.reference] == self.READY),
            self.status.eq(Cat(
                self.valid,
                self.locked,
                self.lost,
                self.waiting,
                self.ready,
                self.reference,
                self.state,
            )),
        ]
        if per_reference_lock:
            self.comb += self.locked.eq(Array(self.lock_visible)[self.reference])
        else:
            self.comb += self.locked.eq(shared_lock_visible)

        # Observation output. A slow reader never stalls the measurement: the latest sample
        # replaces an unconsumed one and the jump in ``sequence`` makes the replacement visible.
        self.sync += [
            If(sample_tick,
                If(self.observations.valid & ~self.observations.ready,
                    self.dropped.eq(self.dropped + 1),
                ),
                self.observations.valid.eq(1),
                self.observations.value.eq(sample_value),
                self.observations.source.eq(sample_ref),
                self.observations.locked.eq(sample_locked),
                self.observations.active.eq(sample_active),
                self.observations.state.eq(sample_state),
                self.observations.initial.eq(sample_first),
                self.observations.sequence.eq(self.sequence),
                self.sequence.eq(self.sequence + 1),
            ).Elif(self.observations.ready,
                self.observations.valid.eq(0),
            )
        ]

    def add_csr(self):
        """Expose the selected-reference status and the latest observation through CSRs."""
        self._status = CSRStatus(fields=[
            CSRField("valid",     size=1,             description="Selected reference has a confirmed observation."),
            CSRField("locked",    size=1,             description="Synchronized lock state of the selected reference."),
            CSRField("lost",      size=1,             description="Selected reference has no edges."),
            CSRField("waiting",   size=1,             description="Selected reference has edges but is not confirmed locked."),
            CSRField("ready",     size=1,             description="Selected reference is confirmed."),
            CSRField("reference", size=self.ref_width, description="Synchronized external reference selection."),
            CSRField("state",     size=2,             description="0: LOST, 1: WAIT, 2: READY."),
        ])
        self._observation = CSRStatus(fields=[
            CSRField("value",    size=self.width,     description="Edges during the last dwell window."),
            CSRField("source",   size=self.ref_width, description="Reference measured for this observation."),
            CSRField("locked",   size=1,             description="Lock state at the observation."),
            CSRField("active",   size=1,             description="Edges seen during the observation window."),
            CSRField("state",    size=2,             description="Reference state at the observation."),
            CSRField("initial",  size=1,             description="First confirmed observation after loss or switch."),
            CSRField("sequence", size=self.seq_width, description="Observation sequence."),
        ])
        self.comb += [
            self._status.status.eq(self.status),
            self._observation.status.eq(self.observations.payload),
        ]

# Compatibility aliases: the monitor covers single- and dual-reference configurations.
RefClockMonitor        = ReferenceClockMonitor
ReferenceMonitor       = ReferenceClockMonitor
DualReferenceClockMonitor = ReferenceClockMonitor
DualClockMonitor          = ReferenceClockMonitor
ClockReferenceMonitor     = ReferenceClockMonitor

# DRP Layout ---------------------------------------------------------------------------------------

_drp_layout = [
    ("clk",                1, DIR_M_TO_S),
    ("en",                 1, DIR_M_TO_S),
    ("we",                 1, DIR_M_TO_S),
    ("rdy",                1, DIR_S_TO_M),
    ("addr", "address_width", DIR_M_TO_S),
    ("di",      "data_width", DIR_M_TO_S),
    ("do",      "data_width", DIR_S_TO_M),
]

# DRP Interface ------------------------------------------------------------------------------------

class DRPInterface(Record):
    def __init__(self, address_width=9, data_width=16):
        Record.__init__(self, set_layout_parameters(_drp_layout,
            address_width = address_width,
            data_width    = data_width,
        ))

# DRP Mux ------------------------------------------------------------------------------------------

class DRPMux(LiteXModule, DRPInterface):
    def __init__(self, **kwargs):
        DRPInterface.__init__(self, **kwargs)
        self.sel = Signal(4)
        self.interfaces = []

    def add_interface(self, interface):
        self.interfaces.append(interface)

    def do_finalize(self):
        assert len(self.interfaces) <= 16
        cases = {}
        for i, interface in enumerate(self.interfaces):
            cases[i] = interface.connect(self)
        self.comb += Case(self.sel, cases)

# DRP Control --------------------------------------------------------------------------------------

class DRPControl(LiteXModule):
    def __init__(self, drp):
        aw = len(drp.addr)
        self._addr  = CSRStorage(aw, description=f"DRP Address ({aw} bits).")
        self._di    = CSRStorage(16, description="DRP Data In (16 bits) for write operation.")
        self._do    = CSRStatus(16,  description="DRP Data Out (16 bits) for read operation.")
        self._we    = CSRStorage(1,  description="DRP Write Enable.")
        self._start = CSRStorage(1,  description="Write to initiate DRP operation.")
        self._done  = CSRStatus(1,   description="DRP operation is complete.")

        # # #

        # Clk.
        self.comb += drp.clk.eq(ClockSignal("sys"))

        # FSM.
        self.fsm = fsm = ResetInserter()(FSM(reset_state="IDLE"))
        self.comb += fsm.reset.eq(self._start.wr_stb)

        fsm.act("IDLE",
            NextState("ACCESS")
        )
        fsm.act("ACCESS",
            drp.en.eq(1),
            drp.we.eq(self._we.storage),
            drp.addr.eq(self._addr.storage),
            drp.di.eq(self._di.storage),
            NextState("WAIT")
        )
        fsm.act("WAIT",
            If(drp.rdy,
                NextValue(self._do.status, drp.do),
                NextState("DONE")
            )
        )
        fsm.act("DONE",
            self._done.status.eq(1)
        )
