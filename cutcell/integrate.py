"""Numerical integration on clipped polygons and interface segments.

The integrator never re-evaluates geometry: it reads polygons and interface
segments from an immutable :class:`~cutcell.snapshot.GeometricState`.  Two
call sequences (surface-first or volume-first) therefore return bit-for-bit
the same numbers, and caches are attached to the state rather than to the
integrator.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

from .geometry import CellClass


@lru_cache(maxsize=16)
def _leggauss(order: int):
    points, weights = np.polynomial.legendre.leggauss(max(1, order))
    return points, weights


def gauss_legendre_segment(start, end, order: int = 4):
    """Physical-space Gauss-Legendre points and weights on a straight segment."""
    start = np.asarray(start, dtype=float)
    end = np.asarray(end, dtype=float)
    points_ref, weights_ref = _leggauss(order)
    half = 0.5 * (end - start)
    length = float(np.linalg.norm(end - start))
    points = 0.5 * (start + end) + np.outer(points_ref, half)
    weights = 0.5 * length * weights_ref
    return points, weights


def polygon_triangulate(polygon: np.ndarray):
    """Fan triangulation of a convex CCW polygon (clipped cells stay convex)."""
    polygon = np.asarray(polygon, dtype=float)
    if polygon.shape[0] < 3:
        return ()
    anchor = polygon[0]
    return tuple((anchor, polygon[i], polygon[i + 1])
                 for i in range(1, polygon.shape[0] - 1))


def _triangle_quadrature(triangle, order: int = 4):
    """Gauss-Legendre product rule on a reference triangle.

    The Duffy map ``(u, v) in [-1, 1]^2 -> (s, t) in the reference triangle``
    has Jacobian ``(1 - t) / 4``; the physical triangle contributes the full
    parallelogram cross product, so the final weight contains ``1/4`` times
    that cross product with no extra factor of two.
    """
    a, b, c = (np.asarray(vertex, dtype=float) for vertex in triangle)
    points_ref, weights_ref = _leggauss(order)
    points = []
    weights = []
    double_area = float((b[0] - a[0]) * (c[1] - a[1])
                        - (b[1] - a[1]) * (c[0] - a[0]))
    for u, wu in zip(points_ref, weights_ref):
        s = 0.5 * (u + 1.0)  # s in [0, 1]
        for v, wv in zip(points_ref, weights_ref):
            t = 0.5 * (v + 1.0)  # t in [0, 1]
            bary_a = 1.0 - s
            bary_b = s * (1.0 - t)
            bary_c = s * t
            point = bary_a * a + bary_b * b + bary_c * c
            points.append(point)
            # ds dt = 1/4 du dv, reference triangle Jacobian gives s,
            # physical triangle Jacobian is |b-a x c-a| = 2 * triangle area.
            weights.append(0.25 * wu * wv * s * double_area)
    return np.asarray(points), np.asarray(weights)


def abs_err(value: float, reference: float) -> float:
    return abs(float(value) - float(reference))


def rel_err(value: float, reference: float, near_zero: float = 1e-10):
    """Relative error, guarded against near-zero references.

    Returns ``None`` when the reference magnitude is below ``near_zero``;
    callers must use the absolute error in that case instead of reporting a
    meaningless (or infinite) relative error.
    """
    if abs(reference) < near_zero:
        return None
    return abs(value - reference) / abs(reference)


def assert_close(value, reference, *, atol: float, rtol: float = 1e-10,
                 near_zero: float = 1e-10, label: str = "") -> None:
    error = abs_err(value, reference)
    relative = rel_err(value, reference, near_zero)
    if relative is None:
        if error > atol:
            raise AssertionError(
                f"{label}: near-zero reference {reference:.3e}, absolute error "
                f"{error:.3e} exceeds atol {atol:.3e}")
        return
    if error > max(atol, rtol * abs(reference)):
        raise AssertionError(
            f"{label}: value {value:.12g} vs reference {reference:.12g}, "
            f"abs={error:.3e}, rel={relative:.3e}")


class CutIntegrator:
    """Surface and volume integration sharing one geometric state."""

    def __init__(self, state, level_set, quad_order: int = 6):
        self.state = state
        self.level_set = level_set
        self.quad_order = int(quad_order)
        self._id = id(self)

    def surface_measure(self) -> float:
        """Total interface length: ``sum |Gamma segments|``."""
        total = 0.0
        for start, end in self.state.interface_segments():
            total += float(np.linalg.norm(np.asarray(end) - np.asarray(start)))
        return total

    def surface_integral(self, scalar=None) -> float:
        """Integrate a scalar field over the zero level-set interface."""
        total = 0.0
        for start, end in self.state.interface_segments():
            points, weights = gauss_legendre_segment(start, end, self.quad_order)
            for point, weight in zip(points, weights):
                total += weight * (1.0 if scalar is None else float(scalar(point)))
        return total

    def normal_integral(self, scalar=None) -> np.ndarray:
        """Integral of the outward signed normal (optionally weighted)."""
        total = None
        for start, end in self.state.interface_segments():
            points, weights = gauss_legendre_segment(start, end, self.quad_order)
            for point, weight in zip(points, weights):
                normal = self.level_set.normal(point)
                value = 1.0 if scalar is None else float(scalar(point))
                contribution = weight * value * normal
                total = contribution if total is None else total + contribution
        return np.zeros(2) if total is None else total

    def volume_integral(self, scalar=None) -> float:
        """Integrate a scalar field over the retained ``phi >= 0`` region."""
        total = 0.0
        for result in self.state.results():
            if result.kind not in (CellClass.INSIDE, CellClass.CUT):
                continue
            for triangle in polygon_triangulate(result.polygon):
                points, weights = _triangle_quadrature(triangle, self.quad_order)
                for point, weight in zip(points, weights):
                    total += weight * (1.0 if scalar is None else float(scalar(point)))
        return total

    def retained_area(self) -> float:
        return self.volume_integral()

    def boundary_flux(self, vector_field) -> float:
        """Closed-boundary flux ``oint v.n ds`` of the retained region.

        The closed boundary is the union of level-set interface segments and
        retained portions of the mesh outer boundary.  Interior edges shared
        by two retained cells cancel exactly and never appear in either set.
        """
        total = 0.0
        for start, end in self.state.interface_segments():
            points, weights = gauss_legendre_segment(start, end, self.quad_order)
            for point, weight in zip(points, weights):
                normal = self.level_set.normal(point)
                total += weight * float(np.dot(vector_field(point), normal))
        for start, end in self.state.outer_boundary_edges():
            points, weights = gauss_legendre_segment(start, end, self.quad_order)
            direction = np.asarray(end) - np.asarray(start)
            normal = np.array([direction[1], -direction[0]]) / np.linalg.norm(direction)
            for point, weight in zip(points, weights):
                total += weight * float(np.dot(vector_field(point), normal))
        return total

    def divergence_check(self, vector_field) -> dict:
        """Compare volume integral of div v with the closed boundary flux."""
        volume_term = self.volume_integral(
            lambda point: float(_divergence(vector_field, point)))
        boundary_term = self.boundary_flux(vector_field)
        return {
            "volume": volume_term,
            "boundary": boundary_term,
            "abs_error": abs(volume_term - boundary_term),
        }


def _same_point(a, b, tol: float = 1e-9) -> bool:
    return np.linalg.norm(np.asarray(a) - np.asarray(b)) <= tol


def _divergence(vector_field, point, eps: float = 1e-7) -> float:
    point = np.asarray(point, dtype=float)
    total = 0.0
    for axis in range(point.size):
        step = eps * max(1.0, abs(point[axis]))
        lo = point.copy()
        hi = point.copy()
        lo[axis] -= step
        hi[axis] += step
        vl = np.asarray(vector_field(lo), dtype=float)
        vh = np.asarray(vector_field(hi), dtype=float)
        total += (vh[axis] - vl[axis]) / (2.0 * step)
    return total
