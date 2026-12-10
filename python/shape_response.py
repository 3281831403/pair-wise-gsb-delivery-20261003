"""State-consistent volume, boundary and mixed shape-response calculations.

The helpers in this module keep the scalar volume and boundary contributions
and the two-direction mixed second response tied to one actual mesh
deformation.  Geometry identity is derived from the deformation degrees of
freedom, never from a parameter name, display value, coefficient name or DOF
number.
"""

from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Optional


_UNSET = object()


class ShapeResponseError(RuntimeError):
    """Base class for shape-response state errors."""


class ShapeTrialRejected(ShapeResponseError):
    """Raised when a candidate shape fails the caller's acceptance predicate."""


@dataclass(frozen=True)
class ShapeGeometryKey:
    mesh_id: int
    digest: str
    ndof: int
    dimension: int

    def as_tuple(self) -> tuple[Any, ...]:
        return (self.mesh_id, self.digest, self.ndof, self.dimension)


@dataclass(frozen=True)
class ShapeGeometrySnapshot:
    key: ShapeGeometryKey
    label: Optional[str]
    parameters: dict[str, Any]
    volume: float
    boundary: float
    total: float
    assemble_seconds: float
    cache_hit: bool


@dataclass(frozen=True)
class MixedShapeResponse:
    """All caller-facing values for one confirmed geometry and direction pair."""

    geometry: ShapeGeometrySnapshot
    mixed_volume: float
    mixed_boundary: float
    mixed: float
    direction_a_digest: str
    direction_b_digest: str
    query_seconds: float
    cache_hit: bool

    @property
    def volume(self) -> float:
        return self.geometry.volume

    @property
    def boundary(self) -> float:
        return self.geometry.boundary

    @property
    def total(self) -> float:
        return self.geometry.total

    @property
    def mixed_second_order(self) -> float:
        return self.mixed


def vector_digest(vector: Any) -> tuple[str, int]:
    """Return a content fingerprint for a real NGSolve vector/GridFunction."""
    if hasattr(vector, "vec"):
        vector = vector.vec
    import numpy as np

    values = np.asarray(vector.FV().NumPy(), dtype=np.float64)
    digest = hashlib.blake2b(values.tobytes(order="C"), digest_size=16).hexdigest()
    return digest, int(values.size)


def geometry_key(mesh: Any, deformation: Any) -> ShapeGeometryKey:
    """Build a content-based key for the mesh and its current deformation."""
    mesh_id = id(mesh)
    dimension = int(getattr(mesh, "dim", getattr(mesh, "dimension", 2)))
    if deformation is None:
        return ShapeGeometryKey(mesh_id, "identity", 0, dimension)
    digest, ndof = vector_digest(deformation)
    return ShapeGeometryKey(mesh_id, digest, ndof, dimension)


