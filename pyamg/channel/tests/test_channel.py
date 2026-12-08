"""Acceptance tests for the budgeted directional channel solver.

The same grid is exercised in forward, reverse and bent configurations.
Every iterative answer is checked against a double-precision sparse direct
solve using the outlet flux and an interior probe, after requiring at least
eight orders of magnitude of residual reduction.
"""

import numpy as np
import pytest
from scipy.sparse import csr_array

from pyamg.channel import (SetupStatus, SolveStatus, accuracy_report,
                           bent_channel, budgeted_air_hierarchy,
                           directional_restriction, discretize, face_flux,
                           make_degenerate_row_problem, make_sink_problem,
                           reference_solve, reverse_channel, solve_channel,
                           straight_channel, truncate_restriction_rows)


RESIDUAL_REDUCTION = 1e-8
FLUX_TOLERANCE = 1e-5


def _corner_probes(length, width):
    corner = length - width
    return {
        'upstream_of_corner': (corner - 2, 0),
        'at_corner': (corner, 0),
    }


@pytest.mark.parametrize('diffusion', [1e-2, 1e-3])
def test_forward_reverse_bent_match_reference(diffusion):
    length, width = 64, 3
    cases = {
        'forward': straight_channel(length, width),
        'reverse': reverse_channel(length, width),
        'bent': bent_channel(length, width),
    }
    for name, grid in cases.items():
        problem = discretize(grid, diffusion=diffusion)
        probes = _corner_probes(length, width) if name == 'bent' else {}
        result = solve_channel(problem, tol=1e-10, maxiter=100,
                               probes=probes)

        assert result.status == SolveStatus.CONVERGED
        assert result.reduction <= RESIDUAL_REDUCTION

        report = accuracy_report(problem, result)
        assert report['flux_relative_error'] <= FLUX_TOLERANCE

        # Direct residual check at the junction rows and full-field error.
        residual = np.linalg.norm(problem.A @ result.x - problem.b)
        initial = np.linalg.norm(problem.b)
        assert residual / initial <= RESIDUAL_REDUCTION
        reference = reference_solve(problem)
        full_error = np.linalg.norm(result.x - reference) \
            / np.linalg.norm(reference)
        assert full_error <= 1e-8

        if name == 'bent':
            # The upstream probe must be accurate even when the outlet flux
            # happens to agree, exposing internal error accumulation.
            for error in report['probe_relative_errors'].values():
                assert error <= FLUX_TOLERANCE


def test_residual_history_reports_eight_order_reduction():
    problem = discretize(bent_channel(48, 3), diffusion=1e-2)
    result = solve_channel(problem, tol=1e-9, maxiter=80,
                           probes=_corner_probes(48, 3))
    assert len(result.residuals) >= 2
    measured = result.residuals[-1] / result.residuals[0]
    assert measured <= RESIDUAL_REDUCTION
    assert result.residuals[0] > result.residuals[-1]


def test_storage_grows_linearly_with_channel_length():
    transfers = []
    sizes = []
    for length in (80, 160, 320):
        problem = discretize(bent_channel(length, 3), diffusion=1e-2)
        setup = budgeted_air_hierarchy(problem.A, row_budget=6)
        assert setup.status == SetupStatus.OK
        transfers.append(setup.transfer_nnz)
        sizes.append(problem.A.shape[0])

    # Doubling the length roughly doubles the near-neighbor storage: the
    # observed ratio must stay close to the unknown-count ratio (~2).
    for first, second, n_first, n_second in zip(transfers, transfers[1:],
                                                sizes, sizes[1:]):
        storage_ratio = second / first
        size_ratio = n_second / n_first
        assert storage_ratio == pytest.approx(size_ratio, rel=0.12)
        assert storage_ratio < 1.3 * size_ratio


def test_row_budget_caps_restriction_width():
    problem = discretize(bent_channel(40, 4), diffusion=1e-2)
    setup = budgeted_air_hierarchy(problem.A, row_budget=4)
    for level in setup.levels[:-1]:
        widths = np.diff(level.R.indptr)
        assert widths.max() <= 4 + 1


def test_aggressive_truncation_preserves_directional_convergence():
    # A degree-2 restriction on a wider bend produces rows that exceed a
    # one-neighbor budget, so truncation provably fires.  The directional
    # transport must still converge in a length-independent iteration count.
    problem = discretize(bent_channel(160, 6), diffusion=1e-2)
    setup = budgeted_air_hierarchy(problem.A, row_budget=1, degree=2)
    assert setup.status == SetupStatus.OK
    assert setup.truncated_rows > 0
    for level in setup.levels[:-1]:
        assert np.diff(level.R.indptr).max() <= 2

    result = solve_channel(problem, row_budget=1, degree=2, tol=1e-10,
                           maxiter=120)
    assert result.status == SolveStatus.CONVERGED
    assert result.iterations <= 12
    report = accuracy_report(problem, result)
    assert report['flux_relative_error'] <= FLUX_TOLERANCE


