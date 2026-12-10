"""
The result path (#98, ``controller/result_path.py``), the L1 -> L2 hop on its own: result
rows from the fabric's edge into the Combiner, by the descriptor the Streamer gave each
tile, and the result event once a tile's rows are in.
"""

from __future__ import annotations

from systars.config import Dataflow, SystolicConfig
from systars.controller.result_path import ResultPath
from systars.errors import L1Error

from ._sim import run_sim

C = 2


def make(dataflow=Dataflow.OUTPUT_STATIONARY):
    return ResultPath(SystolicConfig(grid_rows=C, grid_cols=C, dataflow=dataflow))


def describe(ctx, dut, *, rd, rows, ident, sync=0, hold=0, accumulate=0, epilogue=0):
    for name, value in (("rd", rd), ("rows", rows), ("id", ident), ("sync", sync),
                        ("hold", hold), ("accumulate", accumulate), ("epilogue", epilogue)):  # fmt: skip
        ctx.set(getattr(dut, f"tile_{name}"), value)
    ctx.set(dut.tile_valid, 1)


def row(ctx, dut, values, valid=1):
    for j, v in enumerate(values):
        ctx.set(getattr(dut, f"array_out_c_{j}"), v)
        ctx.set(getattr(dut, f"array_out_c_valid_{j}"), valid)


def test_a_tile_s_rows_go_to_its_combiner_rows_and_then_its_result():
    dut = make()
    writes, results, held = [], [], []

    async def monitor(ctx):
        async for _, _, req, addr, acc, res, rid, rsync, hd in ctx.tick().sample(
            dut.combiner_write_req, dut.combiner_write_addr, dut.combiner_accumulate,
            dut.result, dut.result_id, dut.result_sync, dut.held,
        ):  # fmt: skip
            if req:
                writes.append((addr, acc))
            if res:
                results.append((rid, rsync))
            held.append(hd)

    async def tb(ctx):
        assert ctx.get(dut.tile_ready) and not ctx.get(dut.busy)
        describe(ctx, dut, rd=40, rows=2, ident=7, sync=0x15, accumulate=1)
        await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        assert ctx.get(dut.busy)  # a tile is queued
        for values in ((1, 2), (3, 4)):
            row(ctx, dut, values)
            await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick().repeat(4)
        assert not ctx.get(dut.busy) and not ctx.get(dut.error)

    run_sim(dut, tb, processes=[monitor])
    assert writes == [(40, 1), (41, 1)]
    assert results == [(7, 0x15)]  # once, after the tile's last row
    assert not any(held)  # a tracked command's tile completes nothing


def test_an_untracked_tile_completes_its_command_with_its_results():
    dut = make()
    held = []

    async def monitor(ctx):
        async for _, _, hd, hid in ctx.tick().sample(dut.held, dut.held_id):
            if hd:
                held.append(hid)

    async def tb(ctx):
        describe(ctx, dut, rd=0, rows=1, ident=3, hold=1)
        await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        row(ctx, dut, (5, 6))
        await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick().repeat(4)

    run_sim(dut, tb, processes=[monitor])
    assert held == [3]


def test_a_row_without_a_tile_is_an_l1_error():
    dut = make()

    async def tb(ctx):
        row(ctx, dut, (1, 2))
        await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick().repeat(4)
        assert ctx.get(dut.error)
        assert ctx.get(dut.error_kind) == L1Error.RESULT_WITHOUT_COMMAND
        assert not ctx.get(dut.combiner_write_req)

    run_sim(dut, tb)


def test_a_north_collision_is_an_l1_error():
    dut = make()

    async def tb(ctx):
        ctx.set(dut.array_out_collision, 1)
        await ctx.tick()
        ctx.set(dut.array_out_collision, 0)
        await ctx.tick()
        assert ctx.get(dut.error_kind) == L1Error.NORTH_COLLISION

    run_sim(dut, tb)


