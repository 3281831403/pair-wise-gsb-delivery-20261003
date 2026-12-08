# Full-circle sine/cosine adapter

`FullCircleSineComputer.py` adds a complete-circle phase interface on top of the
existing `SineComputer` CORDIC example. The original core remains unchanged and
is instantiated exactly once by the wrapper.

## Phase encoding

For `fraction_bits = F`, let `SCALE = 2**F` and
`QUARTER = round(pi/2 * SCALE)`. The `phase` port is an unsigned code in
`[0, 4*QUARTER)` and represents:

```text
theta = phase * pi / (2 * QUARTER)
```

The exact quadrant boundaries are `0`, `QUARTER`, `2*QUARTER`, and
`3*QUARTER`. The helper `encode_phase(angle_radians, F)` produces codes in this
convention, and `reference_sine_cosine(phase, F)` provides the independent
`math.sin`/`math.cos` numerical reference.

## Handshake and atomic pair

- `start` is sampled only in `IDLE`; `accepted` is a one-cycle acceptance pulse.
- `busy` remains high until the shared CORDIC transaction commits.
- A `start` arriving while busy produces a one-cycle `rejected` pulse and does
  not change the captured phase.
- The phase and quadrant are captured at acceptance. Later changes to `phase`
  are ignored by the running transaction.
- `cos_out`, `sin_out`, `quadrant_out`, and `done` are updated by the same
  clocked commit logic. `done` is a valid level for the complete tagged pair.
- Reset is active-high and clears `done`, `busy`, and the committed tag. A
  reset during calculation cannot produce a completion pulse from the old
  transaction.
- The CORDIC iteration count is fixed by the configured width, so completion
  latency does not depend on the quadrant.

## Hardware structure

There is one `SineComputer` CORDIC datapath. Quadrant decoding, reduced-angle
selection, one shared constant angle scaler, sign controls, and output rounding
are shared by all four quadrants. The generated Verilog therefore contains one
`fullcirclesinecomputer_cordic_processor` block rather than four quadrant
specific arithmetic engines.

The default configuration uses `fraction_bits=4` and `precision_extra=3`. The
internal CORDIC runs at `F + precision_extra` fractional bits; the committed
results are rounded back to the requested `2**F` output LSB scale.

## Verification

Run the MyHDL/pytest checks:

```powershell
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -q `
  example/cookbook/sinecomp/test_FullCircleSineComputer.py
```

Run the end-to-end numerical, waveform, Verilog, and synthesis checks:

```powershell
.\.venv\Scripts\python.exe -B `
  example/cookbook/sinecomp/verify_full_circle_sine.py

.\.venv\Scripts\python.exe -B `
  example/cookbook/sinecomp/verify_full_circle_sine.py --fraction-bits 6
```

The verification script writes generated Verilog, testbenches, logs, and VCD
files under `example/cookbook/sinecomp/build/`, which is ignored by Git. It
uses Icarus Verilog for the generated-RTL vector check and Yosys with
`select -assert-none t:$dlatch` for the latch check.

Current local results for the committed implementation are:

- `pytest`: 12 passed, including exhaustive F=2..F=6 full-circle sweeps and
  the busy-update, rejection, reset, latency, and boundary scenarios.
- Default F=4: all 100 phase codes have maximum absolute error of 1 output LSB
  against the independent `math` reference; the generated Verilog testbench
  checks the same 100 codes with the required 3-LSB budget and exact axis
  values.
- F=6: all 404 phase codes have maximum absolute error of 1 LSB in the MyHDL
  reference check, and the generated Verilog testbench passes all 404 codes.
- Yosys synthesis completes with zero check problems and no `$dlatch` cells.

The legacy `test_SineComputer.py` still selects `SineComputer_v`, whose CVER
cosimulation entry is not installed in this Windows environment; the new
verification path uses the installed MyHDL simulator, Icarus Verilog, and
Yosys instead.
