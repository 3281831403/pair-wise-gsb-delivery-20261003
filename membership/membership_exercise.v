(** * Membership: a boolean button and the proposition behind it.

    A record is a list of natural numbers.  The observer only sees a
    boolean button: does a given number occur in the record?

    The course presents the same information twice:
      - [memb] is the executable button (a plain boolean function);
      - [In] is the inductive proposition describing the same notion.

    On a plain record of three distinct numbers the two views agree by
    inspection.  The exercise starts to hurt with the empty record and with
    repeated zeros: there the naive candidate only produced evidence for the
    button-lit case and left an unproven hypothesis for the button-off case.
    This development closes both directions, so the button reading is a
    trustworthy hint in either direction and the resulting decision can be
    handed to downstream tactics as a [sumbool]. *)

Require Import Arith.
Require Import Bool.
Require Import List.
Import ListNotations.

(** ** The two representations.

    [memb] scans the record; repeated occurrences (such as the two zeros in
    [0 :: 0 :: l]) do not change the final reading. *)

Fixpoint memb (x : nat) (l : list nat) : bool :=
  match l with
  | [] => false
  | y :: rest => Nat.eqb x y || memb x rest
  end.

(* [In] comes from the standard library:

   Inductive In (A : Type) (x : A) : list A -> Prop :=
   | In_cons_hd : forall l, In x (x :: l)
   | In_cons_tl : forall y l, In x l -> In x (y :: l). *)

(** ** Reflection: the button tells the truth in both directions.

    [reflect P b] is the bridge between a proposition [P] and a boolean [b].
    It carries two constructors, [ReflectT] for [b = true] and
    [ReflectF] for [b = false], so a proof of [reflect (In x l) (memb x l)]
    answers both the lit and the unlit questions. *)

Lemma memb_reflect : forall (x : nat) (l : list nat),
    reflect (In x l) (memb x l).
Proof.
  induction l as [| y rest IH].
  - apply ReflectF.
    simpl.
    intros contra.
    inversion contra.
  - simpl.
    destruct (Nat.eqb_spec x y) as [eq | ne].
    + apply ReflectT.
      rewrite eq.
      apply in_eq.
    + destruct IH as [hit | miss].
      * apply ReflectT.
        apply in_cons.
        exact hit.
      * apply ReflectF.
        intros [head | tail].
        -- apply ne.
           exact (eq_sym head).
        -- apply miss.
           exact tail.
Qed.

(** The two directional facts the original candidate could not provide
    together.  The negative one is no longer an assumption: it is derived
    from the same record. *)

Lemma memb_true_iff : forall (x : nat) (l : list nat),
    memb x l = true <-> In x l.
Proof.
  intros x l.
  symmetry.
  exact (reflect_iff (In x l) (memb x l) (memb_reflect x l)).
Qed.

Lemma memb_false_iff : forall (x : nat) (l : list nat),
    memb x l = false <-> ~ In x l.
Proof.
  intros x l.
  split.
  - intros off hit.
    rewrite (reflect_iff (In x l) (memb x l) (memb_reflect x l)) in hit.
    rewrite off in hit.
    discriminate.
  - intros miss.
    destruct (memb_reflect x l) as [hit | _].
    + exfalso.
      exact (miss hit).
    + reflexivity.
Qed.

(** ** A decision procedure.

    Packaging the reflection as a [sumbool] gives a term that downstream
    tactics can branch on: either the record supports the premise, or it
    supports its negation.  The scope of both conclusions is exactly the
    record passed in; nothing about other records is claimed. *)

Definition mem_decide (x : nat) (l : list nat) :
    {In x l} + {~ In x l} :=
  reflect_dec (In x l) (memb x l) (memb_reflect x l).

(** ** Worked cases.

    Three distinct numbers, where the two views looked identical already. *)

Example three_distinct_hit : In 2 [1; 2; 3].
Proof.
  apply in_cons, in_eq.
Qed.

Example three_distinct_button : memb 2 [1; 2; 3] = true.
Proof.
  reflexivity.
Qed.

(** The empty record: the button is off and the proposition is genuinely
    false, not merely left as a hypothesis. *)

Example empty_button : memb 0 [] = false.
Proof.
  reflexivity.
Qed.

Example empty_miss : ~ In 0 [].
Proof.
  intros contra.
  inversion contra.
Qed.

(** A record with a repeated zero: zero is found (either occurrence lights
    the button) while a different number must still be rejected. *)

Example repeated_zero_hit : In 0 [0; 0; 1].
Proof.
  apply in_eq.
Qed.

Example repeated_zero_button : memb 0 [0; 0; 1] = true.
Proof.
  reflexivity.
Qed.

Example repeated_zero_other_miss : ~ In 7 [0; 0; 1].
Proof.
  intros hit.
  destruct hit as [h | hit].
  - discriminate h.
  - destruct hit as [h | hit].
    + discriminate h.
    + destruct hit as [h | hit].
      * discriminate h.
      * inversion hit.
Qed.

Example repeated_zero_other_button : memb 7 [0; 0; 1] = false.
Proof.
  reflexivity.
Qed.

(** The decision entry point answers every question above without leaving
    anything in the goal context: the same record yields a left branch for
    zero and a right branch for the absent number. *)

Example decide_repeated_zero_hit :
    exists (hit : In 0 [0; 0; 1]), mem_decide 0 [0; 0; 1] = left hit.
Proof.
  destruct (mem_decide 0 [0; 0; 1]) as [hit | miss].
  - exists hit.
    reflexivity.
  - exfalso.
    apply miss.
    apply in_eq.
Qed.

Example decide_repeated_zero_miss :
    exists (miss : ~ In 7 [0; 0; 1]), mem_decide 7 [0; 0; 1] = right miss.
Proof.
  destruct (mem_decide 7 [0; 0; 1]) as [hit | miss].
  - exfalso.
    apply repeated_zero_other_miss.
    exact hit.
  - exists miss.
    reflexivity.
Qed.

(** Reusing the button on a second record cannot erase a positive match
    from the first one: disjunction of membership keeps the earlier hit. *)

Lemma cross_record_hit (x : nat) (l1 l2 : list nat) :
    In x l1 -> In x l1 \/ In x l2.
Proof.
  intros hit.
  left.
  exact hit.
Qed.

(** A genuine negative result is scoped to one record: [~ In x l1] says
    nothing about [l2], so it must never be used to deny a match there. *)

Lemma cross_record_miss_scoped (x : nat) (l1 l2 : list nat) :
    ~ In x l1 -> (In x l2 -> In x l2).
Proof.
  intros _ hit.
  exact hit.
Qed.

Check mem_decide.
Check memb_reflect.
