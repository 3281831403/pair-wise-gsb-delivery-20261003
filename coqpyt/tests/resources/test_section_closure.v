Section RelationClosureExercise.
  Variable A : Type.
  Variable relation : A -> A -> Prop.
  Variable predicate : A -> Prop.

  Hypothesis outer_preserves :
    forall (R : A -> A -> Prop) (x y : A),
      R x y -> predicate x -> predicate y.

  Lemma outer_relation_preserve (edge : A -> A -> Prop) (x y : A) :
    edge x y -> predicate x -> predicate y.
  Proof.
    intros h_edge h_predicate.
    exact (outer_preserves edge x y h_edge h_predicate).
  Qed.

  Section InnerRelation.
    Hypothesis inner_preserves :
      forall (R : A -> A -> Prop) (x y : A),
        R x y -> predicate x -> predicate y.

    Hypothesis inner_extra_fact : Prop.

    Lemma relation_preserve (x y : A) :
      forall (edge : relation x y) (h_predicate : predicate x),
        predicate y.
    Proof.
      intros edge h_predicate.
      exact (inner_preserves relation x y edge h_predicate).
    Qed.

    Lemma relation_preserve_with_extra (x y : A) :
      forall (edge : relation x y) (h_predicate : predicate x),
        predicate y.
    Proof.
      intros edge h_predicate.
      pose proof inner_extra_fact as extra_fact.
      exact (inner_preserves relation x y edge h_predicate).
    Qed.
  End InnerRelation.
End RelationClosureExercise.

Section ExternalUse.
  Variable A : Type.
  Variable relation : A -> A -> Prop.
  Variable predicate : A -> Prop.

  Hypothesis preserves_rule :
    forall (R : A -> A -> Prop) (x y : A),
      R x y -> predicate x -> predicate y.

  Lemma use_relation_preserve (x y : A)
      (edge : relation x y) (h_predicate : predicate x) :
    predicate y.
  Proof.
    exact (relation_preserve A relation predicate preserves_rule
             x y edge h_predicate).
  Qed.
End ExternalUse.