class ShapeResponseService:
    """Compute and cache shape responses with transactional geometry state.

    Parameters
    ----------
    mesh:
        NGSolve mesh whose deformation is the current geometry state.
    volume_integral:
        ``CoefficientFunction * dx`` expression for the plate volume term.
    boundary_integral:
        Optional ``CoefficientFunction * ds`` expression for the boundary term.
    direction_space:
        FESpace containing the two shape-direction GridFunctions.  If omitted,
        the deformation GridFunction's space is used.
    cache_size:
        Maximum number of complete geometry assemblies retained by the LRU
        cache.  The last accepted record remains strongly referenced until a
        rollback or a newer accepted state replaces it.
    compile_derivatives:
        Compile the automatically generated second shape-derivative trees.
    """

    def __init__(
        self,
        mesh: Any,
        volume_integral: Any,
        boundary_integral: Optional[Any] = None,
        direction_space: Any = None,
        *,
        cache_size: int = 8,
        compile_derivatives: bool = True,
    ) -> None:
        self.mesh = mesh
        self.volume_integral = volume_integral
        self.boundary_integral = boundary_integral
        self.direction_space = direction_space
        self.cache_size = max(1, int(cache_size))
        self.compile_derivatives = bool(compile_derivatives)

        self._cache: OrderedDict[tuple[Any, ...], GeometryRecord] = OrderedDict()
        self._current_record: Optional[GeometryRecord] = None
        self._last_good_record: Optional[GeometryRecord] = None
        self._last_good_deformation: Any = None
        self._revision = 0
        self.last_rejection: Optional[dict[str, Any]] = None

    @property
    def current(self) -> Optional[GeometryRecord]:
        return self._current_record

    @property
    def last_good(self) -> Optional[GeometryRecord]:
        return self._last_good_record

    @property
    def revision(self) -> int:
        return self._revision

    def cache_info(self) -> dict[str, int]:
        return {"entries": len(self._cache), "capacity": self.cache_size}

    def clear_cache(self, *, keep_last_good: bool = True) -> None:
        keys = list(self._cache)
        for key in keys:
            record = self._cache[key]
            if keep_last_good and record is self._last_good_record:
                continue
            del self._cache[key]

    def _key_for(self, deformation: Any) -> ShapeGeometryKey:
        return geometry_key(self.mesh, deformation)

    def _cache_get(self, key: ShapeGeometryKey) -> Optional[GeometryRecord]:
        cached = self._cache.get(key.as_tuple())
        if cached is not None:
            self._cache.move_to_end(key.as_tuple())
        return cached

    def _cache_put(self, record: GeometryRecord) -> None:
        key = record.key.as_tuple()
        self._cache[key] = record
        self._cache.move_to_end(key)
        while len(self._cache) > self.cache_size:
            self._cache.popitem(last=False)

    def _build_record(
        self,
        deformation: Any,
        key: ShapeGeometryKey,
        label: Optional[str],
        parameters: Optional[dict[str, Any]],
    ) -> GeometryRecord:
        import ngsolve

        space = self.direction_space
        if space is None and deformation is not None:
            space = getattr(deformation, "space", None)
        if space is None:
            raise ShapeResponseError(
                "A direction_space or a deformation GridFunction is required "
                "for the undeformed geometry"
            )

        previous_deformation = self.mesh.deformation
        if deformation is None:
            self.mesh.UnsetDeformation()
        else:
            self.mesh.SetDeformation(deformation)

        started = time.perf_counter()
        try:
            volume_value = float(ngsolve.Integrate(self.volume_integral, self.mesh))
            boundary_value = 0.0
            if self.boundary_integral is not None:
                boundary_value = float(
                    ngsolve.Integrate(self.boundary_integral, self.mesh)
                )

            trial, test = space.TnT()
            volume_hessian = ngsolve.BilinearForm(space)
            volume_derivative = self.volume_integral.DiffShape(test).DiffShape(trial)
            if self.compile_derivatives:
                volume_derivative = volume_derivative.Compile()
            volume_hessian += volume_derivative

            boundary_hessian = None
            if self.boundary_integral is not None:
                boundary_hessian = ngsolve.BilinearForm(space)
                boundary_derivative = (
                    self.boundary_integral.DiffShape(test).DiffShape(trial)
                )
                if self.compile_derivatives:
                    boundary_derivative = boundary_derivative.Compile()
                boundary_hessian += boundary_derivative

            assembly_started = time.perf_counter()
            volume_hessian.Assemble()
            if boundary_hessian is not None:
                boundary_hessian.Assemble()
            assemble_seconds = time.perf_counter() - assembly_started
            total_seconds = time.perf_counter() - started

            return GeometryRecord(
                key=key,
                label=label,
                parameters=dict(parameters or {}),
                deformation=deformation,
                volume=volume_value,
                boundary=boundary_value,
                total=volume_value + boundary_value,
                volume_hessian=volume_hessian,
                boundary_hessian=boundary_hessian,
                assemble_seconds=assemble_seconds,
                build_seconds=total_seconds,
            )
        finally:
            if previous_deformation is None:
                self.mesh.UnsetDeformation()
            else:
                self.mesh.SetDeformation(previous_deformation)

    def record_for(
        self,
        deformation: Any = _UNSET,
        *,
        label: Optional[str] = None,
        parameters: Optional[dict[str, Any]] = None,
    ) -> tuple[GeometryRecord, bool]:
        """Return the atomic assembly for a geometry, using the content cache."""
        if deformation is _UNSET:
            deformation = self.mesh.deformation
        key = self._key_for(deformation)
        cached = self._cache_get(key)
        if cached is not None:
            return cached, True
        record = self._build_record(deformation, key, label, parameters)
        self._cache_put(record)
        return record, False

    @staticmethod
    def _vector(direction: Any) -> Any:
        return direction.vec if hasattr(direction, "vec") else direction

    def _mixed_pair(
        self,
        record: GeometryRecord,
        direction_a: Any,
        direction_b: Any,
    ) -> tuple[float, float, float, str, str]:
        import ngsolve

        vec_a = self._vector(direction_a)
        vec_b = self._vector(direction_b)

        mixed_volume = float(
            ngsolve.InnerProduct(vec_a, record.volume_hessian.mat * vec_b)
        )
        if record.boundary_hessian is None:
            mixed_boundary = 0.0
        else:
            mixed_boundary = float(
                ngsolve.InnerProduct(vec_a, record.boundary_hessian.mat * vec_b)
            )

        digest_a = vector_digest(vec_a)[0]
        digest_b = vector_digest(vec_b)[0]
        return (
            mixed_volume,
            mixed_boundary,
            mixed_volume + mixed_boundary,
            digest_a,
            digest_b,
        )

    def evaluate(
        self,
        direction_a: Any,
        direction_b: Any,
        deformation: Any = _UNSET,
        *,
        label: Optional[str] = None,
        parameters: Optional[dict[str, Any]] = None,
    ) -> MixedShapeResponse:
        """Compute volume, boundary and mixed response for one geometry."""
        query_started = time.perf_counter()
        record, cache_hit = self.record_for(
            deformation, label=label, parameters=parameters
        )
        mixed_volume, mixed_boundary, mixed, digest_a, digest_b = self._mixed_pair(
            record, direction_a, direction_b
        )
        query_seconds = time.perf_counter() - query_started
        snapshot = ShapeGeometrySnapshot(
            key=record.key,
            label=record.label,
            parameters=record.parameters,
            volume=record.volume,
            boundary=record.boundary,
            total=record.total,
            assemble_seconds=record.assemble_seconds,
            cache_hit=cache_hit,
        )
        return MixedShapeResponse(
            geometry=snapshot,
            mixed_volume=mixed_volume,
            mixed_boundary=mixed_boundary,
            mixed=mixed,
            direction_a_digest=digest_a,
            direction_b_digest=digest_b,
            query_seconds=query_seconds,
            cache_hit=cache_hit,
        )

    def publish(
        self,
        deformation: Any = _UNSET,
        direction_a: Any = None,
        direction_b: Any = None,
        *,
        label: Optional[str] = None,
        parameters: Optional[dict[str, Any]] = None,
        accept: Optional[Callable[[GeometryRecord], bool]] = None,
    ) -> Any:
        """Atomically evaluate and confirm a candidate shape.

        A rejected predicate or an assembly exception leaves the previous
        accepted shape, mesh deformation and result record untouched.
        """
        if deformation is _UNSET:
            deformation = self.mesh.deformation
        record, _ = self.record_for(deformation, label=label, parameters=parameters)

        if accept is not None and not accept(record):
            self.last_rejection = {
                "key": record.key.as_tuple(),
                "label": label,
                "volume": record.volume,
                "boundary": record.boundary,
                "total": record.total,
            }
            raise ShapeTrialRejected(
                f"Shape candidate {record.key.digest[:12]} was rejected; "
                "the last accepted geometry remains active"
            )

        self._revision += 1
        self._current_record = record
        self._last_good_record = record
        self._last_good_deformation = deformation
        self.last_rejection = None

        if deformation is None:
            self.mesh.UnsetDeformation()
        else:
            self.mesh.SetDeformation(deformation)

        if direction_a is not None and direction_b is not None:
            return self.evaluate(
                direction_a,
                direction_b,
                deformation,
                label=label,
                parameters=parameters,
            )
        return record

    update = publish
    commit = publish

    def rollback(self) -> GeometryRecord:
        """Restore the mesh and current record to the last accepted shape."""
        if self._last_good_record is None:
            raise ShapeResponseError("No accepted shape is available for rollback")
        self._current_record = self._last_good_record
        if self._last_good_deformation is None:
            self.mesh.UnsetDeformation()
        else:
            self.mesh.SetDeformation(self._last_good_deformation)
        return self._last_good_record

    def last_good_response(
        self, direction_a: Any, direction_b: Any
    ) -> MixedShapeResponse:
        if self._last_good_record is None:
            raise ShapeResponseError("No accepted shape result is available")
        record = self._last_good_record
        mixed_volume, mixed_boundary, mixed, digest_a, digest_b = self._mixed_pair(
            record, direction_a, direction_b
        )
        snapshot = ShapeGeometrySnapshot(
            key=record.key,
            label=record.label,
            parameters=record.parameters,
            volume=record.volume,
            boundary=record.boundary,
            total=record.total,
            assemble_seconds=record.assemble_seconds,
            cache_hit=True,
        )
        return MixedShapeResponse(
            geometry=snapshot,
            mixed_volume=mixed_volume,
            mixed_boundary=mixed_boundary,
            mixed=mixed,
            direction_a_digest=digest_a,
            direction_b_digest=digest_b,
            query_seconds=0.0,
            cache_hit=True,
        )


