"""Numpy-only driver for the AddressSanitizer native tests.

SciPy's bundled OpenBLAS uses its own allocator, which the Windows
AddressSanitizer runtime cannot own.  To keep the instrumented process free of
that interop conflict, this driver builds and solves the discrete system using
only numpy plus the raw (scipy-free) entry points of the native extension.
"""

import numpy as np


def rotated_tensor(theta, k_along, k_cross):
    """Build Q diag(k_along, k_cross) Q^T without a BLAS matmul.

    Kept as explicit scalar arithmetic so the AddressSanitizer harness never
    invokes numpy's bundled OpenBLAS, whose foreign allocator the Windows
    sanitizer runtime cannot own.
    """
    c, s = np.cos(theta), np.sin(theta)
    return np.array([
        [c * c * k_along + s * s * k_cross,
         c * s * (k_along - k_cross)],
        [c * s * (k_along - k_cross),
         s * s * k_along + c * c * k_cross],
    ])


def coo_to_csr(rows, cols, vals, ndof):
    """Convert flat COO triplets to a CSR representation using numpy only."""
    order = np.lexsort((cols, rows))
    rows, cols, vals = rows[order], cols[order], vals[order]
    indptr = np.zeros(ndof + 1, dtype=np.int64)
    np.add.at(indptr, rows + 1, 1)
    indptr = np.cumsum(indptr)
    return indptr, cols.astype(np.int64), vals


def apply_dirichlet_raw(indptr, indices, vals, b, fixed, prescribed):
    """Symmetric Dirichlet elimination on raw CSR arrays (numpy only)."""
    ndof = len(b)
    is_fixed = np.zeros(ndof, dtype=bool)
    is_fixed[fixed] = True
    value = np.zeros(ndof)
    value[fixed] = prescribed

    keep = np.ones(len(vals), dtype=bool)
    for p in range(len(vals)):
        r = _row_of(indptr, p)
        c = indices[p]
        if is_fixed[r] and not is_fixed[c]:
            b[c] -= vals[p] * value[r]
        if (is_fixed[r] or is_fixed[c]) and r != c:
            keep[p] = False
        elif is_fixed[r] and r == c:
            vals[p] = 1.0
    b[fixed] = prescribed
    indptr, indices, vals = _compress(indptr, indices, vals, keep, ndof)
    return indptr, indices, vals, b


def _row_of(indptr, pointer):
    return int(np.searchsorted(indptr, pointer, side="right") - 1)


def _compress(indptr, indices, vals, keep, ndof):
    new_indices = indices[keep]
    new_vals = vals[keep]
    counts = np.zeros(ndof + 1, dtype=np.int64)
    rows = np.repeat(np.arange(ndof), np.diff(indptr))
    np.add.at(counts, rows[keep] + 1, 1)
    new_indptr = np.cumsum(counts)
    order = np.lexsort((new_indices, rows[keep]))
    return new_indptr, new_indices[order], new_vals[order]


def build_and_solve(native, problem, fixed, prescribed, tol=1e-12,
                    maxiter=3000):
    rows, cols, vals = native.assemble_subtriangles_coo(
        problem.E, problem.V[problem.E], problem.element_tags,
        problem.K_host, problem.K_band, problem.V.shape[0])
    ndof = problem.V.shape[0]
    indptr, indices, csr_vals = coo_to_csr(rows, cols, vals, ndof)
    b = np.zeros(ndof)
    indptr, indices, csr_vals, b = apply_dirichlet_raw(
        indptr, indices, csr_vals, b, fixed, prescribed)
    x, info = native.pcg_solve_raw(indptr, indices, csr_vals, b, tol,
                                   maxiter)
    return x, info
