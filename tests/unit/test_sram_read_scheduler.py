"""Tests for SRAMReadScheduler against a scratchpad model with a one-cycle read_valid pulse."""

import pytest
from amaranth.sim import Simulator

from systars.config import SystolicConfig
from systars.memory.skew_buffer import SRAMReadScheduler

from ._sim import run_sim, skip_without_yosys


def to_signed(v: int, bits: int) -> int:
    v %= 1 << bits
    return v - (1 << bits) if v >> (bits - 1) else v


def row_value(addr: int, n: int, bits: int) -> int:
    """Packed row whose element i is (addr * 16 + i) mod 2**bits."""
    return sum(((addr * 16 + i) % (1 << bits)) << (i * bits) for i in range(n))


@pytest.mark.parametrize("delay", [1, 2, 4])
def test_scheduler_streams_every_k(delay):
    cfg = SystolicConfig(grid_rows=2, grid_cols=2, spad_read_delay=delay)
    dut = SRAMReadScheduler(cfg)
    k_dim, a_base, b_base = 3, 10, 40
    outputs, state = [], {"done": False, "finished": False}

    async def sram(ctx):
        """Scratchpad model matching Scratchpad: a request in cycle N makes
        read_valid pulse for exactly one cycle, in cycle N + delay."""
        pending = []  # (cycles until visible, a_addr, b_addr)
        async for _clk, _rst, a_req, a_addr, b_addr in ctx.tick().sample(
            dut.sp_a_read_req, dut.sp_a_read_addr, dut.sp_b_read_addr
        ):
            # Values set after this edge are visible in cycle N + 1
            pending = [(c - 1, a, b) for c, a, b in pending]
            if a_req:
                pending.append((delay - 1, a_addr, b_addr))
            ready = [p for p in pending if p[0] == 0]
            pending = [p for p in pending if p[0] > 0]
            if ready:
                _, a, b = ready[0]
                ctx.set(dut.sp_a_read_data, row_value(a, 2, cfg.input_bits))
                ctx.set(dut.sp_b_read_data, row_value(b, 2, cfg.weight_bits))
            ctx.set(dut.sp_a_read_valid, bool(ready))
            ctx.set(dut.sp_b_read_valid, bool(ready))

    async def testbench(ctx):
        ctx.set(dut.a_base_addr, a_base)
        ctx.set(dut.b_base_addr, b_base)
        ctx.set(dut.k_dim, k_dim)
        ctx.set(dut.start, 1)
        await ctx.tick()
        ctx.set(dut.start, 0)
        for _ in range(200):
            await ctx.delay(1e-8)  # settle combinational outputs
            if ctx.get(dut.out_valid):
                outputs.append(
                    (
                        [ctx.get(getattr(dut, f"out_a_{i}")) for i in range(2)],
                        [ctx.get(getattr(dut, f"out_b_{j}")) for j in range(2)],
                    )
                )
            if ctx.get(dut.done):
                state["done"] = True
                break
            await ctx.tick()
        state["finished"] = True

    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sim.add_process(sram)
    sim.add_testbench(testbench)
    sim.run_until(400e-6)

    assert state["finished"]
    assert state["done"], "scheduler never finished (missed the read_valid pulse?)"
    assert outputs == [
        (
            [to_signed((a_base + k) * 16 + i, cfg.input_bits) for i in range(2)],
            [to_signed((b_base + k) * 16 + j, cfg.weight_bits) for j in range(2)],
        )
        for k in range(k_dim)
    ]


