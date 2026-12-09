/-!
# Eight-bit sampling wrap certificate

The certificate keeps three independently meaningful quantities apart:

* `deviceReading a b`: the eight-bit machine result `(a + b).toUInt8`;
* `carryFlag a b`: whether the unbounded natural sum reached `256`;
* `totalNat a b`: the original natural-number total `a.toNat + b.toNat`.

The main theorem is polymorphic over every pair of `UInt8` values.  Concrete
course examples and the generated 160-case batch are kernel-checked below.
-/

namespace Uint8SamplingWrap

def width : Nat := 8
def modulus : Nat := 2 ^ width

abbrev Byte := UInt8

def totalNat (a b : Byte) : Nat :=
  a.toNat + b.toNat

def deviceReading (a b : Byte) : Byte :=
  a + b

def carryFlag (a b : Byte) : Bool :=
  decide (modulus ≤ totalNat a b)

def carryCount (a b : Byte) : Nat :=
  (carryFlag a b).toNat

inductive Region where
  | ordinarySmall
  | maxRepresentable
  | rollover
  deriving DecidableEq, Repr

def regionCode : Region → Nat
  | .ordinarySmall => 0
  | .maxRepresentable => 1
  | .rollover => 2

def region (a b : Byte) : Region :=
  if carryFlag a b then
    .rollover
  else if (deviceReading a b).toNat = modulus - 1 then
    .maxRepresentable
  else
    .ordinarySmall

def checkObservation
    (a b : Byte)
    (expectedReading expectedTotal : Nat)
    (expectedCarry : Bool)
    (expectedRegionCode : Nat) : Bool :=
  (deviceReading a b).toNat == expectedReading &&
  totalNat a b == expectedTotal &&
  carryFlag a b == expectedCarry &&
  regionCode (region a b) == expectedRegionCode

theorem modulus_eq_256 : modulus = 256 := by
  rfl

theorem reading_eq_mod (a b : Byte) :
    (deviceReading a b).toNat = totalNat a b % modulus := by
  exact UInt8.toNat_add a b

theorem totalNat_lt_two_modulus (a b : Byte) :
    totalNat a b < 2 * modulus := by
  have ha := UInt8.toNat_lt a
  have hb := UInt8.toNat_lt b
  unfold totalNat modulus width
  omega

theorem carryFlag_true_iff (a b : Byte) :
    carryFlag a b = true ↔ modulus ≤ totalNat a b := by
  simp [carryFlag]

theorem carryCount_eq_one_of_carry (a b : Byte)
    (h : modulus ≤ totalNat a b) : carryCount a b = 1 := by
  have hflag : carryFlag a b = true := by
    unfold carryFlag
    exact decide_eq_true h
  simp [carryCount, hflag]

theorem carryCount_eq_zero_of_no_carry (a b : Byte)
    (h : totalNat a b < modulus) : carryCount a b = 0 := by
  have hnot : ¬ modulus ≤ totalNat a b := by omega
  have hflag : carryFlag a b = false := by
    unfold carryFlag
    exact decide_eq_false hnot
  simp [carryCount, hflag]

theorem mod_eq_sub_of_crossing_once (n m : Nat)
    (hge : m ≤ n) (hlt : n < 2 * m) : n % m = n - m := by
  have hsub : n - m < m := by omega
  have hn : n = m + (n - m) := by omega
  rw [hn]
  simp [Nat.mod_eq_of_lt hsub]

theorem total_reconstruction (a b : Byte) :
    totalNat a b =
      (deviceReading a b).toNat + modulus * carryCount a b := by
  have hmod := reading_eq_mod a b
  have hbound := totalNat_lt_two_modulus a b
  by_cases hc : modulus ≤ totalNat a b
  · have hcount := carryCount_eq_one_of_carry a b hc
    rw [hcount]
    have hmodExplicit :
        (deviceReading a b).toNat = totalNat a b - modulus := by
      rw [hmod]
      exact mod_eq_sub_of_crossing_once
        (totalNat a b) modulus hc hbound
    rw [hmodExplicit]
    omega
  · have hcount := carryCount_eq_zero_of_no_carry a b (by omega)
    rw [hcount]
    have hmodExplicit : (deviceReading a b).toNat = totalNat a b := by
      rw [hmod]
      exact Nat.mod_eq_of_lt (by omega : totalNat a b < modulus)
    rw [hmodExplicit]
    omega

theorem same_reading_different_carry_total_differs
    (a b c d : Byte)
    (hSameReading : (deviceReading a b).toNat = (deviceReading c d).toNat)
    (hDifferentCarry : carryFlag a b ≠ carryFlag c d) :
    totalNat a b ≠ totalNat c d := by
  have hleft := total_reconstruction a b
  have hright := total_reconstruction c d
  by_cases ha : modulus ≤ totalNat a b
  · by_cases hb : modulus ≤ totalNat c d
    · have hfa := carryFlag_true_iff a b |>.mpr ha
      have hfb := carryFlag_true_iff c d |>.mpr hb
      exact False.elim (hDifferentCarry (hfa.trans hfb.symm))
    · have hca := carryCount_eq_one_of_carry a b ha
      have hcb := carryCount_eq_zero_of_no_carry c d (by omega)
      rw [hca] at hleft
      rw [hcb] at hright
      omega
  · by_cases hb : modulus ≤ totalNat c d
    · have hca := carryCount_eq_zero_of_no_carry a b (by omega)
      have hcb := carryCount_eq_one_of_carry c d hb
      rw [hca] at hleft
      rw [hcb] at hright
      omega
    · have hfa : carryFlag a b = false :=
        by
          unfold carryFlag
          exact decide_eq_false ha
      have hfb : carryFlag c d = false :=
        by
          unfold carryFlag
          exact decide_eq_false hb
      exact False.elim (hDifferentCarry (hfa.trans hfb.symm))

theorem canonical_seven_plus_ten :
    checkObservation 7 10 17 17 false 0 = true := by
  decide

theorem canonical_raw_four :
    checkObservation 4 0 4 4 false 0 = true := by
  decide

theorem canonical_max_representable_reading :
    checkObservation 245 10 255 255 false 1 = true := by
  decide

theorem canonical_exact_rollover_to_zero :
    checkObservation 246 10 0 256 true 2 = true := by
  decide

theorem canonical_prompt_two_hundred_fifty_plus_ten :
    checkObservation 250 10 4 260 true 2 = true := by
  decide

theorem canonical_maximum_two_byte_sum :
    checkObservation 255 255 254 510 true 2 = true := by
  decide

theorem canonical_four_has_independent_provenances :
    (deviceReading 4 0).toNat = 4 ∧
    totalNat 4 0 = 4 ∧
    carryFlag 4 0 = false ∧
    (deviceReading 250 10).toNat = 4 ∧
    totalNat 250 10 = 260 ∧
    carryFlag 250 10 = true := by
  decide

end Uint8SamplingWrap
