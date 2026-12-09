# Option survivors — filtering, counting and ordering across segments

Measurement records are represented as `List (Option α)` in Lean
(`list[int | None]` on the Python side):

- `none` / `None` is a **missing** reading and is ignored;
- `some 0` / `0` is a **recorded zero**, an ordinary sample that is kept.

`List.filterMap id` is the operation that separates the two: it drops every
`none` and keeps every recorded value, including zeros, in original order.

## Why the naive checks fail

The starter proof tries to close

```lean
theorem survivorCount (a b : List (Option Nat)) (q : Nat) :
    (List.filterMap id (a ++ b)).count q =
      (List.filterMap id a).count q + (List.filterMap id b).count q
```

with `rfl`, which fails because `filterMap`/`count` do not reduce
definitionally through an append. The shortcut `induction a <;> simp_all`
gets stuck on the `cons` case for the same reason. The equality is not
definitional; it follows from two library distributivity lemmas.

## Deliverables

- `Exercise.lean` — the kernel-checked exercise. It contains:
  - `survivorCount`: count of a specified value distributes over two appended
    segments (`List.filterMap_append` + `List.count_append`);
  - `survivorsOrder`: the kept samples stay in their real segment and order;
  - `missingNeverBecomesZero`: zero survivors only come from literal `some 0`,
    never from `none`;
  - `countAllSegments` / `filterMapFlattenOrder`: the same two facts for an
    arbitrary list of segments, via `List.filterMap_flatten` and
    `List.count_flatten` (works for empty, all-missing and all-repeated
    segments, and for any `q`, not only zero);
  - `swappedSegmentsCount`: swapping two non-empty segments preserves every
    count while the ordered survivors may differ;
  - `filterMapCountAppendGeneral`: a generic reusable lemma over any `BEq`
    type for downstream goals;
  - concrete `#eval`/`example` observations pinning down missing vs. zero.
- `segment_verifier.py` — per-segment Python checks. `SegmentVerdict` reports
  `count_verified` and `order_verified` independently; each verdict is keyed by
  the caller-supplied segment id, so a failed segment keeps its own diagnosis
  and cannot be re-attributed to an equally-valued neighbour.
- `run_verification.py` — drives a real Lean 4 REPL through LeanInteract in
  small replayable steps, cross-checks the Python scenarios and enforces the
  resource budgets.
- `test_segment_verifier.py` — unit tests for the verifier.

## Count vs. order are separate conclusions

Two segmentations can produce the same counts but different ordered samples.
For `target = 0`:

| submission | ordered survivors | count of `0` |
| --- | --- | --- |
| `[1, 0]` then `[0, 2]` | `[1, 0, 0, 2]` | 2 |
| `[0, 2]` then `[1, 0]` | `[0, 2, 1, 0]` | 2 |

The runner asserts both `swap_preserves_count` and `swap_changes_order`, and a
failing segment makes `AggregateReport.all_verified` false without hiding the
diagnosis of any other segment.

## Replay and budgets

Run everything (real Lean kernel + Python checks + performance probe):

```bash
python exercises/option_survivors/run_verification.py
```

Run only the Python unit tests:

```bash
python -m unittest exercises.option_survivors.test_segment_verifier -v
```

The probe processes 200 short segments. On the benchmark image it finishes in
well under the 12-second budget (sub-millisecond for the pure-Python checks),
and the serialized per-segment evidence stays far below the 16 MiB cap because
only compact verdicts — counts, survivors and short diagnoses — are retained,
never the full list of prefixes.
