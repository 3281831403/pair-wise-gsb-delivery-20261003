import Vendor.Priv.Secret

namespace TrustProject

/-- A complete local layer that still relies on an uninspected external proof. -/
theorem external_helper (n : Nat) : n = n := Vendor.Priv.secret_lemma n

/-- The queried target reaches the external dependency through `external_helper`. -/
theorem external_main (n : Nat) : n = n := external_helper n

end TrustProject
