Require Import List.
Import ListNotations.
Require Import PrefixLab.prefix_lemmas.prefix_length.

(* Independent check: requested length larger than the list itself. *)
Lemma check_firstn_overshoot :
  length (firstn 5 [1; 2; 3]) <= 5.
Proof.
  exact (firstn_length_le nat 5 [1; 2; 3]).
Qed.
