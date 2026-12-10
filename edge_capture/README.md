# Dual-channel edge event capture

Synchronous MyHDL design that watches two input lines, accepts each genuine
level transition exactly once, and retains one fixed-size record per accepted
edge in a per-channel FIFO.

## Files

- `edge_capture.py` — `EventChannel` (one channel) and `EdgeCaptureTop`
  (two independent channels plus a shared tick counter).
- `test_edge_capture.py` — requirement-level pytest suite (native MyHDL).
- `smoke_test.py` — standalone end-to-end scripted scenario.
- `convert_check.py` — Verilog conversion entry point.
- `EventChannel.v`, `EdgeCaptureTop.v` — generated synthesizable netlists.

## Requirement mapping

| Requirement | How it is met |
| --- | --- |
| A level held for many cycles never triggers twice | Edge is `armed and enable and (sig != sig_z1)`; once captured, `sig_z1` tracks the level so a stable line cannot re-fire. |
| Reset de-assertion is a baseline, not the first edge | The first sample after reset only sets `armed`; the transition present while reset releases is never reported. |
| Only real, current-round, valid-clock changes become actions | All logic is synchronous on `clock.posedge` and gated by `armed` plus `enable`. |
| A paused/unavailable channel keeps its state; the other channel is unaffected | `enable == 0` re-arms the baseline and blocks writes but never touches the memory; channels have no shared state except clock/reset. |
| Simultaneous new action and existing acknowledgement keep both semantics | Push uses `accept`, pop uses `do_read`; the fill counter applies both in one cycle, so the later stop-read cannot duplicate an action. |
| Capacity matches the physical port | Retention depth is a parameter per channel; `PORT_CONFIGS` provides the two standard depths (8 and 16). |
| Cycles that cannot be accepted have their own observable state | A full FIFO sets a sticky `overflow` flag instead of dropping silently or corrupting confirmed records. |
| Confirmed items do not change when the other port stalls | Each FIFO and its pointers/fill are local to its channel. |
| More waiting does not linearly grow control resources | Wait/pause time lives in the shared tick counter and a one-bit `armed` flag; no shift register or per-cycle storage. |
| Edge queryable within two cycles, conflict-free bandwidth kept | An edge is announced on `event_stb` one cycle after the sampling edge; one event per cycle per channel is supported. |
| Two standard configs keep the original interface speed | Both configs differ only in FIFO depth/timestamp width; no multi-cycle handshake is inserted on the sample path. |
| Synthesizable, latch-free | Outputs are either `always_comb` assignments or clocked registers with every branch assigned; `verilator --lint-only -Wall` is clean. |
| Pause adds neither record count nor record size | Records are always `1 + tick_width` bits; pausing produces no writes. |

## Record format

`record = {polarity, tick}` where `polarity` is the level reached by the edge
(1 = rising, 0 = falling) and `tick` is the free-running time stamp.

## Running the checks

```powershell
# Native simulation
python -m pytest test_edge_capture.py -q
python smoke_test.py

# Regenerate Verilog
python convert_check.py

# Latch / lint check (oss-cad-suite verilator)
verilator_bin.exe --lint-only -Wall EventChannel.v
verilator_bin.exe --lint-only -Wall EdgeCaptureTop.v
```
