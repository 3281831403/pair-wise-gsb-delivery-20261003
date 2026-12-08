Require Import List.
Import ListNotations.
Require Import PrefixLab.prefix_lemmas.prefix_length.

(* Independent check: the universal statement still applies to arbitrary
   types, lengths and lists. *)
Lemma check_firstn_general (A : Type) (n : nat) (l : list A) :
  length (firstn n l) <= n.
Proof.
  exact (firstn_length_le A n l).
Qed.
