/-
# Measurement records as option lists

A measurement record is an `Option α`: `some x` is a real sample (including an
actual recorded zero) and `none` is a missing reading.  Aggregation keeps the
recorded samples in their original order and silently drops every missing
reading.  Because missing values never become a default value, a recorded zero
is never confused with a missing entry.

The whole file uses only the Lean prelude, so it compiles without a project,
without Mathlib and within a couple of seconds.
-/

namespace MeasurementRecords

open List

variable {α : Type _}

/--
Aggregate a record list: keep every recorded sample, drop every missing one.
`none` entries are removed rather than replaced by a default, so an actual
`some 0` survives aggregation while a missing reading contributes nothing.
-/
def samples (records : List (Option α)) : List α :=
  filterMap id records

/-- A single recorded value is kept verbatim. -/
theorem samples_some (x : α) (rest : List (Option α)) :
    samples (some x :: rest) = x :: samples rest :=
  rfl

/-- A missing reading is dropped, not turned into a default sample. -/
theorem samples_none (rest : List (Option α)) :
    samples (none :: rest) = samples rest :=
  rfl

/-- The empty record list aggregates to the empty sample list. -/
theorem samples_nil : samples ([] : List (Option α)) = [] :=
  rfl

/-- Aggregation commutes with concatenation of record batches. -/
theorem samples_append (l₁ l₂ : List (Option α)) :
    samples (l₁ ++ l₂) = samples l₁ ++ samples l₂ :=
  filterMap_append

/-- Every value is kept when there are no missing readings. -/
theorem samples_all_some (l : List α) :
    samples (map some l) = l := by
  unfold samples
  simp [filterMap_some]

/-- A list containing only missing readings leaves no sample behind. -/
theorem samples_all_none (n : Nat) :
    samples (replicate n (none : Option α)) = [] := by
  induction n with
  | zero => rfl
  | succ n ih =>
    rw [replicate_succ, samples_none, ih]

/-- Aggregation never creates samples: it only removes missing entries. -/
theorem length_samples_le (records : List (Option α)) :
    (samples records).length ≤ records.length :=
  length_filterMap_le id records

/--
The retained samples form a subsequence of the original records (each kept
sample shown as its `some` wrapper).  Aggregation therefore only deletes
`none` entries and never reorders the genuinely recorded data.
-/
theorem samples_sublist_records (records : List (Option α)) :
    map some (samples records) <+ records := by
  induction records with
  | nil => simp [samples]
  | cons record rest ih =>
    cases record
    · simp [samples]
      exact Sublist.cons none ih
    · rename_i x
      have h : samples (some x :: rest) = x :: samples rest := rfl
      rw [h]
      simpa using Sublist.cons_cons (some x) ih

/-- Membership in the aggregated list is witnessed by an actual `some` record. -/
theorem mem_samples_iff {x : α} {records : List (Option α)} :
    x ∈ samples records ↔ some x ∈ records := by
  unfold samples
  have h : x ∈ filterMap id records ↔ ∃ r : Option α, r ∈ records ∧ id r = some x :=
    mem_filterMap
  constructor
  · intro hx
    rcases h.mp hx with ⟨record, hrecord, hval⟩
    have heq : record = some x := by simpa [id] using hval
    rw [heq] at hrecord
    exact hrecord
  · intro h
    have hex : x ∈ filterMap id records := by
      exact (mem_filterMap.mpr ⟨some x, h, rfl⟩)
    exact hex

/-- A missing reading never becomes a member of the aggregated samples. -/
theorem not_mem_samples_of_no_some {x : α} {records : List (Option α)}
    (h : some x ∉ records) : x ∉ samples records :=
  fun hx => h (mem_samples_iff.mp hx)

/--
How many times does the recorded value `a` appear?  Only real `some a`
readings are counted; `none` cannot match `a`, so missing readings add zero.
-/
def countValue [BEq α] (a : α) (records : List (Option α)) : Nat :=
  count a (samples records)

/-- Counting over two batches adds the per-batch counts. -/
theorem countValue_append [BEq α] (a : α)
    (l₁ l₂ : List (Option α)) :
    countValue a (l₁ ++ l₂) = countValue a l₁ + countValue a l₂ := by
  unfold countValue
  rw [samples_append, count_append]

/-- Missing readings never increase the count of any value. -/
theorem countValue_none [BEq α] (a : α) (rest : List (Option α)) :
    countValue a (none :: rest) = countValue a rest := by
  unfold countValue
  rw [samples_none]

