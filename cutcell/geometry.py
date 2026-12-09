"""Polygon clipping and cut-cell classification for level-set meshes.

A cell is described by its ordered corner vertices (triangles and quads in
2D).  The level set is sampled at the corners.  The convention throughout the
package is ``phi > 0`` inside the retained material and ``phi < 0`` outside.

The degenerate case where the level set only touches a vertex (all corner
values are non-negative and no edge strictly crosses zero) is reported as an
empty contribution with an explicit, human-readable reason instead of a
zero-area polygon.  Genuine slivers, where at least one edge strictly crosses
zero, produce a real polygon whose shape varies continuously with the level
set.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import numpy as np


class CellClass(Enum):
    """Classification of a cell against the zero level set."""

    INSIDE = "inside"
    OUTSIDE = "outside"
    CUT = "cut"
    VERTEX_TOUCH = "vertex_touch"


@dataclass(frozen=True)
class CutCell:
    """Result of clipping a single cell.

    ``polygon`` holds the retained region (``phi >= 0``) in CCW order; it is
    empty for outside and vertex-touch cells.  ``interface`` holds the zero
    level-set segments, each as a pair of endpoints.  ``reason`` is empty for
    genuine cuts and explains empty degenerate contributions otherwise.
    """

    cell_id: int
    kind: CellClass
    polygon: np.ndarray
    interface: tuple
    area: float
    reason: str = ""

    @property
    def is_empty(self) -> bool:
        return self.polygon.shape[0] == 0


def _as_array(points) -> np.ndarray:
    arr = np.asarray(points, dtype=float)
    if arr.ndim != 2 or arr.shape[1] != 2:
        raise ValueError("Cell vertices must have shape (n, 2).")
    return arr


def unique_vertices(points: np.ndarray, eps: float = 1e-14) -> np.ndarray:
    """Drop repeated consecutive vertices, including the closing duplicate."""
    if points.shape[0] == 0:
        return points
    kept = [points[0]]
    scale = max(1.0, float(np.max(np.linalg.norm(points, axis=1))))
    tol = eps * scale
    for point in points[1:]:
        if np.linalg.norm(point - kept[-1]) > tol:
            kept.append(point)
    if len(kept) > 1 and np.linalg.norm(kept[0] - kept[-1]) <= tol:
        kept.pop()
    return np.asarray(kept, dtype=float)


def polygon_area(points: np.ndarray) -> float:
    """Signed shoelace area; positive for CCW polygons."""
    if points.shape[0] < 3:
        return 0.0
    x = points[:, 0]
    y = points[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def _clip_edge(alpha: float, beta: float, a: np.ndarray, b: np.ndarray):
    """Intersection of edge a->b with phi = 0 given corner values.

    Returns (point, strictly_crossed).  A zero-valued corner is handled by the
    caller through the vertex lists, so this routine only answers strict
    sign changes.
    """
    if alpha * beta < 0.0:
        weight = alpha / (alpha - beta)
        return a + weight * (b - a), True
    return None, False


def clip_polygon(vertices, values):
    """Clip a convex polygon against ``phi >= 0``.

    Returns ``(polygon, interface_segments, crossed)``.  ``crossed`` is True
    only when at least one edge has a strict sign change, which is the
    distinguishing test between a genuine sliver and a vertex-only touch.
    """
    points = _as_array(vertices)
    vals = np.asarray(values, dtype=float)
    if vals.shape[0] != points.shape[0]:
        raise ValueError("One level-set value per vertex is required.")

    inside_polygon = []
    crossings = []
    crossed = False
    count = points.shape[0]

    for i in range(count):
        j = (i + 1) % count
        a, b = points[i], points[j]
        va, vb = vals[i], vals[j]
        a_in, b_in = va >= 0.0, vb >= 0.0

        if a_in:
            inside_polygon.append(a.copy())
        if va == 0.0:
            crossings.append(a.copy())

        hit, strict = _clip_edge(va, vb, a, b)
        if strict:
            crossed = True
            if hit is not None:
                crossings.append(hit)
                inside_polygon.append(hit.copy())

    if not inside_polygon:
        return np.empty((0, 2)), (), crossed

    polygon = unique_vertices(np.asarray(inside_polygon, dtype=float))
    if polygon.shape[0] < 3:
        polygon = np.empty((0, 2))

    interface = _pair_crossings(crossings, points, vals)
    return polygon, interface, crossed


def _pair_crossings(crossings, points, vals):
    """Group edge crossing points into closed interface segments.

    A convex 2D cell cut by a continuous level set has either no crossing or
    one interface segment joining its two boundary crossing points.  Zero
    corners shared by two edges are de-duplicated.
    """
    if len(crossings) < 2:
        return ()
    deduped = unique_vertices(np.asarray(crossings, dtype=float))
    if deduped.shape[0] < 2:
        return ()
    if deduped.shape[0] == 2:
        return ((deduped[0].copy(), deduped[1].copy()),)
    # Non-convex / multiple crossings: connect successive distinct points.
    segments = []
    for i in range(deduped.shape[0] - 1):
        segments.append((deduped[i].copy(), deduped[i + 1].copy()))
    return tuple(segments)


def classify_cell(cell_id: int, vertices, values) -> CutCell:
    """Classify one cell and build its clipped geometry."""
    vals = np.asarray(values, dtype=float)
    points = _as_array(vertices)
    positive = int(np.count_nonzero(vals > 0.0))
    negative = int(np.count_nonzero(vals < 0.0))

    if positive == 0 and negative == vals.size:
        return CutCell(cell_id, CellClass.OUTSIDE, np.empty((0, 2)), (), 0.0,
                       "all corner values are negative")
    if negative == 0 and positive == vals.size:
        return CutCell(cell_id, CellClass.INSIDE, unique_vertices(points), (),
                       abs(polygon_area(points)))

    polygon, interface, crossed = clip_polygon(points, vals)
    if not crossed:
        return CutCell(
            cell_id, CellClass.VERTEX_TOUCH, np.empty((0, 2)), (), 0.0,
            "level set touches a vertex or edge only; no edge strictly "
            "crosses zero, so the contribution is empty by construction",
        )

    area = abs(polygon_area(polygon))
    return CutCell(cell_id, CellClass.CUT, polygon, interface, area)


def cut_cell(cell_id: int, vertices, level_set) -> CutCell:
    """Sample a callable level set at the cell corners and classify it."""
    points = _as_array(vertices)
    values = np.array([float(level_set(point)) for point in points])
    return classify_cell(cell_id, points, values)
