"""Degenerate channel samples used to validate bounded solver behavior.

Real channel networks can contain dead cells (no outgoing advection edge) and
locally degenerate discretization rows.  The helpers here mutate a well-posed
:class:`ChannelProblem` in controlled ways while keeping the operator
nonsingular, so the solver must return finite, bounded answers rather than
propagating NaNs or failing inside the local restriction solves.
"""

import numpy as np
from scipy.sparse import csr_array

from .grid import straight_channel, discretize

__all__ = ['make_sink_problem', 'make_degenerate_row_problem']


def _replace_row(A, row, columns, values):
    """Rebuild one CSR row with explicit columns and values."""
    A = A.tolil()
    for col in list(A.rows[row]):
        A[row, col] = 0
    for col, value in zip(columns, values, strict=True):
        A[row, col] = value
    return A.tocsr()


def make_sink_problem(length=24, width=2, sink_cell=None, diffusion=1e-2):
    """Create a channel with one cell that has no outgoing advection edge.

    The downstream advection coefficient of the sink row is removed and lumped
    onto the diagonal, preserving the row sum.  Diffusion couplings are kept so
    the operator remains nonsingular and the solution stays bounded.

    Parameters
    ----------
    length, width : int
        Channel dimensions.
    sink_cell : tuple[int, int], optional
        Lattice coordinate of the sink.  Defaults to the middle cell of the
        lower cross-section.
    diffusion : float
        Diffusion coefficient.

    Returns
    -------
    ChannelProblem

    """
    problem = discretize(straight_channel(length, width),
                         diffusion=diffusion)
    grid = problem.grid
    if sink_cell is None:
        sink_cell = (length // 2, 0)
    sink = grid.index()[sink_cell]
    A = problem.A.tocsr()

    start, end = A.indptr[sink], A.indptr[sink + 1]
    columns = A.indices[start:end].copy()
    values = A.data[start:end].copy()
    # Remove the downstream (+i) advection coupling if it is present.
    downstream = grid.index().get((sink_cell[0] + 1, sink_cell[1]))
    new_columns = []
    new_values = []
    lumped = 0.0
    for col, value in zip(columns, values, strict=True):
        if col == downstream and value < 0.0:
            lumped = -value
            continue
        new_columns.append(int(col))
        new_values.append(float(value))
    new_values = [v + lumped if c == sink else v
                  for c, v in zip(new_columns, new_values, strict=True)]
    problem.A = _replace_row(A, sink, new_columns, new_values)
    return problem


def make_degenerate_row_problem(length=24, width=2, bad_cell=None,
                                diffusion=1e-2):
    """Create a channel containing a locally degenerate row.

    The marked row is rebuilt with a single weak off-diagonal diffusion
    coupling and equal-magnitude entries, which is the degenerate edge case for
    relative strength measures.  A duplicated entry is inserted before
    ``sum_duplicates`` to mimic a malformed assembly path.  The diagonal is
    kept dominant so the operator stays nonsingular.

    Returns
    -------
    ChannelProblem

    """
    problem = discretize(straight_channel(length, width),
                         diffusion=diffusion)
    grid = problem.grid
    if bad_cell is None:
        bad_cell = (length // 3, 0)
    row = grid.index()[bad_cell]
    A = problem.A.tocsr()

    neighbor_coord = (bad_cell[0], min(bad_cell[1] + 1, width - 1))
    neighbor = grid.index()[neighbor_coord]
    weak = diffusion / grid.spacing
    # Duplicated weak entries are coalesced by sum_duplicates, exercising the
    # degenerate-row handling without changing the final operator sum.
    rows = [row, row, row, row]
    cols = [row, neighbor, neighbor, row]
    vals = [2.0 * weak + 1.0, -0.5 * weak, -0.5 * weak, 0.0]
    patch = csr_array((vals, (rows, cols)), shape=A.shape)
    A = (A + patch).tocsr()
    A.sum_duplicates()
    A.eliminate_zeros()
    problem.A = A
    return problem
