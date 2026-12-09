From Coq Require Import QArith.
Open Scope Q_scope.

(* Endpoints-swapped case: the hypotheses are written with b <= a instead of
   a <= b, so the midpoint is shown to lie in the reversed interval
   [b, a].  This is the symmetric twin of the plain passing proof. *)

Lemma half_nonneg (q : Q) (Hq : 0 <= q) : 0 <= q / 2.
Proof.
  unfold Qdiv.
  apply Qmult_le_0_compat.
  - exact Hq.
  - apply Qlt_le_weak, Qinv_lt_0_compat. reflexivity.
Qed.

Lemma midpoint_swapped_endpoints (a b : Q) (Hba : b <= a) :
  b <= (a + b) / 2 /\ (a + b) / 2 <= a.
Proof.
  assert (Hab : 0 <= a - b).
  { apply (Qle_minus_iff b a) in Hba. exact Hba. }
  split.
  - apply (Qle_minus_iff b ((a + b) / 2)).
    enough (Heq : (a + b) / 2 - b == (a - b) / 2).
    { rewrite Heq. exact (half_nonneg (a - b) Hab). }
    field.
  - apply (Qle_minus_iff ((a + b) / 2) a).
    enough (Heq : a - (a + b) / 2 == (a - b) / 2).
    { rewrite Heq. exact (half_nonneg (a - b) Hab). }
    field.
Qed.
