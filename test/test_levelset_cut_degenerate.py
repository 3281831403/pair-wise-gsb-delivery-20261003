"""Serial regression audit for degenerate level-set cut cells.

The checks in this file exercise ``mfem.MomentFittingIntRules`` through the
same PyMFEM surface/volume rule path used by ``examples/ex38.py``.  They are
intentionally serial and deterministic.  The standalone ``main`` entry point
runs a fast smoke audit; pytest runs the complete numerical and state audit.

A PyMFEM wheel built without ``MFEM_USE_LAPACK`` does not expose
``MomentFittingIntRules``; pytest skips the numerical cases in that runtime.
The repository's ASan/LAPACK verification script builds the matching local
rule module before running this file.
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import sys
import time
import tracemalloc
from typing import Callable

import numpy as np
import pytest

try:
    import resource
except ImportError:  # Windows hosts only collect the file; Linux runs the cases
    resource = None

try:
    import mfem.ser as mfem
except ImportError:  # allow collection without the native MFEM wheel
    mfem = None


class _PyCoefficientFallback:
    def __init__(self, *args, **kwargs):
        pass


if mfem is None:
    class _PyCoefficientNamespace:
        PyCoefficient = _PyCoefficientFallback

    mfem = _PyCoefficientNamespace()


MomentFittingIntRules = getattr(mfem, "MomentFittingIntRules", None)
requires_moment_fitting = pytest.mark.skipif(
    MomentFittingIntRules is None,
    reason="PyMFEM unavailable or built without MFEM_USE_LAPACK/MomentFittingIntRules",
)


EPS = 1.0e-12
THIN_EPS = 1.0e-4


class PythonScalarCoefficient(mfem.PyCoefficient):
    """Scalar coefficient evaluated by a Python callable at physical points."""

    def __init__(self, function: Callable[[np.ndarray], float]):
        self.function = function
        super().__init__()

    def EvalValue(self, x):
        return float(self.function(np.asarray(x, dtype=float)))


@dataclasses.dataclass
class CutMetrics:
    area: float = 0.0
    boundary_integral: float = 0.0
    normal_x: float = 0.0
    normal_y: float = 0.0
    volume: float = 0.0


@dataclasses.dataclass
class ElementRow:
    element: int
    area: float
    volume: float
    surface_points: int
    active: bool


@dataclasses.dataclass
class CutReport:
    case: str
    order: int
    refinement: int
    sequence: str
    metrics: CutMetrics
    total_elements: int
    cut_elements: int
    elapsed_seconds: float
    peak_rss_mib: float
    peak_python_mib: float
    rows: list[ElementRow]

    def to_dict(self) -> dict:
        result = dataclasses.asdict(self)
        result["metrics"] = dataclasses.asdict(self.metrics)
        return result


def make_cartesian_mesh(nx: int, ny: int, sx: float, sy: float, refine: int = 0):
    mesh = mfem.Mesh.MakeCartesian2D(
        nx, ny, mfem.Element.QUADRILATERAL, False, sx, sy, True
    )
    for _ in range(refine):
        mesh.UniformRefinement()
    return mesh


def make_affine_grid(
    nx: int,
    ny: int,
    matrix: np.ndarray,
    center: np.ndarray,
    refine: int = 0,
):
    """Create a quad grid whose reference square is mapped by an affine map."""
    vertices_x = nx + 1
    vertices_y = ny + 1
    mesh = mfem.Mesh(2, vertices_x * vertices_y, nx * ny, 0, 2)

    for j in range(vertices_y):
        reference_y = -1.0 + 2.0 * j / ny
        for i in range(vertices_x):
            reference_x = -1.0 + 2.0 * i / nx
            reference = np.array([reference_x, reference_y])
            physical = np.asarray(center, dtype=float) + matrix @ reference
            mesh.AddVertex([float(physical[0]), float(physical[1])])

    for j in range(ny):
        for i in range(nx):
            lower_left = j * vertices_x + i
            lower_right = lower_left + 1
            upper_right = lower_right + vertices_x
            upper_left = lower_left + vertices_x
            mesh.AddQuad(lower_left, lower_right, upper_right, upper_left)

    mesh.FinalizeQuadMesh(1, 0, True)
    for _ in range(refine):
        mesh.UniformRefinement()
    return mesh


def make_corner_cell(h: float = 1.0):
    mesh = mfem.Mesh(2, 4, 1, 0, 2)
    mesh.AddVertex([0.0, 0.0])
    mesh.AddVertex([h, 0.0])
    mesh.AddVertex([h, h])
    mesh.AddVertex([0.0, h])
    mesh.AddQuad(0, 1, 2, 3)
    mesh.FinalizeQuadMesh(1, 0, True)
    return mesh


def physical_point(transformation, integration_point) -> np.ndarray:
    point = transformation.Transform(integration_point)
    return np.asarray(point, dtype=float).reshape(-1)[:2]


def _surface_weights(rule_factory, transformation, surface_rule):
    weights = mfem.Vector()
    rule_factory.GetSurfaceWeights(transformation, surface_rule, weights)
    return np.asarray(weights.GetDataArray(), dtype=float)


def evaluate_cut(
    mesh,
    level_function: Callable[[np.ndarray], float],
    *,
    order: int = 2,
    level_order: int = 2,
    refinement: int = 0,
    case_name: str = "case",
    sequence: str = "surface-volume",
    boundary_function: Callable[[np.ndarray], float] | None = None,
    normal_function: Callable[[np.ndarray], np.ndarray] | None = None,
    use_shared_factory: bool = False,
) -> CutReport:
    """Evaluate surface and volume metrics from one geometry callback.

    A fresh rule factory is used for each pass by default.  This keeps the
    order-dependent caches inside ``MomentFittingIntRules`` from changing the
    other pass while both passes still receive the same mesh and level-set
    callback state.
    """
    boundary_function = boundary_function or (lambda x: 1.0)
    normal_function = normal_function or (lambda x: np.zeros(2))

    level_coefficient = PythonScalarCoefficient(level_function)
    boundary_coefficient = PythonScalarCoefficient(boundary_function)

    tracemalloc.start()
    start = time.perf_counter()
    metrics = CutMetrics()
    rows_by_element: dict[int, ElementRow] = {}
    cut_count = 0

    def make_factory():
        return MomentFittingIntRules(order, level_coefficient, level_order)

    def row_for(element: int) -> ElementRow:
        if element not in rows_by_element:
            rows_by_element[element] = ElementRow(
                element=element,
                area=0.0,
                volume=0.0,
                surface_points=0,
                active=False,
            )
        return rows_by_element[element]

    def run_surface(factory):
        nonlocal cut_count
        for element in range(mesh.GetNE()):
            transformation = mesh.GetElementTransformation(element)
            surface_rule = mfem.IntegrationRule()
            factory.GetSurfaceIntegrationRule(transformation, surface_rule)
            transformation_weights = _surface_weights(
                factory, transformation, surface_rule
            )

            element_area = 0.0
            element_boundary = 0.0
            element_normal = np.zeros(2)
            for point_index in range(surface_rule.GetNPoints()):
                integration_point = surface_rule.IntPoint(point_index)
                transformation.SetIntPoint(integration_point)
                physical_weight = (
                    float(integration_point.weight)
                    * float(transformation_weights[point_index])
                    * float(transformation.Weight())
                )
                if physical_weight == 0.0:
                    continue
                x = physical_point(transformation, integration_point)
                element_area += physical_weight
                element_boundary += boundary_coefficient.EvalValue(x) * physical_weight
                element_normal += normal_function(x) * physical_weight

            metrics.area += element_area
            metrics.boundary_integral += element_boundary
            metrics.normal_x += float(element_normal[0])
            metrics.normal_y += float(element_normal[1])
            active = abs(element_area) > 1.0e-14
            if active:
                cut_count += 1
            row = row_for(element)
            row.area = element_area
            row.surface_points = surface_rule.GetNPoints()
            row.active = row.active or active

    def run_volume(factory):
        for element in range(mesh.GetNE()):
            transformation = mesh.GetElementTransformation(element)
            volume_rule = mfem.IntegrationRule()
            factory.GetVolumeIntegrationRule(transformation, volume_rule)
            element_volume = 0.0
            for point_index in range(volume_rule.GetNPoints()):
                integration_point = volume_rule.IntPoint(point_index)
                transformation.SetIntPoint(integration_point)
                physical_weight = (
                    float(integration_point.weight) * float(transformation.Weight())
                )
                if physical_weight == 0.0:
                    continue
                element_volume += physical_weight
            metrics.volume += element_volume
            row = row_for(element)
            row.volume = element_volume
            row.surface_points = max(row.surface_points, volume_rule.GetNPoints())
            row.active = row.active or abs(element_volume) > 1.0e-14

    if use_shared_factory:
        shared_factory = make_factory()
        if sequence == "surface-volume":
            run_surface(shared_factory)
            run_volume(shared_factory)
        else:
            run_volume(shared_factory)
            run_surface(shared_factory)
    elif sequence == "surface-volume":
        run_surface(make_factory())
        run_volume(make_factory())
    else:
        run_volume(make_factory())
        run_surface(make_factory())

    elapsed = time.perf_counter() - start
    _, python_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    if resource is not None:
        rss_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    else:
        rss_kib = 0.0
    if sys.platform.startswith("linux"):
        peak_rss_mib = rss_kib / 1024.0
    else:
        peak_rss_mib = rss_kib / (1024.0 * 1024.0)

    return CutReport(
        case=case_name,
        order=order,
        refinement=refinement,
        sequence=sequence,
        metrics=metrics,
        total_elements=mesh.GetNE(),
        cut_elements=cut_count,
        elapsed_seconds=elapsed,
        peak_rss_mib=peak_rss_mib,
        peak_python_mib=python_peak / (1024.0 * 1024.0),
        rows=[rows_by_element[element] for element in range(mesh.GetNE())],
    )


def circle_geometry(center=(2.0, 2.0), radius=1.0):
    center_array = np.asarray(center, dtype=float)

    def level(x):
        relative = x - center_array
        return radius * radius - float(relative @ relative)

    def boundary(x):
        relative = x - center_array
        return 3.0 * relative[0] ** 2 - relative[1] ** 2

    def normal(x):
        relative = x - center_array
        return -(-2.0 * relative) / (2.0 * radius)

    analytic = {
        "area": 2.0 * math.pi * radius,
        "boundary_integral": 2.0 * math.pi * radius**3,
        "normal_x": 0.0,
        "normal_y": 0.0,
        "volume": math.pi * radius**2,
    }
    return level, boundary, normal, analytic


def affine_strip_geometry(matrix: np.ndarray, center=(1.0, 1.0), half_width=0.025):
    inverse = np.linalg.inv(matrix)
    center_array = np.asarray(center, dtype=float)
    second_column_norm = float(np.linalg.norm(matrix[:, 1]))
    determinant = abs(float(np.linalg.det(matrix)))

    def reference_coordinates(x):
        return inverse @ (np.asarray(x, dtype=float) - center_array)

    def level(x):
        u = reference_coordinates(x)
        return half_width * half_width - u[0] ** 2

    def boundary(x):
        u = reference_coordinates(x)
        return u[1] ** 2

    def normal(x):
        u = reference_coordinates(x)
        gradient = -2.0 * u[0] * inverse.T @ np.array([1.0, 0.0])
        norm = float(np.linalg.norm(gradient))
        if norm == 0.0:
            return np.zeros(2)
        return -gradient / norm

    analytic = {
        "area": 4.0 * second_column_norm,
        "boundary_integral": (4.0 / 3.0) * second_column_norm,
        "normal_x": 0.0,
        "normal_y": 0.0,
        "volume": 4.0 * half_width * determinant,
    }
    return level, boundary, normal, analytic


def corner_shift_geometry(shift: float, h: float = 1.0):
    def level(x):
        return float(x[0] + x[1] - shift)

    def normal(x):
        gradient = np.array([1.0, 1.0])
        return -gradient / np.linalg.norm(gradient)

    analytic = {
        "area": math.sqrt(2.0) * max(0.0, min(shift, 2.0 * h)),
        "volume": h * h - 0.5 * max(0.0, min(shift, h)) ** 2,
    }
    return level, lambda x: 1.0, normal, analytic


def absolute_error(actual: float, reference: float) -> float:
    return abs(actual - reference)


def assert_metrics_close(
    report: CutReport,
    analytic: dict,
    *,
    absolute_tolerance: float,
    relative_tolerance: float = 2.0e-3,
):
    values = dataclasses.asdict(report.metrics)
    for name, expected in analytic.items():
        actual = values[name]
        error = absolute_error(actual, expected)
        scale = max(abs(expected), 1.0e-12)
        allowed = max(absolute_tolerance, relative_tolerance * scale)
        assert error <= allowed, (
            f"{report.case}/{report.order}/{name}: actual={actual!r} "
            f"expected={expected!r} abs_error={error:.3e} allowed={allowed:.3e}"
        )


@requires_moment_fitting
@pytest.mark.parametrize("order", [2, 4])
def test_circle_two_orders_against_analytic(order):
    level, boundary, normal, analytic = circle_geometry()
    mesh = make_cartesian_mesh(4, 4, 4.0, 4.0, refine=2)
    report = evaluate_cut(
        mesh,
        level,
        order=order,
        level_order=2,
        case_name=f"circle-o{order}",
        boundary_function=boundary,
        normal_function=normal,
    )
    assert report.cut_elements > 0
    tolerance = 2.0e-3 if order == 2 else 2.0e-4
    assert_metrics_close(report, analytic, absolute_tolerance=tolerance)


@requires_moment_fitting
def test_affine_thin_slice_metrics_and_near_zero_normals():
    matrix = np.array([[1.15, 0.35], [-0.25, 0.90]], dtype=float)
    level, boundary, normal, analytic = affine_strip_geometry(
        matrix, center=(1.0, 1.0), half_width=THIN_EPS / 2.0
    )
    mesh = make_affine_grid(8, 8, matrix, np.array([1.0, 1.0]), refine=1)
    report = evaluate_cut(
        mesh,
        level,
        order=3,
        level_order=3,
        case_name="affine-thin-strip",
        boundary_function=boundary,
        normal_function=normal,
    )
    assert report.cut_elements > 0
    assert_metrics_close(
        report,
        analytic,
        absolute_tolerance=2.0e-3,
        relative_tolerance=5.0e-3,
    )
    assert abs(report.metrics.normal_x) <= 2.0e-3
    assert abs(report.metrics.normal_y) <= 2.0e-3


@requires_moment_fitting
def test_vertex_touch_is_explicit_empty_and_perturbation_is_continuous():
    touch_level, _, _, touch_analytic = corner_shift_geometry(0.0)
    touch_mesh = make_corner_cell()
    touch_report = evaluate_cut(
        touch_mesh, touch_level, order=2, case_name="vertex-touch"
    )
    assert touch_report.metrics.area == 0.0
    assert touch_report.metrics.boundary_integral == 0.0
    assert touch_report.metrics.normal_x == 0.0
    assert touch_report.metrics.normal_y == 0.0
    assert touch_report.cut_elements == 0
    assert touch_report.metrics.volume == pytest.approx(1.0, abs=1.0e-12)

    positive_reports = []
    shifts = [THIN_EPS * factor for factor in (1.0, 2.0, 4.0, 8.0)]
    for shift in shifts:
        level, _, _, analytic = corner_shift_geometry(shift)
        report = evaluate_cut(
            make_corner_cell(), level, order=2, case_name=f"vertex-plus-{shift:g}"
        )
        expected_length = math.sqrt(2.0) * shift
        assert report.metrics.area == pytest.approx(expected_length, rel=2.0e-6, abs=1.0e-10)
        assert report.metrics.volume == pytest.approx(analytic["volume"], rel=2.0e-6, abs=1.0e-10)
        positive_reports.append(report.metrics.area)

    differences = np.diff(np.asarray(positive_reports))
    assert np.all(differences > 0.0)
    assert np.allclose(differences, np.sqrt(2.0) * np.diff(shifts), rtol=2.0e-6)

    negative_level, _, _, _ = corner_shift_geometry(-THIN_EPS)
    negative_report = evaluate_cut(
        make_corner_cell(), negative_level, order=2, case_name="vertex-minus"
    )
    assert negative_report.metrics.area == 0.0
    assert negative_report.metrics.volume == pytest.approx(1.0, abs=1.0e-12)


@requires_moment_fitting
@pytest.mark.parametrize("sequence", ["surface-volume", "volume-surface"])
def test_surface_volume_order_and_geometry_swap_are_isolated(sequence):
    level_a, boundary_a, normal_a, analytic_a = circle_geometry(
        center=(2.0, 2.0), radius=0.9
    )
    level_b, boundary_b, normal_b, analytic_b = circle_geometry(
        center=(2.0, 2.0), radius=1.05
    )
    mesh_a = make_cartesian_mesh(4, 4, 4.0, 4.0, refine=1)
    mesh_b = make_cartesian_mesh(4, 4, 4.0, 4.0, refine=1)

    report_a = evaluate_cut(
        mesh_a,
        level_a,
        order=3,
        case_name=f"order-a-{sequence}",
        sequence=sequence,
        boundary_function=boundary_a,
        normal_function=normal_a,
    )
    report_b = evaluate_cut(
        mesh_b,
        level_b,
        order=3,
        case_name=f"order-b-{sequence}",
        sequence=sequence,
        boundary_function=boundary_b,
        normal_function=normal_b,
    )

    reference_a = evaluate_cut(
        make_cartesian_mesh(4, 4, 4.0, 4.0, refine=1),
        level_a,
        order=3,
        case_name="order-a-reference",
        boundary_function=boundary_a,
        normal_function=normal_a,
    )
    reference_b = evaluate_cut(
        make_cartesian_mesh(4, 4, 4.0, 4.0, refine=1),
        level_b,
        order=3,
        case_name="order-b-reference",
        boundary_function=boundary_b,
        normal_function=normal_b,
    )

    assert report_a.metrics.area == pytest.approx(reference_a.metrics.area, rel=1.0e-12)
    assert report_b.metrics.area == pytest.approx(reference_b.metrics.area, rel=1.0e-12)
    assert report_a.metrics.area != pytest.approx(report_b.metrics.area, rel=1.0e-3)
    assert_metrics_close(report_a, analytic_a, absolute_tolerance=3.0e-3)
    assert_metrics_close(report_b, analytic_b, absolute_tolerance=3.0e-3)


@requires_moment_fitting
def test_scaling_follows_cut_cells_and_memory_is_bounded():
    level, boundary, normal, _ = circle_geometry()
    reports = []
    for refinement in (1, 2, 3):
        mesh = make_cartesian_mesh(6, 6, 4.0, 4.0, refine=refinement)
        report = evaluate_cut(
            mesh,
            level,
            order=2,
            refinement=refinement,
            case_name=f"scaling-r{refinement}",
            boundary_function=boundary,
            normal_function=normal,
        )
        reports.append(report)

    cut_counts = [report.cut_elements for report in reports]
    assert cut_counts[0] > 0
    assert cut_counts[1] >= int(1.5 * cut_counts[0])
    assert cut_counts[2] >= int(1.5 * cut_counts[1])

    time_per_cut = [
        report.elapsed_seconds / max(report.cut_elements, 1) for report in reports
    ]
    assert time_per_cut[-1] <= 20.0 * time_per_cut[0] + 1.0
    assert reports[-1].peak_rss_mib < 512.0
    assert reports[-1].peak_python_mib < 128.0

    repeated = evaluate_cut(
        make_cartesian_mesh(6, 6, 4.0, 4.0, refine=2),
        level,
        order=2,
        case_name="scaling-repeat",
        boundary_function=boundary,
        normal_function=normal,
    )
    assert repeated.metrics.area == pytest.approx(reports[1].metrics.area, rel=1.0e-12)


def run_smoke_audit() -> int:
    if MomentFittingIntRules is None:
        print("SKIP: mfem.MomentFittingIntRules is unavailable; rebuild MFEM with LAPACK.")
        return 0

    level, boundary, normal, analytic = circle_geometry()
    circle_report = evaluate_cut(
        make_cartesian_mesh(4, 4, 4.0, 4.0, refine=1),
        level,
        order=2,
        case_name="smoke-circle-o2",
        boundary_function=boundary,
        normal_function=normal,
    )
    strip_matrix = np.array([[1.15, 0.35], [-0.25, 0.90]])
    strip_level, strip_boundary, strip_normal, strip_analytic = affine_strip_geometry(
        strip_matrix, half_width=THIN_EPS / 2.0
    )
    strip_report = evaluate_cut(
        make_affine_grid(6, 6, strip_matrix, np.array([1.0, 1.0]), refine=0),
        strip_level,
        order=2,
        case_name="smoke-affine-strip",
        boundary_function=strip_boundary,
        normal_function=strip_normal,
    )
    touch_level, _, _, _ = corner_shift_geometry(0.0)
    touch_report = evaluate_cut(make_corner_cell(), touch_level, order=2, case_name="smoke-touch")

    summary = {
        "circle": circle_report.to_dict(),
        "circle_analytic": analytic,
        "affine_strip": strip_report.to_dict(),
        "affine_strip_analytic": strip_analytic,
        "vertex_touch": touch_report.to_dict(),
    }
    print(json.dumps(summary, indent=2, sort_keys=True))

    assert_metrics_close(circle_report, analytic, absolute_tolerance=5.0e-3)
    assert_metrics_close(strip_report, strip_analytic, absolute_tolerance=5.0e-3)
    assert touch_report.metrics.area == 0.0
    return 0


if __name__ == "__main__":
    if "--pytest" in sys.argv:
        raise SystemExit(pytest.main([__file__, "-v", "-s"]))
    raise SystemExit(run_smoke_audit())
