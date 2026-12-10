"""Local, cut-cell quadrature for narrow layers on NGSolve meshes.

The module keeps the geometric decomposition and the numerical evaluation
separate.  A quadrature plan owns the sample locations and their element
attribution; evaluating a coefficient function never mutates the plan.
"""

from __future__ import annotations

import hashlib
import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence

import numpy as np


__all__ = [
    "LayerGeometry",
    "LayerSpec",
    "ThinLayer",
    "FluxProbe",
    "ElementRecord",
    "QuadraturePlan",
    "ThinLayerResult",
    "QuadraturePlanCache",
    "ThinLayerIntegrator",
    "ThinLayerStudy",
    "build_band_plan",
    "build_partition_plan",
    "evaluate_plan",
    "integrate_layer",
    "integrate_thin_layer",
    "integrate_whole_mesh",
    "robust_integrate",
    "mesh_signature",
    "clip_strip",
    "clip_halfplane",
    "split_polygon_line",
    "triangulate_polygon",
    "ThinLayerQuadrature",
    "CutCellThinLayerIntegrator",
    "LayerFluxIntegrator",
    "integrate_thin_layer_flux",
    "measure_thin_layer_fluxes",
]


_TRIANGLE_RULE_CACHE: dict[int, tuple[np.ndarray, np.ndarray]] = {}


def _volume_vorb() -> Any:
    import ngsolve as ngs

    return ngs.VOL


def _point2(point: Sequence[float]) -> np.ndarray:
    array = np.asarray(point, dtype=float)
    if array.shape != (2,):
        raise ValueError("This implementation supports two-dimensional points only")
    return array


def _normalize_normal(normal: Sequence[float]) -> tuple[float, float]:
    normal_array = _point2(normal)
    norm = float(np.linalg.norm(normal_array))
    if not math.isfinite(norm) or norm <= 0.0:
        raise ValueError("Layer normal must be a nonzero finite vector")
    normalized = normal_array / norm
    return float(normalized[0]), float(normalized[1])


def _clean_polygon(polygon: Sequence[Sequence[float]], tolerance: float = 1e-13) -> list[tuple[float, float]]:
    cleaned: list[tuple[float, float]] = []
    for point in polygon:
        x, y = float(point[0]), float(point[1])
        if not math.isfinite(x) or not math.isfinite(y):
            continue
        if not cleaned or math.hypot(x - cleaned[-1][0], y - cleaned[-1][1]) > tolerance:
            cleaned.append((x, y))
    while len(cleaned) > 1 and math.hypot(
        cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]
    ) <= tolerance:
        cleaned.pop()
    return cleaned


def _polygon_area(polygon: Sequence[Sequence[float]]) -> float:
    if len(polygon) < 3:
        return 0.0
    total = 0.0
    for index, current in enumerate(polygon):
        following = polygon[(index + 1) % len(polygon)]
        total += float(current[0]) * float(following[1]) - float(following[0]) * float(current[1])
    return 0.5 * abs(total)


def _segment_plane_intersection(
    start: Sequence[float],
    end: Sequence[float],
    normal: Sequence[float],
    rhs: float,
) -> tuple[float, float]:
    start_array = np.asarray(start, dtype=float)
    end_array = np.asarray(end, dtype=float)
    normal_array = np.asarray(normal, dtype=float)
    start_value = float(normal_array @ start_array)
    end_value = float(normal_array @ end_array)
    denominator = end_value - start_value
    if abs(denominator) < 1e-15:
        return tuple(start_array)  # type: ignore[return-value]
    fraction = (rhs - start_value) / denominator
    fraction = min(1.0, max(0.0, fraction))
    point = start_array + fraction * (end_array - start_array)
    return float(point[0]), float(point[1])


def clip_halfplane(
    polygon: Sequence[Sequence[float]],
    normal: Sequence[float],
    rhs: float,
    *,
    keep_ge: bool = True,
    tolerance: float = 1e-12,
) -> list[tuple[float, float]]:
    """Clip a convex polygon by ``dot(normal, p) >= rhs`` or ``<= rhs``."""
    normal_array = np.asarray(normal, dtype=float)
    points = [tuple(map(float, point)) for point in polygon]
    if not points:
        return []

    def inside(point: Sequence[float]) -> bool:
        value = float(normal_array @ np.asarray(point, dtype=float))
        return value >= rhs - tolerance if keep_ge else value <= rhs + tolerance

    output: list[tuple[float, float]] = []
    for index, current in enumerate(points):
        previous = points[index - 1]
        current_inside = inside(current)
        previous_inside = inside(previous)
        if current_inside:
            if not previous_inside:
                output.append(_segment_plane_intersection(previous, current, normal_array, rhs))
            output.append(current)
        elif previous_inside:
            output.append(_segment_plane_intersection(previous, current, normal_array, rhs))
    return _clean_polygon(output)


