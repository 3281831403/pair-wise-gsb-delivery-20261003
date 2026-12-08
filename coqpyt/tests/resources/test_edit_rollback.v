Require Import Coq.Lists.List.
Import ListNotations.

Lemma independent_before : forall n : nat, n = n.
Proof.
  intros n.
  reflexivity.
Qed.

Lemma append_rollback :
  forall (A : Type) (l1 l2 l3 : list A),
    l1 ++ l2 ++ l3 = (l1 ++ l2) ++ l3.
Proof.
  intros A l1 l2 l3.
  induction l1 as [| x xs IH].
  - simpl.
    reflexivity.
  - simpl.
Admitted.

Lemma independent_after : forall n : nat, n = n.
Proof.
  intros n.
  reflexivity.
Qed.
