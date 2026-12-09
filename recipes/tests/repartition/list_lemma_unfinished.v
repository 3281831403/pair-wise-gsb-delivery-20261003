(* Same list lemma, deliberately left unfinished: there is no closing
   ``Qed.``.  Re-partitioning must keep the last confirmed goal and point at
   the missing terminator instead of fabricating a final result. *)
Require Import List.
Import ListNotations.
Lemma app_nil_r_open : forall (A : Type) (l : list A), l ++ [] = l.
Proof.
  intros A l.
  induction l as [| x xs IH].
  - reflexivity.
  - simpl.