def run_split_latency(
    cfg: SystolicConfig,
    k_dim: int,
    a_delay: int | list[int],
    b_delay: int | list[int],
    *,
    capacity: int | None = None,
    max_cycles: int = 400,
):
    """Run with independent A/B return delays; return outputs and timing counters."""
    dut = (
        SRAMReadScheduler(cfg)
        if capacity is None
        else SRAMReadScheduler(cfg, capacity=capacity)
    )
    a_base, b_base = 10, 40
    outputs: list = []
    state = {"done": False, "finished": False, "requests": 0, "same_clock": 0,
             "max_pending": 0}  # fmt: skip

    async def sram(ctx):
        pending_a: list[tuple[int, int]] = []
        pending_b: list[tuple[int, int]] = []
        a_sent = b_sent = 0
        async for _clk, _rst, a_req, a_addr, b_req, b_addr in ctx.tick().sample(
            dut.sp_a_read_req, dut.sp_a_read_addr, dut.sp_b_read_req, dut.sp_b_read_addr
        ):
            pending_a = [(c - 1, a) for c, a in pending_a]
            pending_b = [(c - 1, b) for c, b in pending_b]
            if a_req:
                delay = a_delay if isinstance(a_delay, int) else a_delay[a_sent % len(a_delay)]
                pending_a.append((delay - 1, a_addr))
                a_sent += 1
            if b_req:
                delay = b_delay if isinstance(b_delay, int) else b_delay[b_sent % len(b_delay)]
                pending_b.append((delay - 1, b_addr))
                b_sent += 1
            ready_a = [p for p in pending_a if p[0] == 0]
            ready_b = [p for p in pending_b if p[0] == 0]
            pending_a = [p for p in pending_a if p[0] > 0]
            pending_b = [p for p in pending_b if p[0] > 0]
            if ready_a:
                ctx.set(dut.sp_a_read_data, row_value(ready_a[0][1], 2, cfg.input_bits))
            if ready_b:
                ctx.set(dut.sp_b_read_data, row_value(ready_b[0][1], 2, cfg.weight_bits))
            ctx.set(dut.sp_a_read_valid, bool(ready_a))
            ctx.set(dut.sp_b_read_valid, bool(ready_b))

    async def testbench(ctx):
        ctx.set(dut.a_base_addr, a_base)
        ctx.set(dut.b_base_addr, b_base)
        ctx.set(dut.k_dim, k_dim)
        ctx.set(dut.start, 1)
        await ctx.tick()
        ctx.set(dut.start, 0)
        for _ in range(max_cycles):
            await ctx.delay(1e-8)
            if ctx.get(dut.sp_a_read_req):
                state["requests"] += 1
            if ctx.get(dut.out_valid):
                outputs.append(
                    (
                        [ctx.get(getattr(dut, f"out_a_{i}")) for i in range(2)],
                        [ctx.get(getattr(dut, f"out_b_{j}")) for j in range(2)],
                    )
                )
                if ctx.get(dut.sp_a_read_req):
                    state["same_clock"] += 1
            state["max_pending"] = max(
                state["max_pending"], state["requests"] - len(outputs)
            )
            if ctx.get(dut.done):
                state["done"] = True
                break
            await ctx.tick()
        state["finished"] = True

    sim = Simulator(dut)
    sim.add_clock(1e-6)
    sim.add_process(sram)
    sim.add_testbench(testbench)
    sim.run_until(max_cycles * 2e-6)
    return outputs, state


@pytest.mark.parametrize("a_delay,b_delay", [(1, 4), (4, 1), (1, 1), (2, 6)])
def test_the_ports_may_return_cycles_apart(a_delay, b_delay):
    """A and B fill the same k's slot on their own schedules, in request order."""
    cfg = SystolicConfig(grid_rows=2, grid_cols=2, spad_read_delay=max(a_delay, b_delay))
    outputs, state = run_split_latency(cfg, 5, a_delay, b_delay)
    a_base, b_base = 10, 40
    assert state["finished"] and state["done"]
    assert outputs == [
        (
            [to_signed((a_base + k) * 16 + i, cfg.input_bits) for i in range(2)],
            [to_signed((b_base + k) * 16 + j, cfg.weight_bits) for j in range(2)],
        )
        for k in range(5)
    ]


def test_a_later_interval_change_does_not_reinterpret_older_requests():
    """A slower interval applies after the requests already in flight; each return
    still belongs to the request that was accepted under its own interval."""
    cfg = SystolicConfig(grid_rows=2, grid_cols=2, spad_read_delay=4)
    outputs, state = run_split_latency(
        cfg, 6, [1, 1, 2, 2, 4, 4], [2, 2, 2, 4, 4, 4]
    )
    a_base, b_base = 10, 40
    assert state["done"]
    assert outputs == [
        (
            [to_signed((a_base + k) * 16 + i, cfg.input_bits) for i in range(2)],
            [to_signed((b_base + k) * 16 + j, cfg.weight_bits) for j in range(2)],
        )
        for k in range(6)
    ]


