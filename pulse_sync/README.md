# PulseFIFO — bounded cross-clock-domain event counter

A measurement-module event bridge for a fast producer clock domain and a slow
consumer clock domain. The fast domain can emit two or three back-to-back
events, and the slow domain may stall for several cycles. Unlike a plain
`amaranth.lib.cdc.PulseSynchronizer`, every admitted event is counted and
delivered exactly once, in order.

## What it provides

- **Explicit admission handshake** — `f_ready`/`f_event` on the fast side. A
  request made while the queue is full is refused that cycle and can be
  retried; the fast side therefore knows exactly which event was accepted.
- **Bounded capacity** — `depth` is a power of two (FIFO mode requires
  `depth >= 2`). `f_ready` is low precisely when the queue is full.
- **Ordered slow-side counting** — `s_pulse` advertises the head event and
  `s_ack` acknowledges it one event at a time, so counts never go negative,
  duplicate, or reorder, even while the fast side keeps requesting.
- **Reset boundary** — asynchronous assertion, synchronous release in each
  domain. After release the queue is empty, so pending counts unambiguously
  belong to the old batch.
- **No per-event data storage** — the only state is Gray-code crossing
  pointers and level counters (control state). Increasing capacity widens the
  pointers; it never allocates a wide data slot per empty event.
- **Simple legacy mode** — `simple=True` selects the single-outstanding-event
  toggle synchronizer (depth effectively 1) for low-speed, well-spaced traffic.

## Files

- `pulse_fifo.py` — the `PulseFIFO` elaboratable (FIFO and simple modes).
- `harness.py` — top-level wrapper with explicit `fast`/`slow` clock domains
  and per-domain reset synchronizers.
- `reference.py` — plain-Python functional reference model.
- `sim_acceptance.py` — coprime-clock (7 ns / 11 ns) acceptance simulation,
  VCD export, backlog drain bound, and reset-boundary checks.
- `export_verilog.py` — Verilog export of both modes.
- `run_synth.py` — yosys synthesis check that asserts zero inferred latches.
- `tests/tb_pulse_sync.v` — independent iverilog/vvp testbench.
- `tests/test_pulse_fifo.py` — pytest unit tests.
- `run_all.py` — runs the whole flow end to end.

## Running

```sh
# Python acceptance simulations (writes build/*.vcd)
python pulse_sync/sim_acceptance.py --depth 4
python pulse_sync/sim_acceptance.py --depth 4 --simple

# Verilog export + iverilog testbench + yosys latch check, all in one
python pulse_sync/run_all.py

# Unit tests
python -m pytest pulse_sync/tests/test_pulse_fifo.py
```

Open any `build/*.vcd` (including `verilog_sim.vcd` from the Verilog run) in
GTKWave to inspect the crossing pointers, levels, and handshake signals.

## Acceptance criteria

Primary acceptance is the equality of fast-side admitted and slow-side
delivered event identities and totals. The simulation additionally checks the
backlog recovery time: with one acknowledge per slow cycle, draining N events
takes N slow cycles plus a bounded, depth-scaled CDC pointer latency.
