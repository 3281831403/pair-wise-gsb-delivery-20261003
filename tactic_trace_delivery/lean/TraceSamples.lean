/-
Tactic trace delivery - paired samples differing by exactly one condition (74875).

Both `sample_rollback` and `sample_first_success` use the SAME tactic body.
The only difference is the condition carried by `hcond`:

  * `sample_rollback`       : `hcond : n % 2 = 1`  -> the gated first arm
    splits the two-field certificate, closes the first field with a macro step,
    then fails on `gated_mod_cases n hcond` (the helper needs `n % 2 = 0`);
    `first` rolls back and the unconditional fallback closes the goal.
  * `sample_first_success`   : `hcond : n % 2 = 0`  -> the identical first arm
    closes both fields on the first attempt; the fallback arm is never run.

The `close_mod_lt` macro expands into two adjacent substantive tactic steps
with macro-generated (synthetic) ranges and no independent source positions.
The Python analyzer must keep them as two distinct committed steps instead of
merging them into one duplicate.

Self-contained Lean 4 core file:
    lean TraceSamples.lean
-/

set_option linter.unusedVariables false

namespace TacticTraceDelivery.TraceSamples

/-- A two-field certificate about division by two, used as the shared goal. -/
structure ParityCert (n : Nat) : Prop where
  mod_lt : n % 2 < 2
  mod_cases : n % 2 = 0 ∨ n % 2 = 1

/-- Gated auxiliary fact: closes the second field only for the even condition.
    The two paired samples call it with the same tactic text; only `hcond`'s
    type (the single condition) changes. -/
theorem gated_mod_cases (n : Nat) (hcond : n % 2 = 0) :
    n % 2 = 0 ∨ n % 2 = 1 :=
  Or.inl hcond

/-- Unconditional fallback that closes the whole certificate. -/
theorem parity_cert_all (n : Nat) : ParityCert n where
  mod_lt := Nat.mod_lt n (by decide)
  mod_cases := Nat.mod_two_eq_zero_or_one n

/-- Macro expanding to two adjacent substantive steps. Both expanded tactic
    nodes are macro-generated with synthetic ranges (no independent positions
    of their own); a position-only dedup would wrongly collapse them. -/
macro "close_mod_lt" n:term : tactic =>
  `(tactic| (have hmod : $n % 2 < 2 := Nat.mod_lt $n (by decide); exact hmod))

/-- Sample A: the condition is odd, so the gated first arm fails and the
    combinator rolls back to the fallback branch. -/
theorem sample_rollback (n : Nat) (hcond : n % 2 = 1) : ParityCert n := by
  first
  | constructor
    · close_mod_lt n
    · exact gated_mod_cases n hcond
  | exact parity_cert_all n

/-- Sample B: the single condition is flipped to even; the identical first arm
    completes on the first try and the fallback is never evaluated. -/
theorem sample_first_success (n : Nat) (hcond : n % 2 = 0) : ParityCert n := by
  first
  | constructor
    · close_mod_lt n
    · exact gated_mod_cases n hcond
  | exact parity_cert_all n

#print axioms sample_rollback
#print axioms sample_first_success

end TacticTraceDelivery.TraceSamples
