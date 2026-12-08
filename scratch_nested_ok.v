Set Nested Proofs Allowed.

Lemma pre_closed : True.
Proof.
  exact I.
Qed.

Theorem outer_main : forall n : nat, n + 0 + 0 = n.
Proof.
  intros n.

  Theorem inner_aux : forall n : nat, n + 0 = n.
  Proof.
    intros n.
    induction n as [| n IH].
    - reflexivity.
    - simpl. rewrite IH. reflexivity.
  Qed.

  rewrite (inner_aux (n + 0)).
  rewrite (inner_aux n).
  reflexivity.
Qed.
