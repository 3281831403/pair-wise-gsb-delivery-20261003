(* A small list lemma used to exercise sentence-level re-partitioning.
   The same source is split into explanatory segments in three different
   ways in test_repartition.py; one of the cuts lands right next to the
   newline comment below. *)
Require Import List.
Import ListNotations.
Lemma app_nil_r : forall (A : Type) (l : list A), l ++ [] = l.
Proof.
  intros A l.
  induction l as [| x xs IH].
  (* base case: the empty list *)
  - reflexivity.
  (* inductive step: push the constructor through the append *)
  - simpl.
    rewrite IH.
    reflexivity.
Qed.

Check app_nil_r.
