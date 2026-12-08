"""Budgeted directional reduction-based AMG hierarchy for thin channels.

Standard lAIR builds its restriction sparsity pattern by expanding strong
neighborhoods by graph distance (``degree=1`` or ``degree=2``).  On a long
channel that turns into a reverse leg, the corner cells couple to both the
upstream and downstream legs.  The neighborhood expansion then grows across
the bend, so restriction fill can climb faster than the channel length.

This construction keeps the directional transport behavior of AIR -- it uses
the production strength measure, Ruge-Stueben C/F splitting and the native
local approximate ideal restriction kernel -- while imposing a hard per-row
neighbor budget.  Every restriction row is truncated to the ``row_budget``
strongest off-diagonal neighbors *after* the local least-squares fit, which
bounds total near-neighbor storage to ``O(N)`` for a fixed budget without
changing the directional character of the weights.
"""

import enum

import numpy as np
from scipy.sparse import csr_array

from ..classical.interpolate import local_air, one_point_interpolation
from ..classical.split import RS
from ..multilevel import MultilevelSolver
from ..relaxation.smoothing import change_smoothers
from ..strength import classical_strength_of_connection

try:
    from ..amg_core import (budgeted_restriction_pass1,
                            budgeted_restriction_pass2)
    _HAS_NATIVE_BUDGET = True
except ImportError:  # pragma: no cover - exercised only without the extension
    _HAS_NATIVE_BUDGET = False

__all__ = ['SetupStatus', 'BudgetedSetup', 'budgeted_air_hierarchy',
           'directional_restriction', 'directional_transfer_budget',
           'truncate_restriction_rows']


class SetupStatus(enum.IntEnum):
    """Outcome of a budgeted hierarchy construction.

    Attributes
    ----------
    OK
        The full hierarchy was built and every level fit within the requested
        transfer budget.
    BUDGET_EXHAUSTED
        The cumulative transfer budget was consumed before coarsening reached
        ``max_coarse``.  The returned hierarchy is still usable, but coarsening
        stopped early.
    UNCOARSENABLE
        The input admits no valid coarse layer, for example an empty operator,
        a degenerate all-C/all-F split, or a non-finite coarse operator.

    """

    OK = 0
    BUDGET_EXHAUSTED = 1
    UNCOARSENABLE = 2


class BudgetedSetup:
    """Result bundle returned by :func:`budgeted_air_hierarchy`.

    Attributes
    ----------
    status : SetupStatus
        Coarsening outcome.
    levels : list
        List of :class:`MultilevelSolver.Level` objects.  Empty when the input
        is uncoarsenable.
    transfer_nnz : int
        Total nonzeros across every restriction and prolongation operator
        actually allocated.
    budget_limit : int
        Hard cap on cumulative transfer nonzeros.
    truncated_rows : int
        Number of restriction rows that hit the per-row neighbor budget.

    """

    def __init__(self, status, levels, transfer_nnz=0, budget_limit=0,
                 truncated_rows=0):
        self.status = SetupStatus(status)
        self.levels = levels
        self.transfer_nnz = int(transfer_nnz)
        self.budget_limit = int(budget_limit)
        self.truncated_rows = int(truncated_rows)

    @property
    def within_budget(self):
        """Whether the hierarchy fit inside the requested transfer budget."""
        return self.status != SetupStatus.BUDGET_EXHAUSTED \
            and self.transfer_nnz <= self.budget_limit

    def as_solver(self, presmoother=None,
                  postsmoother=('fc_jacobi', {'omega': 1.0, 'iterations': 1,
                                              'withrho': False,
                                              'f_iterations': 2,
                                              'c_iterations': 1})):
        """Wrap the levels in a :class:`MultilevelSolver`.

        Raises
        ------
        ValueError
            If the setup did not produce any level.

        """
        if not self.levels:
            raise ValueError('no hierarchy was built for this input')
        ml = MultilevelSolver(self.levels)
        change_smoothers(ml, presmoother, postsmoother)
        return ml


def truncate_restriction_rows(R, row_budget, c_points=None):
    """Cap every restriction row at its strongest ``row_budget`` neighbors.

    The row's self entry (the column matching ``c_points[row]``) is always
    retained.  Remaining entries are ordered by descending magnitude and the
    row is shortened to at most ``row_budget + 1`` nonzeros.  Columns within
    each retained row are kept sorted so the result stays a valid CSR matrix.

    Parameters
    ----------
    R : csr_array
        Restriction operator produced by a directional AIR construction.
    row_budget : int
        Maximum off-diagonal nonzeros permitted in a restriction row.
    c_points : ndarray, optional
        Fine-grid column of the self entry for each row.  Required for a
        rectangular restriction; defaults to the diagonal for square inputs.

    Returns
    -------
    R_trunc : csr_array
        Restriction operator with bounded row width.
    truncated : int
        Number of rows that were shortened.

    """
    R = R.tocsr()
    row_budget = max(int(row_budget), 0)
    if _HAS_NATIVE_BUDGET:
        return _truncate_native(R, row_budget, c_points)
    return _truncate_python(R, row_budget, c_points)


