/-!
# Observation-scoped equivalence: a short two-update exercise

Two updates set two independent fields.  Their final states commute, but the
trace of the first update does not: the very first record changes when the
updates are exchanged.  Consumers that observe only the final moment therefore
see an equivalent result, while consumers that also observe the first moment
get a genuine counterexample.

All results below are closed kernel terms (`rfl`, `decide`, or short
structural inductions); there is no `sorry` and no extra axiom.
-/

inductive Event where
  | setA (v : Nat)
  | setB (v : Nat)
  | stutter
  deriving DecidableEq, Repr

structure Store where
  a : Nat
  b : Nat
  deriving DecidableEq, Repr

def A : Event := .setA 1
def B : Event := .setB 2
def s0 : Store := { a := 0, b := 0 }

def step (s : Store) : Event → Store
  | .setA v => { s with a := v }
  | .setB v => { s with b := v }
  | .stutter => s

def run (s : Store) (es : List Event) : Store :=
  es.foldl step s

def firstEvent (es : List Event) : Option Event :=
  es.head?

def observeFinal (s : Store) (es : List Event) : Store :=
  run s es

def observeFirstAndFinal (s : Store) (es : List Event) : Option Event × Store :=
  (firstEvent es, run s es)

/-! ## Auxiliary lemmas: the local observation contract -/

theorem run_nil (s : Store) : run s [] = s :=
  rfl

theorem run_cons (s : Store) (e : Event) (es : List Event) :
    run s (e :: es) = run (step s e) es :=
  rfl

theorem run_append (s : Store) (es₁ es₂ : List Event) :
    run s (es₁ ++ es₂) = run (run s es₁) es₂ := by
  induction es₁ generalizing s with
  | nil => rfl
  | cons e es _ih =>
      simp [run]

theorem run_stutter (s : Store) (es : List Event) :
    run s (es ++ [.stutter]) = run s es := by
  induction es generalizing s with
  | nil => rfl
  | cons e es _ih =>
      simp [run, step]

/-! ## Main lemma: two updates commute on the final state -/

theorem two_updates_final_commute (s : Store) :
    run s [A, B] = run s [B, A] := by
  simp [run, step, A, B]

theorem two_updates_trace_not_commute :
    [A, B] ≠ [B, A] := by
  decide

theorem first_record_changes :
    firstEvent [A, B] ≠ firstEvent [B, A] := by
  decide

/-! ## Scope boundaries: final-only is equivalent; first-and-final is not -/

theorem final_observation_equiv :
    observeFinal s0 [A, B] = observeFinal s0 [B, A] :=
  two_updates_final_commute s0

theorem first_and_final_counterexample :
    observeFirstAndFinal s0 [A, B] ≠ observeFirstAndFinal s0 [B, A] := by
  decide

theorem full_observation_counterexample :
    [A, B] ≠ [B, A] :=
  two_updates_trace_not_commute

/-! A step that produces no event is allowed: it is invisible to final-state
observers but remains visible to full-trace observers. -/

theorem stutter_final_equiv :
    observeFinal s0 [A, .stutter] = observeFinal s0 [A] := by
  simpa [observeFinal] using run_stutter s0 [A]

theorem stutter_full_counterexample :
    [A, .stutter] ≠ [A] := by
  decide

theorem observation_boundaries :
    observeFinal s0 [A, B] = observeFinal s0 [B, A] ∧
    firstEvent [A, B] ≠ firstEvent [B, A] ∧
    observeFirstAndFinal s0 [A, B] ≠ observeFirstAndFinal s0 [B, A] ∧
    [A, B] ≠ [B, A] := by
  refine ⟨?_, ?_, ?_, ?_⟩
  · exact final_observation_equiv
  · exact first_record_changes
  · exact first_and_final_counterexample
  · exact full_observation_counterexample

-- Descriptive aliases used by the observation-scoped checker.
theorem terminal_state_agreement :
    observeFinal s0 [A, B] = observeFinal s0 [B, A] :=
  final_observation_equiv

theorem scoped_agreement_final :
    observeFinal s0 [A, B] = observeFinal s0 [B, A] :=
  final_observation_equiv

theorem first_moment_counterexample :
    observeFirstAndFinal s0 [A, B] ≠ observeFirstAndFinal s0 [B, A] :=
  first_and_final_counterexample

theorem main_lemma :
    observeFinal s0 [A, B] = observeFinal s0 [B, A] ∧
    firstEvent [A, B] ≠ firstEvent [B, A] ∧
    observeFirstAndFinal s0 [A, B] ≠ observeFirstAndFinal s0 [B, A] ∧
    [A, B] ≠ [B, A] :=
  observation_boundaries

-- Kernel certificates: these must list only Lean's standard axioms.
#print axioms two_updates_final_commute
#print axioms final_observation_equiv
#print axioms first_and_final_counterexample
#print axioms stutter_final_equiv
#print axioms observation_boundaries
#print axioms main_lemma
