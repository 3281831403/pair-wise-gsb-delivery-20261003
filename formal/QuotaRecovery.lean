/-!
# Quota recovery under an explicit capacity premise

The course represents quota values by natural numbers.  Natural subtraction is
total and truncates an over-quota remainder to zero.  Therefore the displayed
remainder alone cannot identify whether the request was exactly within capacity
or exceeded it.
-/

namespace QuotaRecovery

/-- Displayed natural-number remainder, truncated at zero. -/
def displayedRemaining (capacity request : Nat) : Nat :=
  if request ≤ capacity then capacity - request else 0

/-- Capacity reconstructed from the displayed remainder and the request. -/
def recoveredCapacity (capacity request : Nat) : Nat :=
  displayedRemaining capacity request + request

/--
Recovery of the original capacity holds exactly under the original premise
`request ≤ capacity`.  This statement is independent of any displayed numeric
example and applies to every pair of natural-number inputs.
-/
theorem recovery_iff_within_capacity (capacity request : Nat) :
    recoveredCapacity capacity request = capacity ↔ request ≤ capacity := by
  unfold recoveredCapacity displayedRemaining
  by_cases h : request ≤ capacity
  · rw [if_pos h, Nat.sub_add_cancel h]
    constructor
    · intro _
      exact h
    · intro _
      rfl
  · rw [if_neg h]
    simp only [Nat.zero_add]
    constructor
    · intro equal_capacity
      omega
    · intro within
      exact absurd within h

/-- Capacity four and request seven both display zero, but cannot recover four. -/
theorem capacity_four_request_seven :
    displayedRemaining 4 7 = 0 ∧
      recoveredCapacity 4 7 = 7 ∧
      ¬ recoveredCapacity 4 7 = 4 := by
  decide

/-- Capacity seven and request seven display zero and recover the original capacity. -/
theorem capacity_seven_request_seven :
    displayedRemaining 7 7 = 0 ∧
      recoveredCapacity 7 7 = 7 ∧
      recoveredCapacity 7 7 = 7 := by
  decide
end QuotaRecovery
