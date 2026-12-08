# Full-Exchange Synchronous FIFO Verification

Generated: 2026-12-09T04:34:03+08:00

## Design

`amaranth/lib/fifo_exchange.py` defines `FullExchangeSyncFIFO`, which uses the same `FIFOInterface` signals as Amaranth's synchronous FIFO. At full occupancy, `w_rdy` includes a cycle where `r_rdy & r_en` acknowledges the oldest word. The write and read occur at the same clock edge against the same circular slot; the combinational read data is the old head before that edge. The implementation contains one `Memory` bank and no output buffer or second storage array.

## Root-Cause Comparison

The stock `SyncFIFO` derives `w_rdy` only from the current level. The saved probe in `fifo_exchange_artifacts/stock_sync_fifo_probe.txt` shows that at depths 1 and 5, on a full cycle with both requests, stock `w_rdy=0` and write acceptance is 0; the read advances and the writer must present the word again. `FullExchangeSyncFIFO` has `w_rdy=w_accept=r_accept=1` in that same cycle and keeps occupancy at depth.

## Reproduction

```powershell
.\.venv\Scripts\python.exe verify_fifo_exchange.py
```

The repository regression entry point is:

```powershell
.\.venv\Scripts\python.exe -B -m pytest -o addopts= -p no:cacheprovider -q tests/test_lib_fifo_exchange.py
```

The script runs the directed scenario in Amaranth pysim, generates Verilog, compiles and runs the same cycle plan with Icarus Verilog, and runs two Yosys reports: full synthesis/check and memory inference/mapping.

## Depth Results

| Depth | Cycles | Amaranth reads | Icarus | Yosys check | `$latch` cells | Storage |
|---:|---:|---:|---|---|---:|---|
| 1 | 28 | 9 | PASS | 0 problems | 0 | 1 array / 1 Yosys mapping |
| 3 | 42 | 17 | PASS | 0 problems | 0 | 1 array / 1 Yosys mapping |
| 5 | 56 | 25 | PASS | 0 problems | 0 | 1 array / 1 Yosys mapping |

Overall: **PASS**

## Required Behavior Coverage

- Depth 1 and non-power-of-two depths 3 and 5 use the identical generated cycle plan.
- A deterministic randomized scoreboard test in `tests/test_lib_fifo_exchange.py` also checks depths 1, 3, 5, and 7.
- Each depth fills to capacity, performs `2D+4` consecutive full-queue exchanges, then pauses reads for one rejected full write and three idle cycles.
- Every full-exchange cycle has `w_accept=r_accept=1`; the pre-edge `r_data` is the FIFO head from the Python scoreboard.
- The rejected `0xEF` write at full has `w_rdy=w_accept=0`, level remains `D`, and `0xEF` never appears in the observed read sequence.
- All confirmed words are drained in FIFO order. The checked read sequence is exactly the scoreboard sequence, including exchange words and the post-empty word.
- A later fill of unread old words is followed by reset; post-reset read requests see `r_rdy=r_accept=0`, and the following new batch is read without old words.
- The first write into an empty queue makes its data available after one clock edge; the post-empty write/read pair repeats that latency after pointer wrapping.
- Amaranth waveforms are `amaranth_d<D>.vcd`; Icarus waveforms are `wave_verilog_d<D>.vcd`; `amaranth_d<D>.gtkw` opens the Amaranth trace in GTKWave. Cycle tables are `amaranth_trace_d<D>.csv` and `trace_verilog_d<D>.csv`.
- Yosys reports are `yosys_synth_d<D>.log` and `yosys_memory_d<D>.log`; Icarus logs are `icarus_d<D>.log`.

## Key Cycles (Depth 5 Amaranth Trace)