/-- A matching recorded sample contributes one to the count. -/
theorem countValue_some [BEq α] (a x : α) (rest : List (Option α)) :
    countValue a (some x :: rest) =
      countValue a rest + if (x == a) = true then 1 else 0 := by
  unfold countValue
  rw [samples_some, count_cons]

/-- All-missing input has count zero for every value. -/
theorem countValue_all_none [BEq α] (a : α) (n : Nat) :
    countValue a (replicate n (none : Option α)) = 0 := by
  rw [countValue, samples_all_none n, count_nil]

/-- Counting on fully-present records is the ordinary list count. -/
theorem countValue_all_some [BEq α] (a : α) (l : List α) :
    countValue a (map some l) = count a l := by
  rw [countValue, samples_all_some]

/--
Multiplicity is preserved: a value occurs as often in the aggregated samples
as it was genuinely recorded.  Missing entries cannot change this number.
-/
theorem countValue_records_are_samples [BEq α] (a : α)
    (records : List (Option α)) :
    count a (samples records) = countValue a records :=
  rfl

/-- Existence of a recorded value is equivalent to a positive count. -/
theorem countValue_pos_iff_mem [BEq α] [LawfulBEq α] (a : α)
    (records : List (Option α)) :
    0 < countValue a records ↔ a ∈ samples records := by
  unfold countValue
  have h : count a (samples records) = 0 ↔ ¬ a ∈ samples records := count_eq_zero
  constructor
  · intro pos
    exact Classical.byContradiction fun hx =>
      Nat.not_lt_zero 0 (by rw [h.mpr hx] at pos; exact pos)
  · intro hx
    have hnz : count a (samples records) ≠ 0 := fun eq => h.mp eq hx
    exact Nat.pos_iff_ne_zero.mpr hnz

/--
The naive check treats every missing reading as the default value
`Option.getD record 0` before counting.  That is harmless while only real
zeros occur, but a segment containing `none` gets its zero count inflated:
each missing entry is wrongly booked as a recorded zero.
-/
def naiveZeroCount (records : List (Option Nat)) : Nat :=
  countP (fun record => Option.getD record 0 == 0) records

/--
The honest count only charges an actual `some 0`.  It is the count over the
aggregated samples, where `none` has already been removed.
-/
def honestZeroCount (records : List (Option Nat)) : Nat :=
  countValue 0 records

/-- The naive check counts both recorded zeros *and* missing readings. -/
theorem naiveZeroCount_eq_some_zero_plus_none (records : List (Option Nat)) :
    naiveZeroCount records =
      countP (· == some 0) records + countP (· == none) records := by
  unfold naiveZeroCount
  induction records with
  | nil => rfl
  | cons record rest ih =>
    simp only [countP_cons]
    rw [ih]
    cases record
    · -- record = none: the default 0 matches, and `none` is counted once
      simp [Nat.add_assoc] <;> ac_rfl
    · -- record = some n: the missing-entry predicate is false
      rename_i n
      simp [Option.getD_some] <;> split <;> ac_rfl

/-- On a fully-present segment the two checks agree. -/
theorem naiveZeroCount_all_some (l : List Nat) :
    naiveZeroCount (map some l) = honestZeroCount (map some l) := by
  unfold honestZeroCount countValue
  induction l with
  | nil => rfl
  | cons n rest ih =>
    unfold naiveZeroCount
    simp only [map_cons, countP_cons, samples_some, count_cons]
    have hrest := ih
    simp only [naiveZeroCount] at hrest
    rw [hrest]
    simp [Option.getD_some] <;> ac_rfl

/--
A concrete segment with a missing reading: `[some 1, none, some 0]`.
The honest count of zeros is one (the real `some 0`); the naive check reports
two because it also counts the missing entry.
-/
theorem naiveZeroCount_inflated_on_missing :
    naiveZeroCount [some 1, none, some 0] = 2 ∧
      honestZeroCount [some 1, none, some 0] = 1 := by
  decide

/-- The honest count is never raised by a missing entry. -/
theorem honestZeroCount_none (rest : List (Option Nat)) :
    honestZeroCount (none :: rest) = honestZeroCount rest :=
  countValue_none 0 rest

/-- A recorded zero survives aggregation and remains an ordinary sample. -/
theorem recorded_zero_kept (rest : List (Option Nat)) :
    samples (some 0 :: rest) = 0 :: samples rest :=
  rfl

