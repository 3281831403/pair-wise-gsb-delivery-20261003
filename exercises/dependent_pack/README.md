# Dependent pack -- length evidence, append and boundary consumption

The starter exercise packs a list and its declared length into one Lean value:

```lean
def pack (xs : List Nat) : { n : Nat // n = xs.length } := ⟨xs.length, rfl⟩
```

This subtype is sufficient for length arithmetic, but it keeps only the number
and the proof. Two different lists with the same length produce the *same*
record. A downstream consumer that needs the actual samples therefore cannot
identify the record from its declared length alone.

## The record used downstream

`Exercise.lean` also defines a richer `Segment` record:

```lean
structure Segment (α : Type) where
  values : List α
  declared : Nat
  proof : declared = values.length
```

`appendSegment` appends the values and adds the declared lengths while rebuilding
the equality proof. The result is a record, not merely a number, so the values,
the declared length and the proof stay in the same parameter range downstream.

The main kernel facts are:

- `packAppend` -- the original length-addition lemma;
- `appendSegment_evidence` -- the merged record still carries a length proof;
- `sideAt` / `locate` -- positions are classified by valid indices, not by the
  values at a boundary;
- `read_left` / `read_right` -- a legal index obtains the applicable value for
  any element type;
- `read_none_iff` / `read_some_iff` -- out-of-bounds and proven-readable are two
  distinguishable results;
- `empty_right_left_read` / `empty_right_emits_none` -- an empty right segment
  leaves the left evidence usable while the right position is unavailable;
- `same_declared_length_not_same_record` -- same length alone does not identify
  an input record.

## Python verification

`pack_verifier.py` mirrors the same contract:

- each `PackedSegment` retains values, declared length and a verified proof;
- `lookup(index)` returns either a readable segment/local position/value or an
  explicit `out_of_bounds` result;
- boundary observations are reported separately from successful reads;
- evidence is keyed by a content digest (`EvidenceLedger`), never by length;
- an invalid segment produces its own diagnosis and does not remove the
  evidence or reads of other valid segments.

`run_verification.py` drives a real Lean 4 REPL through LeanInteract, re-runs
the reusable facts in a clean environment, exercises a cached environment across
a restart, and measures the 200-segment resource contract.

## Run

```bash
python exercises/dependent_pack/run_verification.py
python -m unittest exercises/dependent_pack.test_pack_verifier -v
```

The pure Python probe over 200 short segments is comfortably below the
12-second budget, and the compact report (segment declarations, boundary
observations and diagnoses) stays far below the 16 MiB evidence budget. No
history of every prefix is retained.
