"""End-to-end acceptance tests for the serial mixed-resolution DG Euler entry.

These tests run inside the prepared mfem guest (or any serial PyMFEM
environment with ``mfem.ser`` and numpy).  They exercise the same quick
profile as ``examples/dg_euler_mixed.py --profile quick`` and assert the
behaviours from task 74868:

* periodic constant equilibrium stays constant for the shared step count;
* the steep front never produces illegal density/pressure;
* periodic total drift is below 1e-6 of the initial total;
* the fine-grid reference gives a finite error magnitude;
* the high-order source run is not permanently downgraded;
* the two assembly modes agree on state and face fluxes with matching
  wavefront location;
* reversed element numbering gives identical physical-coordinate
  conservation records;
* an infeasible given step stops at the last usable time;
* the local P0 backstop fires and the high-order run resumes.

Run in the grading guest, for example::

    python3 -m pytest test/test_dg_euler_mixed.py -q
"""

import os
import sys

import numpy as np
import pytest


EXAMPLES_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "examples"))
if EXAMPLES_DIR not in sys.path:
    sys.path.insert(0, EXAMPLES_DIR)


def _mfem_available() -> bool:
    try:
        import mfem.ser  # noqa: F401
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _mfem_available(),
                                reason="serial PyMFEM binding is not available")


@pytest.fixture(scope="session")
def verification(tmp_path_factory):
    import dg_euler_mixed as entry

    outdir = str(tmp_path_factory.mktemp("dg_euler_evidence"))
    report = entry.run_verification("quick", outdir=outdir, verbose=False)
    return report, outdir


def test_suite_passes(verification):
    report, _ = verification
    failed = {name: ok for name, ok in report["checks"].items() if not ok}
    assert report["passed"] is True, "failed checks: %s" % failed
    assert not failed


def test_evidence_files_written(verification):
    report, outdir = verification
    for filename in ("report.json", "face_flux.csv", "totals.csv",
                     "critical_cells.csv", "physical_ledger.csv",
                     "errors.csv", "verification_summary.txt"):
        path = os.path.join(outdir, filename)
        assert os.path.isfile(path), "missing evidence file %s" % filename
        assert os.path.getsize(path) > 0


def test_constant_equilibrium_exact_and_shared_steps(verification):
    report, _ = verification
    checks = report["checks"]
    assert checks["constant_field_exact"]
    assert checks["same_step_count"]
    metrics = report["metrics"]
    assert metrics["constant_max_nodal_deviation"] < 1e-9
    assert metrics["constant_drift_ratio_max"] < 1e-12
    shared = report["parameters"]["shared_steps"]
    for key in ("constant_element", "constant_matrix_free",
                "front_element", "front_matrix_free"):
        assert report["cases"][key]["steps_completed"] == shared


def test_front_positivity_and_conservation(verification):
    report, _ = verification
    assert report["checks"]["front_no_illegal_state"]
    assert report["checks"]["front_reached_final"]
    assert report["checks"]["total_drift_below_1e6"]
    metrics = report["metrics"]
    assert metrics["front_min_density"] > 0.0
    assert metrics["front_min_pressure"] > 0.0
    assert metrics["front_drift_ratio_max"] < 1e-6
    assert metrics["front_drift_ratio_max"] < 1e-10


def test_fine_reference_error_magnitude(verification):
    report, _ = verification
    assert report["checks"]["fine_reference_finite"]
    assert report["checks"]["coarse_error_magnitude_reported"]
    errors = report["metrics"]["errors"]
    for key in ("front_element", "fine_reference"):
        row = errors[key]
        assert row["available"]
        assert np.isfinite(row["rel_rmse_combined"])
        assert 0.0 < row["rel_rmse_combined"] < 0.25


def test_high_order_retained_without_permanent_downgrade(verification):
    report, _ = verification
    assert report["checks"]["high_order_not_permanently_downgraded"]
    order = report["parameters"]["order"]
    for key in ("constant_element", "constant_matrix_free",
                "front_element", "front_matrix_free", "reversed_numbering"):
        case = report["cases"][key]
        assert case["order"] == order
        assert case["requested_order_retained"] == order
        assert case["p0_backstop_steps"] == 0
        assert case["halving_events"] == 0


def test_two_assembly_modes_wavefront_and_flux(verification):
    report, _ = verification
    assert report["checks"]["assembly_modes_agree"]
    assert report["checks"]["wavefront_face_match"]
    compare = report["metrics"]["assembly_compare"]
    assert compare["state_rel_diff"] < 5e-2
    assert compare["face_flux_rel_diff"] < 5e-2
    assert compare["wavefront_match"]
    # Cost records are present for later accuracy/cost comparisons.
    assert compare["cost_element"]["seconds_per_step"] > 0.0
    assert compare["cost_matrix_free"]["seconds_per_step"] > 0.0