def _truncate_native(R, row_budget, c_points=None):
    """Restriction truncation backed by the ASan-clean native kernel."""
    if c_points is None:
        # Fall back to the diagonal convention for a square restriction.
        if R.shape[0] == R.shape[1]:
            c_points = np.arange(R.shape[0], dtype=R.indptr.dtype)
        else:
            raise ValueError('rectangular restriction requires C-point map')
    c_points = np.asarray(c_points, dtype=R.indptr.dtype)
    row_ptr_out = np.empty(R.shape[0] + 1, dtype=R.indptr.dtype)
    status = budgeted_restriction_pass1(row_ptr_out, R.indptr, R.indices,
                                        c_points, row_budget)
    if status != 0:
        raise ValueError('native restriction pass1 rejected the CSR layout')
    nnz = int(row_ptr_out[-1])
    col_idx = np.empty(nnz, dtype=R.indices.dtype)
    data = np.empty(nnz, dtype=R.data.dtype)
    truncated = budgeted_restriction_pass2(row_ptr_out, col_idx, data,
                                           R.indptr, R.indices, R.data,
                                           c_points, row_budget)
    R_trunc = csr_array((data, col_idx, row_ptr_out), shape=R.shape)
    return R_trunc, int(truncated)


def _truncate_python(R, row_budget, c_points=None):
    """Pure-Python fallback used when the native extension is unavailable."""
    if c_points is None:
        if R.shape[0] == R.shape[1]:
            c_points = np.arange(R.shape[0], dtype=R.indptr.dtype)
        else:
            raise ValueError('rectangular restriction requires C-point map')
    row_ptr = [0]
    col_idx = []
    data = []
    truncated = 0
    for row in range(R.shape[0]):
        start, end = R.indptr[row], R.indptr[row + 1]
        cols = R.indices[start:end]
        vals = R.data[start:end]
        self_col = int(c_points[row])
        self_mask = cols == self_col
        off_cols = cols[~self_mask]
        off_vals = vals[~self_mask]
        self_cols = cols[self_mask]
        self_vals = vals[self_mask]
        if off_cols.size > row_budget:
            order = np.argsort(-np.abs(off_vals), kind='stable')
            off_cols = off_cols[order][:row_budget]
            off_vals = off_vals[order][:row_budget]
            truncated += 1
        cols = np.concatenate((self_cols, off_cols))
        vals = np.concatenate((self_vals, off_vals))
        order = np.argsort(cols, kind='stable')
        cols = cols[order]
        vals = vals[order]
        col_idx.extend(cols.tolist())
        data.extend(vals.tolist())
        row_ptr.append(len(col_idx))
    R_trunc = csr_array((np.asarray(data, dtype=R.dtype),
                         np.asarray(col_idx, dtype=R.indptr.dtype),
                         np.asarray(row_ptr, dtype=R.indptr.dtype)),
                        shape=R.shape)
    return R_trunc, truncated


def directional_transfer_budget(A, splitting, row_budget, theta=0.05,
                                degree=1):
    """Count the truncated sparsity pattern of a directional restriction.

    This is a cheap structural preview used to enforce the cumulative
    transfer budget before allocating the restriction weights.

    Parameters
    ----------
    A : csr_array
        Operator on the current level.
    splitting : ndarray
        C/F splitting, ``1`` for C-points.
    row_budget : int
        Maximum off-diagonal entries per restriction row.
    theta : float
        Strength tolerance used by the local AIR construction.
    degree : int
        Neighborhood expansion degree used by the local AIR construction.

    Returns
    -------
    int
        Number of restriction nonzeros after truncation and the underlying
        restriction operator, so callers can truncate it without rebuilding.

    """
    R = local_air(A, splitting, theta=theta, degree=degree)
    total = 0
    for row in range(R.shape[0]):
        width = R.indptr[row + 1] - R.indptr[row]
        total += int(min(width, row_budget + 1))
    return int(total), R


