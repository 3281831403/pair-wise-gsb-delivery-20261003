"""Thin-channel grids and finite-volume convection-diffusion discretizations.

A channel grid is an embedded graph of cells in the integer lattice.  Each
cell carries a unit velocity vector that defines the local flow direction.
The steady linear convection-diffusion equation

    div(v u) - eps * laplacian(u) = q

is discretized with a first-order upwind scheme on the cell graph.  The
resulting matrix is nonsymmetric when advection dominates, which is the
regime where reduction-based AMG (AIR) is appropriate.

The grids generated here are intentionally narrow (a few cells across) and
long, matching the "thin channel" benchmark described in the module docs.
"""

from dataclasses import dataclass

import numpy as np
from scipy.sparse import csr_array

__all__ = ['ChannelGrid', 'ChannelProblem', 'straight_channel',
           'reverse_channel', 'bent_channel', 'discretize',
           'outflow_cells', 'face_flux', 'reference_solve']


@dataclass
class ChannelGrid:
    """A channel grid stored as a list of lattice cells with a velocity field.

    Parameters
    ----------
    cells : list[tuple[int, int]]
        Ordered list of ``(i, j)`` lattice coordinates.  The ordering defines
        the matrix row index of each cell.
    velocity : ndarray
        Array of shape ``(ncells, 2)`` with the ``(vi, vj)`` velocity at every
        cell.  Rows are unit direction scaled by the flow speed.
    spacing : float
        Uniform cell spacing ``h``.

    """

    cells: list
    velocity: np.ndarray
    spacing: float = 1.0

    @property
    def ncells(self):
        """Number of cells in the grid."""
        return len(self.cells)

    def index(self):
        """Return a mapping from lattice coordinate to row index."""
        return {cell: k for k, cell in enumerate(self.cells)}

    def cell_index(self, coord):
        """Return the row index of a lattice coordinate."""
        return self.index()[coord]


@dataclass
class ChannelProblem:
    """Discretized convection-diffusion problem on a channel grid.

    Attributes
    ----------
    A : csr_array
        Nonsymmetric sparse operator in CSR format.
    b : ndarray
        Right-hand side including inflow boundary contributions.
    grid : ChannelGrid
        Underlying grid.
    diffusion : float
        Diffusion coefficient ``eps``.
    inflow_value : float
        Upstream scalar value imposed on inflow boundary faces.

    """

    A: csr_array
    b: np.ndarray
    grid: ChannelGrid
    diffusion: float
    inflow_value: float


def _cells_straight(length, width):
    """Cells of a straight horizontal channel, flow along ``+i``."""
    return [(i, j) for i in range(length) for j in range(width)]


def straight_channel(length, width, speed=1.0, spacing=1.0):
    """Build a straight channel whose flow points along ``+i``.

    Parameters
    ----------
    length : int
        Number of cells in the flow direction.
    width : int
        Number of cells across the channel.
    speed : float, default 1.0
        Magnitude of the advection velocity.
    spacing : float, default 1.0
        Uniform lattice spacing.

    Returns
    -------
    ChannelGrid

    """
    if min(length, width) < 1:
        raise ValueError('length and width must be positive')
    cells = _cells_straight(length, width)
    velocity = np.zeros((len(cells), 2), dtype=float)
    velocity[:, 0] = speed
    return ChannelGrid(cells=cells, velocity=velocity, spacing=spacing)


def reverse_channel(length, width, speed=1.0, spacing=1.0):
    """Build a straight channel whose flow points along ``-i``.

    The geometry is identical to :func:`straight_channel`; only the velocity
    field is reversed.  This exercises the solver when advection runs against
    the natural matrix ordering.

    """
    grid = straight_channel(length, width, speed=speed, spacing=spacing)
    grid.velocity[:, 0] = -speed
    return grid


def bent_channel(length, width, speed=1.0, spacing=1.0):
    """Build an L-shaped channel with a 90-degree corner and a return leg.

    The horizontal leg occupies ``i = 0 .. length-1``, ``j = 0 .. width-1``
    with flow along ``+i``.  At the corner (the last ``width`` columns) the
    flow turns into a second narrow leg occupying
    ``i = length-width .. length-1``, ``j = width .. 2*width-1`` with flow
    along ``+j``.  A probe is naturally placed just upstream of the corner.

    Parameters
    ----------
    length : int
        Number of cells along the horizontal leg.  Must exceed ``width``.
    width : int
        Number of cells across each leg.

    Returns
    -------
    ChannelGrid

    """
    if length <= width:
        raise ValueError('length must exceed width for a well-defined corner')
    cells = _cells_straight(length, width)
    for i in range(length - width, length):
        for j in range(width, 2 * width):
            cells.append((i, j))

    velocity = np.zeros((len(cells), 2), dtype=float)
    index = {cell: k for k, cell in enumerate(cells)}
    corner_start = length - width
    for (i, j), k in index.items():
        if j < width and i < corner_start:
            velocity[k] = (speed, 0.0)
        elif j >= width:
            velocity[k] = (0.0, speed)
        else:
            # corner block: split the turn smoothly across both directions
            velocity[k] = (speed, speed)
    return ChannelGrid(cells=cells, velocity=velocity, spacing=spacing)


