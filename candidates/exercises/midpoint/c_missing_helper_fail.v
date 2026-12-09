From Coq Require Import QArith.
Open Scope Q_scope.

(* Failure case: the ordered-endpoint hypothesis (a <= b) has been dropped, so
   the non-negativity of (b - a) is no longer available.  The proof tries to
   close the goal with the same half_nonneg helper used by the passing
   candidates, but that auxiliary fact is neither in scope nor provable here;
   the candidate fails at the middle goal rather than at Qed. *)

Lemma midpoint_in_interval_no_order (a b : Q) :
  a <= (a + b) / 2 /\ (a + b) / 2 <= b.
Proof.
  split.
  - apply (Qle_minus_iff a ((a + b) / 2)).
    enough (Heq : (a + b) / 2 - a == (b - a) / 2).
    { rewrite Heq. exact (half_nonneg (b - a) _). }
    field.
  - apply (Qle_minus_iff ((a + b) / 2) b).
    enough (Heq : b - (a + b) / 2 == (b - a) / 2).
    { rewrite Heq. exact (half_nonneg (b - a) _). }
    field.
Qed.
