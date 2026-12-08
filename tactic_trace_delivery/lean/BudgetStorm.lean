/-
Tactic trace delivery - budget sample (74875).

A single `first` command generates many short attempts (40 `fail` arms) before
the winning `omega` arm closes the goal. Every short attempt leaves a tactic
observation in the REPL InfoTree, so the Python tracer can exercise its
trace budget: the committed branch and per-attempt branch summaries are always
kept, while excess detailed aborted-step observations are replaced by an
explicit omission marker. The complete raw trace is archived separately.

Self-contained Lean 4 core file:
    lean BudgetStorm.lean
-/

namespace TacticTraceDelivery.BudgetStorm

theorem storm_demo (n : Nat) : n + 1 > 0 := by
  first
  | fail "short attempt 00"
  | fail "short attempt 01"
  | fail "short attempt 02"
  | fail "short attempt 03"
  | fail "short attempt 04"
  | fail "short attempt 05"
  | fail "short attempt 06"
  | fail "short attempt 07"
  | fail "short attempt 08"
  | fail "short attempt 09"
  | fail "short attempt 10"
  | fail "short attempt 11"
  | fail "short attempt 12"
  | fail "short attempt 13"
  | fail "short attempt 14"
  | fail "short attempt 15"
  | fail "short attempt 16"
  | fail "short attempt 17"
  | fail "short attempt 18"
  | fail "short attempt 19"
  | fail "short attempt 20"
  | fail "short attempt 21"
  | fail "short attempt 22"
  | fail "short attempt 23"
  | fail "short attempt 24"
  | fail "short attempt 25"
  | fail "short attempt 26"
  | fail "short attempt 27"
  | fail "short attempt 28"
  | fail "short attempt 29"
  | fail "short attempt 30"
  | fail "short attempt 31"
  | fail "short attempt 32"
  | fail "short attempt 33"
  | fail "short attempt 34"
  | fail "short attempt 35"
  | fail "short attempt 36"
  | fail "short attempt 37"
  | fail "short attempt 38"
  | fail "short attempt 39"
  | omega

#print axioms storm_demo

end TacticTraceDelivery.BudgetStorm
