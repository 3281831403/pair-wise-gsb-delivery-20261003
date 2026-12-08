# MyHDL UART TX with Break Request

This directory adds a synthesizable MyHDL UART transmitter with an explicit
line-break resource to the repository's UART example family. The ordinary
format remains `8N1`, LSB-first: one start bit, eight data bits, one stop
bit. A break request inserts a high idle/ordering interval after the current
complete frame, drives the pin low for at least one full UART frame, and
returns through one high recovery bit before the waiting byte starts.

## Files

- `uart_break_tx.py` — MyHDL block `uart_break_tx` and the shared state enum.
- `run_myhdl.py` — directed MyHDL simulation, VCD trace and protocol checks.
- `build_verilog.py` — converts the MyHDL block to `build/uart_break_tx.v`.
- `tb_uart_break_demo.v` — Icarus Verilog testbench with the same scenario.
- `wave_check.py` — dependency-free VCD parser, UART decoder and assertions.
- `wave_render.py` — renders the MyHDL/Verilog comparison SVG.
- `run_demo.py` — one command for simulation, conversion, Icarus, checks, SVG
  and Yosys latch/resource analysis.
- `test_uart_break.py` — focused pytest regression tests.

Generated evidence is written under `build/`:

- `myhdl_uart_break.vcd` and `verilog_uart_break.vcd`
- `waveform_comparison.svg`
- `comparison_report.json` and `comparison_report.md`
- `uart_break_tx.v`, `verilog_demo.vvp`
- `uart_break_synth.v` and `synthesis.log`
- `verilog_events.log` and `myhdl_events.json`

## Run

From the repository root:

```powershell
.\.venv\Scripts\python.exe example\uart_break\run_demo.py
```

Run only the MyHDL scenario:

```powershell
.\.venv\Scripts\python.exe example\uart_break\run_myhdl.py
```

Run the focused tests without pytest cache permission issues:

```powershell
.\.venv\Scripts\python.exe -m pytest example\uart_break\test_uart_break.py -q -p no:cacheprovider
```

The orchestrator uses `iverilog`, `vvp` and `yosys` from the configured
`E:\GSB\lowlevel-formal-20261209\tools\cad\oss-cad-suite\bin` toolchain when
they are not already on `PATH`.

## Interface

| Signal | Direction | Meaning |
| --- | --- | --- |
| `tx` | output | UART serial pin, registered. |
| `clk` | input | Clock; the demo uses period 20 time units, equal to one UART bit with `bit_cycles=1`. |
| `reset_n` | input | Async active-low `ResetSignal(0, active=0, isasync=True)`. |
| `tx_valid`, `tx_byte` | input | Byte transfer request and data. |
| `tx_ready` | output | High when the single holding register is empty. |
| `break_req` | input | Rising-edge request for one break transaction. |
| `break_bits[7:0]` | input | Requested break length in UART bit times; values below 10 are clamped to one `10`-bit frame. |
| `break_accepted` | output | One-clock pulse at the exact clock edge that accepts a request. |
| `break_rejected` | output | One-clock pulse when a rising request arrives while the one break resource is busy. |
| `break_busy` | output | Resource occupied from acceptance until break recovery completes. |
| `break_active` | output | High for the actual low break interval. |
| `break_done` | output | Pulse when the break low interval finishes and recovery starts. |
| `break_accept_cycle` | output | Clock-cycle timestamp captured at acceptance. |
| `reject_count` | output | Number of rejected break requests. |
| `cycle_count` | output | Free-running clock cycle counter. |
| `frame_start` | output | One-clock pulse aligned with each actual UART start-bit drive. |

The byte path contains exactly two 8-bit registers: `shift_byte` for the
frame currently on the pin and `hold_byte` for at most one pending word.
There is no byte FIFO, queue array or extra storage in normal operation.

## Directed scenario and measured timeline

The shared scenario uses clock period `20`, bit time `20`, an 8N1 frame time
`200`, and a requested break length of `16` bit times (`320`).

| Time | Observed event |
| ---: | --- |
| 230 | `0xB5` start; first no-break throughput frame. |
| 430 | `0x4A` start, exactly 200 after `0xB5`; it was buffered in `hold_byte` while `0xB5` transmitted. |
| 790 | Stressed ordinary byte `0x5A` start. |
| 810 | Pending byte `0xC3` accepted into the one holding register during `0x5A`. |
| 880 | `break_req` rises at the midpoint of a `0x5A` data bit (offset 90 from frame start). |
| 890 | `break_accepted` pulses on the next clock edge; `break_accept_cycle=38`. |
| 970–990 | `0x5A` stop bit. |
| 990–1010 | Explicit high idle/ordering interval before break. |
| 1010–1330 | Break low for exactly 320 units, 16 bit times and longer than one 200-unit frame. |
| 1120 | Second `break_req` rises inside the active break. |
| 1130 | `break_rejected` pulses; `reject_count` becomes 1. |
| 1020 onward | New byte `0x9C` is held with `tx_valid` while `tx_ready=0`; it does not change the break timer. |
| 1330 | Break ends; `break_done` pulses and one high recovery bit begins. |
| 1350 | `0xC3` starts immediately after the 20-unit recovery boundary; `0x9C` is accepted into the single hold register at the same edge. |
| 1550 | `0x9C` starts back-to-back after `0xC3`. |

The VCD checker decodes the pin independently from `frame_start` and samples
each UART bit at its midpoint. It asserts all bytes, frame spacing, stop and
idle ordering, break length, request mid-bit alignment, acceptance timing,
rejection timing and the post-break start boundary.

## Waveform comparison

Open `build/waveform_comparison.svg` for the rendered four-panel comparison:

1. MyHDL full scenario.
2. Generated Verilog/Icarus full scenario.
3. MyHDL zoom around the request, stop/idle order, break and recovery.
4. Verilog zoom with the same boundaries.

The machine-readable comparison in `build/comparison_report.json` shows zero
timeline mismatches; the extracted event times are identical after Icarus
picosecond VCD normalization to the shared `1ns` time base.

For interactive inspection, open either VCD in GTKWave:

```powershell
gtkwave example\uart_break\build\myhdl_uart_break.vcd
gtkwave example\uart_break\build\verilog_uart_break.vcd
```

## Synthesis check

Yosys `synth -top uart_break_tx` completes with `check` reporting zero
problems. The final statistics contain only clocked flip-flop cells and
combinational cells; no `$_DLATCH` cell appears in the statistics or written
netlist. The check is recorded in `build/synthesis.log` and summarized in
`build/comparison_report.md`.

The baseline no-break back-to-back start interval is `200` time units, i.e.
ten clock cycles for one start + eight data + one stop at `bit_cycles=1`,
matching the one-clock-per-bit timing style of the repository's original
`example/uart_tx/uart_tx.py`.
