From Coq Require Import QArith.
Open Scope Q_scope.

(* First of two candidates whose main error text is byte-for-byte identical
   ("The variable half_nonneg was not found …"), but which live in differently
   named declarations.  The report must keep each declaration separate even
   though the shared message is stored only once. *)

Lemma midpoint_duplicate_error_alpha (a b : Q) (Hab : a <= b) :
  a <= (a + b) / 2.
Proof.
  apply (Qle_minus_iff a ((a + b) / 2)).
  enough (Heq : (a + b) / 2 - a == (b - a) / 2).
  { rewrite Heq. exact (half_nonneg (b - a) _). }
  field.
Qed.
