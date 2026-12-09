(* Same list lemma as ``list_lemma.v`` but written with the append notation
   without loading it.  As-is this does not compile; the re-export step adds
   the missing notation import line (the "small fix"). *)
Lemma app_nil_r_gap : forall (A : Type) (l : list A), l ++ [] = l.
Proof.
  intros A l.
  induction l as [| x xs IH].
  - reflexivity.
  - simpl.
    rewrite IH.
    reflexivity.
Qed.