_FACE_OFFSETS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def discretize(grid, diffusion=1e-2, source=0.0, inflow_value=1.0):
    """Upwind finite-volume discretization of the convection-diffusion problem.

    Each interior face contributes a centered diffusion flux
    ``-eps/h (u_n - u_k)`` and an upwind advection flux.  Boundary faces use a
    zero diffusion gradient (Neumann), so diffusion contributes nothing on the
    boundary; the advection term injects ``inflow_value`` on inflow faces and
    keeps the outgoing state on the diagonal at outflow faces.  In the
    pure-advection limit every cell therefore retains the inflow value up to
    the source term, giving a well-defined, nonzero outlet flux.

    Parameters
    ----------
    grid : ChannelGrid
        Grid with a velocity field.
    diffusion : float, default 1e-2
        Scalar diffusion coefficient ``eps``.
    source : float or ndarray, default 0.0
        Volumetric source term ``q``.
    inflow_value : float, default 1.0
        Scalar value imposed at upwind boundary faces.

    Returns
    -------
    ChannelProblem

    """
    if diffusion < 0:
        raise ValueError('diffusion must be non-negative')
    n = grid.ncells
    index = grid.index()
    h = grid.spacing

    rows = []
    cols = []
    vals = []
    rhs = np.zeros(n, dtype=float)
    if np.isscalar(source):
        source = np.full(n, float(source))
    else:
        source = np.asarray(source, dtype=float)
        if source.shape != (n,):
            raise ValueError('source vector has the wrong shape')
    rhs += source * h

    for k, (i, j) in enumerate(grid.cells):
        vi, vj = grid.velocity[k]
        diag = 0.0
        for di, dj in _FACE_OFFSETS:
            neighbor = (i + di, j + dj)
            normal_velocity = vi * di + vj * dj
            if neighbor in index:
                col = index[neighbor]
                diffusion_coeff = diffusion / h
                if normal_velocity < 0.0:
                    # neighbor is the upwind donor: diffusion plus advection
                    off = -(diffusion_coeff - normal_velocity / h)
                else:
                    # downstream neighbor: centered diffusion coupling only
                    off = -diffusion_coeff
                rows.append(k)
                cols.append(col)
                vals.append(off)
                diag -= off
            else:
                # Boundary face. Diffusion uses a zero gradient, so it adds
                # nothing; only the advection term needs a boundary value.
                if normal_velocity < 0.0:
                    # inflow face: upwind value is the prescribed boundary
                    inflow = -normal_velocity / h
                    diag += inflow
                    rhs[k] += inflow * inflow_value
                elif normal_velocity > 0.0:
                    # outflow face: outgoing state u_k stays on the diagonal
                    diag += normal_velocity / h
        rows.append(k)
        cols.append(k)
        vals.append(diag)

    A = csr_array((vals, (rows, cols)), shape=(n, n)).tocsr()
    A.sum_duplicates()
    return ChannelProblem(A=A, b=rhs, grid=grid, diffusion=diffusion,
                          inflow_value=inflow_value)


def outflow_cells(problem):
    """Return the indices of cells with an outward advection boundary face.

    These are the channel exit cells used to evaluate the outlet flux.
    """
    grid = problem.grid
    index = grid.index()
    outflow = []
    for k, (i, j) in enumerate(grid.cells):
        vi, vj = grid.velocity[k]
        for di, dj in _FACE_OFFSETS:
            normal_velocity = vi * di + vj * dj
            if (i + di, j + dj) not in index and normal_velocity > 0.0:
                outflow.append(k)
                break
    return np.asarray(sorted(set(outflow)), dtype=np.int64)


def face_flux(problem, u):
    """Compute the total convective flux leaving the outlet.

    The flux is summed over the outward boundary faces of the outflow cells.
    The discretization imposes a zero diffusion gradient on every boundary
    face, so the outlet flux is the convective term ``v_n u_k``.
    """
    grid = problem.grid
    index = grid.index()
    total = 0.0
    for k in outflow_cells(problem):
        i, j = grid.cells[k]
        vi, vj = grid.velocity[k]
        for di, dj in _FACE_OFFSETS:
            neighbor = (i + di, j + dj)
            normal_velocity = vi * di + vj * dj
            if neighbor not in index and normal_velocity > 0.0:
                total += normal_velocity * u[k]
    return float(total)


def reference_solve(problem):
    """Double-precision sparse direct reference solution."""
    from scipy.sparse.linalg import splu
    lu = splu(problem.A.tocsc())
    return lu.solve(problem.b)