def test_the_stationary_side_takes_the_partial_sums():
    dut = make(Dataflow.OUTPUT_STATIONARY | Dataflow.B_STATIONARY)
    writes = []

    async def monitor(ctx):
        async for _, _, req, addr in ctx.tick().sample(
            dut.combiner_write_req, dut.combiner_write_addr
        ):
            if req:
                writes.append(addr)

    async def tb(ctx):
        ctx.set(dut.stationary, 1)
        describe(ctx, dut, rd=8, rows=1, ident=1)
        await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        row(ctx, dut, (9, 9))  # north results are ignored in the stationary mode
        await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick().repeat(3)
        assert writes == [] and ctx.get(dut.busy)  # still waiting for its row
        for j in range(C):
            ctx.set(getattr(dut, f"array_out_psum_{j}"), j)
            ctx.set(getattr(dut, f"array_out_psum_valid_{j}"), 1)
        await ctx.tick()
        for j in range(C):
            ctx.set(getattr(dut, f"array_out_psum_valid_{j}"), 0)
        await ctx.tick().repeat(3)

    run_sim(dut, tb, processes=[monitor])
    assert writes == [8]


def test_each_written_row_names_its_registered_block_and_position():
    dut = make()
    seen = []

    async def monitor(ctx):
        async for _, _, req, index, ident, block in ctx.tick().sample(
            dut.combiner_write_req, dut.row_index, dut.row_tile_id, dut.row_block
        ):
            if req:
                seen.append((index, ident, block))

    async def tb(ctx):
        describe(ctx, dut, rd=24, rows=2, ident=9)
        await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        for values in ((1, 2), (3, 4)):
            row(ctx, dut, values)
            await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick().repeat(3)

    run_sim(dut, tb, processes=[monitor])
    # Both rows trace back to the one registered tile (id 9, base block 24), in order
    assert seen == [(0, 9, 24), (1, 9, 24)]


def test_a_legal_all_zero_tile_completes_and_is_not_missing():
    dut = make()

    async def tb(ctx):
        describe(ctx, dut, rd=0, rows=2, ident=4)
        await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        assert ctx.get(dut.row_pending)  # registered, waiting on its rows
        for _ in range(2):
            row(ctx, dut, (0, 0))
            await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick().repeat(4)
        assert not ctx.get(dut.error)
        assert not ctx.get(dut.row_pending) and not ctx.get(dut.row_missing)

    run_sim(dut, tb)


def test_a_registered_tile_without_its_rows_is_reported_missing_in_two_clocks():
    dut = make()
    missing_at = None

    async def monitor(ctx):
        nonlocal missing_at
        async for cycle, _, pending, missing, ident in ctx.tick().sample(
            dut.row_pending, dut.row_missing, dut.row_tile_id
        ):
            if missing and missing_at is None:
                missing_at = cycle

    async def tb(ctx):
        describe(ctx, dut, rd=0, rows=2, ident=11)
        await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        # The tile starts: its first row arrives, then the rest never do.
        row(ctx, dut, (1, 2))
        await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        started_at = None
        for cycle in range(6):
            if ctx.get(dut.row_pending) and started_at is None:
                started_at = cycle
            row(ctx, dut, (0, 0), valid=0)
            await ctx.tick()
        # Registered, started, unfinished: the missing state names the head tile, and is
        # distinct from a finished all-zero tile (which would clear row_pending).
        assert ctx.get(dut.row_missing) and ctx.get(dut.row_tile_id) == 11
        assert ctx.get(dut.row_pending) and not ctx.get(dut.result)
        # The state is settled within the two-system-clock visibility window
        assert missing_at is not None and missing_at - started_at <= dut.MISSING_LATENCY

    run_sim(dut, tb, processes=[monitor])


