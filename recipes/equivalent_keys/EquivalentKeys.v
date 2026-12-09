From Coq Require Import List Arith Bool.
Import ListNotations.

Definition parity_class (n : nat) : bool := Nat.even n.

Definition same_parity_class (x y : nat) : Prop :=
  parity_class x = parity_class y.

Definition exact_original_key (x y : nat) : Prop := x = y.

Compute (Nat.eqb 4 6, Nat.eqb 4 7, Nat.eqb 4 4).
Compute (Bool.eqb (Nat.even 4) (Nat.even 6),
          Bool.eqb (Nat.even 4) (Nat.even 7),
          Bool.eqb (Nat.even 4) (Nat.even 4)).
Compute (filter Nat.even [4; 6; 7; 6]).
Compute (filter Nat.even [4; 8; 9; 8]).
Compute (filter Nat.even [7; 9; 1; 3]).
Compute (filter Nat.even []).
Compute (filter Nat.even [0; 0]).

Lemma same_parity_preserves_category_view (x y : nat) (xs : list nat)
  (h : Nat.even x = Nat.even y) :
  map Nat.even (x :: xs) = map Nat.even (y :: xs).
Proof.
  simpl map.
  rewrite h.
  reflexivity.
Qed.

Lemma same_parity_preserves_even_filter_count (x y : nat) (xs : list nat)
  (h : Nat.even x = Nat.even y) :
  length (filter Nat.even (x :: xs)) =
  length (filter Nat.even (y :: xs)).
Proof.
  destruct (Nat.even x) eqn:hx; destruct (Nat.even y) eqn:hy;
    simpl in h; try discriminate; simpl;
    rewrite hx, hy; reflexivity.
Qed.

Lemma exact_original_key_preserves_filtered_values (x y : nat) (xs : list nat)
  (h : x = y) :
  filter Nat.even (x :: xs) = filter Nat.even (y :: xs).
Proof.
  rewrite h.
  reflexivity.
Qed.

Example four_and_six_share_parity_but_are_different_keys :
  Nat.even 4 = Nat.even 6 /\ 4 <> 6.
Proof.
  split.
  - reflexivity.
  - discriminate.
Qed.

Example four_and_seven_do_not_share_parity :
  Nat.even 4 <> Nat.even 7.
Proof.
  discriminate.
Qed.

Example four_and_four_are_exact_same_key : (4 : nat) = 4.
Proof.
  reflexivity.
Qed.

Example four_six_filtered_values_are_not_equal :
  filter Nat.even [4] <> filter Nat.even [6].
Proof.
  simpl.
  discriminate.
Qed.

Example replacing_unretained_odd_keys_preserves_even_output :
  filter Nat.even [4; 7; 6] = filter Nat.even [4; 9; 6].
Proof.
  reflexivity.
Qed.

Example all_replaced_keys_can_be_unretained :
  filter Nat.even [7; 9] = filter Nat.even [1; 3].
Proof.
  reflexivity.
Qed.

Example zero_is_even_and_duplicates_are_retained :
  filter Nat.even [0; 0] = [0; 0].
Proof.
  reflexivity.
Qed.

Example empty_list_has_empty_filter_output :
  filter Nat.even [] = [].
Proof.
  reflexivity.
Qed.

Definition mod3_class (n : nat) : nat := n mod 3.

Lemma same_mod3_class_preserves_category_view (x y : nat) (xs : list nat)
  (h : x mod 3 = y mod 3) :
  map (fun n => n mod 3) (x :: xs) =
  map (fun n => n mod 3) (y :: xs).
Proof.
  rewrite map_cons, map_cons.
  change (x mod 3 :: map (fun n => n mod 3) xs =
          y mod 3 :: map (fun n => n mod 3) xs).
  rewrite h.
  reflexivity.
Qed.

Example same_named_class_can_have_different_replacements :
  Nat.even 4 = Nat.even 6 /\ 4 mod 3 <> 6 mod 3 /\ 3 mod 3 = 6 mod 3.
Proof.
  split.
  - reflexivity.
  - split.
    + discriminate.
    + reflexivity.
Qed.