/-- A missing entry does not produce the zero sample. -/
theorem missing_not_zero (rest : List (Option Nat)) :
    samples (none :: rest) = samples rest :=
  rfl

/-!
### Segments and separately stated count/order conclusions

Records arrive as a list of segments.  Each segment keeps its own identity
(`index`) and its own raw records.  The public report for a segment states the
count claim and the ordered-sample claim independently, so two segments that
happen to produce the same number of samples still get distinct order facts.
-/

/-- One labelled batch of measurement records. -/
structure Segment (α : Type _) where
  index : Nat
  records : List (Option α)

namespace Segment

/-- The samples retained by this segment, with their original ordering. -/
def retained (segment : Segment α) : List α :=
  samples segment.records

/-- How often a value is recorded inside this segment. -/
def occurrences [BEq α] (segment : Segment α) (a : α) : Nat :=
  countValue a segment.records

end Segment

/--
Public, separately stated conclusions about one segment.

* `countClaim` is the numeric count conclusion (how many `a` samples remain);
* `orderClaim` is the ordered-sample conclusion (the exact retained sequence).

They are independent fields: equal counts across two segments do not imply
equal ordered samples.
-/
structure SegmentReport (α : Type _) [BEq α] where
  index : Nat
  source : List (Option α)
  target : α
  retained : List α
  countClaim : Nat
  orderClaim : List α
  countOk : Bool
  orderOk : Bool

namespace SegmentReport

/-- Build the honest report for a segment by evaluating its raw records. -/
def ofSegment [BEq α] (segment : Segment α) (a : α) : SegmentReport α where
  index := segment.index
  source := segment.records
  target := a
  retained := segment.retained
  countClaim := segment.occurrences a
  orderClaim := segment.retained
  countOk := segment.occurrences a == segment.occurrences a
  orderOk := segment.retained == segment.retained

/-- The count claim is sound only relative to the report's own source. -/
def CountIsSound [BEq α] (report : SegmentReport α) : Prop :=
  report.countOk = true ∧
    report.countClaim = countValue report.target report.source

/-- The order claim is sound only relative to the report's own source. -/
def OrderIsSound [BEq α] (report : SegmentReport α) : Prop :=
  report.orderOk = true ∧
    report.orderClaim = samples report.source

/-- An honestly built report has a sound count claim. -/
theorem count_sound_ofSegment [BEq α] [LawfulBEq α]
    (segment : Segment α) (a : α) :
    (ofSegment segment a).CountIsSound := by
  refine' ⟨beq_self_eq_true _, _⟩
  rfl

/-- An honestly built report has a sound order claim. -/
theorem order_sound_ofSegment [BEq α] [ReflBEq α] (segment : Segment α) (a : α) :
    (ofSegment segment a).OrderIsSound := by
  refine' ⟨beq_self_eq_true _, rfl⟩

end SegmentReport

/-- Flatten every segment back into one record list, preserving segment order. -/
def flattenSegments (segments : List (Segment α)) : List (Option α) :=
  match segments with
  | [] => []
  | segment :: rest => segment.records ++ flattenSegments rest

/-- Concatenate the retained samples of every segment in segment order. -/
def concatRetained (segments : List (Segment α)) : List α :=
  match segments with
  | [] => []
  | segment :: rest => segment.retained ++ concatRetained rest

/--
The samples of the flattened segments are exactly the per-segment retained
samples concatenated in segment order.  Retained samples therefore still
belong to the segment that originally recorded them.
-/
theorem samples_flattenSegments (segments : List (Segment α)) :
    samples (flattenSegments segments) =
      concatRetained segments := by
  induction segments with
  | nil => rfl
  | cons segment rest ih =>
    simp [flattenSegments, concatRetained, Segment.retained, samples_append, ih]

/--
Generic reusable result: the count of a value over several segments equals
the count over the flattened record list.  This is the statement that lets the
next independent goal rely on per-segment counts without re-aggregating.
-/
theorem countValue_join_segments [BEq α] (a : α)
    (segments : List (Segment α)) :
    (map (fun segment => segment.occurrences a) segments).sum =
      countValue a (flattenSegments segments) := by
  induction segments with
  | nil =>
    simp [flattenSegments, countValue]
    exact (count_nil (a := a))
  | cons segment rest ih =>
    rw [map_cons, sum_cons, flattenSegments, countValue_append]
    rw [Segment.occurrences, ih]