def test_a_spurious_row_is_dropped_and_the_next_block_s_rows_keep_their_places():
    dut = make()
    writes = []

    async def monitor(ctx):
        async for _, _, req, addr, data in ctx.tick().sample(
            dut.combiner_write_req, dut.combiner_write_addr, dut.combiner_write_data
        ):
            if req:
                writes.append((addr, data))

    async def tb(ctx):
        # No descriptor registered: an all-zero row that looks like a finished compute
        row(ctx, dut, (0, 0))
        await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick()  # the unowned row is classified within the two-clock window
        assert ctx.get(dut.error_kind) == L1Error.RESULT_WITHOUT_COMMAND

        # A real block registers afterwards; its rows are delivered in order and position
        describe(ctx, dut, rd=10, rows=2, ident=5)
        await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        for values in ((1, 2), (3, 4)):
            row(ctx, dut, values)
            await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick().repeat(3)

    run_sim(dut, tb, processes=[monitor])
    # Only the legal block's two rows, at its own Combiner addresses
    assert [addr for addr, _ in writes] == [10, 11]


def test_back_to_back_rows_keep_full_line_rate_and_the_capacity_is_visible():
    dut = make()
    fired = 0

    async def monitor(ctx):
        nonlocal fired
        async for _, _, req in ctx.tick().sample(dut.combiner_write_req):
            fired += int(req)

    async def tb(ctx):
        assert ctx.get(dut.row_capacity) == C + 1
        assert ctx.get(dut.tile_capacity) >= 4 and not ctx.get(dut.tile_full)
        describe(ctx, dut, rd=0, rows=4, ident=1)
        await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        for values in ((1, 1), (2, 2), (3, 3), (4, 4)):
            row(ctx, dut, values)
            await ctx.tick()  # one row accepted and written per clock, no bubble
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick().repeat(3)
        assert not ctx.get(dut.error)

    run_sim(dut, tb, processes=[monitor])
    assert fired == 4


def test_a_spurious_row_adds_no_fixed_bubble_to_a_legal_block_s_rows():
    dut = make()
    req_pattern = []

    async def monitor(ctx):
        async for _, _, req in ctx.tick().sample(dut.combiner_write_req):
            req_pattern.append(int(req))

    async def tb(ctx):
        # An unowned row first: it is isolated, but must not cost the legal block a beat.
        row(ctx, dut, (9, 9))
        await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick()
        describe(ctx, dut, rd=16, rows=3, ident=6)
        await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        for values in ((1, 1), (2, 2), (3, 3)):
            row(ctx, dut, values)
            await ctx.tick()
        row(ctx, dut, (0, 0), valid=0)
        await ctx.tick().repeat(3)

    run_sim(dut, tb, processes=[monitor])
    # The legal block's three rows fire on three consecutive clocks (a 1,1,1 run): the
    # earlier spurious row inserted no fixed empty beat into the legal output.
    assert sum(req_pattern) == 3
    assert any(
        req_pattern[k : k + 3] == [1, 1, 1] for k in range(len(req_pattern) - 2)
    )


def test_a_full_result_interface_refuses_a_row_and_reports_the_capacity():
    dut = make()

    async def tb(ctx):
        assert ctx.get(dut.row_capacity) == C + 1
        describe(ctx, dut, rd=0, rows=C + 2, ident=2)
        await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        # Only one column delivers, so no row can leave: it fills to the buffer depth,
        # then the interface is full and the next arrival is refused (an overflow).
        saw_full = False
        for _ in range(C + 4):
            ctx.set(dut.array_out_c_0, 7)
            ctx.set(dut.array_out_c_valid_0, 1)
            ctx.set(dut.array_out_c_valid_1, 0)
            if ctx.get(dut.row_full):
                saw_full = True
            await ctx.tick()
        assert saw_full
        assert ctx.get(dut.error)

    run_sim(dut, tb)


def test_the_descriptor_queue_reports_its_exact_capacity_and_full():
    dut = make()
    capacity = None

    async def tb(ctx):
        nonlocal capacity
        capacity = ctx.get(dut.tile_capacity)
        assert not ctx.get(dut.tile_full)
        # Fill the descriptor queue without sending any rows, so nothing retires.
        for ident in range(capacity):
            describe(ctx, dut, rd=ident * 4, rows=1, ident=ident)
            assert ctx.get(dut.tile_ready)
            await ctx.tick()
        ctx.set(dut.tile_valid, 0)
        assert ctx.get(dut.tile_full) and not ctx.get(dut.tile_ready)

    run_sim(dut, tb)
    assert capacity >= 4
