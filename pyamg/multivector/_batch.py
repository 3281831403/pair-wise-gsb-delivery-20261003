"""Batched multigrid solves for many right-hand sides sharing one hierarchy.

The solver in this module drives a *block* (multi-column) V-cycle.  At every
level the sparse operators of the hierarchy are applied to a dense
``(n, k)`` array, so one sparse mat-vec product amortizes over ``k``
right-hand sides at once.  Each column keeps its own stopping state.

Two design constraints shape the implementation:

* The number of simultaneously resident length-``n`` vectors is bounded by
  the ``max_resident_vectors`` argument; the right-hand sides are therefore
  processed in independently sized chunks.
* No state from one call leaks into the next.  Nothing on the cached
  :class:`~pyamg.multilevel.MultilevelSolver` hierarchy is mutated, and every
  work array is local to a call.
"""

from dataclasses import dataclass

import numpy as np

from ..util import upcast

try:  # native acceleration is optional; the module must work without it
    from ..amg_core import multivector as _native
except ImportError:  # pragma: no cover - exercised only with stale binaries
    _native = None


@dataclass
class BatchResult:
    """Outcome of a batched solve, with one entry per input slot.

    Attributes
    ----------
    x : ndarray, shape (n, nrhs)
        Approximate solutions.  Column ``j`` corresponds to input column
        ``j`` regardless of convergence, chunking, or submission order.
    flags : ndarray of int, shape (nrhs,)
        Per-column halting status using the SciPy/PyAMG convention::

             0  converged to the requested tolerance
            >0  budget exhausted; value is the number of cycles run
            -1  budget allowed no cycles, so no work was performed
            <0  other numerical breakdown for that column
    iterations : ndarray of int, shape (nrhs,)
        Number of multigrid cycles actually performed on each column.
    residual_norms : ndarray, shape (nrhs,)
        Final absolute residual 2-norm ``||b - A x||`` for each column.
    """

    x: np.ndarray
    flags: np.ndarray
    iterations: np.ndarray
    residual_norms: np.ndarray

    @property
    def converged(self):
        """Boolean mask of columns that reached the tolerance."""
        return self.flags == 0


def _column_residual_norms(residual):
    """Return the 2-norm of every column of ``residual``."""
    if _native is not None and residual.dtype in (np.float32, np.float64) \
            and residual.flags.f_contiguous:
        n_row, n_col = residual.shape
        norms = np.empty(n_col, dtype=residual.dtype)
        _native.column_norms_2d(residual, n_row, n_col, norms)
        return norms
    return np.linalg.norm(residual, axis=0)


class _BlockCoarseSolver:
    """Apply one cached coarse inverse to every active column at once."""

    def __init__(self, A):
        self._A = A
        self._pinv = None

    def __call__(self, coarse_b):
        if self._pinv is None:
            # factorize once; reuse for every chunk and every column
            self._pinv = np.linalg.pinv(self._A.toarray())
        return self._pinv @ coarse_b


