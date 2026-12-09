# 八位采样编号回卷核验

This directory contains a self-contained certificate and batch report for the
eight-bit sampling-ID wrap case.  It keeps three channels separate:

- `deviceReading`: the UInt8 machine result `(a + b) % 256`;
- `carry`: whether the unbounded natural sum reached `256`;
- `total`: the original natural-number sum `a.toNat + b.toNat`.

The prompt examples are exact anchors:

- `7 + 10 = 17`: natural arithmetic and the device reading agree;
- `250 + 10 = 260`: the device reads `4` with carry;
- `4 + 0 = 4`: the same reading `4` can be a legal raw value with no carry.

## Layout

- `formal/Uint8SamplingWrap.lean`: dependency-free Lean 4 certificate with the
  generic UInt8 theorem, reconstruction lemma, region classifier, dual-origin
  theorem, and anchor checks.
- `formal/lakefile.lean` and `formal/lean-toolchain`: standard Lake entry point.
- `uint8_sampling/model.py`: pure domain model, invariant checks, and the
  exhaustive 65,536-pair oracle.
- `uint8_sampling/cases.py`: deterministic 160-case circular window and fixed
  provenance witnesses.
- `uint8_sampling/lean_certificate.py`: renders the generated batch theorem
  file, runs Lean, and optionally checks the generic theorem through
  Pantograph.
- `uint8_sampling/runner.py`: isolated per-case execution, JSONL persistence,
  report assembly, timing/status checks, and archive creation.
- `uint8_sampling/report.py` and `uint8_sampling/markdown_report.py`: public
  JSON/Markdown/CSV reports and the evidence ZIP.
- `tests/test_uint8_sampling.py`: regression and end-to-end checks.

## Reproduce

Build the generic Lean certificate through the normal Lake entry:

```powershell
cd formal
lake build
cd ..
```

Run the required 160 local cases and publish the report:

```powershell
.\.venv\Scripts\python.exe -m uint8_sampling run `
  --cases 160 `
  --output artifacts/uint8-sampling `
  --with-pantograph
```

The command writes:

- `artifacts/uint8-sampling/report.json`: machine-readable full report;
- `artifacts/uint8-sampling/report.md`: Chinese human-readable report;
- `artifacts/uint8-sampling/cases.csv`: one row per local case;
- `artifacts/uint8-sampling/dual-provenance.json`: equal-reading/carry groups;
- `artifacts/uint8-sampling/results.jsonl`: flushed per-case results;
- `artifacts/uint8-sampling/lean/Certificate.lean`: generated kernel checks;
- `artifacts/uint8-sampling/lean/lean-check.log`: Lean output;
- `artifacts/uint8-sampling/evidence.zip`: bounded evidence archive.

Run the focused tests:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_uint8_sampling.py -q
```

## Guarantees

- The main Lean result is generic over arbitrary `a b : UInt8`; the 160 cases
  are additional kernel-checked instances, not a substitute for the theorem.
- The default 160-case sequence is the consecutive circular UInt8 window
  `a = (245 + i) mod 256` with `b = 10`.  It contains `7 + 10`,
  `245 + 10 -> 255`, `246 + 10 -> 0` with exact rollover, and
  `250 + 10 -> 4` with carry.
- The three regions are mutually exclusive: `ordinary_small`,
  `max_representable`, and `rollover`.
- The public dual-provenance groups independently pair equal readings with
  different carry/total states, including reading `4`: `(4, 0)` gives total 4
  without carry, while `(250, 10)` gives total 260 with carry.
- Each candidate is processed and persisted independently.  A failing
  candidate records an error and continues the batch; verified records are
  not discarded by later failures.
- Each run has a content fingerprint over the case plan, witnesses, and Lean
  source hash.  Changing `--cases` or the certificate source produces a new
  fingerprint and current JSONL result set rather than reusing old state.
- The runner enforces the 12-second verification target and the 16 MiB
  archive limit in the report; the observed Windows/Lean 4.33.1 run is well
  below both limits and the ZIP is only a few hundred KiB.

The Python package uses only the standard library at runtime.  The optional
Pantograph check uses the checkout's local `pantograph` package and REPL; the
Lean batch and Lake build do not require network access.
