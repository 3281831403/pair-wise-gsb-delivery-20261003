"""Auditable mixed-resolution serial DG Euler verification for PyMFEM.

This module implements the end-to-end behaviour requested for the serial
Python DG entry point:

* a periodic one-dimensional domain with deliberately different cell sizes
  (a steep pulse is placed across the coarse/fine transition);
* a constant equilibrium field that must stay constant for the same number
  of time steps as the steep-front run;
* positivity/finiteness checks on density and pressure after every step;
* periodic total-quantity drift measured against the initial total
  (acceptance limit 1e-6);
* a step recovery ladder: rollback -> high-order step with halved dt ->
  one conservative local P0 finite-volume backstop -> stop at the last
  valid time with an explicit reason;
* fine-grid reference errors and an order study on the source mesh, proving
  the short source-grid run keeps its high-order discretisation instead of
  being permanently downgraded to first order;
* two assembly modes of the canonical ex18 DG operator
  (``element`` = preassembled weak divergence / interpolated element flux,
  ``matrix_free`` = quadrature-based nonlinear assembly) compared on wave
  fronts and face fluxes, together with timing/cost records;
* forward and reversed element numbering of the *same* physical state, with
  conservation records keyed by physical coordinates so the two runs can be
  compared independent of element indices.

The heavy numerical kernel is the serial PyMFEM DG Euler operator used by
``examples/ex18_common.py`` (``EulerFlux`` + ``RusanovFlux`` +
``HyperbolicFormIntegrator``).  The NumPy helpers are only used for the
first-order recovery step, physical-coordinate sampling and bookkeeping.

Run ``python examples/dg_euler_mixed.py --help`` for the command line.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

import mfem.ser as mfem

from ex18_common import DGHyperbolicConservationLaws


GAMMA = 1.4
RHO = 0
MOM = 1
ENG = 2
N_CONS = 3
DOMAIN_LENGTH = 1.0

#: Twelve cells whose sizes jump between 0.01 and 0.20.  The last element
#: (index 11, [0.85, 1.0]) has size 0.15 and differs from element 10 (0.10);
#: the periodic seam face joins element 0 (size 0.20) and element 11.
DEFAULT_WIDTHS: Tuple[float, ...] = (
    0.20, 0.10, 0.05, 0.02, 0.01, 0.02,
    0.05, 0.10, 0.15, 0.05, 0.10, 0.15,
)

DRIFT_LIMIT = 1.0e-6
CONSTANT_DEVIATION_LIMIT = 1.0e-9
REVERSE_LEDGER_LIMIT = 1.0e-8
ASSEMBLY_REL_LIMIT = 5.0e-2
RHO_FLOOR = 1.0e-12
PRESSURE_FLOOR = 1.0e-12


# ---------------------------------------------------------------------------
# Pure-NumPy Euler primitives (used by the P0 recovery and profile helpers)
# ---------------------------------------------------------------------------


def conserved_state(rho: float, velocity: float, pressure: float,
                    gamma: float = GAMMA) -> np.ndarray:
    """Build ``U = (rho, rho*u, E)`` from primitive variables."""
    energy = pressure / (gamma - 1.0) + 0.5 * rho * velocity * velocity
    return np.array([rho, rho * velocity, energy], dtype=np.float64)


def pressure_from_state(state: np.ndarray, gamma: float = GAMMA) -> np.ndarray:
    rho = state[RHO]
    momentum = state[MOM]
    energy = state[ENG]
    rho_safe = np.where(rho > 0.0, rho, 1.0)
    kinetic = 0.5 * momentum * momentum / rho_safe
    return (gamma - 1.0) * (energy - kinetic)


def euler_flux_x(state: np.ndarray, gamma: float = GAMMA) -> np.ndarray:
    """Physical +x Euler flux ``F(U)`` for a conserved state vector."""
    rho = float(state[RHO])
    velocity = float(state[MOM]) / rho
    pressure = float(pressure_from_state(state, gamma))
    return np.array([
        state[MOM],
        state[MOM] * velocity + pressure,
        (state[ENG] + pressure) * velocity,
    ], dtype=np.float64)


def rusanov_face_np(left: np.ndarray, right: np.ndarray,
                    gamma: float = GAMMA) -> Tuple[np.ndarray, float]:
    """Rusanov/Lax-Friedrichs normal flux in the +x direction.

    ``left``/``right`` are conserved states on the low-x/high-x sides.
    Returns the +x oriented numerical flux and the max wave speed.
    """
    rho_l, rho_r = left[RHO], right[RHO]
    u_l = left[MOM] / rho_l
    u_r = right[MOM] / rho_r
    p_l = pressure_from_state(left, gamma)
    p_r = pressure_from_state(right, gamma)
    c_l = np.sqrt(gamma * max(p_l, 0.0) / max(rho_l, 1.0e-300))
    c_r = np.sqrt(gamma * max(p_r, 0.0) / max(rho_r, 1.0e-300))
    speed = max(abs(u_l) + c_l, abs(u_r) + c_r)

    flux_l = euler_flux_x(left, gamma)
    flux_r = euler_flux_x(right, gamma)
    flux_hat = 0.5 * (flux_l + flux_r) - 0.5 * speed * (right - left)
    return flux_hat, float(speed)


def periodic_distance(x: np.ndarray, center: float,
                      length: float = DOMAIN_LENGTH) -> np.ndarray:
    delta = np.abs(np.asarray(x, dtype=np.float64) - center)
    return np.minimum(delta, length - delta)


def steep_pulse_profile(*, rho_background: float = 1.0,
                        velocity: float = 0.5,
                        pressure_background: float = 1.0,
                        amplitude_rho: float = 1.0,
                        center: float = 0.385,
                        width: float = 0.018,
                        length: float = DOMAIN_LENGTH,
                        gamma: float = GAMMA) -> Callable[[np.ndarray], np.ndarray]:
    """Smooth steep density pulse with constant pressure/velocity.

    Because pressure and velocity are uniform, the density/energy perturbation
    is an exact periodic Euler advection at ``velocity``; the profile is a
    narrow Gaussian so it stays periodic to machine precision at the seam.
    """
    background = conserved_state(rho_background, velocity,
                                 pressure_background, gamma)

    def profile(x: np.ndarray) -> np.ndarray:
        xarr = np.asarray(x, dtype=np.float64)
        d = periodic_distance(xarr, center, length)
        pulse = np.exp(-0.5 * (d / width) ** 2)
        rho = rho_background + amplitude_rho * pulse
        momentum = rho * velocity
        energy = (pressure_background / (gamma - 1.0)
                  + 0.5 * rho * velocity * velocity)
        if xarr.ndim == 0:
            return np.array([rho, momentum, energy], dtype=np.float64)
        return np.stack([rho, momentum, energy], axis=0)

    return profile


def constant_profile(*, rho: float = 1.0, velocity: float = 0.5,
                     pressure: float = 1.0,
                     gamma: float = GAMMA) -> Callable[[np.ndarray], np.ndarray]:
    state = conserved_state(rho, velocity, pressure, gamma)

    def profile(x: np.ndarray) -> np.ndarray:
        xarr = np.asarray(x, dtype=np.float64)
        if xarr.ndim == 0:
            return state.copy()
        return np.broadcast_to(state[:, None], (N_CONS, xarr.size)).copy()

    return profile


def estimate_max_speed(profile: Callable[[np.ndarray], np.ndarray],
                       n_samples: int = 4096,
                       gamma: float = GAMMA) -> float:
    xs = np.linspace(0.0, DOMAIN_LENGTH, n_samples, endpoint=False)
    states = profile(xs)
    rho = states[RHO]
    velocity = states[MOM] / rho
    pressure = pressure_from_state(states, gamma)
    speed = np.abs(velocity) + np.sqrt(gamma * np.maximum(pressure, 0.0)
                                       / np.maximum(rho, 1.0e-300))
    return float(np.max(speed))


# ---------------------------------------------------------------------------
# Mesh construction with explicit physical-numbering mapping
# ---------------------------------------------------------------------------


@dataclass
class MeshBundle:
    mesh: Any
    widths: np.ndarray          # physical cell lengths, indexed by physical cell j
    edges: np.ndarray           # physical edge coordinates, length ne+1
    centers: np.ndarray         # physical cell centers, indexed by physical cell j
    elem_phys: List[int]        # MFEM element index e -> physical cell j
    reverse: bool
    label: str = "mixed"

    @property
    def ne(self) -> int:
        return len(self.widths)

    @property
    def hmin(self) -> float:
        return float(np.min(self.widths))

    def phys_to_elem(self) -> Dict[int, int]:
        return {phys: elem for elem, phys in enumerate(self.elem_phys)}


def build_periodic_mesh(widths: Sequence[float], *,
                        reverse: bool = False,
                        length: float = DOMAIN_LENGTH,
                        label: str = "mixed") -> MeshBundle:
    """Build a periodic 1D MFEM mesh from physical cell widths.

    The geometry is always the same set of physical intervals.  With
    ``reverse=True`` the segments are inserted in reverse physical order, so
    MFEM element numbering is reversed while every vertex stays at its
    physical coordinate.
    """
    widths_arr = np.asarray(list(widths), dtype=np.float64)
    if widths_arr.size < 2 or np.any(widths_arr <= 0.0):
        raise ValueError("widths must contain at least two positive entries")
    widths_arr = widths_arr / float(widths_arr.sum()) * length
    edges = np.concatenate(([0.0], np.cumsum(widths_arr)))
    edges[-1] = length
    ne = widths_arr.size
    nv = ne + 1

    mesh = mfem.Mesh(1, nv, ne, 0, 1)
    for coordinate in edges:
        mesh.AddVertex(np.array([float(coordinate)], dtype=np.float64))

    insertion_order = range(ne - 1, -1, -1) if reverse else range(ne)
    for physical_index in insertion_order:
        mesh.AddSegment([int(physical_index), int(physical_index + 1)], 1)

    mesh.FinalizeTopology()
    mesh.Finalize()
    mesh.EnsureNodes()
    nodes = mesh.GetNodes()
    for index, coordinate in enumerate(edges):
        nodes[index] = float(coordinate)
    mesh.SetNodes(nodes)

    mapping = mesh.CreatePeriodicVertexMapping((mfem.Vector([float(length)]),))
    periodic = mfem.Mesh.MakePeriodic(mesh, mapping)

    elem_phys = [ne - 1 - e for e in range(ne)] if reverse else list(range(ne))
    centers = 0.5 * (edges[:-1] + edges[1:])
    return MeshBundle(
        mesh=periodic,
        widths=np.diff(edges),
        edges=edges,
        centers=centers,
        elem_phys=elem_phys,
        reverse=bool(reverse),
        label=label,
    )


def build_default_mesh(*, reverse: bool = False) -> MeshBundle:
    return build_periodic_mesh(DEFAULT_WIDTHS, reverse=reverse,
                               label="mixed-forward" if not reverse else "mixed-reversed")


def build_uniform_mesh(cells: int, *, length: float = DOMAIN_LENGTH) -> MeshBundle:
    return build_periodic_mesh(np.full(int(cells), length / int(cells)),
                              reverse=False, length=length, label="uniform-ref")


# ---------------------------------------------------------------------------
# Coefficient and state access
# ---------------------------------------------------------------------------


class PhysicalProfileCoefficient(mfem.VectorPyCoefficient):
    """Python-director vector coefficient wrapping a physical-coordinate profile."""

    def __init__(self, profile: Callable[[np.ndarray], np.ndarray]):
        self._profile = profile
        mfem.VectorPyCoefficient.__init__(self, N_CONS)

    def EvalValue(self, x: np.ndarray) -> np.ndarray:
        values = self._profile(np.asarray(x, dtype=np.float64))
        return np.asarray(values, dtype=np.float64).reshape(N_CONS)


def make_coefficient(profile: Callable[[np.ndarray], np.ndarray]) -> PhysicalProfileCoefficient:
    return PhysicalProfileCoefficient(profile)


def _element_vdofs(vfes: mfem.FiniteElementSpace, element: int) -> np.ndarray:
    array = mfem.intArray(vfes.GetElementVDofs(element))
    return np.asarray(array.GetDataArray(), dtype=np.int64)


def nodal_states(sol: mfem.GridFunction, vfes: mfem.FiniteElementSpace,
                bundle: MeshBundle) -> np.ndarray:
    """Return nodal states shaped ``(ne, dof, N_CONS)``.

    The vector space uses ``Ordering::byNODES`` with component-major storage
    ``[component block of ndofs]``; element vdofs list the blocks per local
    node as ``[comp0 local dofs..., comp1 ..., comp2 ...]``.
    """
    data = np.asarray(sol.GetDataArray(), dtype=np.float64)
    dof = int(vfes.GetFE(0).GetDof())
    states = np.empty((bundle.ne, dof, N_CONS), dtype=np.float64)
    for element in range(bundle.ne):
        vdofs = _element_vdofs(vfes, element)
        local = data[vdofs].reshape(N_CONS, dof).T
        states[element] = local
    return states


def validity_report(states: np.ndarray, *,
                    rho_floor: float = RHO_FLOOR,
                    pressure_floor: float = PRESSURE_FLOOR,
                    gamma: float = GAMMA) -> Dict[str, Any]:
    """Finite/positivity report for states shaped ``(..., N_CONS)``."""
    rho = states[..., RHO]
    momentum = states[..., MOM]
    energy = states[..., ENG]
    pressure = pressure_from_state(states.reshape(-1, N_CONS).T, gamma).reshape(rho.shape)
    finite = np.isfinite(states).all(axis=-1)
    invalid_mask = (~finite) | (rho <= rho_floor) | (pressure <= pressure_floor)
    invalid_count = int(np.count_nonzero(invalid_mask))
    min_density = float(np.min(rho)) if rho.size else float("nan")
    min_pressure = float(np.min(pressure)) if pressure.size else float("nan")

    good = finite & (rho > 0.0) & (pressure > 0.0)
    if np.any(good):
        velocity = momentum[good] / rho[good]
        sound = np.sqrt(gamma * pressure[good] / rho[good])
        max_speed = float(np.max(np.abs(velocity) + sound))
    else:
        max_speed = float("inf")
    return {
        "valid": invalid_count == 0,
        "invalid_count": invalid_count,
        "min_density": min_density,
        "min_pressure": min_pressure,
        "max_speed": max_speed,
    }


def invalid_element_mask(states: np.ndarray, *,
                         rho_floor: float = RHO_FLOOR,
                         pressure_floor: float = PRESSURE_FLOOR,
                         gamma: float = GAMMA) -> np.ndarray:
    """Boolean mask over the first axis (elements) for states (ne, dof, 3)."""
    rho = states[..., RHO]
    pressure = pressure_from_state(states.reshape(-1, N_CONS).T, gamma).reshape(
        states.shape[:2])
    invalid_nodes = ((~np.isfinite(states).all(axis=-1))
                     | (rho <= rho_floor)
                     | (pressure <= pressure_floor))
    return invalid_nodes.any(axis=1)


def one_integral_weights(fes: mfem.FiniteElementSpace) -> np.ndarray:
    """Weights ``w_i = int phi_i dx`` for the scalar DG space."""
    linear_form = mfem.LinearForm(fes)
    linear_form.AddDomainIntegrator(mfem.DomainLFIntegrator(mfem.ConstantCoefficient(1.0)))
    linear_form.Assemble()
    return np.asarray(linear_form.GetDataArray(), dtype=np.float64).copy()


def totals_from_data(data: np.ndarray, ndofs: int,
                     weights: np.ndarray) -> List[float]:
    return [
        float(np.dot(weights, data[k * ndofs:(k + 1) * ndofs]))
        for k in range(N_CONS)
    ]


def cell_integrals(sol: mfem.GridFunction, vfes: mfem.FiniteElementSpace,
                   bundle: MeshBundle, order: int) -> np.ndarray:
    """Integrate each conserved component over every MFEM element.

    Returns an array ``(ne, N_CONS)`` in MFEM element index order.
    """
    data = np.asarray(sol.GetDataArray(), dtype=np.float64)
    geometry = vfes.GetFE(0).GetGeomType()
    rules = mfem.IntRules.Get(geometry, 2 * order + 1)
    result = np.zeros((bundle.ne, N_CONS), dtype=np.float64)
    for element in range(bundle.ne):
        fe = vfes.GetFE(element)
        dof = int(fe.GetDof())
        transform = vfes.GetElementTransformation(element)
        vdofs = _element_vdofs(vfes, element)
        local = data[vdofs].reshape(N_CONS, dof).T
        integrated = np.zeros(N_CONS, dtype=np.float64)
        shape = mfem.Vector(dof)
        for q in range(rules.GetNPoints()):
            point = rules.IntPoint(q)
            transform.SetIntPoint(point)
            fe.CalcShape(point, shape)
            shape_values = np.asarray(shape.GetDataArray(), dtype=np.float64)
            state_at_qp = shape_values @ local
            integrated += state_at_qp * float(point.weight) * float(transform.Weight())
        result[element] = integrated
    return result


def quadrature_validity(sol: mfem.GridFunction, vfes: mfem.FiniteElementSpace,
                        bundle: MeshBundle, order: int) -> Dict[str, Any]:
    """Check positivity at volume quadrature points (stronger than nodes)."""
    data = np.asarray(sol.GetDataArray(), dtype=np.float64)
    geometry = vfes.GetFE(0).GetGeomType()
    rules = mfem.IntRules.Get(geometry, 2 * order + 1)
    samples: List[np.ndarray] = []
    for element in range(bundle.ne):
        fe = vfes.GetFE(element)
        dof = int(fe.GetDof())
        transform = vfes.GetElementTransformation(element)
        vdofs = _element_vdofs(vfes, element)
        local = data[vdofs].reshape(N_CONS, dof).T
        shape = mfem.Vector(dof)
        for q in range(rules.GetNPoints()):
            point = rules.IntPoint(q)
            transform.SetIntPoint(point)
            fe.CalcShape(point, shape)
            samples.append(np.asarray(shape.GetDataArray(), dtype=np.float64) @ local)
    states = np.asarray(samples, dtype=np.float64)
    return validity_report(states)


def sample_on_physical_grid(sol: mfem.GridFunction,
                            vfes: mfem.FiniteElementSpace,
                            bundle: MeshBundle,
                            xs: np.ndarray) -> np.ndarray:
    """Evaluate the DG state at physical coordinates ``xs``.

    Element lookup uses the explicit physical-numbering map, so results are
    invariant under MFEM element reordering once coordinates are matched.
    """
    data = np.asarray(sol.GetDataArray(), dtype=np.float64)
    dof = int(vfes.GetFE(0).GetDof())
    phys_to_elem = bundle.phys_to_elem()
    edges = bundle.edges
    xs = np.asarray(xs, dtype=np.float64)
    result = np.empty((xs.size, N_CONS), dtype=np.float64)
    for index, x in enumerate(xs):
        physical_cell = int(np.searchsorted(edges, x, side="right") - 1)
        physical_cell = min(max(physical_cell, 0), bundle.ne - 1)
        if x >= edges[-1]:
            physical_cell = bundle.ne - 1
        element = phys_to_elem[physical_cell]
        x_left, x_right = edges[physical_cell], edges[physical_cell + 1]
        # MFEM's 1-D segment reference domain is [0, 1]; the element
        # transformation maps xi in [0, 1] linearly onto the physical cell.
        reference_x = (x - x_left) / (x_right - x_left)
        reference_x = min(1.0, max(0.0, reference_x))
        point = mfem.IntegrationPoint()
        point.x = float(reference_x)
        fe = vfes.GetFE(element)
        shape = mfem.Vector(dof)
        fe.CalcShape(point, shape)
        vdofs = _element_vdofs(vfes, element)
        local = data[vdofs].reshape(N_CONS, dof).T
        result[index] = np.asarray(shape.GetDataArray(), dtype=np.float64) @ local
    return result


# ---------------------------------------------------------------------------
# Face flux diagnostics keyed by physical coordinate
# ---------------------------------------------------------------------------


def _face_id_at_x(mesh: mfem.Mesh, x_target: float,
                  length: float = DOMAIN_LENGTH) -> int:
    """Find the MFEM face at a physical coordinate.

    Periodic seam faces may transform to either ``x=0`` or ``x=L`` depending
    on the mesh insertion/numbering order, so matching uses periodic distance.
    """
    for face in range(mesh.GetNumFaces()):
        ftr = mesh.GetFaceElementTransformations(face)
        rules = mfem.IntRules.Get(ftr.GetGeometryType(), 4)
        point = rules.IntPoint(0)
        ftr.SetIntPoint(point)
        x_face = float(np.asarray(ftr.Transform(point), dtype=np.float64)[0])
        direct = abs(x_face - x_target)
        wrapped = min(direct, abs(length - abs(x_face - x_target)))
        if direct <= 1.0e-9 or wrapped <= 1.0e-9:
            return face
    raise KeyError("no face at physical x=%r" % x_target)


def _endpoint_trace(sol: mfem.GridFunction, vfes: mfem.FiniteElementSpace,
                    element: int, side: str) -> np.ndarray:
    fe = vfes.GetFE(element)
    dof = int(fe.GetDof())
    point = mfem.IntegrationPoint()
    # MFEM segment reference endpoints are xi=0 (low-x) and xi=1 (high-x).
    point.x = 0.0 if side == "left" else 1.0
    shape = mfem.Vector(dof)
    fe.CalcShape(point, shape)
    data = np.asarray(sol.GetDataArray(), dtype=np.float64)
    vdofs = _element_vdofs(vfes, element)
    local = data[vdofs].reshape(N_CONS, dof).T
    return np.asarray(shape.GetDataArray(), dtype=np.float64) @ local


def face_flux_records(sol: mfem.GridFunction, vfes: mfem.FiniteElementSpace,
                      bundle: MeshBundle, numerical_flux: mfem.RusanovFlux,
                      time: float) -> List[Dict[str, Any]]:
    """Evaluate the Rusanov flux on every physical interface.

    Records are keyed by the physical interface coordinate (the periodic seam
    is ``x=0``) and always use the low-x trace as state1 and high-x trace as
    state2 with a ``+x`` normal, so the same physical face gets the same
    record regardless of MFEM's internal face/element numbering.
    """
    phys_to_elem = bundle.phys_to_elem()
    normal = mfem.Vector(np.array([1.0], dtype=np.float64))
    records: List[Dict[str, Any]] = []
    for interface in range(bundle.ne):
        x_face = float(bundle.edges[interface])
        left_phys = (interface - 1) % bundle.ne
        right_phys = interface
        elem_left = phys_to_elem[left_phys]
        elem_right = phys_to_elem[right_phys]

        state_left = _endpoint_trace(sol, vfes, elem_left, "right")
        state_right = _endpoint_trace(sol, vfes, elem_right, "left")

        face_id = _face_id_at_x(bundle.mesh, x_face, float(bundle.edges[-1]))
        ftr = bundle.mesh.GetFaceElementTransformations(face_id)
        rules = mfem.IntRules.Get(ftr.GetGeometryType(), 4)
        point = rules.IntPoint(0)
        ftr.SetIntPoint(point)

        vec_left = mfem.Vector(np.ascontiguousarray(state_left))
        vec_right = mfem.Vector(np.ascontiguousarray(state_right))
        flux_vector = mfem.Vector(N_CONS)
        speed = float(numerical_flux.Eval(
            vec_left, vec_right, normal, ftr, flux_vector))
        flux = [float(v) for v in np.asarray(flux_vector.GetDataArray(),
                                             dtype=np.float64)]
        records.append({
            "time": float(time),
            "interface": int(interface),
            "x": x_face,
            "periodic_seam": bool(interface == 0),
            "mfem_face": int(face_id),
            "left_element": int(elem_left),
            "right_element": int(elem_right),
            "left_phys_cell": int(left_phys),
            "right_phys_cell": int(right_phys),
            "jump_rho": float(abs(state_left[RHO] - state_right[RHO])),
            "max_speed": speed,
            "numerical_flux": flux,
            "left_state": [float(v) for v in state_left],
            "right_state": [float(v) for v in state_right],
        })
    return records


def cell_risk_records(states: np.ndarray, integrals: np.ndarray,
                      bundle: MeshBundle, dt: float,
                      top_cells: int) -> List[Dict[str, Any]]:
    """Per-cell risk table with explicit tags for transition/last cells."""
    rows: List[Dict[str, Any]] = []
    ne = bundle.ne
    for element in range(ne):
        phys = bundle.elem_phys[element]
        cell_states = states[element]
        report = validity_report(cell_states[None, ...])
        size = float(bundle.widths[phys])
        center = float(bundle.centers[phys])
        local_cfl = report["max_speed"] * float(dt) / size if size > 0 else float("inf")
        prev_size = float(bundle.widths[(phys - 1) % ne])
        next_size = float(bundle.widths[(phys + 1) % ne])
        ratio_jump = max(size / prev_size, prev_size / size,
                         size / next_size, next_size / size)
        tags = []
        if ratio_jump >= 1.8:
            tags.append("resolution-transition")
        if element == ne - 1:
            tags.append("last-mfem-element")
        if phys == ne - 1:
            tags.append("last-physical-cell")
        if phys == 0:
            tags.append("periodic-seam-cell")
        rows.append({
            "element": int(element),
            "physical_cell": int(phys),
            "x_center": center,
            "size": size,
            "min_density": report["min_density"],
            "min_pressure": report["min_pressure"],
            "max_speed": report["max_speed"],
            "local_cfl": local_cfl,
            "invalid_nodes": report["invalid_count"],
            "tags": tags,
            "integral": [float(v) for v in integrals[element]],
        })
    rows.sort(key=lambda row: (row["local_cfl"], -row["min_pressure"]), reverse=True)
    return rows[:max(1, top_cells)]


def physical_ledger(integrals: np.ndarray, bundle: MeshBundle) -> List[Dict[str, Any]]:
    """Conservation ledger keyed by physical cell coordinate."""
    ledger = []
    for element in range(bundle.ne):
        phys = bundle.elem_phys[element]
        ledger.append({
            "physical_cell": int(phys),
            "x_center": float(bundle.centers[phys]),
            "x_left": float(bundle.edges[phys]),
            "x_right": float(bundle.edges[phys + 1]),
            "length": float(bundle.widths[phys]),
            "mfem_element": int(element),
            "integral_rho": float(integrals[element, RHO]),
            "integral_mom": float(integrals[element, MOM]),
            "integral_eng": float(integrals[element, ENG]),
        })
    ledger.sort(key=lambda row: row["x_center"])
    return ledger


# ---------------------------------------------------------------------------
# Conservative P0 first-order recovery backstop
# ---------------------------------------------------------------------------


def p0_recovery_step(sol: mfem.GridFunction, vfes: mfem.FiniteElementSpace,
                      bundle: MeshBundle, dt: float,
                      gamma: float = GAMMA) -> Dict[str, Any]:
    """Apply one conservative first-order finite-volume (P0) step.

    Cell averages are taken from the current high-order DG state; Rusanov
    face fluxes are computed from those averages with the same physical flux
    formula as the MFEM ``RusanovFlux``.  The updated average is written as a
    constant coefficient block into every DG cell.  The update telescopes
    exactly over the periodic domain, so it cannot introduce total drift.

    This is a recovery *action*, never a permanent mode switch: the caller
    immediately resumes the high-order DG operator on the same P_o space.
    """
    integrals = cell_integrals(sol, vfes, bundle, order=int(vfes.GetFE(0).GetOrder()))
    averages = integrals / bundle.widths[:, None]
    ne = bundle.ne

    face_fluxes = np.zeros((ne, N_CONS), dtype=np.float64)
    speeds = np.zeros(ne, dtype=np.float64)
    for interface in range(ne):
        left_cell = (interface - 1) % ne
        right_cell = interface
        flux_hat, speed = rusanov_face_np(averages[left_cell],
                                          averages[right_cell], gamma)
        face_fluxes[interface] = flux_hat
        speeds[interface] = speed

    new_averages = averages.copy()
    for cell in range(ne):
        flux_right = face_fluxes[(cell + 1) % ne]
        flux_left = face_fluxes[cell]
        new_averages[cell] = (
            averages[cell]
            - dt / bundle.widths[cell] * (flux_right - flux_left)
        )

    pressure = pressure_from_state(new_averages.T, gamma)
    valid = bool(np.all(np.isfinite(new_averages))
                 and np.min(new_averages[:, RHO]) > RHO_FLOOR
                 and np.min(pressure) > PRESSURE_FLOOR)

    data = np.asarray(sol.GetDataArray(), dtype=np.float64)
    dof = int(vfes.GetFE(0).GetDof())
    phys_to_elem = bundle.phys_to_elem()
    for phys_cell in range(ne):
        element = phys_to_elem[phys_cell]
        vdofs = _element_vdofs(vfes, element)
        value = new_averages[phys_cell]
        for component in range(N_CONS):
            data[vdofs[component * dof:(component + 1) * dof]] = value[component]

    return {
        "valid": valid,
        "min_density": float(np.min(new_averages[:, RHO])),
        "min_pressure": float(np.min(pressure)),
        "max_speed": float(np.max(speeds)),
        "dt": float(dt),
        "max_average_change": float(np.max(np.abs(new_averages - averages))),
    }


# ---------------------------------------------------------------------------
# Case runner
# ---------------------------------------------------------------------------


@dataclass
class CaseResult:
    report: Dict[str, Any]
    final_state: np.ndarray
    bundle: MeshBundle
    grid_state: Optional[np.ndarray] = None
    sol: Any = None
    vfes: Any = None


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (np.bool_,)):
        return bool(value)
    return value


def run_case(*, bundle: MeshBundle, order: int,
             profile: Callable[[np.ndarray], np.ndarray],
             dt: float, t_final: float,
             assembly: str = "element",
             cfl: float = 0.3,
             bisect_levels: int = 4,
             allow_p0_backstop: bool = True,
             top_cells: int = 4,
             label: str = "case",
             record_totals_every: int = 1,
             face_times: Optional[Sequence[float]] = None,
             max_steps: Optional[int] = None,
             eval_xs: Optional[np.ndarray] = None,
             with_face_flux: bool = True,
             verbose: bool = False) -> CaseResult:
    """Run one serial DG Euler case with validation and recovery ladder."""
    assembly_key = "matrix_free" if assembly in ("mf", "matrix-free",
                                                 "matrix_free") else "element"
    setup_start = time.perf_counter()
    mesh = bundle.mesh
    ne = bundle.ne

    fec = mfem.DG_FECollection(int(order), 1)
    fes = mfem.FiniteElementSpace(mesh, fec)
    vfes = mfem.FiniteElementSpace(mesh, fec, N_CONS,
                                    mfem.Ordering.byNODES)
    ndofs = int(fes.GetNDofs())

    coefficient = make_coefficient(profile)
    sol = mfem.GridFunction(vfes)
    sol.ProjectCoefficient(coefficient)

    data = np.asarray(sol.GetDataArray(), dtype=np.float64)
    initial_state = data.copy()
    weights = one_integral_weights(fes)
    totals_initial = totals_from_data(data, ndofs, weights)

    states_initial = nodal_states(sol, vfes, bundle)
    report_initial = validity_report(states_initial)
    integrals_initial = cell_integrals(sol, vfes, bundle, order)

    euler_flux = mfem.EulerFlux(1, GAMMA)
    numerical_flux = mfem.RusanovFlux(euler_flux)
    form_integrator = mfem.HyperbolicFormIntegrator(numerical_flux, 1)
    euler = DGHyperbolicConservationLaws(
        vfes, form_integrator,
        preassembleWeakDivergence=(assembly_key == "element"))
    ode_solver = mfem.RK3SSPSolver()
    ode_solver.Init(euler)

    setup_seconds = time.perf_counter() - setup_start
    step_start = time.perf_counter()

    face_snapshots: List[Dict[str, Any]] = []
    if with_face_flux and (face_times is None or 0.0 in list(face_times)):
        face_snapshots.extend(face_flux_records(
            sol, vfes, bundle, numerical_flux, 0.0))

    t = 0.0
    steps_completed = 0
    current_dt = float(dt)
    events: List[Dict[str, Any]] = []
    totals_series: List[Dict[str, Any]] = [{
        "step": 0, "time": 0.0,
        "rho": totals_initial[RHO], "mom": totals_initial[MOM],
        "eng": totals_initial[ENG],
    }]
    min_rho_series: List[float] = [report_initial["min_density"]]
    min_pressure_series: List[float] = [report_initial["min_pressure"]]
    status = "completed"
    stop_message = ""
    last_valid_time = 0.0
    p0_steps = 0
    halving_events = 0

    backup = np.empty_like(initial_state)
    tolerance = 1.0e-12 * max(1.0, abs(t_final))

    while t < t_final - tolerance:
        if max_steps is not None and steps_completed >= max_steps:
            status = "stopped_early"
            stop_message = "max_steps=%d reached at t=%g before t_final=%g" % (
                max_steps, t, t_final)
            break
        dt_step = min(current_dt, t_final - t)
        data = np.asarray(sol.GetDataArray(), dtype=np.float64)
        backup[:] = data

        rejected_report: Optional[Dict[str, Any]] = None
        exception_text = ""
        try:
            t_new, _dt_used = ode_solver.Step(sol, t, dt_step)
            states = nodal_states(sol, vfes, bundle)
            step_report = validity_report(states)
        except Exception as exc:  # native binding errors must become evidence
            step_report = None
            t_new = t
            exception_text = repr(exc)

        if step_report is not None and step_report["valid"]:
            t = float(t_new)
            steps_completed += 1
            last_valid_time = t
            min_rho_series.append(step_report["min_density"])
            min_pressure_series.append(step_report["min_pressure"])
            if steps_completed % max(1, record_totals_every) == 0 or t >= t_final - tolerance:
                totals_now = totals_from_data(
                    np.asarray(sol.GetDataArray(), dtype=np.float64),
                    ndofs, weights)
                totals_series.append({
                    "step": steps_completed, "time": t,
                    "rho": totals_now[RHO], "mom": totals_now[MOM],
                    "eng": totals_now[ENG],
                })
            continue

        rejected_report = step_report
        bad_cells: List[int] = []
        if rejected_report is not None:
            bad_cells = [int(e) for e in np.flatnonzero(
                invalid_element_mask(states, gamma=GAMMA))]
        events.append({
            "type": "high_order_invalid",
            "time": float(t), "step": int(steps_completed),
            "dt_nominal": float(dt_step),
            "invalid_count": None if rejected_report is None
            else rejected_report["invalid_count"],
            "min_density": None if rejected_report is None
            else rejected_report["min_density"],
            "min_pressure": None if rejected_report is None
            else rejected_report["min_pressure"],
            "bad_elements": bad_cells,
            "exception": exception_text,
        })
        if verbose:
            print("  [%s] rejected step at t=%g dt=%g report=%s exc=%s"
                  % (label, t, dt_step, rejected_report, exception_text), flush=True)

        # Roll back the published state before any retry.
        np.asarray(sol.GetDataArray(), dtype=np.float64)[:] = backup
        recovered = False

        for level in range(1, bisect_levels + 1):
            trial_dt = dt_step * (0.5 ** level)
            try:
                ode_solver.Init(euler)
                t_new, _ = ode_solver.Step(sol, t, trial_dt)
                states = nodal_states(sol, vfes, bundle)
                retry_report = validity_report(states)
            except Exception as exc:
                retry_report = None
                t_new = t
                events.append({"type": "retry_exception", "time": float(t),
                               "level": level, "dt": float(trial_dt),
                               "error": repr(exc)})
            if retry_report is not None and retry_report["valid"]:
                halving_events += 1
                events.append({
                    "type": "dt_halve_accepted",
                    "time": float(t), "step": int(steps_completed),
                    "dt_nominal": float(dt_step), "dt_used": float(trial_dt),
                    "halving_level": int(level),
                    "min_density": retry_report["min_density"],
                    "min_pressure": retry_report["min_pressure"],
                })
                t = float(t_new)
                steps_completed += 1
                last_valid_time = t
                current_dt = min(current_dt, trial_dt)
                min_rho_series.append(retry_report["min_density"])
                min_pressure_series.append(retry_report["min_pressure"])
                recovered = True
                break
            np.asarray(sol.GetDataArray(), dtype=np.float64)[:] = backup

        if recovered:
            continue

        if allow_p0_backstop:
            recovery_dt = dt_step * (0.5 ** max(1, bisect_levels))
            p0_info = p0_recovery_step(sol, vfes, bundle, recovery_dt, GAMMA)
            events.append({
                "type": "p0_backstop",
                "time": float(t), "step": int(steps_completed),
                "dt_used": float(recovery_dt),
                "bad_elements": bad_cells,
                **{k: v for k, v in p0_info.items() if k != "dt"},
            })
            if p0_info["valid"]:
                p0_steps += 1
                t += recovery_dt
                steps_completed += 1
                last_valid_time = t
                current_dt = min(current_dt, recovery_dt)
                min_rho_series.append(p0_info["min_density"])
                min_pressure_series.append(p0_info["min_pressure"])
                recovered = True

        if not recovered:
            status = "stopped_early"
            stop_message = (
                "given step dt=%g at t=%g produced an invalid state and no "
                "recovery trial succeeded; last usable time is %g"
                % (dt_step, t, last_valid_time))
            break

    step_seconds = time.perf_counter() - step_start
    final_data = np.asarray(sol.GetDataArray(), dtype=np.float64).copy()
    reached_final = status == "completed" and t >= t_final - tolerance
    if status == "completed" and not reached_final:
        status = "stopped_early"
        stop_message = "step budget ended at t=%g before requested t_final=%g" % (
            t, t_final)

    final_states = nodal_states(sol, vfes, bundle)
    final_report = validity_report(final_states)
    qp_report = quadrature_validity(sol, vfes, bundle, order)
    totals_final = totals_from_data(final_data, ndofs, weights)
    drift = [totals_final[k] - totals_initial[k] for k in range(N_CONS)]
    drift_scale = [max(1.0e-12, abs(v)) for v in totals_initial]
    drift_ratio = max(abs(drift[k]) / drift_scale[k] for k in range(N_CONS))
    max_deviation = float(np.max(np.abs(final_data - initial_state)))

    integrals_final = cell_integrals(sol, vfes, bundle, order)
    risk_cells = cell_risk_records(final_states, integrals_final, bundle,
                                   current_dt, top_cells)
    ledger = physical_ledger(integrals_final, bundle)
    if with_face_flux:
        face_snapshots.extend(face_flux_records(
            sol, vfes, bundle, numerical_flux, t))

    if with_face_flux and face_snapshots:
        wavefront = sorted(face_snapshots[-bundle.ne:],
                           key=lambda record: record["jump_rho"], reverse=True)[:5]
    else:
        wavefront = []

    wall_seconds = setup_seconds + step_seconds
    report = {
        "label": label,
        "assembly": assembly_key,
        "order": int(order),
        "periodic": True,
        "mesh_label": bundle.label,
        "reversed_numbering": bool(bundle.reverse),
        "cells": int(ne),
        "hmin": bundle.hmin,
        "hmax": float(np.max(bundle.widths)),
        "widths": [float(v) for v in bundle.widths],
        "t_requested": float(t_final),
        "t_final": float(t),
        "last_valid_time": float(last_valid_time),
        "status": status,
        "reached_final_time": bool(reached_final),
        "stop_message": stop_message,
        "dt_planned": float(dt),
        "dt_effective_last": float(current_dt),
        "steps_completed": int(steps_completed),
        "halving_events": int(halving_events),
        "p0_backstop_steps": int(p0_steps),
        "events": events,
        "fallback_policy": "rollback + high-order dt bisection + single conservative P0 recovery; spatial order never changes",
        "requested_order_retained": int(order),
        "initial_state": report_initial,
        "final_state": final_report,
        "quadrature_state": qp_report,
        "totals_initial": [float(v) for v in totals_initial],
        "totals_final": [float(v) for v in totals_final],
        "drift": [float(v) for v in drift],
        "drift_ratio": float(drift_ratio),
        "max_nodal_deviation_from_initial": max_deviation,
        "min_density_series": [float(v) for v in min_rho_series],
        "min_pressure_series": [float(v) for v in min_pressure_series],
        "totals_series": totals_series,
        "critical_cells": risk_cells,
        "physical_ledger": ledger,
        "face_flux": face_snapshots,
        "wavefront": wavefront,
        "setup_seconds": float(setup_seconds),
        "step_seconds": float(step_seconds),
        "wall_seconds": float(wall_seconds),
        "cost": {
            "setup_seconds": float(setup_seconds),
            "step_seconds": float(step_seconds),
            "wall_seconds": float(wall_seconds),
            "steps": int(steps_completed),
            "seconds_per_step": float(step_seconds / max(1, steps_completed)),
            "ndofs": int(vfes.GetVSize()),
        },
    }
    grid_state = None
    if eval_xs is not None:
        grid_state = sample_on_physical_grid(sol, vfes, bundle, eval_xs)
    return CaseResult(report=_json_safe(report), final_state=final_data,
                      bundle=bundle, grid_state=grid_state,
                      sol=sol, vfes=vfes)