class BlockMultigridSolver:
    """Reusable batched driver built on top of a multigrid hierarchy.

    Parameters
    ----------
    ml : MultilevelSolver
        An already built AMG hierarchy.  Only its (read-only) operators and
        transfer matrices are used, so the same object can drive many calls.
    cycle : {'V'}, default 'V'
        Multigrid cycle type.  Only V-cycles are supported in block mode.
    presmooth_iterations, postsmooth_iterations : int, default 1
        Number of block Gauss-Seidel smoothing sweeps before and after the
        coarse correction on every level.
    """

    def __init__(self, ml, cycle='V', presmooth_iterations=1,
                 postsmooth_iterations=1):
        if str(cycle).upper() != 'V':
            raise ValueError("only V-cycles are supported for batched solves")
        self.ml = ml
        self.cycle = 'V'
        self.presmooth_iterations = int(presmooth_iterations)
        self.postsmooth_iterations = int(postsmooth_iterations)
        self._coarse = _BlockCoarseSolver(ml.levels[-1].A)
        self._native_ready = _native is not None
        self._csr = [level.A.tocsr() for level in ml.levels]

    def _smooth(self, level_index, A, x, b, iterations, active):
        """Block Gauss-Seidel sweeps over the active columns in-place."""
        if iterations <= 0 or active.size == 0:
            return
        if (self._native_ready and x.dtype in (np.float32, np.float64)
                and x.flags.f_contiguous and b.flags.f_contiguous):
            csr = self._csr[level_index]
            active_idx = active.astype(csr.indptr.dtype, copy=False)
            for _ in range(iterations):
                # symmetric sweep: forward then backward, matching a typical
                # AMG presmoother/postsmoother pair
                _native.block_gauss_seidel(
                    csr.shape[0], csr.indptr, csr.indices, csr.data,
                    x, b, active_idx, x.shape[1], 0)
                _native.block_gauss_seidel(
                    csr.shape[0], csr.indptr, csr.indices, csr.data,
                    x, b, active_idx, x.shape[1], 1)
            return
        self._smooth_numpy(A, x, b, iterations, active)

    @staticmethod
    def _smooth_numpy(A, x, b, iterations, active):
        """Vectorized Jacobi fallback used when the native module is absent."""
        diag = A.diagonal().astype(x.dtype, copy=True)
        diag[diag == 0.0] = 1.0
        for _ in range(iterations):
            x[:, active] += ((b - A @ x) / diag[:, None])[:, active]

    def _cycle(self, level_index, x, b, active):
        """Run one block V-cycle on the active columns in-place."""
        levels = self.ml.levels
        level = levels[level_index]
        A = level.A

        self._smooth(level_index, A, x, b,
                     self.presmooth_iterations, active)

        # Sparse transfers may hand back C-ordered arrays; the native block
        # kernels index these buffers as column major, so force Fortran order
        # at every level rather than relying on inherited layout.
        residual = np.asfortranarray(b - A @ x)
        coarse_b = np.asfortranarray(level.R @ residual)
        coarse_x = np.zeros_like(coarse_b, order='F')

        if level_index == len(levels) - 2:
            coarse_x[:, active] = self._coarse(coarse_b[:, active])
        else:
            self._cycle(level_index + 1, coarse_x, coarse_b, active)

        x += np.asfortranarray(level.P @ coarse_x)
        self._smooth(level_index, A, x, b,
                     self.postsmooth_iterations, active)

    def solve_chunk(self, b, x0=None, tol=1e-8, maxiter=100):
        """Solve one chunk of right-hand sides.

        Parameters
        ----------
        b : ndarray, shape (n, k)
            Right-hand sides for this chunk.
        x0 : ndarray, shape (n, k), optional
            Per-column initial guesses.  Columns left at their default of
            zero start from the origin.
        tol : float
            Relative residual tolerance ``||r|| < tol * ||b||``.  A zero
            right-hand side uses an absolute tolerance (``||b||`` is
            replaced by one).
        maxiter : int
            Maximum number of V-cycles for every column in the chunk.

        Returns
        -------
        BatchResult
            Results for the ``k`` columns of this chunk only.
        """
        b = np.asarray(b)
        if b.ndim == 1:
            b = b[:, None]
        if b.ndim != 2:
            raise ValueError('b must be a 1-D vector or a 2-D array of '
                             'right-hand sides')

        n, k = b.shape
        if n != self.ml.levels[0].A.shape[0]:
            raise ValueError(
                'b has a different number of rows than the hierarchy '
                'operator')

        dtype = upcast(b.dtype, self.ml.levels[0].A.dtype)
        b = np.array(b, dtype=dtype, order='F', copy=True)

        if x0 is None:
            x = np.zeros((n, k), dtype=dtype, order='F')
        else:
            x0 = np.asarray(x0)
            if x0.shape != b.shape:
                raise ValueError('x0 must have the same shape as b')
            x = np.array(x0, dtype=dtype, order='F', copy=True)

        A = self.ml.levels[0].A

        flags = np.empty(k, dtype=np.int64)
        iterations = np.zeros(k, dtype=np.int64)

        norm_b = _column_residual_norms(b)
        scale = np.where(norm_b == 0.0, 1.0, norm_b)
        thresholds = tol * scale

        residual_norms = self._residual_norms(A, x, b, np.arange(k))
        active = np.flatnonzero(residual_norms >= thresholds)
        # columns already at the answer (e.g. an exactly balanced zero load)
        flags[residual_norms < thresholds] = 0
        # any column still active before the first cycle has not converged;
        # if the budget allows no cycles it must report that failure rather
        # than a spurious success
        if maxiter < 1:
            # no cycle can be run; use a distinct non-success status so a
            # zero-budget result is never confused with convergence
            flags[active] = -1
            return BatchResult(x=x, flags=flags, iterations=iterations,
                               residual_norms=residual_norms)

        cycles = 0
        while active.size > 0 and cycles < maxiter:
            self._cycle(0, x, b, active)
            cycles += 1

            active_norms = self._residual_norms(A, x, b, active)
            iterations[active] = cycles

            converged_active = active[active_norms[active]
                                       < thresholds[active]]
            flags[converged_active] = 0
            active = np.setdiff1d(active, converged_active,
                                  assume_unique=True)

        if active.size > 0:
            # anything still active has spent its whole budget; report the
            # iteration count it actually reached
            flags[active] = cycles

        # final, full-width norm reflects every column's last iterate
        residual_norms = self._residual_norms(A, x, b, np.arange(k))

        return BatchResult(x=x, flags=flags, iterations=iterations,
                           residual_norms=residual_norms)

    def _residual_norms(self, A, x, b, active):
        """Per-column residual norms, using the native kernel when available."""
        norms = np.empty(x.shape[1], dtype=np.float64)
        if (self._native_ready and x.dtype in (np.float32, np.float64)
                and x.flags.f_contiguous and b.flags.f_contiguous):
            csr = self._csr[0]
            work = np.empty(x.shape[1], dtype=x.dtype)
            active_idx = active.astype(csr.indptr.dtype, copy=False)
            _native.block_residual_norms(
                csr.shape[0], csr.indptr, csr.indices, csr.data,
                x, b, active_idx, x.shape[1], work)
            norms[:] = work
            return norms
        residual = b - A @ x
        norms[:] = np.linalg.norm(residual, axis=0)
        return norms

    def solve(self, b, x0=None, tol=1e-8, maxiter=100,
              max_resident_vectors=None):
        """Solve a full batch, splitting it into memory-bounded chunks.

        Parameters
        ----------
        b : ndarray, shape (n,) or (n, nrhs)
            One right-hand side per column.
        x0 : ndarray, same shape as b, optional
            Per-column initial guesses.
        tol : float
            Relative residual tolerance.
        maxiter : int
            Maximum number of V-cycles per column.
        max_resident_vectors : int, optional
            Upper bound on the number of length-``n`` vectors held in core
            at once.  ``None`` processes every column in a single chunk.
            Values smaller than the few scratch vectors required by one
            column are clamped up to that minimum.

        Returns
        -------
        BatchResult
            Results reassembled in the original input order.
        """
        b = np.asarray(b)
        one_d = b.ndim == 1
        if one_d:
            b = b[:, None]
        if b.ndim != 2:
            raise ValueError('b must be a 1-D vector or a 2-D array of '
                             'right-hand sides')

        n, nrhs = b.shape

        if x0 is not None:
            x0 = np.asarray(x0)
            if one_d:
                x0 = x0[:, None]

        # one column needs solution + rhs + residual and a handful of
        # level-sized scratch arrays; reserve that minimum footprint
        min_vectors = 4 + 2 * len(self.ml.levels)
        if max_resident_vectors is None:
            chunk_size = nrhs
        else:
            if max_resident_vectors < 1:
                raise ValueError('max_resident_vectors must be positive')
            chunk_size = max(1, int(max_resident_vectors) // min_vectors)

        dtype = upcast(b.dtype, self.ml.levels[0].A.dtype)
        x_all = np.zeros((n, nrhs), dtype=dtype, order='F')
        flags_all = np.empty(nrhs, dtype=np.int64)
        iter_all = np.zeros(nrhs, dtype=np.int64)
        norm_all = np.empty(nrhs, dtype=np.float64)

        for start in range(0, nrhs, chunk_size):
            stop = min(start + chunk_size, nrhs)
            b_chunk = b[:, start:stop]
            x0_chunk = None if x0 is None else x0[:, start:stop]
            result = self.solve_chunk(b_chunk, x0=x0_chunk, tol=tol,
                                      maxiter=maxiter)
            x_all[:, start:stop] = result.x
            flags_all[start:stop] = result.flags
            iter_all[start:stop] = result.iterations
            norm_all[start:stop] = result.residual_norms

        if one_d:
            x_all = x_all[:, 0]

        return BatchResult(x=x_all, flags=flags_all, iterations=iter_all,
                           residual_norms=norm_all)


def solve_many(ml, b, x0=None, tol=1e-8, maxiter=100, cycle='V',
               max_resident_vectors=None, presmooth_iterations=1,
               postsmooth_iterations=1):
    """Solve many right-hand sides while reusing one multigrid hierarchy.

    This is a convenience wrapper around :class:`BlockMultigridSolver` for
    callers that do not need to keep the driver object around.

    Parameters
    ----------
    ml : MultilevelSolver
        Pre-built hierarchy shared by every column.
    b : ndarray, shape (n,) or (n, nrhs)
        Right-hand sides, one per column.
    x0 : ndarray, same shape as b, optional
        Per-column initial guesses.
    tol : float
        Relative residual tolerance.
    maxiter : int
        Maximum number of V-cycles per column.
    cycle : {'V'}
        Cycle type.
    max_resident_vectors : int, optional
        Bound on simultaneously resident length-``n`` vectors.
    presmooth_iterations, postsmooth_iterations : int
        Block Gauss-Seidel smoothing sweeps per level.

    Returns
    -------
    BatchResult
    """
    driver = BlockMultigridSolver(
        ml, cycle=cycle,
        presmooth_iterations=presmooth_iterations,
        postsmooth_iterations=postsmooth_iterations)
    return driver.solve(b, x0=x0, tol=tol, maxiter=maxiter,
                        max_resident_vectors=max_resident_vectors)
