namespace WriteRecords

/--
A write record is described by the half-open interval `[start, start + length)`.

`start` is the first position touched by the record and `length` is the number of
positions it occupies. Positions are natural numbers, so both fields are always
non-negative and every record is a legal input.
-/
structure WriteRecord where
  start  : Nat
  length : Nat
deriving DecidableEq, Repr

/-- The exclusive end position of a write record. -/
def WriteRecord.endPos (r : WriteRecord) : Nat := r.start + r.length

/-- The end position is exactly the start plus the length. -/
theorem endPos_eq (s l : Nat) : (WriteRecord.mk s l).endPos = s + l := rfl

/-- A zero-length record starts and ends at the same position. -/
theorem endPos_zero_length (s : Nat) : (WriteRecord.mk s 0).endPos = s := by
  simp [WriteRecord.endPos]

/-- Records sharing a start are ordered by their end positions as by their lengths. -/
theorem endPos_mono_length (s l1 l2 : Nat) (h : l1 ≤ l2) :
    (WriteRecord.mk s l1).endPos ≤ (WriteRecord.mk s l2).endPos := by
  simp only [WriteRecord.endPos]
  exact Nat.add_le_add_left h s

/-- A strictly longer record sharing the start ends strictly later. -/
theorem endPos_strict_of_lt_length (s l1 l2 : Nat) (h : l1 < l2) :
    (WriteRecord.mk s l1).endPos < (WriteRecord.mk s l2).endPos := by
  simp only [WriteRecord.endPos]
  exact Nat.add_lt_add_left h s

/-- For a fixed start, strict end ordering and strict length ordering coincide. -/
theorem endPos_lt_iff_length_lt (s l1 l2 : Nat) :
    (WriteRecord.mk s l1).endPos < (WriteRecord.mk s l2).endPos ↔ l1 < l2 := by
  simp only [WriteRecord.endPos]
  exact Nat.add_lt_add_iff_left

/-- For a fixed start, equal end positions are equivalent to equal lengths. -/
theorem endPos_eq_iff_length_eq (s l1 l2 : Nat) :
    (WriteRecord.mk s l1).endPos = (WriteRecord.mk s l2).endPos ↔ l1 = l2 := by
  simp only [WriteRecord.endPos]
  exact Nat.add_right_inj

/-- For a fixed start, non-strict end ordering is equivalent to the length ordering. -/
theorem endPos_le_iff_length_le (s l1 l2 : Nat) :
    (WriteRecord.mk s l1).endPos ≤ (WriteRecord.mk s l2).endPos ↔ l1 ≤ l2 := by
  simp only [WriteRecord.endPos]
  exact Nat.add_le_add_iff_left

/--
The necessary condition that was missing from the weak guarantee: a strict end
ordering can only hold when the length ordering is itself strict.
-/
theorem strict_end_requires_strict_length (s l1 l2 : Nat)
    (h : (WriteRecord.mk s l1).endPos < (WriteRecord.mk s l2).endPos) : l1 < l2 := by
  simp only [WriteRecord.endPos] at h
  exact Nat.lt_of_add_lt_add_left h

/-- The strict implication in the other direction, stated independently. -/
theorem strict_length_gives_strict_end (s l1 l2 : Nat) (h : l1 < l2) :
    (WriteRecord.mk s l1).endPos < (WriteRecord.mk s l2).endPos :=
  endPos_strict_of_lt_length s l1 l2 h

end WriteRecords