class GeometryRecord:
    """Cached assembly and scalar contributions for one geometry key."""

    def __init__(
        self,
        *,
        key: ShapeGeometryKey,
        label: Optional[str],
        parameters: dict[str, Any],
        deformation: Any,
        volume: float,
        boundary: float,
        total: float,
        volume_hessian: Any,
        boundary_hessian: Optional[Any],
        assemble_seconds: float,
        build_seconds: float,
    ) -> None:
        self.key = key
        self.label = label
        self.parameters = parameters
        self.deformation = deformation
        self.volume = volume
        self.boundary = boundary
        self.total = total
        self.volume_hessian = volume_hessian
        self.boundary_hessian = boundary_hessian
        self.assemble_seconds = assemble_seconds
        self.build_seconds = build_seconds


ShapeResponseCache = ShapeResponseService
ShapeOptimizationState = ShapeResponseService


def shape_mixed_response(
    mesh: Any,
    volume_integral: Any,
    boundary_integral: Optional[Any],
    direction_a: Any,
    direction_b: Any,
    deformation: Any = _UNSET,
    *,
    cache_size: int = 8,
    compile_derivatives: bool = True,
) -> MixedShapeResponse:
    """Convenience one-shot wrapper around :class:`ShapeResponseService`."""
    service = ShapeResponseService(
        mesh,
        volume_integral,
        boundary_integral,
        direction_space=getattr(direction_a, "space", None),
        cache_size=cache_size,
        compile_derivatives=compile_derivatives,
    )
    return service.evaluate(
        direction_a, direction_b, deformation=deformation
    )
