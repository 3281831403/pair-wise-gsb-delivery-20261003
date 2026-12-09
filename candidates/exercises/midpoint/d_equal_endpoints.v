From Coq Require Import QArith.
Open Scope Q_scope.

(* Endpoints-equal case (a = b): the midpoint collapses onto the single point
   of the degenerate interval, and both inclusions hold by reflexivity after
   rewriting. *)

Lemma half_nonneg (q : Q) (Hq : 0 <= q) : 0 <= q / 2.
Proof.
  unfold Qdiv.
  apply Qmult_le_0_compat.
  - exact Hq.
  - apply Qlt_le_weak, Qinv_lt_0_compat. reflexivity.
Qed.

Lemma midpoint_equal_endpoints (a : Q) :
  a <= (a + a) / 2 /\ (a + a) / 2 <= a.
Proof.
  enough (Hmid : (a + a) / 2 == a).
  { split.
    - apply Qle_lteq. right. symmetry. exact Hmid.
    - apply Qle_lteq. right. exact Hmid. }
  field.
Qed.
