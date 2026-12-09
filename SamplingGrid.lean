/-!
# Sampling-grid conversion under two Lean integer conventions

This file is the Lean reference for the Python helpers in
`leanclient/sampling.py`.  It deliberately keeps both conventions explicit:

* `eucWhole` / `eucRem` use `Int.ediv` / `Int.emod` (Lean's default `/` and `%`).
* `truncWhole` / `truncRem` use `Int.tdiv` / `Int.tmod`.

For `(-7, 3)` the first pair is `(-3, 2)` and the second is `(-2, -1)`.
-/

namespace SamplingGrid

def eucWhole (delta width : Int) : Int :=
  delta.ediv width

def eucRem (delta width : Int) : Int :=
  delta.emod width

def truncWhole (delta width : Int) : Int :=
  delta.tdiv width

def truncRem (delta width : Int) : Int :=
  delta.tmod width

theorem euc_decompose (delta width : Int) :
    eucRem delta width + eucWhole delta width * width = delta := by
  exact Int.emod_add_ediv_mul delta width

theorem trunc_decompose (delta width : Int) :
    truncRem delta width + truncWhole delta width * width = delta := by
  exact Int.tmod_add_tdiv_mul delta width

theorem euc_rem_nonneg {delta width : Int} (h : width ≠ 0) :
    0 ≤ eucRem delta width :=
  Int.emod_nonneg delta h

theorem euc_rem_lt_of_pos {delta width : Int} (h : 0 < width) :
    eucRem delta width < width :=
  Int.emod_lt_of_pos delta h

theorem trunc_rem_nonneg {delta width : Int} (h : 0 ≤ delta) :
    0 ≤ truncRem delta width :=
  Int.tmod_nonneg width h

theorem trunc_rem_lt_of_pos {delta width : Int} (h : 0 < width) :
    truncRem delta width < width :=
  Int.tmod_lt_of_pos delta h

theorem exact_negative_agrees {delta width : Int} (h : width ∣ delta) :
    truncWhole delta width = eucWhole delta width :=
  Int.tdiv_eq_ediv_of_dvd h

theorem example_euc_whole : eucWhole (-7) 3 = -3 := by decide
theorem example_euc_rem : eucRem (-7) 3 = 2 := by decide
theorem example_trunc_whole : truncWhole (-7) 3 = -2 := by decide
theorem example_trunc_rem : truncRem (-7) 3 = -1 := by decide

theorem example_euc_reconstruct : eucRem (-7) 3 + eucWhole (-7) 3 * 3 = -7 := by
  decide

theorem example_trunc_reconstruct :
    truncRem (-7) 3 + truncWhole (-7) 3 * 3 = -7 := by
  decide

end SamplingGrid