def split_polygon_line(
    polygon: Sequence[Sequence[float]],
    normal: Sequence[float],
    rhs: float,
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    lower = clip_halfplane(polygon, normal, rhs, keep_ge=False)
    upper = clip_halfplane(polygon, normal, rhs, keep_ge=True)
    return lower, upper


def clip_strip(
    polygon: Sequence[Sequence[float]],
    geometry: "LayerGeometry",
) -> list[tuple[float, float]]:
    clipped = clip_halfplane(
        polygon, geometry.normal, geometry.lower, keep_ge=True
    )
    return clip_halfplane(clipped, geometry.normal, geometry.upper, keep_ge=False)


def triangulate_polygon(polygon: Sequence[Sequence[float]]) -> list[tuple[tuple[float, float], ...]]:
    cleaned = _clean_polygon(polygon)
    if len(cleaned) < 3 or _polygon_area(cleaned) <= 1e-15:
        return []
    first = cleaned[0]
    triangles: list[tuple[tuple[float, float], ...]] = []
    for index in range(1, len(cleaned) - 1):
        triangle = (first, cleaned[index], cleaned[index + 1])
        if _polygon_area(triangle) > 1e-15:
            triangles.append(triangle)
    return triangles


@dataclass(frozen=True)
class LayerGeometry:
    """Geometric definition of an infinite straight strip in two dimensions."""

    normal: tuple[float, float]
    position: float
    thickness: float
    name: str = "thin-layer"

    def __post_init__(self) -> None:
        object.__setattr__(self, "normal", _normalize_normal(self.normal))
        if not math.isfinite(float(self.position)):
            raise ValueError("Layer position must be finite")
        if not math.isfinite(float(self.thickness)) or self.thickness < 0.0:
            raise ValueError("Layer thickness must be non-negative and finite")

    @property
    def half_width(self) -> float:
        return 0.5 * float(self.thickness)

    @property
    def lower(self) -> float:
        return float(self.position) - self.half_width

    @property
    def upper(self) -> float:
        return float(self.position) + self.half_width

    def signed_distance(self, point: Sequence[float]) -> float:
        return float(np.asarray(self.normal) @ _point2(point) - self.position)

    def key(self) -> tuple[Any, ...]:
        return (
            "layer-geometry-v1",
            self.normal[0],
            self.normal[1],
            float(self.position),
            float(self.thickness),
            self.name,
        )

    @classmethod
    def horizontal(
        cls,
        position: float,
        thickness: float = 0.02,
        name: str = "horizontal-layer",
    ) -> "LayerGeometry":
        return cls((0.0, 1.0), position, thickness, name)

    @classmethod
    def vertical(
        cls,
        position: float,
        thickness: float = 0.02,
        name: str = "vertical-layer",
    ) -> "LayerGeometry":
        return cls((1.0, 0.0), position, thickness, name)


@dataclass
class ThinLayer:
    """A strip geometry plus optional coefficient, sign and cache group."""

    geometry: LayerGeometry
    coefficient: Any = 1.0
    sign: float = 1.0
    group: str | None = None

    def __init__(
        self,
        position: float | None = None,
        thickness: float = 0.02,
        normal: Sequence[float] = (0.0, 1.0),
        *,
        geometry: LayerGeometry | None = None,
        coefficient: Any = 1.0,
        sign: float = 1.0,
        group: str | None = None,
        name: str = "thin-layer",
    ) -> None:
        if geometry is None:
            if position is None:
                raise TypeError("ThinLayer requires position or geometry")
            geometry = LayerGeometry(normal, position, thickness, name)
        self.geometry = geometry
        self.coefficient = coefficient
        self.sign = float(sign)
        self.group = group

    @property
    def name(self) -> str:
        return self.geometry.name

    def key(self) -> tuple[Any, ...]:
        return self.geometry.key()

    @classmethod
    def horizontal(
        cls,
        position: float,
        thickness: float = 0.02,
        *,
        coefficient: Any = 1.0,
        sign: float = 1.0,
        group: str | None = None,
        name: str = "horizontal-layer",
    ) -> "ThinLayer":
        return cls(
            geometry=LayerGeometry.horizontal(position, thickness, name),
            coefficient=coefficient,
            sign=sign,
            group=group,
        )

    @classmethod
    def vertical(
        cls,
        position: float,
        thickness: float = 0.02,
        *,
        coefficient: Any = 1.0,
        sign: float = 1.0,
        group: str | None = None,
        name: str = "vertical-layer",
    ) -> "ThinLayer":
        return cls(
            geometry=LayerGeometry.vertical(position, thickness, name),
            coefficient=coefficient,
            sign=sign,
            group=group,
        )


LayerSpec = LayerGeometry


@dataclass
class FluxProbe:
    """A named local flux component measured on one thin strip."""

    name: str
    integrand: Any
    layer: ThinLayer | LayerGeometry
    sign: float = 1.0
    group: str | None = None
    meaning: str = "local-thin-layer-flux"

    def geometry(self) -> LayerGeometry:
        return self.layer.geometry if isinstance(self.layer, ThinLayer) else self.layer

    def coefficient(self) -> Any:
        return self.layer.coefficient if isinstance(self.layer, ThinLayer) else 1.0

    def effective_sign(self) -> float:
        layer_sign = self.layer.sign if isinstance(self.layer, ThinLayer) else 1.0
        return float(self.sign) * float(layer_sign)

    def group_key(self) -> str | None:
        return self.group or (self.layer.group if isinstance(self.layer, ThinLayer) else None)


@dataclass
class ElementRecord:
    index: int
    number: int
    element_type: str
    value: Any
    point_count: int
    polygon_count: int = 0
    cache_hit: bool = False


@dataclass
class QuadraturePlan:
    key: str
    order: int
    samples: list[dict[str, Any]]
    n_elements: int
    polygon_count: int
    layer_key: tuple[Any, ...] | None = None
    cache_hit: bool = False

    def __len__(self) -> int:
        return len(self.samples)


@dataclass
class ThinLayerResult:
    total: Any
    components: dict[str, Any] = field(default_factory=dict)
    element_values: list[Any] = field(default_factory=list)
    element_records: list[ElementRecord] = field(default_factory=list)
    point_count: int = 0
    evaluations: int = 0
    polygon_count: int = 0
    method: str = "cut-cell-gauss"
    order: int = 20
    cache_hits: int = 0
    cache_misses: int = 0
    key: str | None = None
    run_id: str | None = None
    remainder: Any = None
    residual: Any = None
    error_estimate: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def consistency_error(self) -> float:
        if not self.element_values:
            return 0.0
        reconstructed = sum(self.element_values[1:], self.element_values[0])
        return float(np.max(np.abs(np.asarray(reconstructed, dtype=float) - np.asarray(self.total, dtype=float))))

    @property
    def component_sum(self) -> Any:
        if not self.components:
            return 0.0
        values = list(self.components.values())
        return sum(values[1:], values[0])

    def as_dict(self) -> dict[str, Any]:
        def convert(value: Any) -> Any:
            if isinstance(value, np.ndarray):
                return value.tolist()
            if isinstance(value, (np.floating, np.integer)):
                return value.item()
            if isinstance(value, dict):
                return {key: convert(item) for key, item in value.items()}
            if isinstance(value, (list, tuple)):
                return [convert(item) for item in value]
            return value

        return {
            "total": convert(self.total),
            "components": convert(self.components),
            "element_values": convert(self.element_values),
            "point_count": self.point_count,
            "evaluations": self.evaluations,
            "polygon_count": self.polygon_count,
            "method": self.method,
            "order": self.order,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "key": self.key,
            "run_id": self.run_id,
            "remainder": convert(self.remainder),
            "residual": convert(self.residual),
            "consistency_error": self.consistency_error,
            "metadata": convert(self.metadata),
        }


class QuadraturePlanCache:
    """Cache immutable plans only; coefficient values are evaluated afresh."""

    def __init__(self) -> None:
        self._plans: dict[str, QuadraturePlan] = {}
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> QuadraturePlan | None:
        plan = self._plans.get(key)
        if plan is None:
            self.misses += 1
            return None
        self.hits += 1
        plan.cache_hit = True
        return plan

    def put(self, plan: QuadraturePlan) -> None:
        self._plans[plan.key] = plan

    def clear(self) -> None:
        self._plans.clear()
        self.hits = 0
        self.misses = 0

    def __contains__(self, key: str) -> bool:
        return key in self._plans


def mesh_signature(mesh: Any) -> str:
    """Stable topology/geometry signature used by plan cache keys."""
    try:
        import ngsolve as ngs

        dimension = int(getattr(mesh, "dim", 2))
        n_elements = int(mesh.GetNE(ngs.VOL))
        n_vertices = int(mesh.nv)
        coordinates = np.asarray(
            [tuple(vertex.point)[:dimension] for vertex in mesh.vertices],
            dtype=float,
        )
        coordinate_hash = hashlib.sha256(coordinates.tobytes()).hexdigest()
        connectivity = [
            (str(element.type), tuple(int(vertex.nr) for vertex in element.vertices))
            for element in mesh.Elements(ngs.VOL)
        ]
        payload = repr((dimension, n_elements, n_vertices, coordinate_hash, connectivity))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
    except Exception:
        return f"mesh-object-{id(mesh)}"


def _triangle_rule(order: int) -> tuple[np.ndarray, np.ndarray]:
    if order not in _TRIANGLE_RULE_CACHE:
        import ngsolve as ngs

        if not isinstance(order, (int, np.integer)) or order < 1 or order > 40:
            raise ValueError("Triangle quadrature order must be an integer in [1, 40]")
        rule = ngs.IntegrationRule(ngs.ET.TRIG, int(order))
        points = np.asarray(rule.points, dtype=float)[:, :2]
        weights = np.asarray(rule.weights, dtype=float)
        _TRIANGLE_RULE_CACHE[int(order)] = (points, weights)
    return _TRIANGLE_RULE_CACHE[order]


def _element_polygon(mesh: Any, element: Any) -> list[tuple[float, float]]:
    if int(getattr(mesh, "dim", 2)) != 2:
        raise NotImplementedError("Thin-layer cut-cell integration currently supports 2D meshes")
    polygon: list[tuple[float, float]] = []
    for vertex_id in element.vertices:
        node = mesh.vertices[int(vertex_id.nr)]
        point = node.point
        polygon.append((float(point[0]), float(point[1])))
    if len(polygon) < 3:
        raise ValueError(f"Element {getattr(element, 'nr', '?')} is not a two-dimensional polygon")
    return _clean_polygon(polygon)


def _plan_key(mesh: Any, geometry_key: tuple[Any, ...], order: int, kind: str, lines: Sequence[tuple[Any, float]] = ()) -> str:
    payload = repr(
        (
            "thin-layer-plan-v1",
            kind,
            mesh_signature(mesh),
            int(order),
            geometry_key,
            tuple((normal, rhs) for normal, rhs in lines),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _append_triangle_samples(
    samples: list[dict[str, Any]],
    triangle: Sequence[Sequence[float]],
    order: int,
    *,
    element_index: int,
    element_number: int,
    element_type: str,
    cell_id: str,
) -> int:
    points, weights = _triangle_rule(order)
    first = np.asarray(triangle[0], dtype=float)
    second = np.asarray(triangle[1], dtype=float)
    third = np.asarray(triangle[2], dtype=float)
    edge1 = second - first
    edge2 = third - first
    determinant = float(edge1[0] * edge2[1] - edge1[1] * edge2[0])
    if abs(determinant) <= 1e-15:
        return 0
    count = 0
    for reference_point, reference_weight in zip(points, weights):
        physical = first + float(reference_point[0]) * edge1 + float(reference_point[1]) * edge2
        samples.append(
            {
                "element_index": element_index,
                "element_number": element_number,
                "element_type": element_type,
                "cell": cell_id,
                "x": float(physical[0]),
                "y": float(physical[1]),
                "weight": float(reference_weight) * abs(determinant),
            }
        )
        count += 1
    return count


def build_band_plan(
    mesh: Any,
    layer: ThinLayer | LayerGeometry,
    order: int = 20,
    cache: QuadraturePlanCache | None = None,
) -> QuadraturePlan:
    geometry = layer.geometry if isinstance(layer, ThinLayer) else layer
    key = _plan_key(mesh, geometry.key(), order, "band")
    if cache is not None:
        cached = cache.get(key)
        if cached is not None:
            return cached

    samples: list[dict[str, Any]] = []
    polygon_count = 0
    element_count = 0
    elements = list(mesh.Elements(_volume_vorb()))
    for element_index, element in enumerate(elements):
        polygon = _element_polygon(mesh, element)
        band = clip_strip(polygon, geometry)
        triangles = triangulate_polygon(band)
        if not triangles:
            continue
        element_count += 1
        for cell_index, triangle in enumerate(triangles):
            polygon_count += 1
            _append_triangle_samples(
                samples,
                triangle,
                order,
                element_index=element_index,
                element_number=int(getattr(element, "nr", element_index)),
                element_type=str(element.type),
                cell_id=f"band-{element_index}-{cell_index}",
            )

    plan = QuadraturePlan(
        key=key,
        order=int(order),
        samples=samples,
        n_elements=len(elements),
        polygon_count=polygon_count,
        layer_key=geometry.key(),
    )
    if cache is not None:
        cache.put(plan)
    return plan


def _boundary_lines(layers: Sequence[ThinLayer | LayerGeometry]) -> list[tuple[tuple[float, float], float, str]]:
    lines: list[tuple[tuple[float, float], float, str]] = []
    for layer in layers:
        geometry = layer.geometry if isinstance(layer, ThinLayer) else layer
        lines.append((geometry.normal, geometry.lower, geometry.name))
        lines.append((geometry.normal, geometry.upper, geometry.name))
    return lines


def build_partition_plan(
    mesh: Any,
    layers: Sequence[ThinLayer | LayerGeometry] = (),
    order: int = 20,
    base_order: int = 5,
    cache: QuadraturePlanCache | None = None,
) -> QuadraturePlan:
    """Build a whole-mesh plan whose cell boundaries align with layer edges."""
    line_specs = _boundary_lines(layers)
    lines_for_key = [(normal, rhs) for normal, rhs, _ in line_specs]
    geometry_key = tuple(
        geometry.key()
        for layer in layers
        for geometry in [layer.geometry if isinstance(layer, ThinLayer) else layer]
    )
    key = _plan_key(mesh, geometry_key, order, "partition", lines_for_key)
    if cache is not None:
        cached = cache.get(key)
        if cached is not None:
            return cached

    import ngsolve as ngs

    samples: list[dict[str, Any]] = []
    polygon_count = 0
    elements = list(mesh.Elements(_volume_vorb()))
    for element_index, element in enumerate(elements):
        polygon = _element_polygon(mesh, element)
        active_lines = [
            (normal, rhs, name)
            for normal, rhs, name in line_specs
            if _polygon_intersects_line(polygon, normal, rhs)
        ]
        if not active_lines:
            rule = ngs.IntegrationRule(element.type, int(base_order))
            trafo = mesh.GetTrafo(element)
            for ip in rule:
                mapped = trafo(ip)
                point = mapped.point
                samples.append(
                    {
                        "element_index": element_index,
                        "element_number": int(getattr(element, "nr", element_index)),
                        "element_type": str(element.type),
                        "cell": "native",
                        "x": float(point[0]),
                        "y": float(point[1]),
                        "weight": float(ip.weight) * float(mapped.measure),
                    }
                )
            polygon_count += 1
            continue

        cells = [polygon]
        for normal, rhs, _name in active_lines:
            next_cells: list[list[tuple[float, float]]] = []
            for cell in cells:
                lower, upper = split_polygon_line(cell, normal, rhs)
                if _polygon_area(lower) > 1e-15:
                    next_cells.append(lower)
                if _polygon_area(upper) > 1e-15:
                    next_cells.append(upper)
            cells = next_cells

        for cell_index, cell in enumerate(cells):
            triangles = triangulate_polygon(cell)
            for triangle_index, triangle in enumerate(triangles):
                polygon_count += 1
                _append_triangle_samples(
                    samples,
                    triangle,
                    order,
                    element_index=element_index,
                    element_number=int(getattr(element, "nr", element_index)),
                    element_type=str(element.type),
                    cell_id=f"partition-{element_index}-{cell_index}-{triangle_index}",
                )

    plan = QuadraturePlan(
        key=key,
        order=int(order),
        samples=samples,
        n_elements=len(elements),
        polygon_count=polygon_count,
        layer_key=geometry_key,
    )
    if cache is not None:
        cache.put(plan)
    return plan


def _polygon_intersects_line(polygon: Sequence[Sequence[float]], normal: Sequence[float], rhs: float) -> bool:
    values = [float(np.asarray(normal) @ np.asarray(point, dtype=float)) for point in polygon]
    if any(abs(value - rhs) <= 1e-12 for value in values):
        return True
    return min(values) < rhs - 1e-12 and max(values) > rhs + 1e-12


def evaluate_value(integrand: Any, x: float, y: float, mesh: Any | None = None) -> Any:
    if integrand is None:
        return 1.0
    if isinstance(integrand, (int, float, complex, np.number)):
        return integrand
    is_ngsolve_cf = False
    try:
        import ngsolve as ngs

        is_ngsolve_cf = isinstance(integrand, ngs.CoefficientFunction)
    except Exception:
        is_ngsolve_cf = False
    if is_ngsolve_cf:
        if mesh is None:
            raise ValueError("A NGSolve CoefficientFunction requires the mesh for evaluation")
        mesh_point = mesh(float(x), float(y))
        value = integrand(mesh_point)
        if isinstance(value, tuple):
            return np.asarray(value, dtype=float)
        return value
    if callable(integrand):
        try:
            return integrand(float(x), float(y))
        except TypeError:
            return integrand((float(x), float(y)))
    return integrand


def _to_scalar(value: Any) -> Any:
    array = np.asarray(value)
    if array.ndim == 0:
        return array.item()
    return array


def evaluate_plan(
    plan: QuadraturePlan,
    integrand: Any,
    mesh: Any | None = None,
    *,
    scale: Any = 1.0,
    sign: float = 1.0,
    component_name: str | None = None,
    run_id: str | None = None,
) -> ThinLayerResult:
    total: Any = None
    element_totals: list[Any] = [None] * plan.n_elements
    element_points = [0] * plan.n_elements
    element_polygons: dict[int, set[str]] = {}
    element_types: dict[int, str] = {}
    element_numbers: dict[int, int] = {}
    evaluations = 0

    for sample in plan.samples:
        value = evaluate_value(integrand, sample["x"], sample["y"], mesh)
        weighted = np.asarray(value, dtype=float) * float(sample["weight"]) * float(sign) * np.asarray(scale, dtype=float)
        if total is None:
            total = np.zeros_like(weighted)
        total = total + weighted
        index = int(sample["element_index"])
        element_types[index] = str(sample.get("element_type", ""))
        element_numbers[index] = int(sample.get("element_number", index))
        if element_totals[index] is None:
            element_totals[index] = np.zeros_like(weighted)
        element_totals[index] = element_totals[index] + weighted
        element_points[index] += 1
        element_polygons.setdefault(index, set()).add(str(sample["cell"]))
        evaluations += 1

    if total is None:
        total = 0.0
        element_totals = [0.0] * plan.n_elements
    else:
        element_totals = [0.0 if value is None else value for value in element_totals]

    records: list[ElementRecord] = []
    for index, value in enumerate(element_totals):
        records.append(
            ElementRecord(
                index=index,
                number=element_numbers.get(index, index),
                element_type=element_types.get(index, ""),
                value=_to_scalar(value),
                point_count=element_points[index],
                polygon_count=len(element_polygons.get(index, ())),
                cache_hit=plan.cache_hit,
            )
        )

    result = ThinLayerResult(
        total=_to_scalar(total),
        components={component_name: _to_scalar(total)} if component_name else {},
        element_values=[_to_scalar(value) for value in element_totals],
        element_records=records,
        point_count=len(plan.samples),
        evaluations=evaluations,
        polygon_count=plan.polygon_count,
        method="cut-cell-gauss",
        order=plan.order,
        cache_hits=1 if plan.cache_hit else 0,
        cache_misses=0 if plan.cache_hit else 1,
        key=plan.key,
        run_id=run_id,
        metadata={"plan_cache_hit": plan.cache_hit},
    )
    return result


def _unpack_layer(layer: ThinLayer | LayerGeometry) -> tuple[LayerGeometry, Any, float, str | None]:
    if isinstance(layer, ThinLayer):
        return layer.geometry, layer.coefficient, layer.sign, layer.group
    return layer, 1.0, 1.0, None


def integrate_layer(
    integrand: Any,
    mesh: Any,
    layer: ThinLayer | LayerGeometry,
    order: int = 20,
    *,
    cache: QuadraturePlanCache | None = None,
    scale: Any = None,
    sign: float | None = None,
    run_id: str | None = None,
) -> ThinLayerResult:
    geometry, coefficient, layer_sign, _group = _unpack_layer(layer)
    effective_scale = coefficient if scale is None else np.asarray(scale, dtype=float) * np.asarray(coefficient, dtype=float)
    effective_sign = layer_sign if sign is None else float(sign) * layer_sign
    plan = build_band_plan(mesh, geometry, order=order, cache=cache)
    result = evaluate_plan(
        plan,
        integrand,
        mesh,
        scale=effective_scale,
        sign=effective_sign,
        component_name=geometry.name,
        run_id=run_id,
    )
    result.metadata["layer_key"] = geometry.key()
    result.metadata["coefficient_group"] = getattr(layer, "group", None)
    return result


def integrate_thin_layer(
    integrand: Any,
    mesh: Any,
    layer: ThinLayer | LayerGeometry | None = None,
    *,
    layers: Sequence[ThinLayer | LayerGeometry] = (),
    order: int = 20,
    cache: QuadraturePlanCache | None = None,
) -> ThinLayerResult:
    if layer is not None:
        return integrate_layer(integrand, mesh, layer, order=order, cache=cache)
    if not layers:
        return robust_integrate(integrand, mesh)
    combined = ThinLayerResult(total=0.0, method="multi-layer-cut-cell-gauss", order=order)
    for current_layer in layers:
        current = integrate_layer(integrand, mesh, current_layer, order=order, cache=cache)
        name = current_layer.name if isinstance(current_layer, ThinLayer) else current_layer.name
        combined.components[name] = current.total
        combined.total = np.asarray(combined.total) + np.asarray(current.total)
        combined.point_count += current.point_count
        combined.evaluations += current.evaluations
        combined.polygon_count += current.polygon_count
        combined.cache_hits += current.cache_hits
        combined.cache_misses += current.cache_misses
    combined.total = _to_scalar(combined.total)
    combined.residual = 0.0
    return combined


def integrate_whole_mesh(
    integrand: Any,
    mesh: Any,
    layers: Sequence[ThinLayer | LayerGeometry] = (),
    *,
    order: int = 20,
    base_order: int = 5,
    cache: QuadraturePlanCache | None = None,
) -> ThinLayerResult:
    if not layers:
        return robust_integrate(integrand, mesh, order=base_order)
    plan = build_partition_plan(mesh, layers, order=order, base_order=base_order, cache=cache)
    return evaluate_plan(plan, integrand, mesh)


def robust_integrate(integrand: Any, mesh: Any, order: int = 5) -> ThinLayerResult:
    import ngsolve as ngs

    value = ngs.Integrate(integrand, mesh, order=order)
    try:
        element_values = list(
            ngs.Integrate(integrand, mesh, order=order, element_wise=True)
        )
    except Exception:
        element_values = []
    point_count = 0
    try:
        for element in mesh.Elements(ngs.VOL):
            point_count += len(ngs.IntegrationRule(element.type, int(order)))
    except Exception:
        point_count = 0
    return ThinLayerResult(
        total=value,
        components={"whole-mesh": value},
        element_values=element_values,
        point_count=point_count,
        evaluations=point_count,
        method="ngsolve-native",
        order=int(order),
        key=f"native-{mesh_signature(mesh)}-{order}",
        metadata={"native_element_wise_sum": float(np.sum(np.asarray(element_values, dtype=float)))},
    )


class ThinLayerIntegrator:
    """Reusable integrator with an immutable plan cache and point budget."""

    def __init__(
        self,
        order: int = 20,
        *,
        cache_plans: bool = True,
        point_budget: int | None = 90_000,
        base_order: int = 5,
    ) -> None:
        self.order = int(order)
        self.base_order = int(base_order)
        self.point_budget = point_budget
        self.cache = QuadraturePlanCache() if cache_plans else None

    def integrate_layer(
        self,
        integrand: Any,
        mesh: Any,
        layer: ThinLayer | LayerGeometry,
        *,
        order: int | None = None,
        sign: float | None = None,
        scale: Any = None,
        run_id: str | None = None,
    ) -> ThinLayerResult:
        result = integrate_layer(
            integrand,
            mesh,
            layer,
            order=self.order if order is None else int(order),
            cache=self.cache,
            sign=sign,
            scale=scale,
            run_id=run_id,
        )
        self._check_budget(result)
        return result

    def integrate_mesh(
        self,
        integrand: Any,
        mesh: Any,
        layers: Sequence[ThinLayer | LayerGeometry] = (),
        *,
        order: int | None = None,
    ) -> ThinLayerResult:
        result = integrate_whole_mesh(
            integrand,
            mesh,
            layers,
            order=self.order if order is None else int(order),
            base_order=self.base_order,
            cache=self.cache,
        )
        self._check_budget(result)
        return result

    def build_plan(
        self,
        mesh: Any,
        layer: ThinLayer | LayerGeometry,
        *,
        order: int | None = None,
    ) -> QuadraturePlan:
        return build_band_plan(
            mesh,
            layer,
            order=self.order if order is None else int(order),
            cache=self.cache,
        )

    def clear_cache(self) -> None:
        if self.cache is not None:
            self.cache.clear()

    def _check_budget(self, result: ThinLayerResult) -> None:
        if self.point_budget is not None and result.point_count > self.point_budget:
            raise ValueError(
                f"Thin-layer quadrature used {result.point_count} points; "
                f"budget is {self.point_budget}"
            )


class ThinLayerStudy:
    """Collect independent local flux runs and replay retained run records."""

    def __init__(
        self,
        mesh: Any | None = None,
        *,
        order: int = 20,
        cache_plans: bool = True,
        point_budget: int | None = 90_000,
    ) -> None:
        self.mesh = mesh
        self.integrator = ThinLayerIntegrator(
            order,
            cache_plans=cache_plans,
            point_budget=point_budget,
        )
        self.probes: dict[str, FluxProbe] = {}
        self.runs: dict[str, ThinLayerResult] = {}
        self._specs: dict[str, FluxProbe] = {}
        self._counter = 0

    def add_probe(self, probe: FluxProbe) -> "ThinLayerStudy":
        self.probes[probe.name] = probe
        return self

    def measure_probe(
        self,
        probe: FluxProbe | str,
        mesh: Any | None = None,
        *,
        integrand: Any | None = None,
    ) -> ThinLayerResult:
        if isinstance(probe, str):
            probe = self.probes[probe]
        active_mesh = self.mesh if mesh is None else mesh
        if active_mesh is None:
            raise ValueError("A mesh is required to measure a probe")
        self._counter += 1
        run_id = f"thin-layer-run-{self._counter:04d}-{uuid.uuid4().hex[:8]}"
        result = self.integrator.integrate_layer(
            integrand if integrand is not None else probe.integrand,
            active_mesh,
            probe.layer,
            order=self.integrator.order,
            sign=probe.sign,
            run_id=run_id,
        )
        result.components = {probe.name: result.total}
        result.metadata["probe_name"] = probe.name
        result.metadata["probe_meaning"] = probe.meaning
        result.metadata["coefficient_group"] = probe.group_key()
        result.metadata["attribution"] = [
            {
                "element_index": record.index,
                "element_number": record.number,
                "point_count": record.point_count,
                "polygon_count": record.polygon_count,
            }
            for record in result.element_records
            if record.point_count
        ]
        self.runs[run_id] = result
        self._specs[run_id] = probe
        return result

    def measure(
        self,
        probes: Sequence[FluxProbe] | None = None,
        mesh: Any | None = None,
        *,
        background: Any = None,
        background_order: int = 5,
    ) -> ThinLayerResult:
        selected = list(probes) if probes is not None else list(self.probes.values())
        if not selected:
            raise ValueError("At least one FluxProbe is required")
        active_mesh = self.mesh if mesh is None else mesh
        if active_mesh is None:
            raise ValueError("A mesh is required to measure probes")

        components: dict[str, Any] = {}
        probe_results: dict[str, ThinLayerResult] = {}
        total = np.float64(0.0)
        point_count = 0
        cache_hits = 0
        cache_misses = 0
        for probe in selected:
            result = self.measure_probe(probe, active_mesh)
            components[probe.name] = result.total
            probe_results[probe.name] = result
            total = total + np.asarray(result.total, dtype=float)
            point_count += result.point_count
            cache_hits += result.cache_hits
            cache_misses += result.cache_misses

        remainder: Any = None
        if background is not None:
            remainder_result = robust_integrate(background, active_mesh, order=background_order)
            remainder = remainder_result.total
            total = total + np.asarray(remainder, dtype=float)
            point_count += remainder_result.point_count

        residual = np.asarray(total, dtype=float) - sum(
            (np.asarray(value, dtype=float) for value in components.values()),
            np.float64(0.0),
        )
        if background is not None:
            residual = residual - np.asarray(remainder, dtype=float)
        else:
            residual = np.float64(0.0)

        combined = ThinLayerResult(
            total=_to_scalar(total),
            components=components,
            point_count=point_count,
            evaluations=point_count,
            method="thin-layer-study",
            order=self.integrator.order,
            cache_hits=cache_hits,
            cache_misses=cache_misses,
            remainder=remainder,
            residual=_to_scalar(residual),
            metadata={
                "probe_results": {name: result.run_id for name, result in probe_results.items()},
                "probe_run_ids": {name: result.run_id for name, result in probe_results.items()},
            },
        )
        return combined

    def replay(self, run_id: str) -> ThinLayerResult:
        if run_id not in self._specs:
            raise KeyError(f"Unknown run id: {run_id}")
        probe = self._specs[run_id]
        return self.measure_probe(probe, self.mesh)

    def clear_cache(self) -> None:
        self.integrator.clear_cache()


ThinLayerQuadrature = ThinLayerIntegrator
CutCellThinLayerIntegrator = ThinLayerIntegrator
LayerFluxIntegrator = ThinLayerIntegrator


def integrate_thin_layer_flux(
    integrand: Any,
    mesh: Any,
    layer: ThinLayer | LayerGeometry,
    *,
    order: int = 20,
    cache: QuadraturePlanCache | None = None,
) -> ThinLayerResult:
    return integrate_layer(integrand, mesh, layer, order=order, cache=cache)


def measure_thin_layer_fluxes(
    probes: Sequence[FluxProbe],
    mesh: Any,
    *,
    order: int = 20,
    background: Any = None,
) -> ThinLayerResult:
    study = ThinLayerStudy(mesh, order=order)
    return study.measure(probes, mesh, background=background)
