"""
SkewBuffer - Input skew buffers for systolic array wavefront injection.

The SkewBuffer provides the staggered timing needed for systolic array operation.
For matrix multiply C = A @ B:
- A rows enter from the left, row i delayed by i cycles
- B columns enter from the top, column j delayed by j cycles

This creates the diagonal wavefront pattern where PE[i,j] receives its first
valid (a,b) pair at cycle (i + j).

Architecture:
                         SRAM Read Pipeline
                               │
                    ┌──────────┴──────────┐
                    │    Skew Buffer      │
                    │                     │
          Lane 0 ───┤→ [      ] ──────────┼──→ Array in_0
          Lane 1 ───┤→ [REG   ] ──────────┼──→ Array in_1
          Lane 2 ───┤→ [REG][REG] ────────┼──→ Array in_2
          Lane 3 ───┤→ [REG][REG][REG] ───┼──→ Array in_3
                    │     ...             │
                    └─────────────────────┘

Each lane i has i pipeline registers, creating the skew pattern.
Data entering lane 0 appears immediately; lane N-1 appears N-1 cycles later.

Memory Timing (250MHz, 4-cycle SRAM):
    Cycle 0: Issue read request
    Cycle 1: Address decode
    Cycle 2: Bitline sense
    Cycle 3: Output mux
    Cycle 4: Data valid at skew buffer input
    Cycle 4+i: Data valid at array input for lane i
"""

from amaranth import Array, Module, Mux, Signal, signed, unsigned
from amaranth.lib.wiring import Component, In, Out

from ..config import SystolicConfig


class SkewBuffer(Component):
    """
    Skew buffer for one dimension of systolic array input.

    Implements N lanes where lane i has i stages of delay.
    Used for both A (row) and B (column) inputs.

    Ports:
        in_data_0..N: Input data for each lane (from SRAM read)
        in_valid: Input data is valid
        out_data_0..N: Skewed output data for each lane
        out_valid_0..N: Per-lane valid signals
        flush: Clear all pipeline registers

    Parameters:
        num_lanes: Number of parallel lanes (array rows or columns)
        data_width: Width of each data element in bits
        name_prefix: Prefix for signal names ("a" or "b")
    """

    def __init__(self, num_lanes: int, data_width: int, name_prefix: str = ""):
        self.num_lanes = num_lanes
        self.data_width = data_width
        self.name_prefix = name_prefix

        ports = {
            "in_valid": In(1),
            "flush": In(1),
        }

        # Per-lane input and output ports
        for i in range(num_lanes):
            ports[f"in_data_{i}"] = In(signed(data_width))
            ports[f"out_data_{i}"] = Out(signed(data_width))
            ports[f"out_valid_{i}"] = Out(1)

        super().__init__(ports)

    def elaborate(self, _platform):
        m = Module()

        n = self.num_lanes
        w = self.data_width

        # Create skew pipeline for each lane
        # Lane i has i stages of delay
        for lane in range(n):
            in_data = getattr(self, f"in_data_{lane}")
            out_data = getattr(self, f"out_data_{lane}")
            out_valid = getattr(self, f"out_valid_{lane}")

            if lane == 0:
                # Lane 0: no delay, direct pass-through
                m.d.comb += [
                    out_data.eq(in_data),
                    out_valid.eq(self.in_valid),
                ]
            else:
                # Lane i: i stages of pipeline registers
                data_pipe = [
                    Signal(signed(w), name=f"{self.name_prefix}_pipe_{lane}_{stage}")
                    for stage in range(lane)
                ]
                valid_pipe = [
                    Signal(name=f"{self.name_prefix}_valid_{lane}_{stage}") for stage in range(lane)
                ]

                # First stage from input
                with m.If(self.flush):
                    m.d.sync += [
                        data_pipe[0].eq(0),
                        valid_pipe[0].eq(0),
                    ]
                with m.Else():
                    m.d.sync += [
                        data_pipe[0].eq(in_data),
                        valid_pipe[0].eq(self.in_valid),
                    ]

                # Chain remaining stages
                for stage in range(1, lane):
                    with m.If(self.flush):
                        m.d.sync += [
                            data_pipe[stage].eq(0),
                            valid_pipe[stage].eq(0),
                        ]
                    with m.Else():
                        m.d.sync += [
                            data_pipe[stage].eq(data_pipe[stage - 1]),
                            valid_pipe[stage].eq(valid_pipe[stage - 1]),
                        ]

                # Output from last stage
                m.d.comb += [
                    out_data.eq(data_pipe[-1]),
                    out_valid.eq(valid_pipe[-1]),
                ]

        return m


