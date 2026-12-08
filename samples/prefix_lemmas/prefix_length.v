Require Import List.
Import ListNotations.

(* The missing exercise, kept as the original universal statement. *)
Lemma firstn_length_le :
  forall (A : Type) (n : nat) (l : list A), length (firstn n l) <= n.
Proof.
  intros A n l.
  induction n as [| k IH] in l |-*.
  - simpl. apply le_n.
  - destruct l as [| x xs].
    + simpl. apply le_0_n.
    + simpl. apply le_n_S. exact (IH xs).
Qed.
