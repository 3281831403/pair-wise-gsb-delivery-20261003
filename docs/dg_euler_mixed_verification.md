# Mixed-resolution serial DG Euler verification (task 74868)

This adds an end-to-end, machine-checkable behaviour to the **serial PyMFEM
Python entry point** for the double-precision DG Euler case described in the
task: a pulse crossing cells of very different sizes can occasionally produce
non-finite / non-physical local states, and a smaller step sometimes hides the
problem.  The new entry reproduces the behaviour on a small periodic mesh and
records face fluxes, global totals and the most fragile cells so that
different assembly modes can be compared for accuracy and cost.

## Files

- `examples/dg_mixed.py` — mesh construction (forward/reversed numbering),
  physical profiles, MFEM DG Euler driver (the upstream
  `ex18_common.DGHyperbolicConservationLaws` operator with both assembly
  modes), state/positivity diagnostics, physical-coordinate face-flux and
  cell-ledger records, the adaptive recovery ladder (rollback → high-order
  dt bisection → one conservative P0 first-order backstop → stop at the last
  valid time), fine-grid sampling/errors and the full report orchestration.
- `examples/dg_euler_mixed.py` — the serial CLI entry point.  Runs the whole
  acceptance suite, writes `report.json` + CSV tables, prints
  `DG_EULER_VERIFY_JSON <compact report>` and
  `DG_EULER_VERIFY_PASSED true|false`, and exits `0`/`1`.
- `test/test_dg_euler_mixed.py` — pytest acceptance tests (14 tests) covering
  every acceptance clause, the reversed-numbering physical ledger, the stop
  contract, the P0 backstop and the NumPy flux kernel.
- `test/cpp/test_dg_euler_mixed_asan.cpp` +
  `test/cpp/run_dg_euler_mixed_asan.sh` — native ASan harness that builds the
  same 12-cell mixed periodic mesh, asserts the **last** element
  (`x in [0.85, 1.0]`, size `0.15`) differs from the previous one (`0.10`) and
  is covered by the periodic seam face, assembles/applies the DG Euler
  operator, checks finiteness of the last-cell DOF block and unwinds the
  object graph before exit.

## Running

In the prepared loopback mfem guest (the same runtime used by the harness):

```bash
# Default: fast full acceptance run (~20-30 s under TCG), fits the 53 s
# default guest helper timeout
python3 -B examples/dg_euler_mixed.py --profile quick

# Richer headline run: P2, t_final=0.02, 57 shared steps, 64-cell reference
# (~47 s of solver time under TCG; use a larger guest timeout)
python3 -B examples/dg_euler_mixed.py --profile standard

# Heavier: 128-cell reference plus P1/P2/P3 source-mesh order study
python3 -B examples/dg_euler_mixed.py --profile thorough

# Pytest acceptance suite
python3 -B -m pytest test/test_dg_euler_mixed.py -q

# Native ASan build + run (uses the MFEM headers/lib of the mfem wheel)
bash test/cpp/run_dg_euler_mixed_asan.sh
```

Through the host helper (which packs the checkout and runs it in the guest):

```powershell
gsb-guest mfem examples/dg_euler_mixed.py
gsb-guest mfem -m pytest test/test_dg_euler_mixed.py -q
# The default guest timeout is 53 s; the default (quick) profile fits.  For
# standard/thorough use the review/guest_eval driver with --guest-timeout 240+.
```

Evidence is written to `dg_euler_evidence/` (override with `--outdir`):
`report.json`, `face_flux.csv`, `totals.csv`, `critical_cells.csv`,
`physical_ledger.csv`, `errors.csv` and `verification_summary.txt`.

## Acceptance mapping