def test_one_port_keeps_its_value_while_the_other_is_late():
    """Port A's value is visible on its own; it waits in its request's slot for B."""
    cfg = SystolicConfig(grid_rows=2, grid_cols=2, spad_read_delay=1)
    dut = SRAMReadScheduler(cfg)
    seen = {}

    async def testbench(ctx):
        ctx.set(dut.a_base_addr, 10)
        ctx.set(dut.b_base_addr, 40)
        ctx.set(dut.k_dim, 1)
        ctx.set(dut.start, 1)
        await ctx.tick()
        ctx.set(dut.start, 0)
        await ctx.tick().until(dut.sp_a_read_req)
        ctx.set(dut.sp_a_read_data, row_value(10, 2, cfg.input_bits))
        ctx.set(dut.sp_a_read_valid, 1)
        await ctx.delay(1e-8)
        seen["a_only"] = (
            ctx.get(dut.out_valid),
            ctx.get(dut.out_a_valid),
            ctx.get(dut.out_b_valid),
            [ctx.get(getattr(dut, f"out_a_{i}")) for i in range(2)],
        )
        await ctx.tick()  # the scheduler samples A's valid
        ctx.set(dut.sp_a_read_valid, 0)
        await ctx.delay(1e-8)
        seen["a_held"] = (ctx.get(dut.out_valid), ctx.get(dut.out_a_valid))
        ctx.set(dut.sp_b_read_data, row_value(40, 2, cfg.weight_bits))
        ctx.set(dut.sp_b_read_valid, 1)
        await ctx.delay(1e-8)
        seen["both"] = (
            ctx.get(dut.out_valid),
            ctx.get(dut.out_a_valid),
            ctx.get(dut.out_b_valid),
            [ctx.get(getattr(dut, f"out_b_{j}")) for j in range(2)],
        )
        seen["done"] = ctx.get(dut.done)
        await ctx.tick()  # B's valid and the completed pair
        ctx.set(dut.sp_b_read_valid, 0)

    run_sim(dut, testbench)
    assert seen["a_only"] == (
        False,
        True,
        False,
        [to_signed(10 * 16 + i, cfg.input_bits) for i in range(2)],
    )
    assert seen["a_held"] == (False, True)
    assert seen["both"] == (
        True,
        True,
        True,
        [to_signed(40 * 16 + j, cfg.weight_bits) for j in range(2)],
    )
    assert seen["done"]


def test_a_valid_with_no_outstanding_request_is_ignored():
    """An old read_valid pulse is not evidence that a new round has returned data."""
    cfg = SystolicConfig(grid_rows=2, grid_cols=2, spad_read_delay=1)
    dut = SRAMReadScheduler(cfg)

    async def testbench(ctx):
        ctx.set(dut.sp_a_read_data, row_value(10, 2, cfg.input_bits))
        ctx.set(dut.sp_b_read_data, row_value(40, 2, cfg.weight_bits))
        ctx.set(dut.sp_a_read_valid, 1)
        ctx.set(dut.sp_b_read_valid, 1)
        await ctx.tick().repeat(3)
        assert not ctx.get(dut.out_valid)
        assert not ctx.get(dut.out_a_valid) and not ctx.get(dut.out_b_valid)
        assert not ctx.get(dut.done) and not ctx.get(dut.busy)

    run_sim(dut, testbench)


def test_the_next_request_issues_in_the_clock_a_pair_retires():
    """The steady state is one k a clock: retiring k and issuing k + 1 share a clock."""
    cfg = SystolicConfig(grid_rows=2, grid_cols=2, spad_read_delay=2)
    _, state = run_split_latency(cfg, 6, 2, 2)
    assert state["same_clock"] > 0


def test_capacity_bounds_values_while_one_port_is_paused():
    """One slow port never needs more than ``capacity`` retained results."""
    cfg = SystolicConfig(grid_rows=2, grid_cols=2, spad_read_delay=4)
    outputs, state = run_split_latency(cfg, 6, 1, 8, capacity=2)
    assert state["done"] and len(outputs) == 6
    assert state["max_pending"] <= 2


