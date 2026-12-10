"""
ResultPath - the L1 -> L2 hop: the fabric's results into the Combiner.

In the KPU's CSP model (kpu-sim, ``docs/01-architecture/kpu-execution-model.md``) the
result path takes the fabric's results from L1 into L2, where the Combiner merges them
(#68). This process holds the tile's L1 result buffers and writes their rows into the
Combiner (``memory/combiner.py``): its write port, shared with the BlockMover's inbound
leg, which writes only in the clocks this process leaves free.

- The **north** result buffers (output-stationary) take the C tile the fabric sends
  north at the end of a reduction; the **south** ones (weight- and input-stationary)
  take the partial sums leaving the bottom row. Each turns its columns back into
  row-major rows (``memory/stream_buffer.py``). ``stationary`` picks the side.
- A **result tile** is described by the Streamer when it starts the COMPUTE that
  produces it (``tile_*``): its Combiner rows (``rd``, ``rows``), merge or overwrite
  (``accumulate``), the epilogue code, and the command's ID and ``cmd_sync``. The
  descriptors wait in an in-order queue (the Streamer starts a producing command only
  when the queue has room, ``tile_ready``), and the rows that arrive fill the oldest.

**The process:**

- *Inputs:* the result tiles' descriptors, in order; the fabric's result rows, through
  the L1 result buffers. Its Combiner slot was taken by the Streamer's ``ACQUIRE`` as the
  COMPUTE started.
- *Fires* on every result row as it leaves an L1 result buffer: the row is written into
  the Combiner at once, against the head descriptor. The row's ownership is therefore
  always answerable, and a row's data alone never identifies its state:

  - a **legal** row is a row the head descriptor expects (a legal all-zero row is still
    legal);
  - a **spurious** row (``RESULT_WITHOUT_COMMAND``) arrives with no descriptor registered.
    It is never written to the Combiner, so it cannot enter a block's legal output, and it
    never stalls another block's rows: the descriptor FIFO and the row counters keep their
    state, so a later registered block still delivers its rows at their original positions;
  - a **missing** result is a registered descriptor whose rows have stopped arriving while
  it still waits at the head. The path counts registrations against completions, so
  ``row_pending`` names every registered-but-unfinished tile and ``row_missing`` the subset
  whose first row has already appeared (a tile merely waiting for its first row is normal
  in-flight work). Both settle within two system clocks of the registration or completion
  handshake (``missing_latency``): a descriptor is never retired on data, only once its exact
  number of rows have been written, so a missing block can never be mistaken for a finished
  legal all-zero one.

  The result buffers give the fabric backpressure while the path holds a row it cannot
  place (their ``credit_j``), so the in-flight rows the path accepts keep the buffers'
  capacity: an over-capacity arrival is refused at the edge and seen here as a buffer
  overflow, never as silently dropped storage. ``row_capacity``/``row_full`` report that
  capacity from the result interface, and ``tile_capacity``/``tile_full`` the descriptor
  queue's.
- *Outputs:* the rows in the Combiner; once a tile's last row is in, the ``result``
  event (``result_id``, ``result_sync``), on which ``SystolicTop`` emits the Combiner
  slot's tile-ready token (``SIGNAL``) to the BlockMover's outbound leg. A tile of an
  untracked command (``hold``) also completes that command then (``held``).
- *Credits returned:* none (the L1 result buffers have no credits: the schedule keeps
  them from overflowing, and an overflow is an error).

``error`` (sticky) and ``error_kind`` (``L1Error``, from the clock ``error`` rises): a
row without a descriptor (``RESULT_WITHOUT_COMMAND``), two OS results meeting on a north
link (``array_out_collision``), or a result buffer overflowing. A registered tile whose
results stop is the non-sticky ``row_missing`` status, not a fault: a late but legal row
clears it, while a spurious row is always an error. A valid schedule never raises ``error``.
"""