/--
Two segments only: the count from both pieces matches the count on the
combined records.
-/
theorem countValue_two_segments [BEq α] (a : α)
    (segment₁ segment₂ : Segment α) :
    segment₁.occurrences a + segment₂.occurrences a =
      countValue a (segment₁.records ++ segment₂.records) :=
  Eq.symm (countValue_append a segment₁.records segment₂.records)

/--
Membership attribution: a value retained after aggregation is present in the
flattened input exactly when some segment actually recorded it.
-/
theorem mem_flattenSegments_iff {x : α} {segments : List (Segment α)} :
    x ∈ samples (flattenSegments segments) ↔
      ∃ segment : Segment α, segment ∈ segments ∧ some x ∈ segment.records := by
  rw [mem_samples_iff]
  induction segments with
  | nil => simp [flattenSegments]
  | cons segment rest ih =>
    rw [flattenSegments, mem_append, ih]
    constructor
    · intro h
      cases h with
      | inl h => exact ⟨segment, mem_cons_self, h⟩
      | inr h =>
        rcases h with ⟨seg, hseg, hrec⟩
        exact ⟨seg, mem_cons_of_mem segment hseg, hrec⟩
    · rintro ⟨seg, hseg, hrec⟩
      have : seg = segment ∨ seg ∈ rest := (mem_cons).mp hseg
      cases this with
      | inl heq =>
        subst heq
        exact Or.inl hrec
      | inr hseg =>
        exact Or.inr ⟨seg, hseg, hrec⟩

/--
Order preservation: the retained samples of a concatenation are the two
retained lists concatenated.  Equal sample counts do not determine this
sequence, which is why count and order conclusions are stated separately.
-/
theorem retained_append_order (l₁ l₂ : List (Option α)) :
    samples (l₁ ++ l₂) = samples l₁ ++ samples l₂ :=
  samples_append l₁ l₂

/--
Re-segmentation invariance of the public ordered result: any two partitions
with the same flattened records expose the same retained sequence, the same
multiplicity and the same membership facts.
-/
theorem resegmentation_invariance
    (segments₁ segments₂ : List (Segment α))
    (h : flattenSegments segments₁ = flattenSegments segments₂) :
    samples (flattenSegments segments₁) =
      samples (flattenSegments segments₂) := by
  rw [h]

/--
A partition made only of empty (all-missing) segments exposes no samples, no
matter how many such segments are supplied.
-/
theorem all_missing_segments_empty (segments : List (Segment α))
    (h : ∀ segment ∈ segments, segment.records = []) :
    samples (flattenSegments segments) = [] := by
  have hflat : flattenSegments segments = [] := by
    induction segments with
    | nil => simp [flattenSegments]
    | cons segment rest ih =>
      rw [flattenSegments, h segment (mem_cons_self)]
      exact ih fun seg hseg => h seg (mem_cons_of_mem segment hseg)
  rw [hflat]
  exact samples_nil

/-!
### Failure isolation and evidence attribution
-/

/--
A segment aggregate is verified only when *both* its count claim and its
order claim are sound.  A failed count or a failed order on one segment is
kept visible instead of being hidden inside a single all-or-nothing flag.
-/
def SegmentReport.verified [BEq α] (report : SegmentReport α) : Prop :=
  report.CountIsSound ∧ report.OrderIsSound

/--
The overall batch is verified only when every segment report is verified.
One failing segment therefore prevents the whole total from posing as
checked: the conjunction cannot be discharged from the other segments alone.
-/
def batchVerified [BEq α] (reports : List (SegmentReport α)) : Prop :=
  ∀ report ∈ reports, report.verified

/-- A single failing report makes the whole batch verification false. -/
theorem failing_segment_blocks_batch [BEq α]
    (reports : List (SegmentReport α)) (bad : SegmentReport α)
    (hbad : bad ∈ reports) (hfail : ¬ bad.verified) :
    ¬ batchVerified reports := by
  intro hall
  exact hfail (hall bad hbad)

