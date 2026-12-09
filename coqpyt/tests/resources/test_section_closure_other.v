Module IndependentRelationContract.
  Section OtherRelation.
    Variable A : Type.
    Variable relation : A -> A -> Prop.
    Variable predicate : A -> Prop.

    Hypothesis other_preserves :
      forall (x y : A), relation x y -> predicate x -> predicate y.

    Lemma relation_preserve (x y : A) :
      relation x y -> predicate x -> predicate y.
    Proof.
      exact (other_preserves x y).
    Qed.
  End OtherRelation.
End IndependentRelationContract.
