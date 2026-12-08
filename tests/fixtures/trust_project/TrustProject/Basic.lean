namespace TrustProject

/-- A genuinely complete list-length proof with no placeholders. -/
theorem length_map_id (xs : List α) : (xs.map id).length = xs.length := by
  induction xs with
  | nil => rfl
  | cons head tail ih =>
    simp only [List.map_cons, List.length_cons, ih]

/-- Unrelated unfinished declaration: present, but not reachable from the targets. -/
theorem unrelated_placeholder : True := sorry

namespace OtherNamespace

/-- Same short name as the placeholder helper below, but fully proved. -/
theorem deep_helper2 (xs : List α) : xs.length = xs.length := rfl

/-- Resolves to `OtherNamespace.deep_helper2`, never to `TrustProject.deep_helper2`. -/
theorem other_main (xs : List α) : xs.length = xs.length := deep_helper2 xs

end OtherNamespace

end TrustProject
