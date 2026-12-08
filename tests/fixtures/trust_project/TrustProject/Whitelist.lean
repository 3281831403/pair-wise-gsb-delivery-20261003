namespace TrustProject

/-- A pre-existing assumption explicitly accepted by the caller. -/
axiom trusted_white_list (n : Nat) : n = n

/-- A normal proof built on the whitelisted assumption. -/
theorem whitelist_main (n : Nat) : n = n := trusted_white_list n

end TrustProject
