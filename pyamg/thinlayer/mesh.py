"""Structured triangular meshes, rotations, and material level-set helpers."""

import numpy as np


def rotation_matrix(theta):
    """Return the 2-D rotation matrix ``Q(theta)``."""
    c, s = np.cos(theta), np.sin(theta)
    return np.array([[c, -s], [s, c]], dtype=float)


def build_structured_mesh(nx, ny, box=(0.0, 1.0, 0.0, 1.0)):
    """Build a structured triangulation of a rectangle.

    The rectangle ``[x0, x1] x [y0, y1]`` is covered by ``nx x ny`` square
    cells, each split into two counter-clockwise triangles along the
    lower-left to upper-right diagonal.

    Node ordering matches :func:`pyamg.gallery.diffusion.diffusion_variable`:
    the node at logical index ``(ix, iy)`` has flat index ``ix*ny + iy`` so
    that ``y`` varies fastest.

    Parameters
    ----------
    nx, ny : int
        Number of cells in the x and y directions.
    box : tuple
        ``(x0, x1, y0, y1)`` physical extent of the rectangle.

    Returns
    -------
    V : ndarray, shape (nv, 2)
        Vertex coordinates.
    E : ndarray, shape (ntri, 3), dtype int
        Triangle vertex indices, counter-clockwise.
    """
    x0, x1, y0, y1 = box
    xs = np.linspace(x0, x1, nx + 1)
    ys = np.linspace(y0, y1, ny + 1)
    gx, gy = np.meshgrid(xs, ys, indexing='ij')
    V = np.column_stack((gx.ravel(), gy.ravel()))

    jx, jy = np.meshgrid(np.arange(nx), np.arange(ny), indexing='ij')
    jx = jx.ravel()
    jy = jy.ravel()
    n00 = jx * (ny + 1) + jy
    n10 = (jx + 1) * (ny + 1) + jy
    n01 = jx * (ny + 1) + (jy + 1)
    n11 = (jx + 1) * (ny + 1) + (jy + 1)
    lower = np.column_stack((n00, n10, n11))
    upper = np.column_stack((n00, n11, n01))
    E = np.vstack((lower, upper)).astype(np.int64)
    return V, E


def rotate_points(V, theta, center=None):
    """Rotate point array ``V`` by ``theta`` radians about ``center``."""
    if center is None:
        center = 0.5 * (V.min(axis=0) + V.max(axis=0))
    Q = rotation_matrix(theta)
    return (V - center) @ Q.T + center


def material_tensors(theta, k_along, k_cross):
    """Anisotropic conductivity tensor ``Q diag(k_along, k_cross) Q^T``."""
    Q = rotation_matrix(theta)
    return Q @ np.diag([k_along, k_cross]) @ Q.T


def band_regions(level_sets, points):
    """Classify points into material regions from signed level sets.

    Parameters
    ----------
    level_sets : sequence of callable
        Signed-distance-like functions describing the band boundaries.  A
        point lies inside the band when every level set is non-positive.
    points : ndarray, shape (n, 2)
        Points to classify.

    Returns
    -------
    inside : ndarray of bool, shape (n,)
        ``True`` for points inside the thin band (material 1).
    """
    points = np.atleast_2d(points)
    inside = np.ones(points.shape[0], dtype=bool)
    for level in level_sets:
        inside &= level(points) <= 0.0
    return inside
