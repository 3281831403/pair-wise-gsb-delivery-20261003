import TrustProject.Deep

namespace TrustProject

/-- Main target: no warning of its own, tainted two layers below in `Deep.lean`. -/
theorem transitive_placeholder_main (xs : List α) : (xs ++ []).length = xs.length :=
  TrustProject.deep_helper1 xs

end TrustProject
