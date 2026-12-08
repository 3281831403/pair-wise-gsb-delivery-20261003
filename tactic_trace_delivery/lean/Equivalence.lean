/-
Tactic trace delivery - flagship equivalence sample (question 74875).

Self-contained Lean 4 core file (no Mathlib / lake dependencies):
    lean Equivalence.lean

The proposition is the parity equivalence
    IsEven n  <->  n % 2 = 0

`isEven_forward` is the originally checkable forward direction.
`isEven_reverse` is the missing reverse sub-proof that this delivery completes.
Its proof is the discriminating rollback trace:
  * the first `first` arm uses `refine ⟨?w, ?h⟩`, really producing a witness
    goal and an equality goal;
  * its first bullet closes the witness goal with `n / 2` (a genuine
    one-goal advance), then its second bullet introduces a LOCAL auxiliary
    fact that shares the name `parity_bridge` with the top-level auxiliary
    lemma used by the winning arm;
  * the second bullet fails (a parity proposition is not the required
    equality) and the whole arm is rolled back;
  * the second arm applies the real top-level `parity_bridge` and closes.

The Python tracer (`tracekit`) reconstructs the committed branch and resolves
the same-named fact to the top-level declaration that actually appears in the
final proof term.
-/

namespace TacticTraceDelivery

/-- `IsEven n` means `n` is twice some natural number. -/
def IsEven (n : Nat) : Prop :=
  ∃ k, n = 2 * k

/-- The canonical auxiliary fact for the reverse direction.
    This is the `parity_bridge` that participates in the final proof. -/
theorem parity_bridge (n : Nat) (h : n % 2 = 0) : IsEven n := by
  have hd : n = 2 * (n / 2) := by
    have hdiv := Nat.div_add_mod n 2
    omega
  exact ⟨n / 2, hd⟩

/-- Forward direction: `IsEven n -> n % 2 = 0`.
    This direction was already checkable before the delivery. -/
theorem isEven_forward (n : Nat) (h : IsEven n) : n % 2 = 0 := by
  rcases h with ⟨k, rfl⟩
  omega

/-- Reverse direction (completed by this delivery):
    `n % 2 = 0 -> IsEven n`.

    The first arm is the failed attempt: `refine ⟨?w, ?h⟩` produces two
    subgoals. The first bullet supplies `n / 2` for the witness goal and
    closes it; the second bullet introduces a LOCAL `have parity_bridge`
    whose type is `n % 2 = 0`, shadowing the top-level auxiliary lemma name.
    Its `exact parity_bridge` fails because the remaining goal is
    `n = 2 * (n / 2)`. The arm is rolled back by `first`; the standalone
    replay preserves that exact same-name diagnostic. The second arm is the
    committed proof using the real `TacticTraceDelivery.parity_bridge` together
    with the local hypothesis `h`. -/
theorem isEven_reverse (n : Nat) (h : n % 2 = 0) : IsEven n := by
  first
  | refine ⟨?w, ?h⟩
    · exact n / 2
    · have parity_bridge : n % 2 = 0 := h
      exact parity_bridge
  | exact parity_bridge n h

/-- The full equivalence, built from the two independently checked directions. -/
theorem isEven_iff_mod_two (n : Nat) : IsEven n ↔ n % 2 = 0 :=
  ⟨isEven_forward n, isEven_reverse n⟩

#print axioms isEven_forward
#print axioms isEven_reverse
#print axioms isEven_iff_mod_two

end TacticTraceDelivery
