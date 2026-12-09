/-
Reference semantics for the indexed type-class exercise explainer.

One type constructor ``Solve`` is applied to different indices.  Indices four
and seven carry instances whose premises point at each other, index three
closes directly, and index seven additionally has a local-only override.
This file is checked with plain ``lean`` to keep the engine's expectations
honest about what the real elaborator accepts and rejects.
-/

class Solve (n : Nat) : Type where
  answer : Nat

opaque useFour : Nat := 4
opaque useSeven : Nat := 7

-- Index three has a direct, premise-free instance.
instance instThree : Solve 3 where
  answer := 3

section LocalOverride
-- Index seven is solvable only while this local declaration is in scope.
local instance instSevenLocal : Solve useSeven where
  answer := 777

#eval (inferInstance : Solve useSeven).answer -- 777
#eval (inferInstance : Solve 3).answer -- 3
end LocalOverride

-- After the section closes the local candidate is gone; a fresh goal with no
-- global instance must fail rather than inherit the historical local proof.
opaque useEight : Nat := 8

/- The mutual-dependency shape exercised by the Python engine:

  instance instFour : Solve useFour where
    answer := (inferInstance : Solve useSeven).answer
  instance instSeven : Solve useSeven where
    answer := (inferInstance : Solve useFour).answer

Lean rejects this at elaboration with ``synthInstanceFailed``; the engine
reports the same conclusion as a premise mismatch with a cycle returning to
the original parameterised goal.
-/
