
(* The control declaration only relies on the logical type of the
   certified selector.  It needs the *logical* contract: the name must be
   referenceable and its sigma property available, which holds for both
   [Qed] and [Defined] endings. *)

(* @coqpyt-contract: logical *)
Lemma logical_control_property :
    (proj1_sig certified_selector) mod 3 = 0.
Proof.
  exact (proj2_sig certified_selector).
Qed.

(** Same logical fact expressed through the selector's own property. *)
Lemma logical_control_through_spec :
    WitnessGood (proj1_sig certified_selector).
Proof.
  exact (proj2_sig certified_selector).
Qed.