def test_a_run_may_start_in_the_done_clock():
    """A back-to-back run starts without an idle bubble; its first request follows."""
    cfg = SystolicConfig(grid_rows=2, grid_cols=2, spad_read_delay=1)
    dut = SRAMReadScheduler(cfg)
    got, seen = [], {}

    async def memory(ctx):
        pending = None
        async for _clk, _rst, a_req, a_addr, b_req, b_addr in ctx.tick().sample(
            dut.sp_a_read_req, dut.sp_a_read_addr, dut.sp_b_read_req, dut.sp_b_read_addr
        ):
            if pending is None:
                ctx.set(dut.sp_a_read_valid, 0)
                ctx.set(dut.sp_b_read_valid, 0)
            else:
                ctx.set(dut.sp_a_read_data, row_value(pending[0], 2, cfg.input_bits))
                ctx.set(dut.sp_b_read_data, row_value(pending[1], 2, cfg.weight_bits))
                ctx.set(dut.sp_a_read_valid, 1)
                ctx.set(dut.sp_b_read_valid, 1)
            pending = (a_addr, b_addr) if a_req else None

    def sample(ctx):
        return (
            [ctx.get(getattr(dut, f"out_a_{i}")) for i in range(2)],
            [ctx.get(getattr(dut, f"out_b_{j}")) for j in range(2)],
        )

    async def testbench(ctx):
        ctx.set(dut.a_base_addr, 10)
        ctx.set(dut.b_base_addr, 40)
        ctx.set(dut.k_dim, 1)
        ctx.set(dut.start, 1)
        await ctx.tick()
        ctx.set(dut.start, 0)
        for _ in range(50):
            await ctx.delay(1e-8)
            if ctx.get(dut.out_valid):
                got.append(sample(ctx))
            if ctx.get(dut.done):
                break
            await ctx.tick()
        assert ctx.get(dut.done)
        # Start the next run in the same clock the first reports done.
        ctx.set(dut.a_base_addr, 20)
        ctx.set(dut.b_base_addr, 50)
        ctx.set(dut.start, 1)
        await ctx.tick()
        ctx.set(dut.start, 0)
        await ctx.delay(1e-8)
        seen["req"] = ctx.get(dut.sp_a_read_req)
        for _ in range(50):
            await ctx.delay(1e-8)
            if ctx.get(dut.out_valid):
                got.append(sample(ctx))
            if ctx.get(dut.done):
                break
            await ctx.tick()

    run_sim(dut, testbench, processes=[memory])
    assert seen["req"]
    assert got == [
        ([to_signed(10 * 16 + i, cfg.input_bits) for i in range(2)],
         [to_signed(40 * 16 + j, cfg.weight_bits) for j in range(2)]),
        ([to_signed(20 * 16 + i, cfg.input_bits) for i in range(2)],
         [to_signed(50 * 16 + j, cfg.weight_bits) for j in range(2)]),
    ]  # fmt: skip


def test_zero_k_finishes_without_a_read():
    cfg = SystolicConfig(grid_rows=2, grid_cols=2)
    dut = SRAMReadScheduler(cfg)
    seen = {}

    async def testbench(ctx):
        ctx.set(dut.k_dim, 0)
        ctx.set(dut.start, 1)
        await ctx.tick()
        ctx.set(dut.start, 0)
        await ctx.delay(1e-8)
        seen["done"] = ctx.get(dut.done)
        await ctx.tick()
        seen["busy"] = ctx.get(dut.busy)

    run_sim(dut, testbench)
    assert seen == {"done": 1, "busy": 0}


def test_verilog_has_no_latch(tmp_path):
    skip_without_yosys()
    import json

    from amaranth.back import verilog
    from amaranth._toolchain.yosys import find_yosys

    cfg = SystolicConfig(grid_rows=2, grid_cols=2)
    output = verilog.convert(SRAMReadScheduler(cfg), name="SRAMReadScheduler")
    assert "module SRAMReadScheduler" in output
    source, netlist = tmp_path / "scheduler.v", tmp_path / "scheduler.json"
    source.write_text(output)
    yosys = find_yosys(lambda ver: ver >= (0, 40))
    script = f"read_verilog {source.as_posix()}; proc; opt; write_json {netlist.as_posix()}"
    yosys.run(["-p", script])
    module = json.loads(netlist.read_text())["modules"]["SRAMReadScheduler"]
    cells = module["cells"]
    assert not [c for c in cells.values() if "latch" in c["type"].lower()]
