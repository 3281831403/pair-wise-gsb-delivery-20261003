# Sensor

A small, dependency-free Lean 4 library that models sensor polling records with
two layers of optional state and proves how they collapse, classify, and
transform.

It uses only the Lean core library (`Init`), so it builds offline and can be
re-checked in a fresh workspace without any prior interactive session.

## The two layers of missing state

A round produces a `Record := Option Report`, where each `Report` itself carries
an `Option Reading`:

| Record shape | Meaning | `flatten` | `statusOf` |
| --- | --- | --- | --- |
| `none` | no report received | `none` | `noReport` |
| `some { sample := none }` | report received, no reading | `none` | `reportWithoutReading` |
| `some { sample := some s }` | genuine sample `s` (incl. `0`) | `some s` | `ok s` |

Key points:

* Collapsing to one option maps **both** missing reasons to `none`.
* The richer `Status` / `MissingReason` view keeps those two reasons distinct.
* `some 0` is a valid reading. Presence is decided by the inner option, never
  by whether the numeric value is zero.
* Missing reasons are computed by case analysis on the source record, not
  guessed from the final flattened value.

## Modules

* `Sensor/Domain.lean` — records, reports, `flatten`, `statusOf`,
  `MissingReason`, and equational/iff characterisations.
* `Sensor/Transform.lean` — `mapRecord`/`mapReport` and the proof that any total
  transformation preserves the value meaning of every sample. Nothing assumes
  injectivity, so collisions and constant transformations are covered.
* `Sensor/Batch.lean` — independent, source-attested per-entry results, the
  partial `confirmedReadings` view (one unproven entry never blocks the rest),
  and batch-level specifications.
* `Sensor/Properties.lean` — public, transformation-agnostic guarantees,
  including the constant-transform and input-collision cases.
* `Sensor/Bench.lean` — a deterministic 200-record batch and its specifications.

## Build

```sh
lake build Sensor
```

## Batch benchmark

From the repository root (the Pantograph Python environment is provided by the
surrounding workspace):

```sh
.venv/Scripts/python.exe scripts/bench_batch.py
```

The driver resolves all 200 records through Pantograph, retrieving each result
together with its source expression and a closed proof. It asserts:

* wall-clock time at most 12 seconds, and
* serialized evidence at most 16 MiB.

Observed locally: roughly 1 second and well under 100 KiB of evidence, with
67 no-report, 67 report-without-reading, and 66 genuine-sample entries.
