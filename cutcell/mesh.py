"""Small structured mesh helpers for the cut-cell tests."""

from __future__ import annotations

import numpy as np


def structured_quad_mesh(nx: int, ny: int, bounds=(0.0, 1.0, 0.0, 1.0)):
    """Build an axis-aligned quad mesh.

    Returns ``(cells, vertices)`` where each cell lists its four corners in
    CCW order starting from the lower-left corner.
    """
    if len(bounds) != 4:
        raise ValueError("bounds must be (x0, x1, y0, y1).")
    x0, x1, y0, y1 = bounds
    xs = np.linspace(x0, x1, nx + 1)
    ys = np.linspace(y0, y1, ny + 1)
    vertices = np.array([[x, y] for y in ys for x in xs], dtype=float).reshape(
        (ny + 1) * (nx + 1), 2)
    cells = []
    for j in range(ny):
        for i in range(nx):
            lower_left = j * (nx + 1) + i
            lower_right = lower_left + 1
            upper_left = (j + 1) * (nx + 1) + i
            upper_right = upper_left + 1
            corners = [
                vertices[lower_left],
                vertices[lower_right],
                vertices[upper_right],
                vertices[upper_left],
            ]
            cells.append(np.asarray(corners))
    return cells, vertices


def single_quad(origin=(0.0, 0.0), size=(1.0, 1.0)):
    """One CCW quad, handy for controlled vertex-touch experiments."""
    ox, oy = origin
    sx, sy = size
    return [np.array([
        [ox, oy],
        [ox + sx, oy],
        [ox + sx, oy + sy],
        [ox, oy + sy],
    ])]
