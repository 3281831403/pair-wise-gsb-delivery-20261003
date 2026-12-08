
(* The target below declares that it needs the *reducible* contract:
   the producer must have been closed with [Defined] so that the witness
   actually computes.  A [Qed] (logical-only) ending must be rejected by
   the contract gate and the [eq_refl] observation must fail. *)

(* @coqpyt-contract: reducible *)
Definition computed_witness : nat := proj1_sig certified_selector.

Compute computed_witness.

(** Downstream proof that observes the *computed concrete witness* [6].
    It closes by reduction only when [certified_selector] is transparent
    (closed with [Defined]); under a [Qed] logical closure the final
    [reflexivity] cannot unify the stuck projection with [6]. *)
Lemma computed_witness_is_six : computed_witness = 6.
Proof.
  simpl.
  reflexivity.
Qed.
