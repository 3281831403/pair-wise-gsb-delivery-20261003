From Coq Require Import QArith.
Open Scope Q_scope.

(* Second of the identical-error pair: a different declaration name
   (midpoint_duplicate_error_beta), the same missing auxiliary fact, and thus
   the same headline error message as 06.  Both stay first-class candidates. *)

Lemma midpoint_duplicate_error_beta (u v : Q) (Huv : u <= v) :
  u <= (u + v) / 2.
Proof.
  apply (Qle_minus_iff u ((u + v) / 2)).
  enough (Heq : (u + v) / 2 - u == (v - u) / 2).
  { rewrite Heq. exact (half_nonneg (v - u) _). }
  field.
Qed.
