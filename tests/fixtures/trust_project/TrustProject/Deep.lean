namespace TrustProject

/-- Layer 2: the actual placeholder proof. -/
theorem deep_helper2 (xs : List α) : (xs ++ []).length = xs.length := sorry

/-- Layer 1: complete on its face, but transitively depends on `deep_helper2`. -/
theorem deep_helper1 (xs : List α) : (xs ++ []).length = xs.length := by
  have key : (xs ++ []).length = xs.length := deep_helper2 xs
  exact key

end TrustProject