def test_int64_indexed_problem_is_supported():
    problem = discretize(bent_channel(120, 3), diffusion=1e-2)
    problem.A.indptr = problem.A.indptr.astype(np.int64)
    problem.A.indices = problem.A.indices.astype(np.int64)
    setup = budgeted_air_hierarchy(problem.A, row_budget=6)
    assert setup.status == SetupStatus.OK
    assert setup.levels[0].R.indptr.dtype == np.int64
    result = solve_channel(problem, tol=1e-10, maxiter=100)
    assert result.status == SolveStatus.CONVERGED
    assert result.reduction <= RESIDUAL_REDUCTION


def test_native_and_python_truncation_agree():
    from pyamg.channel.hierarchy import _HAS_NATIVE_BUDGET, _truncate_python
    from pyamg.channel.hierarchy import _truncate_native
    problem = discretize(bent_channel(40, 4), diffusion=1e-2)
    setup = budgeted_air_hierarchy(problem.A, row_budget=5)
    R = setup.levels[0].R
    c_points = np.flatnonzero(setup.levels[0].splitting == 1) \
        if hasattr(setup.levels[0], 'splitting') else np.arange(R.shape[0])
    native_R, native_count = _truncate_native(R, 4, c_points)
    python_R, python_count = _truncate_python(R, 4, c_points)
    assert native_count == python_count
    assert native_R.shape == python_R.shape
    assert np.allclose(native_R.indptr, python_R.indptr)
    assert np.allclose(native_R.indices, python_R.indices)
    assert np.allclose(native_R.data, python_R.data)
    assert _HAS_NATIVE_BUDGET


def test_sink_and_degenerate_rows_are_bounded():
    for builder in (make_sink_problem, make_degenerate_row_problem):
        problem = builder()
        result = solve_channel(problem, tol=1e-8, maxiter=120)
        assert result.x is not None
        assert np.isfinite(result.x).all()
        assert np.abs(result.x).max() < 1e6
        reference = reference_solve(problem)
        error = np.linalg.norm(result.x - reference) \
            / np.linalg.norm(reference)
        assert error <= 1e-7


def test_budget_exhaustion_is_distinguishable():
    problem = make_sink_problem(length=48)
    setup = budgeted_air_hierarchy(problem.A, transfer_budget=40)
    assert setup.status == SetupStatus.BUDGET_EXHAUSTED
    assert not setup.within_budget
    assert setup.transfer_nnz <= setup.budget_limit


def test_inaccurate_result_is_distinguishable():
    problem = discretize(straight_channel(48, 3), diffusion=1e-3)
    result = solve_channel(problem, tol=1e-13, maxiter=1)
    assert result.status == SolveStatus.INACCURATE
    assert result.reduction > 1e-13


def test_uncoarsenable_inputs_are_reported():
    empty = csr_array((0, 0))
    assert budgeted_air_hierarchy(empty).status == SetupStatus.UNCOARSENABLE

    problem = discretize(straight_channel(12, 2))
    bad = problem.A.copy()
    bad.data[0] = np.nan
    assert budgeted_air_hierarchy(bad).status == SetupStatus.UNCOARSENABLE

    bad_problem = discretize(straight_channel(12, 2))
    bad_problem.A = bad
    result = solve_channel(bad_problem)
    assert result.status == SolveStatus.UNCOARSENABLE
    assert result.x is None


def test_symmetric_diffusion_only_problem_converges():
    # Pure diffusion yields a symmetric M-matrix; the nonsymmetric-aware
    # construction must still reduce the residual by eight orders.
    problem = discretize(straight_channel(40, 4), diffusion=1.0)
    result = solve_channel(problem, tol=1e-10, maxiter=120)
    assert result.status == SolveStatus.CONVERGED
    assert result.reduction <= RESIDUAL_REDUCTION


def test_outlet_flux_is_conserved_against_reference():
    problem = discretize(bent_channel(48, 3), diffusion=1e-2)
    reference = reference_solve(problem)
    result = solve_channel(problem, tol=1e-10, maxiter=100,
                           probes=_corner_probes(48, 3))
    flux_error = abs(face_flux(problem, result.x)
                     - face_flux(problem, reference)) \
        / abs(face_flux(problem, reference))
    assert flux_error <= FLUX_TOLERANCE