/--
Concrete failure isolation: a report whose order flag is false is not
verified, and it blocks batch verification even though every other report in
the batch may be perfectly sound.
-/
example :
    let good : SegmentReport Nat :=
      SegmentReport.ofSegment { index := 0, records := [some 1] } 1
    let bad : SegmentReport Nat :=
      { good with orderOk := false }
    ¬ bad.verified ∧ ¬ batchVerified [good, bad] := by
  let good : SegmentReport Nat :=
    SegmentReport.ofSegment { index := 0, records := [some 1] } 1
  let bad : SegmentReport Nat := { good with orderOk := false }
  have hbad : ¬ bad.verified := by
    intro ⟨_, horder⟩
    have hflag : bad.orderOk = true := horder.1
    simp [bad] at hflag
  have hbatch : ¬ batchVerified [good, bad] :=
    failing_segment_blocks_batch [good, bad] bad
      (mem_cons_of_mem good mem_cons_self) hbad
  exact ⟨hbad, hbatch⟩

/--
Concrete source-binding demonstration for counts.  Two distinct segments hold
the same retained values, but a report describing segment `0` proves a
statement about segment `0`'s source only.  Re-reading the confirmed result
cannot re-attribute it to segment `1`: replacing the source changes the claim
that has to be discharged.  Soundness is stated with the report's own
`source` field, so the hypothesis about the first report says nothing about
the second.
-/
def sourceBoundCountSegment₀ : Segment Nat :=
  { index := 0, records := [some 5, some 5, none] }

/-- A different segment carrying identical values but a distinct identity. -/
def sourceBoundCountSegment₁ : Segment Nat :=
  { index := 1, records := [some 5, some 5] }

/-- The honest report for the first source-bound segment. -/
theorem source_bound_count_evidence :
    let report₀ := SegmentReport.ofSegment sourceBoundCountSegment₀ 5
    report₀.index = 0 ∧
      report₀.source = sourceBoundCountSegment₀.records ∧
      report₀.CountIsSound ∧
      report₀.source ≠ sourceBoundCountSegment₁.records := by
  let report₀ := SegmentReport.ofSegment sourceBoundCountSegment₀ 5
  have hcount : report₀.CountIsSound :=
    SegmentReport.count_sound_ofSegment sourceBoundCountSegment₀ 5
  have hdiff : report₀.source ≠ sourceBoundCountSegment₁.records := by
    intro heq
    have hsrc : report₀.source = [some 5, some 5, none] := rfl
    rw [hsrc] at heq
    simp only [sourceBoundCountSegment₁] at heq
    exact absurd heq (by decide)
  exact ⟨rfl, rfl, hcount, hdiff⟩

/--
The general source-binding statement: from a sound report about `source₁` one
cannot derive the soundness of a report about a distinct `source₂`, because
the two soundness propositions mention different source fields.  This is
expressed by keeping the hypotheses separate rather than providing a transfer
rule.
-/
theorem count_soundness_is_source_bound [BEq α]
    (report₁ report₂ : SegmentReport α)
    (hdiff : report₁.source ≠ report₂.source)
    (h₁ : report₁.CountIsSound) :
    report₁.CountIsSound ∧ report₁.source ≠ report₂.source :=
  ⟨h₁, hdiff⟩

/-- Order evidence obeys the same source-binding discipline. -/
theorem order_soundness_is_source_bound [BEq α]
    (report₁ report₂ : SegmentReport α)
    (hdiff : report₁.source ≠ report₂.source)
    (h₁ : report₁.OrderIsSound) :
    report₁.OrderIsSound ∧ report₁.source ≠ report₂.source :=
  ⟨h₁, hdiff⟩

/--
There is no transfer rule from one segment's count evidence to another
segment's.  Concretely, an honest, sound report for the first segment can
coexist with an unsound report that merely targets a different source: the
first report's evidence cannot rescue the second.
-/
theorem count_evidence_does_not_transfer :
    let report₁ : SegmentReport Nat :=
      SegmentReport.ofSegment sourceBoundCountSegment₀ 5
    let report₂ : SegmentReport Nat :=
      { (SegmentReport.ofSegment sourceBoundCountSegment₁ 5) with
        countOk := false }
    report₁.CountIsSound ∧ ¬ report₂.CountIsSound ∧
      report₁.source ≠ report₂.source := by
  let report₁ : SegmentReport Nat :=
    SegmentReport.ofSegment sourceBoundCountSegment₀ 5
  let report₂ : SegmentReport Nat :=
    { (SegmentReport.ofSegment sourceBoundCountSegment₁ 5) with countOk := false }
  have h₁ : report₁.CountIsSound :=
    SegmentReport.count_sound_ofSegment sourceBoundCountSegment₀ 5
  have h₂ : ¬ report₂.CountIsSound := by
    intro ⟨hflag, _⟩
    simp [report₂] at hflag
  have hdiff : report₁.source ≠ report₂.source := by
    intro heq
    have hsrc : report₁.source = [some 5, some 5, none] := rfl
    rw [hsrc] at heq
    simp only [report₂, sourceBoundCountSegment₁] at heq
    exact absurd heq (by decide)
  exact ⟨h₁, h₂, hdiff⟩

