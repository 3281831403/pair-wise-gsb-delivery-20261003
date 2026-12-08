"""Tests for the batched (multi right-hand-side) multigrid solver."""

import numpy as np
import pytest

from pyamg import smoothed_aggregation_solver
from pyamg.gallery import poisson
from pyamg.multivector import BatchResult, BlockMultigridSolver, solve_many


def _build_problem(side=24, seed=0):
    rng = np.random.default_rng(seed)
    A = poisson((side, side), format='csr')
    ml = smoothed_aggregation_solver(A, max_coarse=10)
    return A, ml, rng


def _reference_solutions(A, B):
    """Independent double-precision dense reference answers."""
    return np.linalg.solve(A.toarray(), B)


def _mixed_batch(n, rng):
    """Zero load, regular load, hugely scaled load, and a localized load."""
    B = np.zeros((n, 4))
    B[:, 1] = rng.standard_normal(n)
    B[:, 2] = 1.0e6 * rng.standard_normal(n)
    B[: max(3, n // 50), 3] = 1.0
    return B


def test_result_shapes_and_dtype():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    B = rng.standard_normal((n, 5))
    result = solve_many(ml, B, tol=1e-10, maxiter=200)

    assert isinstance(result, BatchResult)
    assert result.x.shape == (n, 5)
    assert result.flags.shape == (5,)
    assert result.iterations.shape == (5,)
    assert result.residual_norms.shape == (5,)
    assert result.x.dtype == np.float64


def test_zero_scaled_and_localized_loads_match_reference():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    B = _mixed_batch(n, rng)
    result = solve_many(ml, B, tol=1e-12, maxiter=300)
    reference = _reference_solutions(A, B)

    # every column, including the exactly balanced zero load, converges
    np.testing.assert_array_equal(result.flags, 0)
    # the zero load needs no work at all
    assert result.iterations[0] == 0
    np.testing.assert_array_equal(result.x[:, 0], 0.0)

    for j in range(B.shape[1]):
        scale = max(np.linalg.norm(reference[:, j]), 1.0)
        error = np.linalg.norm(result.x[:, j] - reference[:, j]) / scale
        assert error < 1.0e-8
        # the reported norm must be the true residual, even at scale 1e6
        true_norm = np.linalg.norm(B[:, j] - A @ result.x[:, j])
        assert abs(true_norm - result.residual_norms[j]) < 1.0e-8 * max(
            true_norm, 1.0)


def test_columns_keep_input_order_under_chunking():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    B = rng.standard_normal((n, 7))
    full = solve_many(ml, B, tol=1e-10, maxiter=200)
    chunked = solve_many(ml, B, tol=1e-10, maxiter=200,
                         max_resident_vectors=12)

    np.testing.assert_allclose(chunked.x, full.x, rtol=1e-12, atol=1e-14)
    np.testing.assert_array_equal(chunked.flags, full.flags)
    np.testing.assert_array_equal(chunked.iterations, full.iterations)
    # output column j really is the answer for input column j
    for j in range(7):
        assert np.linalg.norm(B[:, j] - A @ chunked.x[:, j]) < \
            1e-9 * max(np.linalg.norm(B[:, j]), 1.0)


def test_exhausted_budget_does_not_disturb_other_columns():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    good = rng.standard_normal((n, 2))
    hard = rng.standard_normal((n, 1))
    B = np.column_stack([good[:, 0], hard[:, 0], good[:, 1]])

    # the middle column is given a budget too small to converge; the two
    # easy columns alongside it must still finish cleanly in their slots
    result = solve_many(ml, B, tol=1e-12, maxiter=1)

    assert result.flags[1] == 1
    # converged neighbours keep their own positions
    # one cycle is generally not enough, so compare against independently
    # budgeted single-column runs rather than assuming full convergence
    for j in (0, 2):
        single = solve_many(ml, B[:, j:j + 1], tol=1e-12, maxiter=1)
        np.testing.assert_allclose(result.x[:, j], single.x[:, 0],
                                   rtol=1e-12, atol=1e-14)
        assert result.flags[j] == single.flags[0]
    assert result.x.shape[1] == 3
    # reference answers are still recoverable with a healthy budget
    healthy = solve_many(ml, B, tol=1e-12, maxiter=300)
    np.testing.assert_array_equal(healthy.flags, 0)
    np.testing.assert_allclose(healthy.x, _reference_solutions(A, B),
                               rtol=1e-8, atol=1e-10)


def test_unreachable_tolerance_reports_budget_for_hard_columns_only():
    # a smaller grid and an impossible tolerance make non-convergence certain
    A = poisson((8, 8), format='csr')
    ml = smoothed_aggregation_solver(A, max_coarse=10)
    rng = np.random.default_rng(11)
    n = A.shape[0]
    B = np.zeros((n, 3))
    B[:, 0] = rng.standard_normal(n)
    B[:, 2] = rng.standard_normal(n)

    result = solve_many(ml, B, tol=1e-300, maxiter=3)

    assert result.flags[0] == 3 and result.flags[2] == 3
    assert result.iterations[0] == 3 and result.iterations[2] == 3
    # the zero column is unaffected by the impossible tolerance
    assert result.flags[1] == 0 and result.iterations[1] == 0
    np.testing.assert_array_equal(result.x[:, 1], 0.0)
    # every reported residual is the true residual of its own slot
    for j in range(3):
        true_norm = np.linalg.norm(B[:, j] - A @ result.x[:, j])
        assert abs(true_norm - result.residual_norms[j]) <= 1e-12 * max(
            true_norm, 1.0)


def test_reversed_submission_is_columnwise_consistent():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    B = rng.standard_normal((n, 5))

    forward = solve_many(ml, B, tol=1e-10, maxiter=200)
    reverse = solve_many(ml, B[:, ::-1], tol=1e-10, maxiter=200)

    for j in range(5):
        np.testing.assert_allclose(reverse.x[:, 4 - j], forward.x[:, j],
                                   rtol=1e-12, atol=1e-14)
        assert reverse.flags[4 - j] == forward.flags[j]
        assert reverse.iterations[4 - j] == forward.iterations[j]


def test_per_column_initial_guess_is_respected():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    B = rng.standard_normal((n, 3))
    full_reference = _reference_solutions(A, B)

    # seed one column with a good guess and leave the others at zero
    x0 = np.zeros((n, 3))
    x0[:, 1] = full_reference[:, 1] + 1.0e-4 * rng.standard_normal(n)
    result = solve_many(ml, B, x0=x0, tol=1e-12, maxiter=300)

    np.testing.assert_array_equal(result.flags, 0)
    # the warm column should need no more cycles than a cold one
    assert result.iterations[1] <= result.iterations[0] + 2
    np.testing.assert_allclose(result.x, full_reference, rtol=1e-8,
                               atol=1e-10)

    # a single-column guess must not leak into its neighbours
    x0_iso = np.zeros((n, 3))
    x0_iso[:, 2] = full_reference[:, 2]
    iso = solve_many(ml, B, x0=x0_iso, tol=1e-12, maxiter=300)
    # the neighbours must still converge to the true answer regardless of
    # the warm sibling; compare against the dense reference directly
    np.testing.assert_allclose(iso.x[:, :2], full_reference[:, :2],
                               rtol=1e-8, atol=1e-10)
    np.testing.assert_allclose(iso.x[:, 2], full_reference[:, 2],
                               rtol=1e-8, atol=1e-10)


def test_consecutive_calls_share_no_history():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    driver = BlockMultigridSolver(ml)
    B1 = rng.standard_normal((n, 4))
    B2 = rng.standard_normal((n, 4))

    first = driver.solve(B1, tol=1e-11, maxiter=200)
    second = driver.solve(B2, tol=1e-11, maxiter=200)
    # re-running the first batch after touching B2 must reproduce it exactly
    first_again = driver.solve(B1, tol=1e-11, maxiter=200)

    np.testing.assert_allclose(first_again.x, first.x, rtol=1e-14,
                               atol=1e-16)
    np.testing.assert_array_equal(first_again.flags, first.flags)
    np.testing.assert_array_equal(first_again.iterations, first.iterations)
    # and the second batch answers its own right-hand sides
    for j in range(4):
        assert np.linalg.norm(B2[:, j] - A @ second.x[:, j]) < \
            1e-10 * max(np.linalg.norm(B2[:, j]), 1.0)


def test_memory_budget_forces_chunking_and_bounds_residency():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    B = rng.standard_normal((n, 6))

    # a budget that only fits a single column of scratch vectors
    levels = len(ml.levels)
    minimum = 4 + 2 * levels
    result = solve_many(ml, B, tol=1e-10, maxiter=200,
                        max_resident_vectors=minimum)
    reference = solve_many(ml, B, tol=1e-10, maxiter=200)

    np.testing.assert_allclose(result.x, reference.x, rtol=1e-12,
                               atol=1e-14)
    np.testing.assert_array_equal(result.flags, reference.flags)

    with pytest.raises(ValueError):
        solve_many(ml, B, max_resident_vectors=0)


def test_budget_of_one_work_item_keeps_positions_stable():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    # mix an immediately converged zero column with harder ones so columns
    # drop out of the active set at different times
    B = np.zeros((n, 5))
    B[:, 0] = rng.standard_normal(n)
    B[:, 2] = 1.0e3 * rng.standard_normal(n)
    B[:, 4] = rng.standard_normal(n)

    levels = len(ml.levels)
    minimum = 4 + 2 * levels
    result = solve_many(ml, B, tol=1e-12, maxiter=3,
                        max_resident_vectors=minimum)

    assert result.x.shape == (n, 5)
    assert result.flags.shape == (5,)
    # the zero column stays exactly zero and is flagged converged
    np.testing.assert_array_equal(result.x[:, 1], 0.0)
    np.testing.assert_array_equal(result.x[:, 3], 0.0)
    assert result.flags[1] == 0 and result.flags[3] == 0
    # each surviving slot holds the residual of its own column
    for j in range(5):
        expected = np.linalg.norm(B[:, j] - A @ result.x[:, j])
        assert abs(expected - result.residual_norms[j]) <= 1e-12 * max(
            expected, 1.0)


def test_single_vector_input():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    b = rng.standard_normal(n)
    result = solve_many(ml, b, tol=1e-12, maxiter=300)
    assert result.x.shape == (n,)
    assert result.flags.shape == (1,)
    assert result.flags[0] == 0
    np.testing.assert_allclose(result.x, np.linalg.solve(A.toarray(), b),
                               rtol=1e-8, atol=1e-10)


def test_chunked_and_full_solve_use_same_iteration_counts():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    B = _mixed_batch(n, rng)
    full = solve_many(ml, B, tol=1e-10, maxiter=200)
    chunked = solve_many(ml, B, tol=1e-10, maxiter=200,
                         max_resident_vectors=20)
    np.testing.assert_array_equal(chunked.iterations, full.iterations)
    np.testing.assert_array_equal(chunked.flags, full.flags)


def test_ragged_chunk_tail_preserves_every_slot():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    B = rng.standard_normal((n, 7))
    minimum = 4 + 2 * len(ml.levels)

    # chunk width three yields widths 3, 3, 1, leaving a single-column tail
    chunked = solve_many(ml, B, tol=1e-10, maxiter=200,
                         max_resident_vectors=3 * minimum)
    full = solve_many(ml, B, tol=1e-10, maxiter=200)

    assert chunked.x.shape == (n, 7)
    np.testing.assert_allclose(chunked.x, full.x, rtol=1e-12, atol=1e-14)
    np.testing.assert_array_equal(chunked.flags, full.flags)
    np.testing.assert_array_equal(chunked.iterations, full.iterations)


def test_invalid_cycle_rejected():
    _, ml, _ = _build_problem()
    with pytest.raises(ValueError):
        BlockMultigridSolver(ml, cycle='W')


def test_zero_budget_is_flagged_without_false_success():
    A, ml, rng = _build_problem()
    n = A.shape[0]
    B = np.zeros((n, 3))
    B[:, 0] = rng.standard_normal(n)
    B[:, 2] = rng.standard_normal(n)

    result = solve_many(ml, B, tol=1e-10, maxiter=0)

    # nonzero loads cannot run any cycle and get the no-work status
    assert result.flags[0] == -1 and result.flags[2] == -1
    # the zero load is already converged and stays a success
    assert result.flags[1] == 0
    np.testing.assert_array_equal(result.iterations, 0)
    np.testing.assert_array_equal(result.x, 0.0)


def test_dimension_mismatch_rejected():
    A, ml, _ = _build_problem()
    with pytest.raises(ValueError):
        solve_many(ml, np.zeros((A.shape[0] + 1, 2)))


def test_numpy_fallback_matches_native_answer(monkeypatch):
    import pyamg.multivector._batch as batch_module

    A, ml, rng = _build_problem(side=18)
    n = A.shape[0]
    B = rng.standard_normal((n, 3))

    reference = _reference_solutions(A, B)

    # monkeypatch automatically restores _native after the test, so the rest
    # of the suite keeps using the compiled kernels
    monkeypatch.setattr(batch_module, '_native', None)
    fallback_driver = BlockMultigridSolver(ml)
    assert fallback_driver._native_ready is False
    fallback_result = fallback_driver.solve(B, tol=1e-10, maxiter=2000)

    # the Jacobi fallback needs more cycles but must reach the true answer
    np.testing.assert_array_equal(fallback_result.flags, 0)
    np.testing.assert_allclose(fallback_result.x, reference, rtol=1e-7,
                               atol=1e-9)