def test_reversed_numbering_physical_ledger_consistency(verification):
    report, _ = verification
    assert report["checks"]["reverse_numbering_physical_consistency"]
    reverse = report["metrics"]["reverse_numbering"]
    assert reverse["ledger_rel_diff"] <= 1e-8
    assert reverse["face_flux_rel_diff"] <= 1e-6
    assert reverse["totals_rel_delta"] <= 1e-10


def test_infeasible_step_reports_last_valid_time(verification):
    report, _ = verification
    assert report["checks"]["invalid_step_reports_stop_time"]
    info = report["metrics"]["infeasible_step"]
    assert info["status"] == "stopped_early"
    assert info["last_valid_time"] == 0.0
    assert "last usable time" in info["stop_message"]
    # The recorded failure is a real illegal state, not a silent NaN publish.
    assert info["events"]
    assert info["events"][0]["type"] == "high_order_invalid"


def test_p0_backstop_local_and_resumes_high_order(verification):
    report, _ = verification
    assert report["checks"]["p0_kernel_conservative"]
    assert report["checks"]["p0_backstop_local_and_resumes_high_order"]
    p0 = report["metrics"]["p0_backstop_e2e"]
    assert p0["p0_steps"] >= 1
    assert p0["final_valid"]
    assert p0["drift_ratio"] < 1e-6


def test_aggressive_step_ladder_is_handled(verification):
    report, _ = verification
    assert report["checks"]["aggressive_step_ladder_works"]
    recovery = report["metrics"]["aggressive_recovery"]
    assert recovery["status"] in ("completed", "stopped_early")


def test_mesh_numbering_mapping_is_physical_invariant():
    import dg_mixed as dm

    forward = dm.build_default_mesh(reverse=False)
    reversed_mesh = dm.build_default_mesh(reverse=True)
    np.testing.assert_allclose(forward.edges, reversed_mesh.edges)
    np.testing.assert_allclose(forward.centers, reversed_mesh.centers)
    np.testing.assert_allclose(forward.widths, reversed_mesh.widths)
    # elem_phys is a permutation: every physical cell appears exactly once.
    assert sorted(forward.elem_phys) == list(range(forward.ne))
    assert sorted(reversed_mesh.elem_phys) == list(range(reversed_mesh.ne))
    # Reversed MFEM element k maps to physical cell ne-1-k.
    assert reversed_mesh.elem_phys == [
        reversed_mesh.ne - 1 - e for e in range(reversed_mesh.ne)]


def test_rusanov_flux_is_consistent_and_positive_speed():
    import dg_mixed as dm

    rng = np.random.default_rng(74868)
    for _ in range(5):
        state = dm.conserved_state(1.0 + rng.random(), 0.5 + 0.2 * rng.random(),
                                   0.8 + 0.4 * rng.random())
        flux_equal, speed_equal = dm.rusanov_face_np(state, state)
        # Consistency: identical traces reduce the Rusanov flux to the physical flux.
        np.testing.assert_allclose(flux_equal, dm.euler_flux_x(state),
                                   rtol=1e-12, atol=1e-12)
        assert speed_equal > 0.0 and np.isfinite(speed_equal)

    left = dm.conserved_state(1.0, 0.5, 1.0)
    right = dm.conserved_state(0.7, -0.2, 0.8)
    flux_lr, speed = dm.rusanov_face_np(left, right)
    central = 0.5 * (dm.euler_flux_x(left) + dm.euler_flux_x(right))
    expected = central - 0.5 * speed * (right - left)
    np.testing.assert_allclose(flux_lr, expected, rtol=1e-12, atol=1e-12)


def test_p0_recovery_step_is_conservative_on_small_mesh():
    import dg_mixed as dm

    bundle = dm.build_periodic_mesh([0.3, 0.1, 0.25, 0.35], label="tiny")
    profile = dm.steep_pulse_profile(center=0.5, width=0.08,
                                     amplitude_rho=0.8)
    fec = dm.mfem.DG_FECollection(2, 1)
    fes = dm.mfem.FiniteElementSpace(bundle.mesh, fec)
    vfes = dm.mfem.FiniteElementSpace(
        bundle.mesh, fec, dm.N_CONS, dm.mfem.Ordering.byNODES)
    sol = dm.mfem.GridFunction(vfes)
    sol.ProjectCoefficient(dm.make_coefficient(profile))
    ndofs = int(fes.GetNDofs())
    weights = dm.one_integral_weights(fes)
    before = dm.totals_from_data(np.asarray(sol.GetDataArray()), ndofs, weights)
    info = dm.p0_recovery_step(sol, vfes, bundle, 1.0e-4)
    after = dm.totals_from_data(np.asarray(sol.GetDataArray()), ndofs, weights)
    assert info["valid"]
    for k in range(dm.N_CONS):
        assert abs(after[k] - before[k]) < 1e-12


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
