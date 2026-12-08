(* Syntactically legal, but the proof is never closed with Qed/Defined. *)

Lemma unfinished_true : True.
Proof.
  exact I.
