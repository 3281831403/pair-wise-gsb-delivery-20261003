(*
reduction_batch.v

A sequence of independent small computable functions.  The reduction
inspector checks the reduction result of a *selected* declaration via a
targeted [Compute] query; its per-query cost must not depend on the size
of the proof bodies of the heavy lemmas below.
*)

Require Import Coq.Arith.Arith.
Require Import Coq.Lists.List.
Import ListNotations.

(** * A string of independent small functions *)
Definition small_f0 : nat := 0 + 0.
Definition small_f1 : nat := 1 + 1.
Definition small_f2 : nat := 2 * 3.
Definition small_f3 : nat := Nat.mul 6 7.
Definition small_f4 : nat := Nat.add 10 20.
Definition small_f5 : nat := Nat.sub 100 37.
Definition small_f6 : nat := 100 / 4.
Definition small_f7 : nat := 17 mod 5.
Definition small_f8 : nat := length [1; 2; 3; 4; 5].
Definition small_f9 : nat := nth 2 [10; 20; 30; 40] 0.

Compute small_f3.
Compute small_f7.

(** * Large independent proof bodies (must not inflate selected queries) *)

Lemma heavy_rev_involutive : forall l : list nat, rev (rev l) = l.
Proof.
  intros l.
  induction l as [| x l IH].
  - simpl. reflexivity.
  - simpl. rewrite rev_app_distr. simpl. rewrite IH. reflexivity.
Qed.

Lemma heavy_map_map : forall (l : list nat) (f g : nat -> nat),
    map f (map g l) = map (fun x => f (g x)) l.
Proof.
  intros l f g.
  induction l as [| x l IH].
  - reflexivity.
  - simpl. rewrite IH. reflexivity.
Qed.

Lemma heavy_append_nil : forall l : list nat, l ++ [] = l.
Proof.
  intros l.
  induction l as [| x l IH].
  - reflexivity.
  - simpl. rewrite IH. reflexivity.
Qed.

Lemma heavy_nat_add_assoc : forall a b c : nat,
    (a + b) + c = a + (b + c).
Proof.
  intros a b c.
  induction a as [| a IH].
  - reflexivity.
  - simpl. rewrite IH. reflexivity.
Qed.

(** * Budget probe

    Peano [fib] uses unary natural numbers, so reducing a moderately
    large instance is expensive.  A inspector budget shorter than the
    reduction time must surface the explicit [budget_exceeded] status
    instead of hanging or raising. *)
Fixpoint peano_fib (n : nat) : nat :=
  match n with
  | 0 => 0
  | S n0 =>
    match n0 with
    | 0 => 1
    | S n' => peano_fib n0 + peano_fib n'
    end
  end.

Definition budget_probe : nat := peano_fib 24.
