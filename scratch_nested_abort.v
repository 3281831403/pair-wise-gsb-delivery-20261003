Set Nested Proofs Allowed.

Lemma pre_closed : True.
Proof.
  exact I.
Qed.

Theorem outer_abort : forall n : nat, n + 0 = n.
Proof.
  intros n.

  Theorem aborted_helper : forall n : nat, n + 0 = n.
  Proof.
    intros n.
    induction n as [| n IH].
    - reflexivity.
    - simpl. rewrite IH. reflexivity.
  Abort.

  induction n as [| n IH].
  - reflexivity.
  - simpl. rewrite IH. reflexivity.
Qed.
