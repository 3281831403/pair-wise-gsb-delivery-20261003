/-!
# Exercise sheet: order relations

A very short order lemma (`LocalScope.one_le_one`) is provable inside
`section FlippedOrder`, where a *local instance* gives the `≤` symbol a
flipped meaning.  When the lemma is extracted and checked standalone, the
same symbol falls back to the global `LE Nat` instance, i.e. it silently
points to *another* relation.

The section opens the notation `≼` only for a small region and gives the
relation its meaning through the local instance `flipLE`.  Outside the
section, the sheet also contains normal exercises (one of them with the
same name `one_le_one`) that use the usual `≤` on `Nat`.

Some small goals are intentionally left unproved (`sorry`) in the text;
they are meant to be completed before the conclusions are checked.
-/

/-- Normal exercise outside the section: the usual `≤` on `Nat`. -/
theorem one_le_one : (1 : Nat) ≤ 1 := Nat.le.refl

namespace LocalScope

section FlippedOrder

/-- Local instance: inside this section, `a ≤ b` means `Nat.le b a`. -/
local instance flipLE : LE Nat where
  le a b := Nat.le b a

/-- Notation opened only for this small region of the sheet. -/
local infix:50 " ≼ " => LE.le

/-- Auxiliary lemma constructed in this section: a very short order lemma.
    Provable here; extracted standalone, `≤` points to another relation. -/
theorem one_le_one : (1 : Nat) ≤ 1 := Nat.le.refl

/-- The author switched to an explicit type for the same conclusion:
    the local semantics must give a consistent result under both display forms. -/
theorem one_le_one_explicit : @LE.le Nat flipLE 1 1 := Nat.le.refl

/-- Same-shape comparison proposition (flipped relation).
    Its proof references the auxiliary lemma built in this section. -/
theorem two_le_one : (2 : Nat) ≤ 1 := by sorry

/-- Same-shape comparison proposition via the section-local notation. -/
theorem three_le_one : (3 : Nat) ≼ 1 := by sorry

end FlippedOrder

end LocalScope

/-- Global twin of `LocalScope.two_le_one`: same shape, but the usual relation.
    It happens to be true as well. -/
theorem one_le_two : (1 : Nat) ≤ 2 := by sorry