| Requirement | Where it is checked |
| --- | --- |
| Periodic boundary + mixed cell sizes | `build_default_mesh` (12 widths `0.20…0.01…0.15`), `Mesh.MakePeriodic` |
| Constant equilibrium stays constant for the same step count | `constant_element`/`constant_matrix_free` vs the shared `dt_plan`/`shared_steps`; check `constant_field_exact`, `same_step_count` |
| Steep front, no illegal density/pressure | `front_element`/`front_matrix_free` node **and** quadrature positivity; check `front_no_illegal_state` |
| Periodic total drift < 1e-6 of initial total | `totals_from_data` (exact `∫φ_i` weights); check `total_drift_below_1e6` (observed ~1e-15) |
| Given step without a valid solution reports the last usable time | `infeasible_step_stop` (`dt=0.02`, no recovery) → `status=stopped_early`, `last_valid_time=0`, explicit `stop_message`; check `invalid_step_reports_stop_time` |
| Fine-grid reference gives error magnitude | `fine_reference` (64 uniform cells, matrix-free) and common-grid sampling vs the exact advected pulse; `errors.csv` |
| High-order short run not permanently downgraded | Main runs stay P2 with zero fallback events; the P0 backstop is a single conservative recovery step followed by the same P_o operator; check `high_order_not_permanently_downgraded` and `p0_backstop_local_and_resumes_high_order` |
| Two assembly modes compare wavefront + face flux and cost | `element` (preassembled weak divergence / interpolated element flux) vs `matrix_free` (quadrature nonlinear assembly); `assembly_compare` with state/face relative diffs, wavefront physical `x`, and per-case `cost` timings |
| Reversed numbering + physical-coordinate conservation records agree | `reversed_numbering` mesh inserts segments in reverse order with identical coordinates; ledgers/face fluxes keyed by physical `x`; check `reverse_numbering_physical_consistency` |
| Native ASan covers the last different-size cell and exit cleanup | `test/cpp/test_dg_euler_mixed_asan.cpp` + runner; marker `DG_EULER_ASAN_CLEANUP_OK` |

## Measured results (guest, Debian 12 / g++ 12 / PyMFEM 4.10.0.3 wheel, TCG)

`standard` profile (P2/SSP-RK3, `t_final=0.02`, 57 steps, CFL schedule
`dt = cfl·hmin/(|u|+c)/(2o+1)`):

- All 15 report checks `PASS`; `DG_EULER_VERIFY_PASSED true`.
- Constant field max nodal deviation `6.1e-16`; constant total drift `0.0`.
- Steep pulse (Gaussian σ=0.03, ρ∈[1,2], p=1, u=0.5, centre `x=0.385`
  across the `0.01/0.02/0.05` resolution jump): min density `0.9947`,
  min pressure `≈1.0`; front total drift ratio `3.7e-15` (limit `1e-6`).
- Error vs the exact periodic advected pulse (relative combined RMSE on a
  1024-point physical grid): mixed source grid `3.71e-3`; 64-cell uniform
  reference `2.07e-4`; source-vs-fine `3.71e-3`.
- Assembly modes: state relative diff `9.7e-16`, face-flux relative diff
  `1.9e-15`; wavefront face matches at `x=0.45`; measured cost
  (`seconds_per_step` in the emulated guest) ≈ `0.122` (element) vs
  `0.052` (matrix-free) for the front, i.e. the matrix-free path is about
  2.3× cheaper per step here while producing the same short-run result.
- Reversed numbering: physical ledger and face-flux differences exactly
  `0.0`; total relative delta `0.0`.
- Robustness probes reproduce the reported failure mode deterministically:
  a harsh narrow front (`σ=0.012`, amplitude 1.2) at `dt=0.008` produces
  NaN/negative states at the transition cells; rollback + halving recovers
  (2 accepted halvings, e.g. `0.008→0.002→0.001`) and completes with drift
  `8.6e-16`.  A bare `dt=0.02` step with no recovery stops at `t=0` with the
  illegal-state report (`min_density=-4.28`, `min_pressure=-0.13` in the
  corresponding first trial).  The integrated P0 backstop fires twice in the
  dedicated probe (conservative Rusanov FV update, drift `0.0`) and the run
  resumes the P2 operator to the final time.
- `pytest test/test_dg_euler_mixed.py -q`: **14 passed** (~23 s).
- ASan harness: built with `g++ -std=c++17 -g -O1 -fsanitize=address` against
  the wheel MFEM and run with `ASAN_OPTIONS=detect_leaks=0:halt_on_error=1`;
  output ends with `DG_EULER_ASAN_CLEANUP_OK` and the script prints
  `DG_EULER_ASAN_SCRIPT_OK`, exit code 0 (no ASan diagnostics).

The `quick` profile repeats the same assertions on a smaller schedule
(`t_final=0.01`, 29 shared steps, 24-cell reference) and is the recommended
command for the 53 s default guest helper timeout.  `thorough` adds P1/P3
source-grid order studies and a 128-cell reference for convergence/cost
comparisons of the two assembly modes.