class SRAMReadScheduler(Component):
    """
    Schedules staggered SRAM reads for systolic array feeding.

    For an NxN array computing over K iterations:
    - Issues read requests in a pattern that, combined with skew buffers,
      produces the correct wavefront timing
    - Handles SRAM latency by pipelining requests

    The two read ports are independent: a bank group may return its row for
    ``k`` a few clocks after the other group returns its row for the same
    ``k``.  Requests are therefore tagged by their position in the request
    stream, and each port's returns fill that request's slot.  The result for
    ``k`` leaves only when both slots are full, in request order.  A port that
    is late never loses what the other port already returned, and a valid pulse
    with no outstanding request is ignored rather than paired with a later one.

    ``capacity`` bounds the requests in flight.  It is an explicit storage
    budget, not a function of how long the scheduler runs: at most that many A
    and B results are retained.  When one port is slower than the other, the
    scheduler stops issuing at that bound until an older request retires.

    Timing (4-cycle SRAM, parallel read):
        Cycle 0: Issue read for k=0 (all rows of A, all cols of B)
        Cycle 4: Data arrives at skew buffer inputs
        Cycle 4: Lane 0 data enters array
        Cycle 5: Lane 1 data enters array
        ...
        Cycle 4+N-1: Lane N-1 data enters array
        Cycle 5: Issue read for k=1
        ...

    Ports:
        start: Begin a new matmul operation
        a_base_addr: Base address of A in scratchpad
        b_base_addr: Base address of B in scratchpad
        k_dim: Inner dimension (number of k iterations)

        sp_a_read_req: Scratchpad A read request
        sp_a_read_addr: Scratchpad A read address
        sp_a_read_data: Scratchpad A read data (packed rows)
        sp_a_read_valid: Scratchpad A data valid

        sp_b_read_req: Scratchpad B read request
        sp_b_read_addr: Scratchpad B read address
        sp_b_read_data: Scratchpad B read data (packed cols)
        sp_b_read_valid: Scratchpad B data valid

        out_valid: Both operands for the oldest outstanding k are available
        out_a_valid: Port A's operand for the oldest outstanding k is available
        out_b_valid: Port B's operand for the oldest outstanding k is available
        busy: Operation in progress
        done: Operation complete
        capacity: Requests in flight the scheduler may retain
    """

    def __init__(self, config: SystolicConfig, capacity: int | None = None):
        self.config = config
        if capacity is None:
            # Enough for the two port pipelines to run apart, while remaining a
            # small, fixed window rather than growing with the run.
            capacity = max(2, 2 * max(1, config.spad_read_delay))
        if capacity < 1:
            raise ValueError(f"capacity must be positive, got {capacity}")
        self.capacity = capacity

        total_rows = config.grid_rows * config.tile_rows
        total_cols = config.grid_cols * config.tile_cols

        ports = {
            # Control
            "start": In(1),
            "a_base_addr": In(32),
            "b_base_addr": In(32),
            "k_dim": In(16),
            # Scratchpad A interface
            "sp_a_read_req": Out(1),
            "sp_a_read_addr": Out(32),
            "sp_a_read_data": In(unsigned(config.sp_width)),
            "sp_a_read_valid": In(1),
            # Scratchpad B interface
            "sp_b_read_req": Out(1),
            "sp_b_read_addr": Out(32),
            "sp_b_read_data": In(unsigned(config.sp_width)),
            "sp_b_read_valid": In(1),
            # Status
            "out_valid": Out(1),
            "out_a_valid": Out(1),
            "out_b_valid": Out(1),
            "busy": Out(1),
            "done": Out(1),
            # Current k index (for external use)
            "current_k": Out(16),
        }

        # Unpacked output data (one element per row/col)
        for i in range(total_rows):
            ports[f"out_a_{i}"] = Out(signed(config.input_bits))
        for j in range(total_cols):
            ports[f"out_b_{j}"] = Out(signed(config.weight_bits))

        super().__init__(ports)

    def elaborate(self, _platform):
        m = Module()
        cfg = self.config

        total_rows = cfg.grid_rows * cfg.tile_rows
        total_cols = cfg.grid_cols * cfg.tile_cols
        depth = self.capacity
        index_bits = max(1, (depth - 1).bit_length())

        # Counters, in request order.  A request is "k", which is the position in
        # the stream: `issued` is the next k to ask for, `retired` the next k to
        # emit, and a_head/b_head the next k each port is expected to return.
        # They are one bit wider than k_dim so the terminal increment cannot wrap.
        running = Signal()
        k_limit = Signal(16)
        issued = Signal(17)
        retired = Signal(17)
        a_head = Signal(17)
        b_head = Signal(17)

        # Latched addresses
        a_base = Signal(32)
        b_base = Signal(32)

        # One retained result per request in flight, indexed by k modulo depth.
        a_data = [Signal(unsigned(cfg.sp_width), name=f"a_slot_{i}") for i in range(depth)]
        b_data = [Signal(unsigned(cfg.sp_width), name=f"b_slot_{i}") for i in range(depth)]
        a_ok = [Signal(name=f"a_ok_{i}") for i in range(depth)]
        b_ok = [Signal(name=f"b_ok_{i}") for i in range(depth)]

        retire_index = Signal(index_bits)
        a_index = Signal(index_bits)
        b_index = Signal(index_bits)
        m.d.comb += [
            retire_index.eq(retired % depth),
            a_index.eq(a_head % depth),
            b_index.eq(b_head % depth),
        ]

        # A pulse with no outstanding request is stale: it belongs to an older
        # run or an older request that was already retired.  Never turn it into
        # evidence for the next request.
        a_return = Signal()
        b_return = Signal()
        m.d.comb += [
            a_return.eq(self.sp_a_read_valid & (a_head < issued)),
            b_return.eq(self.sp_b_read_valid & (b_head < issued)),
        ]

        # The oldest outstanding request can retire only when both ports have
        # filled its slot.  An arriving value participates in this same clock.
        a_for_retire = Signal()
        b_for_retire = Signal()
        a_ready = Signal()
        b_ready = Signal()
        have_request = Signal()
        pair_ready = Signal()
        m.d.comb += [
            a_for_retire.eq(a_return & (a_head == retired)),
            b_for_retire.eq(b_return & (b_head == retired)),
            a_ready.eq(Array(a_ok)[retire_index] | a_for_retire),
            b_ready.eq(Array(b_ok)[retire_index] | b_for_retire),
            have_request.eq(retired < issued),
            pair_ready.eq(have_request & a_ready & b_ready),
        ]

        # A retiring request frees its window slot in this clock, so the next
        # request may be issued in the same clock.  That keeps the steady state
        # at one k per clock when both ports return together.
        issue_now = Signal()
        m.d.comb += [
            issue_now.eq(
                running
                & (issued < k_limit)
                & ((issued - retired - pair_ready) < depth)
            ),
            self.sp_a_read_req.eq(issue_now),
            self.sp_b_read_req.eq(issue_now),
            self.sp_a_read_addr.eq(a_base + issued),
            self.sp_b_read_addr.eq(b_base + issued),
        ]

        a_value = Signal(unsigned(cfg.sp_width))
        b_value = Signal(unsigned(cfg.sp_width))
        m.d.comb += [
            a_value.eq(Mux(a_for_retire, self.sp_a_read_data, Array(a_data)[retire_index])),
            b_value.eq(Mux(b_for_retire, self.sp_b_read_data, Array(b_data)[retire_index])),
            self.out_valid.eq(pair_ready),
            self.out_a_valid.eq(have_request & a_ready),
            self.out_b_valid.eq(have_request & b_ready),
        ]

        # Unpack A data (one element per row) and B data (one per column).  The
        # side that is ready exposes its own value even while the other is late.
        for i in range(total_rows):
            start_bit = i * cfg.input_bits
            end_bit = start_bit + cfg.input_bits
            m.d.comb += getattr(self, f"out_a_{i}").eq(
                Mux(self.out_a_valid, a_value[start_bit:end_bit], 0)
            )
        for j in range(total_cols):
            start_bit = j * cfg.weight_bits
            end_bit = start_bit + cfg.weight_bits
            m.d.comb += getattr(self, f"out_b_{j}").eq(
                Mux(self.out_b_valid, b_value[start_bit:end_bit], 0)
            )

        last_retire = Signal()
        m.d.comb += [
            last_retire.eq(pair_ready & ((retired + 1) >= k_limit)),
            self.done.eq((running & (k_limit == 0)) | last_retire),
            self.busy.eq(running),
            self.current_k.eq(retired[:16]),
        ]

        # Accept a run when idle or in the clock the last one reports done (the
        # host may keep the stream back-to-back).  Its request window starts
        # empty, so no result from the previous run can appear as the new
        # run's first one.
        accept_start = Signal()
        m.d.comb += accept_start.eq(self.start & (~running | self.done))
        with m.If(accept_start):
            m.d.sync += [
                running.eq(1),
                k_limit.eq(self.k_dim),
                a_base.eq(self.a_base_addr),
                b_base.eq(self.b_base_addr),
                issued.eq(0),
                retired.eq(0),
                a_head.eq(0),
                b_head.eq(0),
            ]
            for i in range(depth):
                m.d.sync += [a_ok[i].eq(0), b_ok[i].eq(0)]

        with m.Elif(running):
            # A port's value lands in the slot of the request it answers, not in
            # the oldest free slot: the two ports may be at different k.
            for i in range(depth):
                with m.If(a_return & (a_index == i)):
                    m.d.sync += [a_data[i].eq(self.sp_a_read_data), a_ok[i].eq(1)]
                with m.If(b_return & (b_index == i)):
                    m.d.sync += [b_data[i].eq(self.sp_b_read_data), b_ok[i].eq(1)]

            with m.If(a_return):
                m.d.sync += a_head.eq(a_head + 1)
            with m.If(b_return):
                m.d.sync += b_head.eq(b_head + 1)
            with m.If(issue_now):
                m.d.sync += issued.eq(issued + 1)

            # Retiring clears the slots after any same-clock return has filled
            # them, so a value cannot be consumed again by the next request.
            with m.If(pair_ready):
                m.d.sync += retired.eq(retired + 1)
                for i in range(depth):
                    with m.If(retire_index == i):
                        m.d.sync += [a_ok[i].eq(0), b_ok[i].eq(0)]

            with m.If(self.done):
                m.d.sync += running.eq(0)

        return m