def directional_restriction(A, splitting, row_budget, theta=0.05, degree=1,
                            c_points=None):
    """Build a budgeted directional restriction operator.

    The native local AIR kernel supplies the directional weights; a
    deterministic magnitude truncation then enforces the per-row neighbor
    budget.

    Parameters
    ----------
    A : csr_array
        Current level operator.
    splitting : ndarray
        C/F splitting (``1`` marks C-points).
    row_budget : int
        Maximum strong off-diagonal neighbors retained in each row.
    theta : float
        Relative strength tolerance.
    degree : int
        Neighborhood expansion degree (1 or 2).
    c_points : ndarray, optional
        Fine-grid column of each restriction row's self entry.  Computed from
        ``splitting`` when not supplied.

    Returns
    -------
    R : csr_array
        Restriction operator with bounded row width.
    truncated : int
        Number of rows that were truncated.

    """
    R = local_air(A, splitting, theta=theta, degree=degree)
    if c_points is None:
        c_points = np.flatnonzero(splitting == 1).astype(A.indptr.dtype)
    c_points = np.asarray(c_points, dtype=A.indptr.dtype)
    if _HAS_NATIVE_BUDGET:
        return _truncate_native(R, row_budget, c_points)
    return _truncate_python(R, row_budget, c_points)


def _coarsening_split(A, strength_theta):
    """Compute a Ruge-Stueben C/F split with the production strength measure."""
    C = classical_strength_of_connection(A, theta=strength_theta, norm='min')
    splitting = RS(C, second_pass=True)
    return splitting, C


def budgeted_air_hierarchy(A, row_budget=6, transfer_budget=None,
                          max_levels=20, max_coarse=20, theta=0.05,
                          strength_theta=0.3, degree=1):
    """Construct a multilevel hierarchy with bounded transfer storage.

    Parameters
    ----------
    A : csr_array
        Finest-level nonsymmetric operator.
    row_budget : int, default 6
        Maximum strong off-diagonal neighbors in a restriction row.
    transfer_budget : int, optional
        Hard cap on the cumulative number of transfer (R and P) nonzeros.
        Defaults to ``8 * A.nnz``, comfortably above the linear near-neighbor
        requirement of a channel discretization.
    max_levels : int, default 20
        Maximum number of levels.
    max_coarse : int, default 20
        Stop coarsening once a level has at most this many unknowns.
    theta : float, default 0.05
        Strength tolerance of the local AIR restriction.
    strength_theta : float, default 0.3
        Strength tolerance of the C/F splitting strength measure.
    degree : int, default 1
        Neighborhood expansion degree of the local AIR restriction.

    Returns
    -------
    BudgetedSetup

    """
    if not hasattr(A, 'indptr'):
        A = csr_array(A)
    A = A.tocsr().astype(float)
    if A.shape[0] == 0 or A.shape[0] != A.shape[1]:
        return BudgetedSetup(SetupStatus.UNCOARSENABLE, [])
    if not np.isfinite(A.data).all():
        return BudgetedSetup(SetupStatus.UNCOARSENABLE, [])
    if transfer_budget is None:
        transfer_budget = 8 * A.nnz

    levels = [MultilevelSolver.Level()]
    levels[0].A = A
    transfer_nnz = 0
    truncated_rows = 0
    current = A

    while len(levels) < max_levels and current.shape[0] > max_coarse:
        splitting, C = _coarsening_split(current, strength_theta)
        c_count = int(np.count_nonzero(splitting == 1))
        if c_count == 0 or c_count == current.shape[0]:
            return BudgetedSetup(SetupStatus.UNCOARSENABLE, levels,
                                 transfer_nnz, transfer_budget, truncated_rows)

        r_count, restriction = directional_transfer_budget(
            current, splitting, row_budget, theta, degree)
        # P carries one nonzero per fine row in one-point interpolation.
        level_cost = r_count + current.shape[0]
        if transfer_nnz + level_cost > transfer_budget:
            return BudgetedSetup(SetupStatus.BUDGET_EXHAUSTED, levels,
                                 transfer_nnz, transfer_budget, truncated_rows)

        c_points = np.flatnonzero(splitting == 1).astype(current.indptr.dtype)
        if _HAS_NATIVE_BUDGET:
            R, truncated = _truncate_native(restriction, row_budget,
                                            c_points)
        else:
            R, truncated = _truncate_python(restriction, row_budget,
                                            c_points)
        P = one_point_interpolation(current, C, splitting)
        coarse = (R @ current @ P).tocsr()
        coarse.eliminate_zeros()
        if coarse.shape[0] < 2 or coarse.nnz == 0 or \
                not np.isfinite(coarse.data).all():
            return BudgetedSetup(SetupStatus.UNCOARSENABLE, levels,
                                 transfer_nnz, transfer_budget, truncated_rows)

        levels[-1].splitting = splitting.astype(bool)
        levels[-1].R = R
        levels[-1].P = P
        transfer_nnz += R.nnz + P.nnz
        truncated_rows += truncated

        coarse_level = MultilevelSolver.Level()
        coarse_level.A = coarse
        levels.append(coarse_level)
        current = coarse

    return BudgetedSetup(SetupStatus.OK, levels, transfer_nnz,
                         transfer_budget, truncated_rows)
