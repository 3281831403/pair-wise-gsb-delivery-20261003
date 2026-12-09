/-!
# Observation-order certificates

Two updates write the two slots of `Nat × Nat`.  The final pair is independent
of update order, but the records observed after the first update are not.

The theorems below keep three claims separate:

1. final-state exchange is true under the update equations;
2. the complete two-point traces are a concrete counterexample to unrestricted
   event-order exchange;
3. a observer restricted to the final point, or to an explicit emission
   policy, gets only the equivalence justified by that smaller observation
   boundary.
-/

namespace ObservationOrder

abbrev State := Nat × Nat

def writeFirst (state : State) (value : Nat) : State :=
  (value, state.2)

def writeSecond (state : State) (value : Nat) : State :=
  (state.1, value)

def finalAfterFirstThenSecond (state : State) (a b : Nat) : State :=
  writeSecond (writeFirst state a) b

def finalAfterSecondThenFirst (state : State) (a b : Nat) : State :=
  writeFirst (writeSecond state b) a

theorem final_state_exchange (state : State) (a b : Nat) :
    finalAfterFirstThenSecond state a b =
      finalAfterSecondThenFirst state a b := by
  rfl

/-- Records at observation point `0` (after update one) and point `1`
(after update two / the final state). -/
def traceFirstThenSecond (state : State) (a b : Nat) : List State :=
  [writeFirst state a, writeSecond (writeFirst state a) b]

def traceSecondThenFirst (state : State) (a b : Nat) : List State :=
  [writeSecond state b, writeFirst (writeSecond state b) a]

def canonicalLeftTrace : List State :=
  traceFirstThenSecond (0, 0) 3 7

def canonicalRightTrace : List State :=
  traceSecondThenFirst (0, 0) 3 7

#eval canonicalLeftTrace
#eval canonicalRightTrace
#eval finalAfterFirstThenSecond (0, 0) 3 7
#eval finalAfterSecondThenFirst (0, 0) 3 7

theorem canonical_final_states_are_both_3_7 :
    finalAfterFirstThenSecond (0, 0) 3 7 = (3, 7) ∧
      finalAfterSecondThenFirst (0, 0) 3 7 = (3, 7) := by
  constructor <;> rfl

/-- Kernel-checked counterexample: equal final storage does not make the
complete ordered records equal. -/
theorem canonical_traces_are_not_exchangeable :
    canonicalLeftTrace ≠ canonicalRightTrace := by
  decide

theorem canonical_first_records_differ :
    canonicalLeftTrace.head? = some (3, 0) ∧
      canonicalRightTrace.head? = some (0, 7) ∧
      canonicalLeftTrace.head? ≠ canonicalRightTrace.head? := by
  decide

def projectAt (trace : List State) (points : List Nat) : List State :=
  points.filterMap fun index => trace[index]?

def firstPoint : List Nat := [0]

def finalPoint : List Nat := [1]

def firstAndFinalPoints : List Nat := [0, 1]

def initialFirstFinalPoints : List Nat := [0, 1, 2]

def withInitialPoint (initial : State) (trace : List State) : List State :=
  initial :: trace

def canonicalLeftTimeline : List State :=
  withInitialPoint (0, 0) canonicalLeftTrace

def canonicalRightTimeline : List State :=
  withInitialPoint (0, 0) canonicalRightTrace

/-- The small consumer is allowed to observe only the fixed last point. -/
theorem final_point_view_agrees :
    projectAt canonicalLeftTrace finalPoint =
      projectAt canonicalRightTrace finalPoint := by
  decide

theorem final_point_view_general (state : State) (a b : Nat) :
    projectAt (traceFirstThenSecond state a b) finalPoint =
      projectAt (traceSecondThenFirst state a b) finalPoint := by
  rfl

/-- Adding the first observation point restores the genuine distinction. -/
theorem first_and_final_views_differ :
    projectAt canonicalLeftTrace firstAndFinalPoints ≠
      projectAt canonicalRightTrace firstAndFinalPoints := by
  decide

