
(* A short downstream proof that consumes the closed selector result and
    checks the concrete witness by reduction.  This is the "next short
    proof" that follows the closing interaction. *)
Lemma consume_selector_witness : proj1_sig certified_selector = 6.
Proof.
  simpl.
  reflexivity.
Qed.
