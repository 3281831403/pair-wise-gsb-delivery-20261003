# Multiplexed seven-segment stopwatch display

`seg7_mux.py` turns the existing stopwatch BCD-digit example into a
time-multiplexed display.  The important property is that a complete frame is
built from one latched BCD sample: updating a counter cannot mix an old tens
digit with a new ones/tenths digit, and a new segment code is never driven while
an old digit select is still active.

## Interface

| Signal | Direction | Meaning |
|---|---|---|
| `seg[6:0]` | out | Active-low segment code from `seven_segment.py` (`7'h7f` is blank) |
| `digit_sel[N-1:0]` | out | One-hot, active-high digit select |
| `blank` | out | High for exactly `blank_cycles` between digit selections |
| `frame` | out | One-clock pulse at a frame boundary |
| `active_data[N*4-1:0]` | out | BCD sample used for the whole current frame |
| `value` | in | Packed BCD control data, nibble 0 is the right-most digit |
| `write` | in | Request strobe |
| `ready` | out | Queue has room and no clear is active |
| `accept` | out | `write and ready`; accepted requests are queued in order |
| `clear` | in | Blank immediately, discard queued requests, restart at zero |
| `reset` | in | Active-high asynchronous reset |
| `clock` | in | Display scan clock |

`digits`, `frame_cycles`, `blank_cycles` and `brightness_budget` are block
parameters.  The default is four digits, a 256-cycle frame, 4 blank cycles and
60 active cycles per digit:

* per-digit active duty = `60 / 256 = 23.44%`, above the 20% budget;
* the known inter-digit transition is `4` scan-clock cycles;
* a frame is `4 * (60 + 4) = 256` cycles.

The request queue is only two BCD words (`request0`, `request1`).  It is not a
per-frame segment-code buffer.  If two requests are accepted while a frame is
being scanned, the next two frame boundaries consume them in order.  A third
request is not accepted until `ready` is high again.

## Stopwatch connection

`multiplexed_stopwatch.py` contains `BcdDisplayMux` and `StopWatchMux`.
`BcdDisplayMux` accepts the existing `tens`, `ones` and `tenths` BCD outputs
plus a `sample` pulse.  `StopWatchMux` is the complete three-digit stopwatch:
it uses a BCD counter with the same counting behavior as the original
`TimeCount`, samples the BCD outputs once per 10 Hz tick, and scans the same
three digits on one shared segment bus.

## Verification

Run the MyHDL checks:

```text
python -B -m pytest -p no:cacheprovider -q example/cookbook/stopwatch/test_seg7_mux.py
python -B -m pytest -p no:cacheprovider -q example/cookbook/stopwatch/test_multiplexed_stopwatch.py
python -B -m pytest -p no:cacheprovider -q example/cookbook/stopwatch/test_verilog_seg7_mux.py
```

The third test converts the design with MyHDL, compiles and runs the generated
Verilog with Icarus Verilog, and synthesizes it with Yosys.  It checks:

* no inferred latch (`$dlatch`);
* no inferred memory cell;
* at most 80 flip-flops (the current design synthesizes to 67);
* one-hot/blank behavior and the two-request frame sequence in the generated
Verilog.

The checked-in `seg7_mux.v` and `stopwatch_mux.v` are generated copies of the
current modules for inspection; the test regenerates and verifies them from
the MyHDL source.

Capture the requested waveforms:

```text
python -B example/cookbook/stopwatch/capture_waveforms.py
```

This writes `waves/tens_ones_carry.vcd` and `waves/ones_only.vcd`.
