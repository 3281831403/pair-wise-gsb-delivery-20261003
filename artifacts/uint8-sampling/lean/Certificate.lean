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

/-! Generated 160-case and witness checks. Do not edit by hand. -/
namespace Uint8SamplingWrap

set_option maxRecDepth 100000

theorem generated_case_001 : checkObservation 245 10 255 255 false 1 = true := by decide
theorem generated_case_002 : checkObservation 246 10 0 256 true 2 = true := by decide
theorem generated_case_003 : checkObservation 247 10 1 257 true 2 = true := by decide
theorem generated_case_004 : checkObservation 248 10 2 258 true 2 = true := by decide
theorem generated_case_005 : checkObservation 249 10 3 259 true 2 = true := by decide
theorem generated_case_006 : checkObservation 250 10 4 260 true 2 = true := by decide
theorem generated_case_007 : checkObservation 251 10 5 261 true 2 = true := by decide
theorem generated_case_008 : checkObservation 252 10 6 262 true 2 = true := by decide
theorem generated_case_009 : checkObservation 253 10 7 263 true 2 = true := by decide
theorem generated_case_010 : checkObservation 254 10 8 264 true 2 = true := by decide
theorem generated_case_011 : checkObservation 255 10 9 265 true 2 = true := by decide
theorem generated_case_012 : checkObservation 0 10 10 10 false 0 = true := by decide
theorem generated_case_013 : checkObservation 1 10 11 11 false 0 = true := by decide
theorem generated_case_014 : checkObservation 2 10 12 12 false 0 = true := by decide
theorem generated_case_015 : checkObservation 3 10 13 13 false 0 = true := by decide
theorem generated_case_016 : checkObservation 4 10 14 14 false 0 = true := by decide
theorem generated_case_017 : checkObservation 5 10 15 15 false 0 = true := by decide
theorem generated_case_018 : checkObservation 6 10 16 16 false 0 = true := by decide
theorem generated_case_019 : checkObservation 7 10 17 17 false 0 = true := by decide
theorem generated_case_020 : checkObservation 8 10 18 18 false 0 = true := by decide
theorem generated_case_021 : checkObservation 9 10 19 19 false 0 = true := by decide
theorem generated_case_022 : checkObservation 10 10 20 20 false 0 = true := by decide
theorem generated_case_023 : checkObservation 11 10 21 21 false 0 = true := by decide
theorem generated_case_024 : checkObservation 12 10 22 22 false 0 = true := by decide
theorem generated_case_025 : checkObservation 13 10 23 23 false 0 = true := by decide
theorem generated_case_026 : checkObservation 14 10 24 24 false 0 = true := by decide
theorem generated_case_027 : checkObservation 15 10 25 25 false 0 = true := by decide
theorem generated_case_028 : checkObservation 16 10 26 26 false 0 = true := by decide
theorem generated_case_029 : checkObservation 17 10 27 27 false 0 = true := by decide
theorem generated_case_030 : checkObservation 18 10 28 28 false 0 = true := by decide
theorem generated_case_031 : checkObservation 19 10 29 29 false 0 = true := by decide
theorem generated_case_032 : checkObservation 20 10 30 30 false 0 = true := by decide
theorem generated_case_033 : checkObservation 21 10 31 31 false 0 = true := by decide
theorem generated_case_034 : checkObservation 22 10 32 32 false 0 = true := by decide
theorem generated_case_035 : checkObservation 23 10 33 33 false 0 = true := by decide
theorem generated_case_036 : checkObservation 24 10 34 34 false 0 = true := by decide
theorem generated_case_037 : checkObservation 25 10 35 35 false 0 = true := by decide
theorem generated_case_038 : checkObservation 26 10 36 36 false 0 = true := by decide
theorem generated_case_039 : checkObservation 27 10 37 37 false 0 = true := by decide
theorem generated_case_040 : checkObservation 28 10 38 38 false 0 = true := by decide
theorem generated_case_041 : checkObservation 29 10 39 39 false 0 = true := by decide
theorem generated_case_042 : checkObservation 30 10 40 40 false 0 = true := by decide
theorem generated_case_043 : checkObservation 31 10 41 41 false 0 = true := by decide
theorem generated_case_044 : checkObservation 32 10 42 42 false 0 = true := by decide
theorem generated_case_045 : checkObservation 33 10 43 43 false 0 = true := by decide
theorem generated_case_046 : checkObservation 34 10 44 44 false 0 = true := by decide
theorem generated_case_047 : checkObservation 35 10 45 45 false 0 = true := by decide
theorem generated_case_048 : checkObservation 36 10 46 46 false 0 = true := by decide
theorem generated_case_049 : checkObservation 37 10 47 47 false 0 = true := by decide
theorem generated_case_050 : checkObservation 38 10 48 48 false 0 = true := by decide
theorem generated_case_051 : checkObservation 39 10 49 49 false 0 = true := by decide
theorem generated_case_052 : checkObservation 40 10 50 50 false 0 = true := by decide
theorem generated_case_053 : checkObservation 41 10 51 51 false 0 = true := by decide
theorem generated_case_054 : checkObservation 42 10 52 52 false 0 = true := by decide
theorem generated_case_055 : checkObservation 43 10 53 53 false 0 = true := by decide
theorem generated_case_056 : checkObservation 44 10 54 54 false 0 = true := by decide
theorem generated_case_057 : checkObservation 45 10 55 55 false 0 = true := by decide
theorem generated_case_058 : checkObservation 46 10 56 56 false 0 = true := by decide
theorem generated_case_059 : checkObservation 47 10 57 57 false 0 = true := by decide
theorem generated_case_060 : checkObservation 48 10 58 58 false 0 = true := by decide
theorem generated_case_061 : checkObservation 49 10 59 59 false 0 = true := by decide
theorem generated_case_062 : checkObservation 50 10 60 60 false 0 = true := by decide
theorem generated_case_063 : checkObservation 51 10 61 61 false 0 = true := by decide
theorem generated_case_064 : checkObservation 52 10 62 62 false 0 = true := by decide
theorem generated_case_065 : checkObservation 53 10 63 63 false 0 = true := by decide
theorem generated_case_066 : checkObservation 54 10 64 64 false 0 = true := by decide
theorem generated_case_067 : checkObservation 55 10 65 65 false 0 = true := by decide
theorem generated_case_068 : checkObservation 56 10 66 66 false 0 = true := by decide
theorem generated_case_069 : checkObservation 57 10 67 67 false 0 = true := by decide
theorem generated_case_070 : checkObservation 58 10 68 68 false 0 = true := by decide
theorem generated_case_071 : checkObservation 59 10 69 69 false 0 = true := by decide
theorem generated_case_072 : checkObservation 60 10 70 70 false 0 = true := by decide
theorem generated_case_073 : checkObservation 61 10 71 71 false 0 = true := by decide
theorem generated_case_074 : checkObservation 62 10 72 72 false 0 = true := by decide
theorem generated_case_075 : checkObservation 63 10 73 73 false 0 = true := by decide
theorem generated_case_076 : checkObservation 64 10 74 74 false 0 = true := by decide
theorem generated_case_077 : checkObservation 65 10 75 75 false 0 = true := by decide
theorem generated_case_078 : checkObservation 66 10 76 76 false 0 = true := by decide
theorem generated_case_079 : checkObservation 67 10 77 77 false 0 = true := by decide
theorem generated_case_080 : checkObservation 68 10 78 78 false 0 = true := by decide
theorem generated_case_081 : checkObservation 69 10 79 79 false 0 = true := by decide
theorem generated_case_082 : checkObservation 70 10 80 80 false 0 = true := by decide
theorem generated_case_083 : checkObservation 71 10 81 81 false 0 = true := by decide
theorem generated_case_084 : checkObservation 72 10 82 82 false 0 = true := by decide
theorem generated_case_085 : checkObservation 73 10 83 83 false 0 = true := by decide
theorem generated_case_086 : checkObservation 74 10 84 84 false 0 = true := by decide
theorem generated_case_087 : checkObservation 75 10 85 85 false 0 = true := by decide
theorem generated_case_088 : checkObservation 76 10 86 86 false 0 = true := by decide
theorem generated_case_089 : checkObservation 77 10 87 87 false 0 = true := by decide
theorem generated_case_090 : checkObservation 78 10 88 88 false 0 = true := by decide
theorem generated_case_091 : checkObservation 79 10 89 89 false 0 = true := by decide
theorem generated_case_092 : checkObservation 80 10 90 90 false 0 = true := by decide
theorem generated_case_093 : checkObservation 81 10 91 91 false 0 = true := by decide
theorem generated_case_094 : checkObservation 82 10 92 92 false 0 = true := by decide
theorem generated_case_095 : checkObservation 83 10 93 93 false 0 = true := by decide
theorem generated_case_096 : checkObservation 84 10 94 94 false 0 = true := by decide
theorem generated_case_097 : checkObservation 85 10 95 95 false 0 = true := by decide
theorem generated_case_098 : checkObservation 86 10 96 96 false 0 = true := by decide
theorem generated_case_099 : checkObservation 87 10 97 97 false 0 = true := by decide
theorem generated_case_100 : checkObservation 88 10 98 98 false 0 = true := by decide
theorem generated_case_101 : checkObservation 89 10 99 99 false 0 = true := by decide
theorem generated_case_102 : checkObservation 90 10 100 100 false 0 = true := by decide
theorem generated_case_103 : checkObservation 91 10 101 101 false 0 = true := by decide
theorem generated_case_104 : checkObservation 92 10 102 102 false 0 = true := by decide
theorem generated_case_105 : checkObservation 93 10 103 103 false 0 = true := by decide
theorem generated_case_106 : checkObservation 94 10 104 104 false 0 = true := by decide
theorem generated_case_107 : checkObservation 95 10 105 105 false 0 = true := by decide
theorem generated_case_108 : checkObservation 96 10 106 106 false 0 = true := by decide
theorem generated_case_109 : checkObservation 97 10 107 107 false 0 = true := by decide
theorem generated_case_110 : checkObservation 98 10 108 108 false 0 = true := by decide
theorem generated_case_111 : checkObservation 99 10 109 109 false 0 = true := by decide
theorem generated_case_112 : checkObservation 100 10 110 110 false 0 = true := by decide
theorem generated_case_113 : checkObservation 101 10 111 111 false 0 = true := by decide
theorem generated_case_114 : checkObservation 102 10 112 112 false 0 = true := by decide
theorem generated_case_115 : checkObservation 103 10 113 113 false 0 = true := by decide
theorem generated_case_116 : checkObservation 104 10 114 114 false 0 = true := by decide
theorem generated_case_117 : checkObservation 105 10 115 115 false 0 = true := by decide
theorem generated_case_118 : checkObservation 106 10 116 116 false 0 = true := by decide
theorem generated_case_119 : checkObservation 107 10 117 117 false 0 = true := by decide
theorem generated_case_120 : checkObservation 108 10 118 118 false 0 = true := by decide
theorem generated_case_121 : checkObservation 109 10 119 119 false 0 = true := by decide
theorem generated_case_122 : checkObservation 110 10 120 120 false 0 = true := by decide
theorem generated_case_123 : checkObservation 111 10 121 121 false 0 = true := by decide
theorem generated_case_124 : checkObservation 112 10 122 122 false 0 = true := by decide
theorem generated_case_125 : checkObservation 113 10 123 123 false 0 = true := by decide
theorem generated_case_126 : checkObservation 114 10 124 124 false 0 = true := by decide
theorem generated_case_127 : checkObservation 115 10 125 125 false 0 = true := by decide
theorem generated_case_128 : checkObservation 116 10 126 126 false 0 = true := by decide
theorem generated_case_129 : checkObservation 117 10 127 127 false 0 = true := by decide
theorem generated_case_130 : checkObservation 118 10 128 128 false 0 = true := by decide
theorem generated_case_131 : checkObservation 119 10 129 129 false 0 = true := by decide
theorem generated_case_132 : checkObservation 120 10 130 130 false 0 = true := by decide
theorem generated_case_133 : checkObservation 121 10 131 131 false 0 = true := by decide
theorem generated_case_134 : checkObservation 122 10 132 132 false 0 = true := by decide
theorem generated_case_135 : checkObservation 123 10 133 133 false 0 = true := by decide
theorem generated_case_136 : checkObservation 124 10 134 134 false 0 = true := by decide
theorem generated_case_137 : checkObservation 125 10 135 135 false 0 = true := by decide
theorem generated_case_138 : checkObservation 126 10 136 136 false 0 = true := by decide
theorem generated_case_139 : checkObservation 127 10 137 137 false 0 = true := by decide
theorem generated_case_140 : checkObservation 128 10 138 138 false 0 = true := by decide
theorem generated_case_141 : checkObservation 129 10 139 139 false 0 = true := by decide
theorem generated_case_142 : checkObservation 130 10 140 140 false 0 = true := by decide
theorem generated_case_143 : checkObservation 131 10 141 141 false 0 = true := by decide
theorem generated_case_144 : checkObservation 132 10 142 142 false 0 = true := by decide
theorem generated_case_145 : checkObservation 133 10 143 143 false 0 = true := by decide
theorem generated_case_146 : checkObservation 134 10 144 144 false 0 = true := by decide
theorem generated_case_147 : checkObservation 135 10 145 145 false 0 = true := by decide
theorem generated_case_148 : checkObservation 136 10 146 146 false 0 = true := by decide
theorem generated_case_149 : checkObservation 137 10 147 147 false 0 = true := by decide
theorem generated_case_150 : checkObservation 138 10 148 148 false 0 = true := by decide
theorem generated_case_151 : checkObservation 139 10 149 149 false 0 = true := by decide
theorem generated_case_152 : checkObservation 140 10 150 150 false 0 = true := by decide
theorem generated_case_153 : checkObservation 141 10 151 151 false 0 = true := by decide
theorem generated_case_154 : checkObservation 142 10 152 152 false 0 = true := by decide
theorem generated_case_155 : checkObservation 143 10 153 153 false 0 = true := by decide
theorem generated_case_156 : checkObservation 144 10 154 154 false 0 = true := by decide
theorem generated_case_157 : checkObservation 145 10 155 155 false 0 = true := by decide
theorem generated_case_158 : checkObservation 146 10 156 156 false 0 = true := by decide
theorem generated_case_159 : checkObservation 147 10 157 157 false 0 = true := by decide
theorem generated_case_160 : checkObservation 148 10 158 158 false 0 = true := by decide
theorem generated_witness_raw_four_4_0 : checkObservation 4 0 4 4 false 0 = true := by decide
theorem generated_witness_raw_four_2_2 : checkObservation 2 2 4 4 false 0 = true := by decide
theorem generated_witness_zero_0_0 : checkObservation 0 0 0 0 false 0 = true := by decide
theorem generated_witness_max_byte_255_0 : checkObservation 255 0 255 255 false 1 = true := by decide
theorem generated_witness_raw_seventeen_16_1 : checkObservation 16 1 17 17 false 0 = true := by decide
theorem generated_witness_wrap_seventeen_246_27 : checkObservation 246 27 17 273 true 2 = true := by decide
theorem generated_witness_raw_residue_254_254_0 : checkObservation 254 0 254 254 false 0 = true := by decide
theorem generated_witness_max_sum_255_255 : checkObservation 255 255 254 510 true 2 = true := by decide

end Uint8SamplingWrap
