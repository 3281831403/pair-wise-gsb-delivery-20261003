From Coq Require Import QArith.
Open Scope Q_scope.

(* A bounded-rationals exercise: the midpoint of an ordered interval [a, b]
   stays inside the interval.  This is the plain, warning-free proof. *)

Lemma half_nonneg (q : Q) (Hq : 0 <= q) : 0 <= q / 2.
Proof.
  unfold Qdiv.
  apply Qmult_le_0_compat.
  - exact Hq.
  - apply Qlt_le_weak, Qinv_lt_0_compat. reflexivity.
Qed.

Lemma midpoint_in_interval (a b : Q) (Hab : a <= b) :
  a <= (a + b) / 2 /\ (a + b) / 2 <= b.
Proof.
  assert (Hba : 0 <= b - a).
  { apply (Qle_minus_iff a b) in Hab. exact Hab. }
  split.
  - apply (Qle_minus_iff a ((a + b) / 2)).
    enough (Heq : (a + b) / 2 - a == (b - a) / 2).
    { rewrite Heq. exact (half_nonneg (b - a) Hba). }
    field.
  - apply (Qle_minus_iff ((a + b) / 2) b).
    enough (Heq : b - (a + b) / 2 == (b - a) / 2).
    { rewrite Heq. exact (half_nonneg (b - a) Hba). }
    field.
Qed.
