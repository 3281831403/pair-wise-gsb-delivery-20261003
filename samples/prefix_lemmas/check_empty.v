Require Import List.
Import ListNotations.
Require Import PrefixLab.prefix_lemmas.prefix_length.

(* Independent check: empty list, requested for any prefix length. *)
Lemma check_firstn_empty (n : nat) : length (firstn n ([] : list nat)) <= n.
Proof.
  exact (firstn_length_le nat n []).
Qed.