theorem first_point_view_differs :
    projectAt canonicalLeftTrace firstPoint ≠
      projectAt canonicalRightTrace firstPoint := by
  decide

/-- Expanding the boundary to include the initial point does not erase the
first-update difference. -/
theorem expanded_initial_view_differs :
    projectAt canonicalLeftTimeline initialFirstFinalPoints ≠
      projectAt canonicalRightTimeline initialFirstFinalPoints := by
  decide

/-- Filtered event stream under a convention where the first step is allowed
to emit no recorded event. -/
def emittedStates (recordFirst recordSecond : Bool)
    (firstRecord finalState : State) : List State :=
  (if recordFirst then [firstRecord] else []) ++
    (if recordSecond then [finalState] else [])

theorem silent_first_emission_view_agrees :
    emittedStates false true (3, 0) (3, 7) =
      emittedStates false true (0, 7) (3, 7) := by
  decide

theorem suppress_final_first_view_differs :
    emittedStates true false (3, 0) (3, 7) ≠
      emittedStates true false (0, 7) (3, 7) := by
  decide

theorem both_silent_emission_is_vacuous :
    emittedStates false false (3, 0) (3, 7) = [] ∧
      emittedStates false false (0, 7) (3, 7) = [] := by
  constructor <;> rfl

inductive ScopeVerdict where
  | equivalent
  | different
  | empty
  deriving DecidableEq, Repr

def scopeVerdict (left right : List State) (points : List Nat) : ScopeVerdict :=
  let leftView := projectAt left points
  let rightView := projectAt right points
  if leftView.isEmpty && rightView.isEmpty then
    ScopeVerdict.empty
  else if leftView = rightView then
    ScopeVerdict.equivalent
  else
    ScopeVerdict.different

#eval scopeVerdict canonicalLeftTrace canonicalRightTrace finalPoint
#eval scopeVerdict canonicalLeftTrace canonicalRightTrace firstAndFinalPoints
#eval scopeVerdict canonicalLeftTrace canonicalRightTrace firstPoint
#eval scopeVerdict canonicalLeftTrace canonicalRightTrace []

theorem verdict_final_point_is_equivalent :
    scopeVerdict canonicalLeftTrace canonicalRightTrace finalPoint =
      ScopeVerdict.equivalent := by
  decide

theorem verdict_first_and_final_is_different :
    scopeVerdict canonicalLeftTrace canonicalRightTrace firstAndFinalPoints =
      ScopeVerdict.different := by
  decide

theorem verdict_first_point_is_different :
    scopeVerdict canonicalLeftTrace canonicalRightTrace firstPoint =
      ScopeVerdict.different := by
  decide

theorem verdict_empty_scope_is_empty :
    scopeVerdict canonicalLeftTrace canonicalRightTrace [] =
      ScopeVerdict.empty := by
  decide

/-- Main ladder: each later step uses only the conclusion justified by its
current observation convention.  Final-state exchange does not imply complete
trace exchange; the final-only scope does imply the scoped equivalence. -/
theorem observation_order_ladder :
    finalAfterFirstThenSecond (0, 0) 3 7 = (3, 7) ∧
      finalAfterSecondThenFirst (0, 0) 3 7 = (3, 7) ∧
      canonicalLeftTrace.head? = some (3, 0) ∧
      canonicalRightTrace.head? = some (0, 7) ∧
      scopeVerdict canonicalLeftTrace canonicalRightTrace finalPoint =
        ScopeVerdict.equivalent ∧
      scopeVerdict canonicalLeftTrace canonicalRightTrace firstAndFinalPoints =
        ScopeVerdict.different := by
  refine ⟨rfl, rfl, by decide, by decide, by decide, by decide⟩

#print axioms final_state_exchange
#print axioms canonical_traces_are_not_exchangeable
#print axioms final_point_view_agrees
#print axioms first_and_final_views_differ
#print axioms observation_order_ladder

end ObservationOrder
