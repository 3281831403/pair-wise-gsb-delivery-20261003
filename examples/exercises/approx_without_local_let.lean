-- Negative approximation used by the acceptance check.
--
-- If the local `let value : Nat := 3` is discarded while extracting the
-- small goal, the remaining type is generalized over an arbitrary `value`.
-- The resulting proposition `∀ value : Nat, value = 3` is false; `rfl`
-- cannot prove it.  The acceptance script compiles this file and expects a
-- nonzero Lean exit status.

theorem approx_without_local_let : ∀ (value : Nat), value = 3 := by
  intro value
  rfl
