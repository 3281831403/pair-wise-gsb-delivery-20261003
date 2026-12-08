(* Before version: the expensive reduction is repeated inside the lemma. *)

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

(* Slow initialization without an open proof: its cost must stay here and
   must never be attributed to the small lemma that follows. *)
Definition warm_pipeline := Eval vm_compute in ack 3 8.

Lemma control_reflexivity (n : nat) : n = n.
Proof.
  reflexivity.
Qed.

Lemma control_easy : 1 + 1 = 2.
Proof.
  easy.
Qed.

Lemma ack_big_value : ack 3 11 = 16381.
Proof.
  vm_compute.
  reflexivity.
Qed.
