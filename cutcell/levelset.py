"""Level-set representations used by the cut-cell integration tests.

All level sets follow the convention ``phi > 0`` inside the material.
Three flavours are provided:

* :class:`AnalyticLevelSet` wraps an arbitrary callable and is the reference
  implementation;
* :class:`P1LevelSet` and :class:`P2LevelSet` sample the same scalar field on
  piecewise-linear / piecewise-quadratic nodal sets, matching the two FE
  orders required by the serial comparison;
* :class:`AffineLevelSet` composes another level set with an invertible
  affine map so the same geometry can be sheared into a thin sliver while
  keeping analytically known integrals.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


def unit_normal(phi, point, eps: float = 1e-9) -> np.ndarray:
    """Outward unit normal ``-grad(phi) / |grad(phi)|`` via central differences."""
    point = np.asarray(point, dtype=float)
    grad = np.empty_like(point)
    for axis in range(point.size):
        step = eps * max(1.0, abs(point[axis]))
        lo = point.copy()
        hi = point.copy()
        lo[axis] -= step
        hi[axis] += step
        grad[axis] = (phi(hi) - phi(lo)) / (2.0 * step)
    norm = float(np.linalg.norm(grad))
    if norm == 0.0:
        raise ValueError("Degenerate level-set gradient: cannot define a normal.")
    return -grad / norm


class AnalyticLevelSet:
    """Callable level set with an optional analytic gradient."""

    def __init__(self, func, gradient=None, name: str = "analytic"):
        self._func = func
        self._gradient = gradient
        self.name = name

    def __call__(self, point):
        return float(self._func(np.asarray(point, dtype=float)))

    def gradient(self, point) -> np.ndarray:
        point = np.asarray(point, dtype=float)
        if self._gradient is not None:
            return np.asarray(self._gradient(point), dtype=float)
        grad = np.empty_like(point)
        eps = 1e-9
        for axis in range(point.size):
            step = eps * max(1.0, abs(point[axis]))
            lo = point.copy()
            hi = point.copy()
            lo[axis] -= step
            hi[axis] += step
            grad[axis] = (self(hi) - self(lo)) / (2.0 * step)
        return grad

    def normal(self, point) -> np.ndarray:
        grad = self.gradient(point)
        return -grad / np.linalg.norm(grad)


class CircleLevelSet(AnalyticLevelSet):
    """Solid circle: ``phi = radius - distance(center, x)``."""

    def __init__(self, center=(0.0, 0.0), radius: float = 1.0):
        self.center = np.asarray(center, dtype=float)
        self.radius = float(radius)
        super().__init__(self._eval, self._grad, name=f"circle(r={radius:g})")

    def _eval(self, point) -> float:
        delta = np.asarray(point, dtype=float) - self.center
        return self.radius - float(np.linalg.norm(delta))

    def _grad(self, point) -> np.ndarray:
        delta = np.asarray(point, dtype=float) - self.center
        norm = float(np.linalg.norm(delta))
        if norm == 0.0:
            # Any direction is valid at the center; the interface never lies there.
            return np.array([1.0, 0.0])
        return -delta / norm


class PlaneLevelSet(AnalyticLevelSet):
    """Linear level set ``n . (x - x0) + offset`` with constant gradient."""

    def __init__(self, normal=(1.0, 0.0), point=(0.0, 0.0), offset: float = 0.0):
        self.normal_vec = np.asarray(normal, dtype=float)
        self.normal_vec /= np.linalg.norm(self.normal_vec)
        self.point = np.asarray(point, dtype=float)
        self.offset = float(offset)
        super().__init__(self._eval, self._grad, name="plane")

    def _eval(self, point) -> float:
        return float(self.normal_vec @ (np.asarray(point, dtype=float) - self.point)) + self.offset

    def _grad(self, point) -> np.ndarray:
        return self.normal_vec.copy()


class AffineLevelSet(AnalyticLevelSet):
    """Level set composed with ``x = A y + b`` (``phi_A(y) = phi(A y + b)``).

    The pull-back lets a circle become an ellipse or a sheared thin sliver.
    The physical-space gradient is obtained by the chain rule with the inverse
    transpose of ``A``.
    """

    def __init__(self, base: AnalyticLevelSet, matrix, translation=None):
        self.base = base
        self.matrix = np.asarray(matrix, dtype=float)
        self.translation = np.zeros(self.matrix.shape[0]) if translation is None \
            else np.asarray(translation, dtype=float)
        if self.matrix.shape[0] != self.matrix.shape[1] != self.translation.size:
            raise ValueError("Affine matrix and translation have inconsistent shapes.")
        self.inverse = np.linalg.inv(self.matrix)
        super().__init__(self._eval, self._grad, name=f"affine({base.name})")

    def pull_back(self, point) -> np.ndarray:
        return self.matrix @ np.asarray(point, dtype=float) + self.translation

    def _eval(self, point) -> float:
        return self.base(self.pull_back(point))

    def _grad(self, point) -> np.ndarray:
        local_grad = self.base.gradient(self.pull_back(point))
        return self.inverse.T @ local_grad

    def jacobian_determinant(self) -> float:
        return abs(float(np.linalg.det(self.matrix)))


class _MeshNodalLevelSet(AnalyticLevelSet):
    """Nodal level set sampled independently on every mesh cell.

    Each cell stores its own nodal values of the base analytic level set.
    Evaluation locates the containing cell and interpolates in its reference
    coordinates, which is the finite-element interpretation of a P1 or P2
    scalar field on an axis-aligned quad mesh.
    """

    order = 0

    def __init__(self, base: AnalyticLevelSet, cells, name: str):
        self.base = base
        self.cells = [np.asarray(cell, dtype=float) for cell in cells]
        self._cell_values = [self._sample_cell(cell, base) for cell in self.cells]
        self._build_lookup()
        super().__init__(self._eval, gradient=None, name=name)

    def _sample_cell(self, cell, base):
        raise NotImplementedError

    def clipping_nodes(self, cell_index: int):
        """Physical points and level-set values used to clip one cell."""
        raise NotImplementedError

    def _build_lookup(self):
        # Structured axis-aligned quads: recover nx/ny from unique corner
        # coordinates and map a point to a cell with O(1) index arithmetic.
        x_edges = sorted({round(float(vertex[0]), 12)
                          for cell in self.cells for vertex in cell})
        y_edges = sorted({round(float(vertex[1]), 12)
                          for cell in self.cells for vertex in cell})
        self._x_edges = np.asarray(x_edges)
        self._y_edges = np.asarray(y_edges)
        self._nx = self._x_edges.size - 1
        self._ny = self._y_edges.size - 1
        if len(self.cells) != self._nx * self._ny:
            raise ValueError("Nodal level sets expect a structured quad mesh.")

    @property
    def values(self) -> np.ndarray:
        return np.concatenate(self._cell_values)

    def _locate(self, point):
        point = np.asarray(point, dtype=float)
        ix = int(np.searchsorted(self._x_edges, point[0], side="right") - 1)
        iy = int(np.searchsorted(self._y_edges, point[1], side="right") - 1)
        ix = min(max(ix, 0), self._nx - 1)
        iy = min(max(iy, 0), self._ny - 1)
        index = iy * self._nx + ix
        return index, self.cells[index]

    @staticmethod
    def _local_coordinates(cell, point):
        lower = cell[0]
        upper = cell[2]
        return (point - lower) / (upper - lower)

    def _shapes(self, local):
        raise NotImplementedError

    def _eval(self, point) -> float:
        index, cell = self._locate(point)
        local = self._local_coordinates(cell, np.asarray(point, dtype=float))
        return float(self._shapes(local) @ self._cell_values[index])


def _bilinear_shapes(xi: float, eta: float) -> np.ndarray:
    return np.array([
        (1.0 - xi) * (1.0 - eta),
        xi * (1.0 - eta),
        xi * eta,
        (1.0 - xi) * eta,
    ])


class P1LevelSet(_MeshNodalLevelSet):
    """Piecewise-bilinear level set using the four cell corners."""

    order = 1

    def __init__(self, base: AnalyticLevelSet, cells, name: str = "p1"):
        super().__init__(base, cells, name)

    def _sample_cell(self, cell, base):
        return np.array([base(vertex) for vertex in cell])

    def _shapes(self, local):
        return _bilinear_shapes(local[0], local[1])

    def clipping_nodes(self, cell_index: int):
        cell = self.cells[cell_index]
        return cell, self._cell_values[cell_index]


def _quadratic_serendipity_shapes(xi: float, eta: float) -> np.ndarray:
    corners = np.array([
        (1.0 - xi) * (1.0 - eta) * (1.0 - 2.0 * xi - 2.0 * eta),
        xi * (1.0 - eta) * (2.0 * xi - 2.0 * eta - 1.0),
        xi * eta * (2.0 * xi + 2.0 * eta - 3.0),
        (1.0 - xi) * eta * (2.0 * eta - 2.0 * xi - 1.0),
    ])
    mids = 4.0 * np.array([
        xi * (1.0 - xi) * (1.0 - eta),
        xi * eta * (1.0 - eta),
        xi * (1.0 - xi) * eta,
        (1.0 - xi) * eta * (1.0 - eta),
    ])
    return np.concatenate([corners, mids])


class P2LevelSet(_MeshNodalLevelSet):
    """Piecewise-quadratic serendipity level set on each quad.

    Nodes are the four corners followed by the lower, right, upper and left
    edge midpoints, matching the reference ordering used by MFEM's Q2 space.
    """

    order = 2

    def __init__(self, base: AnalyticLevelSet, cells, name: str = "p2"):
        super().__init__(base, cells, name)

    def _sample_cell(self, cell, base):
        mid_lower, mid_right, mid_upper, mid_left = (
            0.5 * (cell[0] + cell[1]),
            0.5 * (cell[1] + cell[2]),
            0.5 * (cell[2] + cell[3]),
            0.5 * (cell[3] + cell[0]),
        )
        midpoints = np.array([mid_lower, mid_right, mid_upper, mid_left])
        nodes = np.vstack([cell, midpoints])
        return np.array([base(node) for node in nodes])

    def _shapes(self, local):
        return _quadratic_serendipity_shapes(local[0], local[1])

    def clipping_nodes(self, cell_index: int):
        cell = self.cells[cell_index]
        mid_lower, mid_right, mid_upper, mid_left = (
            0.5 * (cell[0] + cell[1]),
            0.5 * (cell[1] + cell[2]),
            0.5 * (cell[2] + cell[3]),
            0.5 * (cell[3] + cell[0]),
        )
        ordered_nodes = np.array([
            cell[0], mid_lower, cell[1], mid_right,
            cell[2], mid_upper, cell[3], mid_left,
        ])
        corner = self._cell_values[cell_index][:4]
        mids = self._cell_values[cell_index][4:]
        ordered_values = np.array([
            corner[0], mids[0], corner[1], mids[1],
            corner[2], mids[2], corner[3], mids[3],
        ])
        return ordered_nodes, ordered_values