from amaranth import Cat, Module, Mux, Signal, signed
from amaranth.lib.fifo import SyncFIFO
from amaranth.lib.wiring import Component, In, Out

from ..config import Dataflow, SystolicConfig
from ..errors import FirstErrorKind, L1Error
from ..memory.stream_buffer import ResultBuffers
from .sync import Sync


def result_tile_layout(config: SystolicConfig) -> list[tuple[str, object]]:
    """A result tile's descriptor fields, in the order the queue packs them."""
    rows = config.grid_rows * config.tile_rows
    block = min(config.sp_width // config.input_bits, config.sp_width // config.weight_bits)
    return [("rd", 32), ("accumulate", 1), ("rows", range(block + rows + 1)),
            ("hold", 1), ("id", 8), ("sync", Sync.BITS), ("epilogue", 4)]  # fmt: skip


class ResultPath(Component):
    """The result path (see the module docstring).

    Ports:
        tile_valid, tile_ready, tile_<field>: a result tile's descriptor
            (``result_tile_layout``), taken in the clock ``tile_valid`` is high (the
            Streamer raises it only with ``tile_ready``)
        tile_full, tile_capacity: the descriptor queue is full, and its depth: the
            registered work the result interface can hold, visible in the clock a
            descriptor is accepted or retired
        stationary: The fabric's mode (0 = OS: the north buffers; 1 = the south ones)
        array_out_c_*, array_out_c_valid_*, array_out_psum_*, array_out_psum_valid_*,
            array_out_collision: The fabric's result edges (see ``SystolicArray``)
        combiner_write_req, combiner_write_addr, combiner_write_data,
            combiner_accumulate, combiner_write_epilogue: The Combiner's write port
        result, result_id, result_sync: A tile's results are in the Combiner
        held, held_id, held_sync: An untracked command's results are in: it completes
        busy: A tile is queued or a result buffer holds rows
        row_tile_id, row_block, row_index: The block (the head descriptor's id) and
            row a result interface row belongs to, valid with ``combiner_write_req`` and
            stable in the two clocks after the row's ownership is settled
        row_pending: A registered tile still waits for rows (its last row is not in yet)
        row_missing: A registered, started tile is still unfinished (its last row has not
            arrived): a missing result, distinct from a finished legal all-zero tile
        row_full, row_capacity: The result buffers' in-flight row capacity is exhausted,
            and its depth
        error, error_kind: Sticky schedule error, and the first one's ``L1Error``
    """

    # The registered/pending and the started/missing status are each one register off the
    # tile or fabric handshake, so an ownership or completion change is visible within two
    # system clocks.
    MISSING_LATENCY = 2

    # Each result buffer and the kind its error reports (an overflow)
    L1_UNITS = (
        ("north", L1Error.NORTH_RESULT_OVERFLOW),
        ("south", L1Error.SOUTH_RESULT_OVERFLOW),
    )

    def __init__(self, config: SystolicConfig):
        self.config = config
        rows = config.grid_rows * config.tile_rows
        cols = config.grid_cols * config.tile_cols
        self.rows, self.cols = rows, cols
        self.block = min(
            config.sp_width // config.input_bits, config.sp_width // config.weight_bits
        )
        self.supports_os = bool(config.dataflow & Dataflow.OUTPUT_STATIONARY)
        self.supports_stationary = bool(
            config.dataflow & (Dataflow.A_STATIONARY | Dataflow.B_STATIONARY)
        )
        self.layout = result_tile_layout(config)
        ports: dict[str, object] = {"tile_valid": In(1), "tile_ready": Out(1)}
        for name, shape in self.layout:
            ports[f"tile_{name}"] = In(shape)
        ports["tile_full"] = Out(1)
        ports["tile_capacity"] = Out(8)
        ports.update(
            {
                "stationary": In(1),
                "combiner_write_req": Out(1),
                "combiner_write_addr": Out(32),
                "combiner_write_data": Out(signed(config.combiner_width)),
                "combiner_write_epilogue": Out(4),
                "combiner_accumulate": Out(1),
                "result": Out(1),
                "result_id": Out(8),
                "result_sync": Out(Sync.BITS),
                "held": Out(1),
                "held_id": Out(8),
                "held_sync": Out(Sync.BITS),
                "busy": Out(1),
                "row_tile_id": Out(8),
                "row_block": Out(8),
                "row_index": Out(range(self.block + rows + 1)),
                "row_pending": Out(1),
                "row_missing": Out(1),
                "row_full": Out(1),
                "row_capacity": Out(8),
                "error": Out(1),
                "error_kind": Out(4),
                "array_out_collision": In(1),
            }
        )
        for j in range(cols):
            ports[f"array_out_c_{j}"] = In(signed(config.acc_bits))
            ports[f"array_out_c_valid_{j}"] = In(1)
            ports[f"array_out_psum_{j}"] = In(signed(config.acc_bits))
            ports[f"array_out_psum_valid_{j}"] = In(1)
        super().__init__(ports)  # type: ignore[arg-type]

        # L1's result buffers, built here so kpu_gen.trace's probes reach them (None: the
        # dataflow lacks the side)
        C = cols
        self.north = (
            ResultBuffers(C, C + 1, config.acc_bits, drain_gate=True)
            if self.supports_os
            else None
        )
        self.south = (
            ResultBuffers(C, C + 1, config.acc_bits, drain_gate=True)
            if self.supports_stationary
            else None
        )

    def elaborate(self, _platform):
        m = Module()
        cfg = self.config
        R, C, KB = self.rows, self.cols, self.block
        north, south = self.north, self.south

        # Result tiles in flight: where their rows go. Deep enough for every tile in
        # flight: a command's last row is written about D + R + C + KB clocks after it
        # starts, and streams start R or more apart
        width = sum(Signal(shape).shape().width for _, shape in self.layout)
        depth = 2 + -(-(cfg.spad_read_delay + 6 + R + C + KB) // R)
        depth = max(4, depth)
        m.submodules.results = res_q = SyncFIFO(width=width, depth=depth)
        m.d.comb += [
            res_q.w_en.eq(self.tile_valid),
            res_q.w_data.eq(Cat(*(getattr(self, f"tile_{name}") for name, _ in self.layout))),
            self.tile_ready.eq(res_q.w_rdy),
            self.tile_full.eq(~res_q.w_rdy),
            self.tile_capacity.eq(depth),
        ]
        tile, offset = {}, 0
        for name, shape in self.layout:
            w = Signal(shape).shape().width
            tile[name] = res_q.r_data[offset : offset + w]
            offset += w

        def result_side(rb: ResultBuffers, *, stationary: bool):
            """Take one side's fabric edge (stationary selects north (0) or south (1)).

            The fabric is push-only with no flow control, so the L1 buffers take every
            edge row as before; the schedule keeps them from overflowing. The rows'
            ownership is settled at the buffers' output, where the head descriptor is
            known, not here at the edge (a result may legitimately arrive a few clocks
            before the descriptor that names it).
            """
            edge = "psum" if stationary else "c"
            selected = self.stationary if stationary else ~self.stationary
            for j in range(C):
                m.d.comb += [
                    getattr(rb, f"in_{j}").eq(getattr(self, f"array_out_{edge}_{j}")),
                    getattr(rb, f"in_valid_{j}").eq(
                        selected & getattr(self, f"array_out_{edge}_valid_{j}")
                    ),
                ]

        if north is not None:
            m.submodules.north_results = north
            result_side(north, stationary=False)
        if south is not None:
            m.submodules.south_results = south
            result_side(south, stationary=True)

        # A result row arriving on the fabric edge this clock (the active side's columns).
        # This is the schedule's true activity: the L1 buffers add their own latency and, in
        # the stationary dataflow, legal rows are spaced several clocks apart at the output.
        if north is not None and south is not None:
            edge_n = Cat(*(getattr(self, f"array_out_c_valid_{j}") for j in range(C))).any()
            edge_s = Cat(*(getattr(self, f"array_out_psum_valid_{j}") for j in range(C))).any()
            edge_active = Mux(self.stationary, edge_s, edge_n)
        elif north is not None:
            edge_active = Cat(
                *(getattr(self, f"array_out_c_valid_{j}") for j in range(C))
            ).any()
        else:
            edge_active = Cat(
                *(getattr(self, f"array_out_psum_valid_{j}") for j in range(C))
            ).any()

        error = Signal()
        local_kind = Signal(4)  # the first of this process's own errors

        def fault(k: L1Error):
            m.d.sync += error.eq(1)
            with m.If(~error):
                m.d.sync += local_kind.eq(k)

        # The rows: L1 result buffers -> Combiner rows
        row_count = Signal(range(KB + R + 1))
        row_valid = Signal()
        row_data = Signal(cfg.combiner_width)
        if north is not None and south is not None:
            m.d.comb += [
                row_valid.eq(Mux(self.stationary, south.out_valid, north.out_valid)),
                row_data.eq(Mux(self.stationary, south.out_data, north.out_data)),
            ]
        else:
            rb = north if north is not None else south
            m.d.comb += [row_valid.eq(rb.out_valid), row_data.eq(rb.out_data)]

        # A one-row isolation register at the L1 output, used only for a row with no
        # registered owner (no head tile, or the head tile's row count already spent). That
        # spurious row is held and dropped without a Combiner write and without touching the
        # descriptor queue, so it can never enter a block's legal output or take a later
        # block's row position. A row with an owner passes straight through (no register),
        # keeping the conflict-free full line rate: back-to-back owned rows fire every clock.
        skid_valid = Signal()
        skid_data = Signal(cfg.combiner_width)
        skid_spurious = Signal()

        # The head tile still expects a row: rows already written are below its count.
        head_wants_row = res_q.r_rdy & (row_count < tile["rows"])
        # Owned rows always drain (the register is bypassed). An unowned row drains only to
        # free a spurious row the isolation register already holds; the first unowned row is
        # held in the buffers and latched, so it is never silently popped and lost.
        drain_enable = head_wants_row | skid_spurious
        for rb in (north, south):
            if rb is not None:
                m.d.comb += rb.drain_enable.eq(drain_enable)
        # A row the buffers present but the gate refuses to pop: no registered work owns it
        # (or the head count is spent). It never enters the legal path.
        spurious_at_output = row_valid & ~drain_enable

        with m.If(spurious_at_output):
            # Latch the refused row's data so it is observed and isolated, then dropped.
            m.d.sync += [skid_valid.eq(1), skid_data.eq(row_data), skid_spurious.eq(1)]
        with m.Elif(skid_spurious):
            # The held spurious row is discarded: it never reaches the Combiner.
            m.d.sync += skid_valid.eq(0)
        with m.If(spurious_at_output):
            fault(L1Error.RESULT_WITHOUT_COMMAND)

        # A legal row is presented straight from the buffers whenever a tile still owns one;
        # the skid register only ever holds spurious data, never a legal row.
        legal_row = row_valid & head_wants_row
        last_row = legal_row & (row_count == tile["rows"] - 1)
        with m.If(legal_row):
            m.d.comb += [
                self.combiner_write_req.eq(1),
                self.combiner_write_addr.eq(tile["rd"] + row_count),
                self.combiner_write_data.eq(row_data),
                self.combiner_accumulate.eq(tile["accumulate"]),
                self.combiner_write_epilogue.eq(tile["epilogue"]),
                res_q.r_en.eq(last_row),
                self.result.eq(last_row),
                self.result_id.eq(tile["id"]),
                self.result_sync.eq(tile["sync"]),
                self.held.eq(last_row & tile["hold"]),
                self.held_id.eq(tile["id"]),
                self.held_sync.eq(tile["sync"]),
            ]
            with m.If(last_row):
                m.d.sync += row_count.eq(0)
            with m.Else():
                m.d.sync += row_count.eq(row_count + 1)

        # The reverse lookup: the block (the head descriptor) and the row of it that each
        # result-interface row writes. Registered with the row, so it is stable the clock
        # the write fires and the clock after (the two-system-clock visibility window).
        m.d.comb += [
            self.row_tile_id.eq(tile["id"]),
            self.row_block.eq(tile["rd"]),
            self.row_index.eq(row_count),
        ]

        # Registered vs completed tiles. The three result states are kept distinct by
        # construction, never by the row's data: a tile is *registered* the clock its
        # descriptor enters the queue, *completed* the clock its exact last row is written,
        # and *missing* while it is registered and started but not yet completed. Counting
        # registrations against completions means a legal all-zero tile (registered and then
        # completed on its real rows) is never missing, whatever the dataflow's row spacing.
        registered_count = Signal(16)
        completed_count = Signal(16)
        with m.If(self.tile_valid & self.tile_ready):
            m.d.sync += registered_count.eq(registered_count + 1)
        with m.If(last_row):
            m.d.sync += completed_count.eq(completed_count + 1)

        # A registered tile is outstanding until it completes. ``row_pending`` is the
        # registered-but-unfinished state: it is asserted from registration (two clocks at
        # most after the descriptor handshake) until the last row's completion.
        m.d.comb += self.row_pending.eq(registered_count != completed_count)

        # The head tile has begun producing on the fabric edge. A tile still waiting for its
        # first row is normal in-flight work; only a tile whose rows started and then did not
        # reach its last row is a missing result. The register updates one clock after the
        # first edge row, so the condition is settled within the two-clock visibility window.
        head_started = Signal()
        with m.If(~self.row_pending | last_row):
            # The head tile retired (its last row), or no tile is outstanding: the next
            # head starts fresh, so a gap before its first row is not a missing result.
            m.d.sync += head_started.eq(0)
        with m.Elif(edge_active):
            m.d.sync += head_started.eq(1)
        # Missing: registered, started, but still unfinished (its last row never arrived).
        # This is a steady status, not a timeout: it cannot fire on a legal inter-row gap or
        # the gap before a tile's first row, and it clears the clock the tile completes.
        m.d.comb += self.row_missing.eq(self.row_pending & head_started)

        with m.If(self.array_out_collision):
            fault(L1Error.NORTH_COLLISION)

        # The result interface's in-flight row capacity: the L1 buffers' depth. Full is
        # the active side refusing a column; a row turned away then reports its overflow.
        row_depth = C + 1
        if north is not None and south is not None:
            north_full = ~Cat(*(getattr(north, f"credit_{j}") for j in range(C))).all()
            south_full = ~Cat(*(getattr(south, f"credit_{j}") for j in range(C))).all()
            full_now = Mux(self.stationary, south_full, north_full)
        else:
            rb0 = north if north is not None else south
            full_now = ~Cat(*(getattr(rb0, f"credit_{j}") for j in range(C))).all()
        m.d.comb += [
            self.row_capacity.eq(row_depth),
            self.row_full.eq(full_now),
        ]

        busy = res_q.r_rdy
        for rb in (north, south):
            if rb is not None:
                busy = busy | rb.busy
        busy = busy | skid_valid
        m.d.comb += self.busy.eq(busy)

        # This process's own errors, then each result buffer's: the first to rise names
        # the kind
        buffers = {"north": north, "south": south}
        units = [(error, local_kind)] + [
            (buffers[name].error, k) for name, k in self.L1_UNITS if buffers[name] is not None
        ]
        m.submodules.first_kind = first = FirstErrorKind(len(units), 4)
        for i, (err, k) in enumerate(units):
            m.d.comb += [getattr(first, f"error_{i}").eq(err), getattr(first, f"kind_{i}").eq(k)]
        m.d.comb += [self.error.eq(first.error), self.error_kind.eq(first.kind)]
        return m
