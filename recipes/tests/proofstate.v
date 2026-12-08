(* A small two-subgoal exercise used by proofstate.py. *)
Lemma two_subgoals (H : True) : True /\ (True -> True).
Proof.
  (* [split] turns the conjunction into two subgoals. *)
  split.
  (* [Show.] prints the current proof state; it changes no hypotheses. *)
  Show.
  (* [exact I] closes the first goal and exposes the second. *)
  - exact I.
  (* [intros _] makes the second conclusion concrete. *)
  - intros _.
    exact I.
Qed.