class SkewedArrayFeeder(Component):
    """
    Complete skewed feeding system for systolic array.

    Combines:
    - SRAM read scheduler (handles memory latency)
    - A skew buffer (row delays)
    - B skew buffer (column delays)

    Data flow:
        Scratchpad ──→ Read Scheduler ──→ Skew Buffers ──→ Systolic Array

    Memory organization (after BlockMover transpose):
        Scratchpad A banks: Row k of A stored at address k
            Read produces: [A[0,k], A[1,k], ..., A[N-1,k]] (column k of A^T = row k of A)
            Actually for row-major A: [A[k,0], A[k,1], ..., A[k,N-1]]

        Scratchpad B banks: Column k of B stored at address k (transposed by BlockMover)
            Read produces: [B[0,k], B[1,k], ..., B[N-1,k]] = column k of B

    For C = A @ B, at iteration k:
        - Feed A[*,k] to left edge (row k of A, becomes column vector)
        - Feed B[k,*] to top edge (row k of B^T = column k of B)

    Wait, let me reconsider the data layout more carefully:

    For systolic array computing C[i,j] = sum_k A[i,k] * B[k,j]:
        - Row i of array needs A[i,0], A[i,1], ..., A[i,K-1] over time
        - Column j of array needs B[0,j], B[1,j], ..., B[K-1,j] over time

    Memory layout for feeding:
        - A stored row-major: A[i,*] is contiguous
          For k=0: feed A[0,0] to row 0, A[1,0] to row 1, etc.
          This requires reading column k of A, which means strided access
          OR store A transposed: A^T[k,*] = A[*,k] is contiguous

        - B stored column-major (transposed by BlockMover): B^T[j,*] = B[*,j] is contiguous
          For k=0: feed B[0,0] to col 0, B[0,1] to col 1, etc.
          This is row k of B, which is contiguous in original B

    Simplest approach: Both A and B stored with k as the row index
        - A bank: address k contains [A[0,k], A[1,k], ..., A[N-1,k]]
        - B bank: address k contains [B[k,0], B[k,1], ..., B[M-1,0]]

    This means:
        - A is stored transposed (column-major)
        - B is stored row-major (natural for feeding columns to array)

    Actually, let's match the typical convention:
        - A stored row-major in original DRAM, BlockMover loads without transpose
          Scratchpad A: address i contains row i of A = [A[i,0], A[i,1], ...]
        - B stored row-major in DRAM, BlockMover transposes during load
          Scratchpad B: address j contains column j of B = [B[0,j], B[1,j], ...]

    For matmul iteration k:
        - Need A[*,k]: this is column k of A, requires reading all rows
          With row-major storage, this is strided - not ideal
        - Need B[k,*]: this is row k of B, but we stored columns
          With column-major (transposed) storage, we read address k and get [B[k,0], B[k,1], ...]
          Wait, that's wrong. If address j has column j, then to get row k we need all addresses.

    Let me think again about the standard approach:

    For weight-stationary (B stationary):
        - Preload B into array (one column at a time, stays in place)
        - Stream A through (row at a time)

    For output-stationary (C stationary):
        - Stream both A and B
        - A[i,k] enters at row i, time offset by i
        - B[k,j] enters at col j, time offset by j

    The key insight: for each k iteration, we need:
        - One element per array row from A: specifically A[row, k]
        - One element per array column from B: specifically B[k, col]

    Memory organization for efficient access:
        - Store A in "k-major" order: address k has [A[0,k], A[1,k], ..., A[rows-1,k]]
          This means A is stored transposed!
        - Store B in "k-major" order: address k has [B[k,0], B[k,1], ..., B[k,cols-1]]
          This means B is stored normally (row-major)

    BlockMover responsibility:
        - When loading A from DRAM (row-major), transpose to column-major in scratchpad
        - When loading B from DRAM (row-major), store directly (already correct layout)

    Or alternatively, require software to prepare data in the right layout.

    For this implementation, I'll document the expected layout and assume BlockMover handles it.

    Ports:
        start: Begin feeding sequence
        a_base_addr: Base address of A data in scratchpad
        b_base_addr: Base address of B data in scratchpad
        k_dim: Number of k iterations

        Scratchpad interfaces (directly connected)

        Array outputs (directly connected to systolic array inputs)

        Status signals
    """

    def __init__(self, config: SystolicConfig):
        self.config = config

        total_rows = config.grid_rows * config.tile_rows
        total_cols = config.grid_cols * config.tile_cols

        ports = {
            # Control
            "start": In(1),
            "a_base_addr": In(32),
            "b_base_addr": In(32),
            "k_dim": In(16),
            # Scratchpad A interface
            "sp_a_read_req": Out(1),
            "sp_a_read_addr": Out(32),
            "sp_a_read_data": In(unsigned(config.sp_width)),
            "sp_a_read_valid": In(1),
            # Scratchpad B interface
            "sp_b_read_req": Out(1),
            "sp_b_read_addr": Out(32),
            "sp_b_read_data": In(unsigned(config.sp_width)),
            "sp_b_read_valid": In(1),
            # Status
            "busy": Out(1),
            "done": Out(1),
            "feeding": Out(1),  # Currently outputting valid data to array
        }

        # Skewed outputs to systolic array
        for i in range(total_rows):
            ports[f"array_in_a_{i}"] = Out(signed(config.input_bits))
            ports[f"array_in_a_valid_{i}"] = Out(1)
        for j in range(total_cols):
            ports[f"array_in_b_{j}"] = Out(signed(config.weight_bits))
            ports[f"array_in_b_valid_{j}"] = Out(1)

        super().__init__(ports)

    def elaborate(self, _platform):
        m = Module()
        cfg = self.config

        total_rows = cfg.grid_rows * cfg.tile_rows
        total_cols = cfg.grid_cols * cfg.tile_cols

        # Instantiate read scheduler
        scheduler = SRAMReadScheduler(cfg)
        m.submodules.scheduler = scheduler

        # Instantiate skew buffers
        a_skew = SkewBuffer(total_rows, cfg.input_bits, "a")
        b_skew = SkewBuffer(total_cols, cfg.weight_bits, "b")
        m.submodules.a_skew = a_skew
        m.submodules.b_skew = b_skew

        # Connect control signals
        m.d.comb += [
            scheduler.start.eq(self.start),
            scheduler.a_base_addr.eq(self.a_base_addr),
            scheduler.b_base_addr.eq(self.b_base_addr),
            scheduler.k_dim.eq(self.k_dim),
        ]

        # Connect scratchpad interfaces (pass through)
        m.d.comb += [
            self.sp_a_read_req.eq(scheduler.sp_a_read_req),
            self.sp_a_read_addr.eq(scheduler.sp_a_read_addr),
            scheduler.sp_a_read_data.eq(self.sp_a_read_data),
            scheduler.sp_a_read_valid.eq(self.sp_a_read_valid),
            self.sp_b_read_req.eq(scheduler.sp_b_read_req),
            self.sp_b_read_addr.eq(scheduler.sp_b_read_addr),
            scheduler.sp_b_read_data.eq(self.sp_b_read_data),
            scheduler.sp_b_read_valid.eq(self.sp_b_read_valid),
        ]

        # Connect scheduler outputs to skew buffer inputs
        m.d.comb += [
            a_skew.in_valid.eq(scheduler.out_valid),
            b_skew.in_valid.eq(scheduler.out_valid),
            a_skew.flush.eq(0),  # Could connect to a reset signal
            b_skew.flush.eq(0),
        ]

        for i in range(total_rows):
            m.d.comb += getattr(a_skew, f"in_data_{i}").eq(getattr(scheduler, f"out_a_{i}"))

        for j in range(total_cols):
            m.d.comb += getattr(b_skew, f"in_data_{j}").eq(getattr(scheduler, f"out_b_{j}"))

        # Connect skew buffer outputs to array interface
        for i in range(total_rows):
            m.d.comb += [
                getattr(self, f"array_in_a_{i}").eq(getattr(a_skew, f"out_data_{i}")),
                getattr(self, f"array_in_a_valid_{i}").eq(getattr(a_skew, f"out_valid_{i}")),
            ]

        for j in range(total_cols):
            m.d.comb += [
                getattr(self, f"array_in_b_{j}").eq(getattr(b_skew, f"out_data_{j}")),
                getattr(self, f"array_in_b_valid_{j}").eq(getattr(b_skew, f"out_valid_{j}")),
            ]

        # Status outputs
        # feeding is true when any skew buffer output is valid
        any_a_valid = Signal()
        any_b_valid = Signal()

        m.d.comb += any_a_valid.eq(0)
        m.d.comb += any_b_valid.eq(0)

        for i in range(total_rows):
            m.d.comb += any_a_valid.eq(any_a_valid | getattr(a_skew, f"out_valid_{i}"))
        for j in range(total_cols):
            m.d.comb += any_b_valid.eq(any_b_valid | getattr(b_skew, f"out_valid_{j}"))

        m.d.comb += [
            self.busy.eq(scheduler.busy | any_a_valid | any_b_valid),
            self.done.eq(scheduler.done & ~any_a_valid & ~any_b_valid),
            self.feeding.eq(any_a_valid & any_b_valid),
        ]

        return m