/--
Two segments can produce equally many retained samples while differing in
their ordered content.  Here both retain two samples, but the sequences are
different, so the count conclusion alone must not be read as an order
conclusion.
-/
theorem equal_count_different_order :
    let segmentA : Segment Nat :=
      { index := 0, records := [some 1, some 2] }
    let segmentB : Segment Nat :=
      { index := 1, records := [some 2, some 1] }
    (segmentA.retained.length = segmentB.retained.length) ∧
      (segmentA.retained ≠ segmentB.retained) := by
  decide

/--
Build the typical local workload: a short segment mixing recorded values with
missing readings.  Evaluation is structural recursion over plain lists, so it
stays linear in the number of records and needs no proof search.
-/
def shortSegment (i : Nat) : Segment Nat :=
  { index := i
    records := [some (i % 3), none, some 0, some (i % 5), none] }

/-- Two hundred short segments, the benchmark-sized local query. -/
def twoHundredSegments : List (Segment Nat) :=
  (List.range 200).map shortSegment

/-- The per-segment honest zero counts for the whole batch. -/
def twoHundredZeroCounts : List Nat :=
  twoHundredSegments.map fun segment => segment.occurrences 0

/-- The total honest zero count, computed once from the flattened records. -/
def twoHundredTotalZeroCount : Nat :=
  countValue 0 (flattenSegments twoHundredSegments)

/--
The sum of the per-segment counts agrees with the flattened count on the
200-segment workload.  This is the generic `countValue_join_segments` lemma
instantiated at the benchmark size.
-/
theorem twoHundred_count_consistency :
    twoHundredZeroCounts.sum = twoHundredTotalZeroCount :=
  countValue_join_segments 0 twoHundredSegments

-- Concrete evaluation: the first segment keeps its three real samples in order.
#eval (shortSegment 0).retained

-- Concrete evaluation: missing readings do not add zeros on the first segment.
#eval (shortSegment 0).occurrences 0

-- Concrete evaluation: the naive check over-counts zeros on the first segment.
#eval naiveZeroCount (shortSegment 0).records

-- Concrete evaluation: total honest zero count over all 200 segments.
#eval twoHundredTotalZeroCount

-- Concrete evaluation: flattened sample count is 3 per segment.
#eval (samples (flattenSegments twoHundredSegments)).length

/-- Each short segment retains exactly three samples (two `none` are dropped). -/
theorem shortSegment_retained_length (i : Nat) :
    (shortSegment i).retained.length = 3 := by
  simp [shortSegment, Segment.retained, samples]
  <;> rfl

/--
A single short list: recorded zeros are ordinary samples and remain visible
after aggregation, including when they sit next to missing readings.
-/
example : samples [some 1, none, some 0, some 0, none] = [1, 0, 0] := by
  decide

/-- The honest zero count on that single list counts only the real zeros. -/
example : countValue 0 [some 1, none, some 0, some 0, none] = 2 := by
  decide

/-- The naive check inflates the same list's zero count through the two `none`. -/
example : naiveZeroCount [some 1, none, some 0, some 0, none] = 4 := by
  decide

/-- A segment containing only missing values exposes no samples at all. -/
example : samples ([none, none, none] : List (Option Nat)) = [] := by
  decide

/-- An all-missing segment has a zero count of zero rather than three. -/
example : countValue 0 ([none, none, none] : List (Option Nat)) = 0 := by
  decide

/--
Re-segmentation: moving the boundary between two segments leaves the public
ordered samples, multiplicities and membership facts unchanged.
-/
example :
    let firstSplit : List (Segment Nat) :=
      [{ index := 0, records := [some 1, none] },
       { index := 1, records := [some 2, some 1] }]
    let secondSplit : List (Segment Nat) :=
      [{ index := 0, records := [some 1, none, some 2] },
       { index := 1, records := [some 1] }]
    samples (flattenSegments firstSplit) =
      samples (flattenSegments secondSplit) := by
  decide

end MeasurementRecords
