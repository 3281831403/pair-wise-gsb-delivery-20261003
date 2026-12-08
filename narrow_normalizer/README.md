# Narrow Normalizer with Sticky Bit

A streaming MyHDL datapath that left-justifies a word using a leading-zero
counter, narrows it to a smaller output window, and tells downstream logic
whether any discarded bit still carried information.

## Blocks

- `lzc.py` — combinational leading-zero counter. All-zero input returns
  `count = W` with `valid = 0`, so callers that only need the shift amount
  keep using it unchanged.
- `barrel_shifter.py` — logarithmic left barrel shifter built purely from
  mux levels; it infers no storage and no per-shift-amount register copies.
- `narrow_normalizer.py` — two-stage ready/valid pipeline. Stage one
  registers the normalized bundle (data, shift, sticky, zero flag); the
  output register is the second bank. Read-side stalls freeze both banks.
- `reference.py` — pure-Python behavioural model used as the oracle.

## Output semantics

Each accepted input produces `(out_data, out_shift, out_sticky, out_zero)`:

- `out_zero` is the dedicated all-zero state (`out_shift = W`, data zero).
- `out_sticky` is the OR reduction of the bits shifted past the output
  window. A set bit landing on the output's least-significant edge is
  retained and never sets sticky by itself.

## Throughput and back-pressure

- Fixed two-cycle latency with no back-pressure.
- Sustains one accepted word per clock under continuous input.
- When `out_ready` is low the pipeline freezes; data, shift and sticky stay
  bound to the same transaction until it drains.

## Verification

Run the whole suite from the repository root:

```
.venv/Scripts/python.exe -m pytest narrow_normalizer/tests -q
```

- `test_lzc` — exhaustive small-width counter checks.
- `test_normalizer_exhaustive` — every input for small widths, with and
  without read-side stalls.
- `test_acceptance_samples` — all-zero, lowest-bit-only, fits-output-edge
  and one-bit-beyond-edge cases for odd and power-of-two widths.
- `test_backpressure` — the second result is held for two stalled cycles
  and its bundle stays consistent.
- `test_sticky` — output-edge bit set while every discarded bit is zero,
  proving sticky originates only from the discarded segment.
- `test_throughput` — wide design keeps fixed latency and full throughput.
- `test_equivalence` — Icarus Verilog replays the MyHDL stimulus trace on
  the generated Verilog; outputs match field by field.
- `test_synthesis` — Yosys reports zero latches, mux-only shifter logic,
  and exactly two fixed register banks regardless of shift repertoire.

Generated Verilog, vectors and synthesis reports land under `build/`,
which is git-ignored.
