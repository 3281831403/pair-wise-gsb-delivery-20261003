"""Direct tests for the native block kernels.

These exercise short columns, inactive slots, and ragged active sets so the
address sanitizer build has meaningful bounds to check.
"""

import numpy as np
from scipy import sparse

from pyamg.amg_core import multivector as native


def _spd_csr(n, seed=0):
    rng = np.random.default_rng(seed)
    dense = rng.standard_normal((n, n))
    dense = dense @ dense.T + n * np.eye(n)
    return dense, sparse.csr_array(dense)


def test_native_available():
    assert native is not None


def test_block_gauss_seidel_matches_reference_with_ragged_active():
    n, k = 7, 5
    dense, csr = _spd_csr(n)
    rng = np.random.default_rng(1)
    b = np.asfortranarray(rng.standard_normal((n, k)))
    x = np.zeros((n, k), order='F')
    # ragged active set: deliberately non-contiguous and missing columns
    active = np.array([0, 2, 4], dtype=np.int32)

    for _ in range(25):
        native.block_gauss_seidel(csr.shape[0], csr.indptr, csr.indices,
                                  csr.data, x, b, active, k, 0)

    def reference_gs(rhs):
        guess = np.zeros(n)
        for _ in range(25):
            for i in range(n):
                guess[i] = (rhs[i] - dense[i, :i] @ guess[:i]
                            - dense[i, i + 1:] @ guess[i + 1:]) / dense[i, i]
        return guess

    for col in active:
        np.testing.assert_allclose(x[:, col], reference_gs(b[:, col]),
                                   rtol=1e-10, atol=1e-12)
    # inactive columns must remain untouched
    inactive = np.setdiff1d(np.arange(k), active)
    np.testing.assert_array_equal(x[:, inactive], 0.0)


def test_forward_and_backward_sweeps_run_on_short_columns():
    # a single active column inside a wider allocation stresses both the
    # leading-dimension indexing and the loop bounds under ASan
    n, k = 3, 4
    dense, csr = _spd_csr(n, seed=2)
    b = np.asfortranarray(np.ones((n, k)))
    x = np.zeros((n, k), order='F')
    active = np.array([3], dtype=np.int32)

    native.block_gauss_seidel(csr.shape[0], csr.indptr, csr.indices,
                              csr.data, x, b, active, k, 0)
    native.block_gauss_seidel(csr.shape[0], csr.indptr, csr.indices,
                              csr.data, x, b, active, k, 1)

    np.testing.assert_array_equal(x[:, :3], 0.0)
    assert np.count_nonzero(x[:, 3]) == n


def test_residual_norms_agree_with_numpy_and_skip_inactive():
    n, k = 6, 4
    dense, csr = _spd_csr(n, seed=3)
    rng = np.random.default_rng(4)
    x = np.asfortranarray(rng.standard_normal((n, k)))
    b = np.asfortranarray(rng.standard_normal((n, k)))
    active = np.array([1, 3], dtype=np.int32)

    norms = np.zeros(k, dtype=np.float64)
    work = np.zeros(k, dtype=np.float64)
    native.block_residual_norms(csr.shape[0], csr.indptr, csr.indices,
                                csr.data, x, b, active, k, work)
    norms[:] = work

    expected = np.linalg.norm(b - dense @ x, axis=0)
    np.testing.assert_allclose(norms[active], expected[active], rtol=1e-12)
    # untouched slots stay at their initialized value
    assert norms[0] == 0.0 and norms[2] == 0.0


def test_column_norms_2d():
    rng = np.random.default_rng(5)
    data = np.asfortranarray(rng.standard_normal((9, 3)))
    norms = np.empty(3)
    native.column_norms_2d(data, 9, 3, norms)
    np.testing.assert_allclose(norms, np.linalg.norm(data, axis=0),
                               rtol=1e-12)


def test_int64_index_dtype():
    n, k = 4, 2
    dense, csr32 = _spd_csr(n, seed=6)
    csr = csr32.copy()
    csr.indptr = csr.indptr.astype(np.int64)
    csr.indices = csr.indices.astype(np.int64)
    b = np.asfortranarray(np.ones((n, k)))
    x = np.zeros((n, k), order='F')
    active = np.array([0, 1], dtype=np.int64)
    native.block_gauss_seidel(csr.shape[0], csr.indptr, csr.indices,
                              csr.data, x, b, active, k, 0)
    assert np.isfinite(x).all()
