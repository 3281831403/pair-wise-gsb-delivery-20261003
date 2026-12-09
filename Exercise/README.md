# Measurement records exercise

This exercise models measurement records as option lists.  A record is an
`Option α`:

- `some x` is a genuinely recorded sample, including an actual zero;
- `none` is a missing reading and is ignored during aggregation.

The formalization lives in
[`MeasurementRecords.lean`](MeasurementRecords.lean) and uses only the Lean
prelude (no Mathlib).

## Main definitions

- `samples records` — keep every `some` sample in order and drop every `none`,
  so a recorded zero survives while a missing reading contributes nothing.
- `countValue a records` — honest count of `a` over the retained samples;
  missing entries never inflate it.
- `naiveZeroCount records` — the flawed check that replaces each `none` by the
  default zero; `naiveZeroCount_inflated_on_missing` shows the inflation.
- `Segment`, `SegmentReport`, `SegmentReport.verified`, `batchVerified` —
  per-segment public state with the count conclusion and the ordered-sample
  conclusion stated separately, plus failure isolation.
- `flattenSegments` and `countValue_join_segments` — per-segment counts sum to
  the count over the flattened records, independently of how segments are cut.

## Key guarantees

- Missing values and recorded zeros are distinct (`samples_none`,
  `recorded_zero_kept`, `mem_samples_iff`).
- Segment counts match the whole-record count
  (`countValue_join_segments`, `countValue_two_segments`).
- Retained samples keep their true order, multiplicity and segment
  attribution (`samples_sublist_records`, `samples_flattenSegments`,
  `mem_flattenSegments_iff`, `resegmentation_invariance`).
- Equal counts do not imply equal ordered samples
  (`equal_count_different_order`).
- A failing segment blocks the whole batch
  (`failing_segment_blocks_batch` and the concrete example below it).
- Confirmed evidence is source-bound and cannot be reassigned to another
  segment with equal values (`count_evidence_does_not_transfer`).
- All-missing input exposes no samples (`samples_all_none`,
  `all_missing_segments_empty`).

## Running

With Lean 4.33.1 on `PATH`, either compile the single file directly:

```bash
lean Exercise/MeasurementRecords.lean
```

or build the Lake project from the repository root:

```bash
lake build Exercise
```

Both finish in a few seconds.  The included `#eval` queries cover the
200-short-segment workload (`twoHundredSegments`); the whole source file is
well under 16 MiB.
