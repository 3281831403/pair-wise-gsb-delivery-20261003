(*
selector_base.v

A small *computable selector*: [next_multiple] scans upwards from a seed
and returns the first multiple of 3 it finds.  For the concrete exercise
call [selector_call] = [next_multiple 4 10] the computed witness is [6].

The named declaration [certified_selector] packages that computed witness
together with the property [WitnessGood w := w mod 3 = 0].  Its proof is
left with one open subgoal after the [exists] step.  The completion scripts
in [scripts/] close that subgoal with two different ending contracts:

  * complete_*_qed.v      ends with [Qed]     -> logical closure, the sealed
                                                 witness is not reducible
  * complete_*_defined.v  ends with [Defined] -> reducibility preserved, the
                                                 downstream proof computes 6

Three completion styles are provided: direct tactics, an [Ltac]
abbreviation and a nested helper lemma.
*)

Require Import Coq.Arith.Arith.

(** * The computable selector *)

(** [next_multiple k fuel] returns the first number >= [k] that is a
    multiple of 3, scanning at most [fuel] iterations. *)
Fixpoint next_multiple (k fuel : nat) : nat :=
  match fuel with
  | 0 => k
  | S f => if Nat.eqb (k mod 3) 0 then k else next_multiple (S k) f
  end.

(** The property that the returned witness must satisfy. *)
Definition WitnessGood (w : nat) : Prop := w mod 3 = 0.

(** The concrete selector invocation used by the exercise.  It reduces to 6. *)
Definition selector_call : nat := next_multiple 4 10.

Compute selector_call.

(** Abbreviated closing tactic, used by the abbreviation completion. *)
Ltac close_selector_goal := simpl; reflexivity.

(** A nested small lemma proving the correctness fact for the concrete
    selector call.  The nested-lemma completion applies this lemma. *)
Lemma selector_goal_aux : selector_call mod 3 = 0.
Proof.
  close_selector_goal.
Qed.

(** * The certified selector (the named declaration under test)

    The [exists] step supplies the computed witness [selector_call]
    (which reduces to 6).  The remaining goal is the correctness property
    [WitnessGood selector_call].  A completion script fills this subgoal
    and chooses the ending contract. *)
Definition certified_selector : { w : nat | WitnessGood w }.
Proof.
  exists selector_call.
  (* @@SELECTOR_SUBGOAL_FILL@@ *)
