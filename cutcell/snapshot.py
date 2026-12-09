"""Immutable geometric states built once per level-set sampling.

A :class:`GeometricState` samples the level set, classifies every cell and
stores the resulting polygons and interface segments.  Integration routines
receive the state rather than re-evaluating geometry, so a surface pass and a
volume pass provably consume the same polygons.  Re-sampling after a
 perturbation creates a new state whose coefficient caches start empty.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import numpy as np

from .geometry import CellClass, CutCell, classify_cell, polygon_area


@dataclass(frozen=True)
class CellData:
    """Vertices of one mesh cell in CCW order."""

    cell_id: int
    vertices: np.ndarray


class GeometricState:
    """A frozen snapshot of mesh geometry against one level-set evaluation."""

    def __init__(self, cells: Iterable, level_set, *, tag: str = ""):
        self._cells = []
        self._results = []
        self._tag = tag
        # Caches are keyed by the integrator identity so that swapping states
        # can never expose coefficients computed for an earlier sampling.
        self._coefficient_cache = {}
        self._build(cells, level_set)
        self._fingerprint = self._make_fingerprint(level_set, self._sampled)

    def _build(self, cells, level_set) -> None:
        all_vertices = []
        sampled = []
        for index, cell in enumerate(cells):
            vertices = np.asarray(cell, dtype=float)
            all_vertices.append(vertices)
            data = CellData(index, vertices.copy())
            if hasattr(level_set, "clipping_nodes"):
                clip_points, values = level_set.clipping_nodes(index)
                result = classify_cell(index, np.asarray(clip_points, dtype=float),
                                       values)
                # P2 clipping nodes include edge midpoints; keep the original
                # quad corners as the stored cell geometry but retain the
                # clipped polygon produced from the full nodal set.
            else:
                values = np.array([float(level_set(vertex)) for vertex in vertices])
                result = classify_cell(index, vertices, values)
            sampled.append(values)
            self._cells.append(data)
            self._results.append(result)
        if all_vertices:
            stacked = np.vstack(all_vertices)
            self._box_min = stacked.min(axis=0)
            self._box_max = stacked.max(axis=0)
        else:
            self._box_min = np.empty(0)
            self._box_max = np.empty(0)
        self._sampled = np.concatenate(sampled) if sampled else np.empty(0)

    @staticmethod
    def _make_fingerprint(level_set, sampled) -> int:
        parts = [type(level_set).__name__, getattr(level_set, "name", "")]
        if hasattr(level_set, "values"):
            parts.append(repr(getattr(level_set, "values").round(15).tolist()))
        parts.append(repr(np.round(sampled, 15).tolist()))
        return hash("|".join(parts))

    @property
    def fingerprint(self) -> int:
        return self._fingerprint

    @property
    def tag(self) -> str:
        return self._tag

    @property
    def num_cells(self) -> int:
        return len(self._results)

    def cells(self):
        return iter(self._cells)

    def results(self) -> tuple:
        return tuple(self._results)

    def by_class(self, kind: CellClass) -> tuple:
        return tuple(result for result in self._results if result.kind is kind)

    @property
    def cut_cells(self) -> tuple:
        return self.by_class(CellClass.CUT)

    @property
    def vertex_touch_cells(self) -> tuple:
        return self.by_class(CellClass.VERTEX_TOUCH)

    @property
    def num_cut_cells(self) -> int:
        return len(self.cut_cells)

    def retained_area(self) -> float:
        return float(sum(result.area for result in self._results
                         if result.kind in (CellClass.INSIDE, CellClass.CUT)))

    def interface_segments(self) -> tuple:
        segments = []
        seen = set()
        for result in self._results:
            for start, end in result.interface:
                key_a = tuple(np.round(start, 12))
                key_b = tuple(np.round(end, 12))
                key = tuple(sorted((key_a, key_b)))
                if key in seen:
                    continue
                seen.add(key)
                segments.append((np.asarray(key[0]), np.asarray(key[1])))
        return tuple(segments)

    def outer_boundary_edges(self) -> tuple:
        """Outer boundary edges of the retained region.

        Only mesh-boundary edges are considered; interior edges cancel between
        neighbouring retained cells.  For cut cells the clipped polygon is
        used, so a partially retained boundary cell contributes only its
        retained portion of the outer edge.
        """
        merged = {}
        for cell, result in zip(self._cells, self._results):
            if result.kind not in (CellClass.INSIDE, CellClass.CUT):
                continue
            vertices = result.polygon if result.kind is CellClass.CUT else cell.vertices
            for i in range(vertices.shape[0]):
                start = vertices[i]
                end = vertices[(i + 1) % vertices.shape[0]]
                if not self._on_mesh_boundary(start, end):
                    continue
                key_a = tuple(np.round(start, 12))
                key_b = tuple(np.round(end, 12))
                key = tuple(sorted((key_a, key_b)))
                orientation = 1.0 if key[0] == key_a else -1.0
                if key in merged:
                    merged[key][2] += orientation
                else:
                    merged[key] = [np.asarray(key[0]), np.asarray(key[1]),
                                   orientation]
        return tuple((start, end) for start, end, balance in merged.values()
                     if balance != 0.0)

    def _on_mesh_boundary(self, start, end, tol: float = 1e-10) -> bool:
        points = np.vstack([np.asarray(start), np.asarray(end)])
        mins = points.min(axis=0)
        maxs = points.max(axis=0)
        for axis in range(points.shape[1]):
            if abs(mins[axis] - self._box_min[axis]) <= tol and \
                    abs(maxs[axis] - self._box_min[axis]) <= tol:
                return True
            if abs(mins[axis] - self._box_max[axis]) <= tol and \
                    abs(maxs[axis] - self._box_max[axis]) <= tol:
                return True
        return False

    def coefficient(self, integrator_id: int, key, factory):
        """Return a per-state cached coefficient or build it once.

        The cache is local to this state, so coefficients generated for a
        previous level-set sampling cannot be read after the state changes.
        """
        bucket = self._coefficient_cache.setdefault(integrator_id, {})
        if key not in bucket:
            bucket[key] = factory()
        return bucket[key]

    def cached_keys(self, integrator_id: int):
        return tuple(sorted(self._coefficient_cache.get(integrator_id, {}).keys()))

    def auxiliary_arrays(self) -> int:
        """Number of numpy arrays retained as integration-side auxiliary data."""
        return sum(len(bucket) for bucket in self._coefficient_cache.values())


class CutReport:
    """Human-readable summary used by tests and diagnostics."""

    def __init__(self, state: GeometricState):
        self.state = state

    def counts(self) -> dict:
        return {kind.value: len(state_by_class(self.state, kind))
                for kind in CellClass}

    def as_text(self) -> str:
        lines = [
            f"GeometricState '{self.state.tag}' (fingerprint={self.state.fingerprint})",
            f"  cells={self.state.num_cells} cut={self.state.num_cut_cells} "
            f"vertex_touch={len(self.state.vertex_touch_cells)}",
            f"  retained_area={self.state.retained_area():.15g}",
        ]
        for result in self.state.vertex_touch_cells:
            lines.append(f"  cell {result.cell_id}: empty contribution ({result.reason})")
        return "\n".join(lines)


def state_by_class(state: GeometricState, kind: CellClass) -> tuple:
    return state.by_class(kind)
