-- Position-aware PyPantograph exercise fixture.
--
-- The two namespace branches expose the same display name `exercise`.
-- Their source ranges and local `let` values are distinct.  The unrelated
-- lemmas below show that a large surrounding file can coexist with a selected
-- exercise without being merged into the selected goal context.

theorem gsb_unrelated_00 : (0 : Nat) = 0 := rfl
theorem gsb_unrelated_01 : (1 : Nat) = 1 := rfl
theorem gsb_unrelated_02 : (2 : Nat) = 2 := rfl
theorem gsb_unrelated_03 : (3 : Nat) = 3 := rfl
theorem gsb_unrelated_04 : (4 : Nat) = 4 := rfl
theorem gsb_unrelated_05 : (5 : Nat) = 5 := rfl
theorem gsb_unrelated_06 : (6 : Nat) = 6 := rfl
theorem gsb_unrelated_07 : (7 : Nat) = 7 := rfl
theorem gsb_unrelated_08 : (8 : Nat) = 8 := rfl
theorem gsb_unrelated_09 : (9 : Nat) = 9 := rfl
theorem gsb_unrelated_10 : (10 : Nat) = 10 := rfl
theorem gsb_unrelated_11 : (11 : Nat) = 11 := rfl
theorem gsb_unrelated_12 : (12 : Nat) = 12 := rfl
theorem gsb_unrelated_13 : (13 : Nat) = 13 := rfl
theorem gsb_unrelated_14 : (14 : Nat) = 14 := rfl
theorem gsb_unrelated_15 : (15 : Nat) = 15 := rfl

namespace GsbExercise

namespace LeftBranch

/-- The local definition fixes `value` to `3`; `value = 3` is `rfl`. -/
theorem exercise : True := by
  let value : Nat := 3
  have check : value = 3 := by
    sorry
  trivial

end LeftBranch

namespace RightBranch

/-- An independent branch with a different local value. -/
theorem exercise : True := by
  let value : Nat := 7
  have check : value = 7 := by
    sorry
  trivial

end RightBranch

end GsbExercise
