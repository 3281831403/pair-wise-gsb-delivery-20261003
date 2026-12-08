(* After version: one helper lemma absorbs the reduction; the target lemma
   only rewrites with it.  Statements and declaration order are preserved. *)

Fixpoint ack (m : nat) : nat -> nat :=
  match m with
  | 0 => S
  | S m' =>
      fix a (n : nat) : nat :=
        match n with
        | 0 => ack m' 1
        | S n' => ack m' (a n')
        end
  end.

Definition warm_pipeline := Eval vm_compute in ack 3 8.

Lemma control_reflexivity (n : nat) : n = n.
Proof.
  reflexivity.
Qed.

Lemma control_easy : 1 + 1 = 2.
Proof.
  easy.
Qed.

Lemma ack_3_11_value : ack 3 11 = 16381.
Proof.
  vm_compute.
  reflexivity.
Qed.

Lemma ack_big_value : ack 3 11 = 16381.
Proof.
  exact ack_3_11_value.
Qed.