| Cycle | Phase | Level | Full | w_rdy | w_accept | r_rdy | r_accept | w_data | r_data |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 3 | fill_0 | 0 | 0 | 1 | 1 | 0 | 0 | 10 | 00 |
| 8 | full_exchange_0 | 5 | 1 | 1 | 1 | 1 | 1 | 40 | 10 |
| 21 | full_exchange_13 | 5 | 1 | 1 | 1 | 1 | 1 | 4d | 48 |
| 22 | blocked_full_write | 5 | 1 | 0 | 0 | 1 | 0 | ef | 49 |
| 30 | drain_4 | 1 | 0 | 1 | 0 | 1 | 1 | 00 | 4d |
| 33 | post_empty_write | 0 | 0 | 1 | 1 | 0 | 0 | 5a | 49 |
| 41 | cutoff_reset_0 | 5 | 1 | 0 | 0 | 1 | 0 | 00 | 20 |
| 50 | after_reset_new_drain_0 | 5 | 1 | 1 | 0 | 1 | 1 | 00 | 80 |

## Artifacts

- `fifo_exchange_artifacts/amaranth_d1.gtkw`
- `fifo_exchange_artifacts/amaranth_d1.vcd`
- `fifo_exchange_artifacts/amaranth_d3.gtkw`
- `fifo_exchange_artifacts/amaranth_d3.vcd`
- `fifo_exchange_artifacts/amaranth_d5.gtkw`
- `fifo_exchange_artifacts/amaranth_d5.vcd`
- `fifo_exchange_artifacts/amaranth_trace_d1.csv`
- `fifo_exchange_artifacts/amaranth_trace_d3.csv`
- `fifo_exchange_artifacts/amaranth_trace_d5.csv`
- `fifo_exchange_artifacts/final_run_console.log`
- `fifo_exchange_artifacts/full_exchange_fifo_d1.v`
- `fifo_exchange_artifacts/full_exchange_fifo_d3.v`
- `fifo_exchange_artifacts/full_exchange_fifo_d5.v`
- `fifo_exchange_artifacts/icarus_d1.log`
- `fifo_exchange_artifacts/icarus_d3.log`
- `fifo_exchange_artifacts/icarus_d5.log`
- `fifo_exchange_artifacts/stock_sync_fifo_probe.txt`
- `fifo_exchange_artifacts/tb_full_exchange_d1.v`
- `fifo_exchange_artifacts/tb_full_exchange_d1.vvp`
- `fifo_exchange_artifacts/tb_full_exchange_d3.v`
- `fifo_exchange_artifacts/tb_full_exchange_d3.vvp`
- `fifo_exchange_artifacts/tb_full_exchange_d5.v`
- `fifo_exchange_artifacts/tb_full_exchange_d5.vvp`
- `fifo_exchange_artifacts/trace_verilog_d1.csv`
- `fifo_exchange_artifacts/trace_verilog_d3.csv`
- `fifo_exchange_artifacts/trace_verilog_d5.csv`
- `fifo_exchange_artifacts/verification_summary.json`
- `fifo_exchange_artifacts/wave_verilog_d1.vcd`
- `fifo_exchange_artifacts/wave_verilog_d3.vcd`
- `fifo_exchange_artifacts/wave_verilog_d5.vcd`
- `fifo_exchange_artifacts/yosys_memory_d1.log`
- `fifo_exchange_artifacts/yosys_memory_d1.ys`
- `fifo_exchange_artifacts/yosys_memory_d3.log`
- `fifo_exchange_artifacts/yosys_memory_d3.ys`
- `fifo_exchange_artifacts/yosys_memory_d5.log`
- `fifo_exchange_artifacts/yosys_memory_d5.ys`
- `fifo_exchange_artifacts/yosys_synth_d1.json`
- `fifo_exchange_artifacts/yosys_synth_d1.log`
- `fifo_exchange_artifacts/yosys_synth_d1.ys`
- `fifo_exchange_artifacts/yosys_synth_d3.json`
- `fifo_exchange_artifacts/yosys_synth_d3.log`
- `fifo_exchange_artifacts/yosys_synth_d3.ys`
- `fifo_exchange_artifacts/yosys_synth_d5.json`
- `fifo_exchange_artifacts/yosys_synth_d5.log`
- `fifo_exchange_artifacts/yosys_synth_d5.ys`
