"""Serial PyMFEM H(curl) entry for a coarse/fine tangential seam case.

The manufactured field below is smooth and satisfies the homogeneous natural
curl condition on the unprescribed outer boundary chain.  Only boundary
attribute 1 is converted to essential H(curl) true DOFs; attribute 2 remains
a free natural boundary segment and is retained as a control.

Sample runs::

    python examples/seam_hcurl.py --mode matrix
    python examples/seam_hcurl.py --mode case --order 2 --refine 1
    python examples/seam_hcurl.py --mode matrix --json-output seam-results.json
"""

from __future__ import annotations

import argparse
import gc
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

import mfem.ser as mfem


DEFAULT_MESH = Path(__file__).resolve().parent.parent / "data" / "seam_hcurl.mesh"
PRESCRIBED_BDR_ATTRIBUTES = (1,)
UNPRESCRIBED_BDR_ATTRIBUTES = (2,)
COARSE_ELEMENT_ATTRIBUTE = 10
FINE_ELEMENT_ATTRIBUTE = 20
SEAM_X = 1.0


class ManufacturedProblem:
    """Known smooth 2D H(curl) manufactured solution."""

    def __init__(
        self,
        length_x: float = 2.0,
        height_y: float = 1.0,
        curl_amplitude: float = 0.35,
        constant_x: float = 0.60,
        constant_y: float = 0.25,
        gradient_amplitude: float = 0.12,
    ) -> None:
        self.length_x = float(length_x)
        self.height_y = float(height_y)
        self.curl_amplitude = float(curl_amplitude)
        self.constant_x = float(constant_x)
        self.constant_y = float(constant_y)
        self.gradient_amplitude = float(gradient_amplitude)

    @property
    def kx(self) -> float:
        return math.pi / self.length_x

    @property
    def ky(self) -> float:
        return math.pi / self.height_y

    def field(self, x: float, y: float) -> np.ndarray:
        kx = self.kx
        ky = self.ky
        return np.array(
            [
                self.constant_x
                + self.gradient_amplitude * kx
                * math.cos(kx * x)
                * math.cos(ky * y),
                self.constant_y
                - self.gradient_amplitude * ky
                * math.sin(kx * x)
                * math.sin(ky * y)
                - (self.curl_amplitude / kx)
                * math.cos(kx * x)
                * (self.height_y - y),
            ],
            dtype=np.float64,
        )

    def curl(self, x: float, y: float) -> float:
        return (
            self.curl_amplitude
            * math.sin(self.kx * x)
            * (self.height_y - y)
        )

    def rhs(self, x: float, y: float) -> np.ndarray:
        kx = self.kx
        omega = self.curl(x, y)
        curl_curl_x = -self.curl_amplitude * math.sin(kx * x)
        curl_curl_y = (
            -self.curl_amplitude * kx * math.cos(kx * x)
            * (self.height_y - y)
        )
        return self.field(x, y) + np.array(
            [curl_curl_x, curl_curl_y], dtype=np.float64
        )


class ExactVectorCoefficient(mfem.VectorPyCoefficient):
    def __init__(self, problem: ManufacturedProblem) -> None:
        super().__init__(2)
        self.problem = problem

    def EvalValue(self, x: mfem.Vector) -> List[float]:
        value = self.problem.field(float(x[0]), float(x[1]))
        return [float(value[0]), float(value[1])]


class ExactCurlCoefficient(mfem.VectorPyCoefficient):
    def __init__(self, problem: ManufacturedProblem) -> None:
        super().__init__(1)
        self.problem = problem

    def EvalValue(self, x: mfem.Vector) -> List[float]:
        return [self.problem.curl(float(x[0]), float(x[1]))]


class RHSCoefficient(mfem.VectorPyCoefficient):
    def __init__(self, problem: ManufacturedProblem) -> None:
        super().__init__(2)
        self.problem = problem

    def EvalValue(self, x: mfem.Vector) -> List[float]:
        value = self.problem.rhs(float(x[0]), float(x[1]))
        return [float(value[0]), float(value[1])]


def load_mesh(meshfile: str | Path, refine: int) -> mfem.Mesh:
    mesh = mfem.Mesh(str(meshfile), 1, 1)
    for _ in range(max(0, int(refine))):
        mesh.UniformRefinement()
    if mesh.Dimension() != 2:
        raise ValueError("seam_hcurl requires a two-dimensional mesh")
    return mesh


def vertex_coordinates(mesh: mfem.Mesh, vertex_id: int) -> np.ndarray:
    return np.asarray(mesh.GetVertexArray(int(vertex_id)), dtype=np.float64)[:2]


def segment_quadrature(order: int) -> List[Tuple[float, float]]:
    rule = mfem.IntRules.Get(mfem.Geometry.SEGMENT, int(order))
    return [
        (float(rule.IntPoint(index).x), float(rule.IntPoint(index).weight))
        for index in range(rule.GetNPoints())
    ]


def parent_edge_point(local_edge: int, parameter: float) -> mfem.IntegrationPoint:
    point = mfem.IntegrationPoint()
    point.Init(2)
    if local_edge == 0:
        point.x, point.y = parameter, 0.0
    elif local_edge == 1:
        point.x, point.y = 1.0, parameter
    elif local_edge == 2:
        point.x, point.y = 1.0 - parameter, 1.0
    elif local_edge == 3:
        point.x, point.y = 0.0, 1.0 - parameter
    else:
        raise ValueError(f"unsupported quad edge {local_edge}")
    return point


def edge_geometry(
    mesh: mfem.Mesh, edge_id: int
) -> Tuple[np.ndarray, np.ndarray, float, np.ndarray]:
    vertices = mesh.GetEdgeVertices(int(edge_id))
    start = vertex_coordinates(mesh, vertices[0])
    end = vertex_coordinates(mesh, vertices[1])
    delta = end - start
    length = float(np.linalg.norm(delta))
    tangent = delta / length if length > 0.0 else np.array([1.0, 0.0])
    return start, end, length, tangent


def find_seam_records(
    mesh: mfem.Mesh,
    seam_x: float = SEAM_X,
    coarse_attribute: int = COARSE_ELEMENT_ATTRIBUTE,
    fine_attribute: int = FINE_ELEMENT_ATTRIBUTE,
) -> List[Dict[str, Any]]:
    groups: Dict[int, List[Dict[str, Any]]] = {}
    tolerance = 1.0e-10

    for element_id in range(mesh.GetNE()):
        attribute = int(mesh.GetAttribute(element_id))
        if attribute not in (coarse_attribute, fine_attribute):
            continue

        edge_ids, orientations = mesh.GetElementEdges(element_id)
        for local_edge, edge_id in enumerate(edge_ids):
            edge_id = int(edge_id)
            vertices = mesh.GetEdgeVertices(edge_id)
            start = vertex_coordinates(mesh, vertices[0])
            end = vertex_coordinates(mesh, vertices[1])
            vertical_at_seam = (
                abs(start[0] - seam_x) < tolerance
                and abs(end[0] - seam_x) < tolerance
                and abs(start[1] - end[1]) > tolerance
            )
            if not vertical_at_seam:
                continue

            groups.setdefault(edge_id, []).append(
                {
                    "element": int(element_id),
                    "attribute": attribute,
                    "local_edge": int(local_edge),
                    "orientation": int(orientations[local_edge]),
                }
            )

    records: List[Dict[str, Any]] = []
    for edge_id, sides in sorted(groups.items()):
        attributes = {side["attribute"] for side in sides}
        if len(sides) != 2 or attributes != {coarse_attribute, fine_attribute}:
            continue
        start, end, length, tangent = edge_geometry(mesh, edge_id)
        records.append(
            {
                "edge_id": edge_id,
                "start": start,
                "end": end,
                "length": length,
                "tangent": tangent,
                "sides": sides,
                "opposite_orientation": sides[0]["orientation"] * sides[1]["orientation"] < 0,
            }
        )
    return records


def find_boundary_records(mesh: mfem.Mesh) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for boundary_id in range(mesh.GetNBE()):
        attribute = int(mesh.GetBdrAttribute(boundary_id))
        edge_ids, boundary_orientations = mesh.GetBdrElementEdges(boundary_id)
        edge_id = int(edge_ids[0])
        boundary_orientation = (
            int(boundary_orientations[0]) if len(boundary_orientations) else 1
        )

        adjacent_element, _info = mesh.GetBdrElementAdjacentElement(boundary_id)
        element_id = int(adjacent_element)
        element_edges, element_orientations = mesh.GetElementEdges(element_id)
        local_edge = next(
            index
            for index, candidate in enumerate(element_edges)
            if int(candidate) == edge_id
        )

        records.append(
            {
                "boundary_id": int(boundary_id),
                "attribute": attribute,
                "edge_id": edge_id,
                "boundary_orientation": boundary_orientation,
                "element": element_id,
                "local_edge": int(local_edge),
                "side_orientation": int(element_orientations[local_edge]),
            }
        )
    return records


def solution_tangent_at_canonical_parameter(
    mesh: mfem.Mesh,
    solution_grid_function: mfem.GridFunction,
    side: Dict[str, Any],
    canonical_parameter: float,
    tangent: np.ndarray,
    transformation: mfem.ElementTransformation,
) -> Tuple[np.ndarray, float]:
    local_parameter = (
        canonical_parameter
        if side["orientation"] >= 0
        else 1.0 - canonical_parameter
    )
    point = parent_edge_point(side["local_edge"], local_parameter)
    values = mfem.Vector(2)
    solution_grid_function.GetVectorValue(side["element"], point, values)
    position = np.asarray(transformation.Transform(point), dtype=np.float64)[:2]

    vector = np.asarray(values.GetDataArray(), dtype=np.float64)[:2]
    return position, float(np.dot(vector, tangent))


def evaluate_seam(
    mesh: mfem.Mesh,
    solution_grid_function: mfem.GridFunction,
    record: Dict[str, Any],
    quadrature: Sequence[Tuple[float, float]],
    problem: ManufacturedProblem,
) -> Dict[str, float]:
    tangent = record["tangent"]
    length = record["length"]
    transformations = [
        mesh.GetElementTransformation(side["element"]) for side in record["sides"]
    ]
    squared_error = [0.0, 0.0]
    max_error = [0.0, 0.0]
    squared_jump = 0.0
    max_jump = 0.0
    squared_orientation_artifact = 0.0
    max_orientation_artifact = 0.0

    for parameter, weight in quadrature:
        positions: List[np.ndarray] = []
        tangents: List[float] = []
        for side, transformation in zip(record["sides"], transformations):
            position, tangent_value = solution_tangent_at_canonical_parameter(
                mesh,
                solution_grid_function,
                side,
                parameter,
                tangent,
                transformation,
            )
            positions.append(position)
            tangents.append(tangent_value)

        exact_vector = problem.field(float(positions[0][0]), float(positions[0][1]))
        exact_tangent = float(np.dot(exact_vector, tangent))
        quadrature_length = float(weight) * length

        for index, tangent_value in enumerate(tangents):
            error = tangent_value - exact_tangent
            squared_error[index] += quadrature_length * error * error
            max_error[index] = max(max_error[index], abs(error))

        jump = abs(tangents[0] - tangents[1])
        squared_jump += quadrature_length * jump * jump
        max_jump = max(max_jump, jump)

        local_tangents = [
            side["orientation"] * tangent_value
            for side, tangent_value in zip(record["sides"], tangents)
        ]
        orientation_artifact = abs(local_tangents[0] - local_tangents[1])
        squared_orientation_artifact += (
            quadrature_length * orientation_artifact * orientation_artifact
        )
        max_orientation_artifact = max(
            max_orientation_artifact, orientation_artifact
        )

    return {
        "error_l2_side_0": math.sqrt(squared_error[0]),
        "error_l2_side_1": math.sqrt(squared_error[1]),
        "error_rms_side_0": math.sqrt(squared_error[0] / length),
        "error_rms_side_1": math.sqrt(squared_error[1] / length),
        "error_l2_mean": math.sqrt(0.5 * (squared_error[0] + squared_error[1])),
        "error_rms_mean": math.sqrt(
            0.5 * (squared_error[0] + squared_error[1]) / length
        ),
        "max_abs_error_side_0": max_error[0],
        "max_abs_error_side_1": max_error[1],
        "jump_l2": math.sqrt(squared_jump),
        "jump_rms": math.sqrt(squared_jump / length),
        "jump_max": max_jump,
        "orientation_artifact_jump_l2": math.sqrt(squared_orientation_artifact),
        "orientation_artifact_jump_rms": math.sqrt(
            squared_orientation_artifact / length
        ),
        "orientation_artifact_jump_max": max_orientation_artifact,
    }


def evaluate_boundary_group(
    mesh: mfem.Mesh,
    solution_grid_function: mfem.GridFunction,
    records: Sequence[Dict[str, Any]],
    quadrature: Sequence[Tuple[float, float]],
    problem: ManufacturedProblem,
) -> Dict[str, float]:
    squared_error = 0.0
    total_length = 0.0
    max_error = 0.0

    for record in records:
        _start, _end, length, tangent = edge_geometry(mesh, record["edge_id"])
        side = {
            "element": record["element"],
            "local_edge": record["local_edge"],
            "orientation": record["side_orientation"],
        }
        transformation = mesh.GetElementTransformation(record["element"])
        for parameter, weight in quadrature:
            position, tangent_value = solution_tangent_at_canonical_parameter(
                mesh,
                solution_grid_function,
                side,
                parameter,
                tangent,
                transformation,
            )
            exact_vector = problem.field(float(position[0]), float(position[1]))
            exact_tangent = float(np.dot(exact_vector, tangent))
            error = tangent_value - exact_tangent
            quadrature_length = float(weight) * length
            squared_error += quadrature_length * error * error
            max_error = max(max_error, abs(error))
        total_length += length

    return {
        "edge_count": len(records),
        "tangential_l2_error": math.sqrt(squared_error),
        "tangential_rms_error": math.sqrt(squared_error / total_length),
        "max_abs_tangential_error": max_error,
        "total_length": total_length,
    }


def jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (np.floating, np.integer)):
        return value.item()
    if isinstance(value, (Path,)):
        return str(value)
    return value


def solve_seam_case(
    order: int = 1,
    refine: int = 1,
    meshfile: str | Path = DEFAULT_MESH,
    problem: Optional[ManufacturedProblem] = None,
    quadrature_order: Optional[int] = None,
) -> Dict[str, Any]:
    """Assemble and solve one current-mesh H(curl) seam problem."""
    problem = problem or ManufacturedProblem()
    order = int(order)
    refine = int(refine)
    if order < 1:
        raise ValueError("H(curl) order must be at least one")
    if quadrature_order is None:
        quadrature_order = max(5, 2 * order + 1)
    quadrature = segment_quadrature(quadrature_order)

    mesh = load_mesh(meshfile, refine)
    finite_element_collection = mfem.ND_FECollection(order, mesh.Dimension())
    fespace = mfem.FiniteElementSpace(mesh, finite_element_collection)

    maximum_attribute = int(mesh.bdr_attributes.Max())
    essential_attributes = mfem.intArray([0] * maximum_attribute)
    for attribute in PRESCRIBED_BDR_ATTRIBUTES:
        essential_attributes[int(attribute) - 1] = 1
    essential_true_dofs = mfem.intArray()
    fespace.GetEssentialTrueDofs(essential_attributes, essential_true_dofs)

    exact_coefficient = ExactVectorCoefficient(problem)
    curl_coefficient = ExactCurlCoefficient(problem)
    rhs_coefficient = RHSCoefficient(problem)

    linear_form = mfem.LinearForm(fespace)
    linear_form.AddDomainIntegrator(
        mfem.VectorFEDomainLFIntegrator(rhs_coefficient)
    )
    linear_form.Assemble()

    solution = mfem.GridFunction(fespace)
    solution.ProjectCoefficient(exact_coefficient)

    bilinear_form = mfem.BilinearForm(fespace)
    bilinear_form.AddDomainIntegrator(
        mfem.CurlCurlIntegrator(mfem.ConstantCoefficient(1.0))
    )
    bilinear_form.AddDomainIntegrator(
        mfem.VectorFEMassIntegrator(mfem.ConstantCoefficient(1.0))
    )
    bilinear_form.Assemble()

    operator_handle = mfem.OperatorPtr()
    true_x = mfem.Vector()
    true_b = mfem.Vector()
    bilinear_form.FormLinearSystem(
        essential_true_dofs,
        solution,
        linear_form,
        operator_handle,
        true_x,
        true_b,
    )

    sparse_operator = operator_handle.AsSparseMatrix()
    smoother = mfem.GSSmoother(sparse_operator)
    mfem.PCG(
        operator_handle,
        smoother,
        true_b,
        true_x,
        0,
        1000,
        1.0e-14,
        0.0,
    )

    residual = mfem.Vector(true_x.Size())
    sparse_operator.Mult(true_x, residual)
    residual.Add(-1.0, true_b)
    residual_norm = float(residual.Norml2())
    rhs_norm = float(true_b.Norml2())
    self_consistency_error = residual_norm / max(rhs_norm, 1.0e-300)

    bilinear_form.RecoverFEMSolution(true_x, linear_form, solution)

    hcurl_error = float(solution.ComputeHCurlError(exact_coefficient, curl_coefficient))
    l2_error = float(solution.ComputeL2Error(exact_coefficient))

    reference_grid = mfem.GridFunction(fespace)
    reference_grid.ProjectCoefficient(exact_coefficient)
    solution_data = np.asarray(solution.GetDataArray(), dtype=np.float64)
    reference_data = np.asarray(reference_grid.GetDataArray(), dtype=np.float64)
    essential_dof_list = [int(dof) for dof in essential_true_dofs.ToList()]
    prescribed_dof_difference = (
        solution_data[essential_dof_list] - reference_data[essential_dof_list]
        if essential_dof_list
        else np.array([0.0])
    )
    prescribed_constraint_error_max = float(
        np.max(np.abs(prescribed_dof_difference))
    )
    prescribed_constraint_error_rms = float(
        np.sqrt(np.mean(prescribed_dof_difference ** 2))
    )

    seam_records = find_seam_records(mesh)
    seam_metrics = [
        evaluate_seam(
            mesh, solution, record, quadrature, problem
        )
        for record in seam_records
    ]
    boundary_records = find_boundary_records(mesh)
    boundary_metrics: Dict[int, Dict[str, float]] = {}
    for attribute in (
        *PRESCRIBED_BDR_ATTRIBUTES,
        *UNPRESCRIBED_BDR_ATTRIBUTES,
    ):
        group = [
            record
            for record in boundary_records
            if record["attribute"] == int(attribute)
        ]
        if group:
            boundary_metrics[int(attribute)] = evaluate_boundary_group(
                mesh, solution, group, quadrature, problem
            )

    seam_aggregate = aggregate_metric_dicts(seam_metrics)
    prescribed = boundary_metrics.get(int(PRESCRIBED_BDR_ATTRIBUTES[0]))
    unprescribed = boundary_metrics.get(int(UNPRESCRIBED_BDR_ATTRIBUTES[0]))

    result: Dict[str, Any] = {
        "order": order,
        "refine": refine,
        "meshfile": str(meshfile),
        "dimension": mesh.Dimension(),
        "num_elements": mesh.GetNE(),
        "num_edges": mesh.GetNEdges(),
        "num_boundary_elements": mesh.GetNBE(),
        "num_hcurl_dofs": fespace.GetTrueVSize(),
        "num_essential_true_dofs": essential_true_dofs.Size(),
        "prescribed_constraint_error_max": prescribed_constraint_error_max,
        "prescribed_constraint_error_rms": prescribed_constraint_error_rms,
        "essential_boundary_attributes": list(PRESCRIBED_BDR_ATTRIBUTES),
        "unprescribed_boundary_attributes": list(UNPRESCRIBED_BDR_ATTRIBUTES),
        "seam_x": SEAM_X,
        "seam_edge_count": len(seam_records),
        "seam_orientation_reversal_count": sum(
            int(record["opposite_orientation"]) for record in seam_records
        ),
        "seam_edge_ids": [record["edge_id"] for record in seam_records],
        "seam_records": [
            {
                "edge_id": record["edge_id"],
                "start": record["start"],
                "end": record["end"],
                "length": record["length"],
                "sides": record["sides"],
                "opposite_orientation": record["opposite_orientation"],
            }
            for record in seam_records
        ],
        "boundary_edge_ids_by_attribute": {
            str(attribute): [
                record["edge_id"]
                for record in boundary_records
                if record["attribute"] == attribute
            ]
            for attribute in boundary_metrics
        },
        "global_hcurl_error": hcurl_error,
        "global_l2_error": l2_error,
        "self_consistency_error": self_consistency_error,
        "linear_residual_norm": residual_norm,
        "rhs_norm": rhs_norm,
        "seam": seam_aggregate,
        "outer_boundary": {
            "prescribed_attribute": int(PRESCRIBED_BDR_ATTRIBUTES[0]),
            "prescribed": prescribed,
            "unprescribed_attribute": int(UNPRESCRIBED_BDR_ATTRIBUTES[0]),
            "unprescribed": unprescribed,
        },
    }

    del solution
    del reference_grid
    del bilinear_form
    del linear_form
    del fespace
    del finite_element_collection
    del mesh
    gc.collect()
    return jsonable(result)


def aggregate_metric_dicts(metrics: Sequence[Dict[str, float]]) -> Dict[str, float]:
    if not metrics:
        return {}
    keys = metrics[0].keys()
    aggregate: Dict[str, float] = {}
    for key in keys:
        if key.endswith("_l2") or key.endswith("_squared"):
            aggregate[key] = math.sqrt(sum(item[key] ** 2 for item in metrics))
        elif key.endswith("_max") or key.endswith("_max_jump"):
            aggregate[key] = max(item[key] for item in metrics)
        else:
            aggregate[key] = sum(item[key] for item in metrics) / len(metrics)
    return aggregate


def run_matrix(
    orders: Sequence[int] = (1, 2),
    refinements: Sequence[int] = (0, 1),
    meshfile: str | Path = DEFAULT_MESH,
) -> Dict[str, Any]:
    cases = [
        solve_seam_case(order=order, refine=refine, meshfile=meshfile)
        for order in orders
        for refine in refinements
    ]

    checks: List[Dict[str, Any]] = []
    ok = True

    def add_check(name: str, passed: bool, detail: Any) -> None:
        nonlocal ok
        ok = ok and bool(passed)
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    for case in cases:
        add_check(
            f"self_consistency_o{case['order']}_r{case['refine']}",
            case["self_consistency_error"] < 1.0e-6,
            case["self_consistency_error"],
        )
        add_check(
            f"seam_orientation_o{case['order']}_r{case['refine']}",
            case["seam_edge_count"] > 0
            and case["seam_orientation_reversal_count"] == case["seam_edge_count"],
            {
                "seam_edge_count": case["seam_edge_count"],
                "reversal_count": case["seam_orientation_reversal_count"],
            },
        )
        add_check(
            f"seam_continuity_o{case['order']}_r{case['refine']}",
            case["seam"]["jump_max"] < 1.0e-8,
            case["seam"]["jump_max"],
        )
        add_check(
            f"prescribed_constraint_o{case['order']}_r{case['refine']}",
            case["prescribed_constraint_error_max"] < 1.0e-6
            and case["prescribed_constraint_error_rms"] < 1.0e-6,
            {
                "max": case["prescribed_constraint_error_max"],
                "rms": case["prescribed_constraint_error_rms"],
            },
        )
        add_check(
            f"orientation_artifact_visible_o{case['order']}_r{case['refine']}",
            case["seam"]["orientation_artifact_jump_max"] > 0.05,
            case["seam"]["orientation_artifact_jump_max"],
        )
        add_check(
            f"free_outer_segment_present_o{case['order']}_r{case['refine']}",
            case["outer_boundary"]["unprescribed"] is not None
            and case["outer_boundary"]["unprescribed"]["edge_count"] > 0
            and case["num_essential_true_dofs"] < case["num_hcurl_dofs"],
            {
                "essential_dofs": case["num_essential_true_dofs"],
                "total_dofs": case["num_hcurl_dofs"],
                "free_edges": case["outer_boundary"]["unprescribed"]["edge_count"],
            },
        )

    for order in orders:
        coarse = next(
            case for case in cases if case["order"] == order and case["refine"] == min(refinements)
        )
        fine = next(
            case for case in cases if case["order"] == order and case["refine"] == max(refinements)
        )
        add_check(
            f"manufactured_convergence_order_{order}",
            fine["global_hcurl_error"] < coarse["global_hcurl_error"],
            {
                "coarse_hcurl_error": coarse["global_hcurl_error"],
                "fine_hcurl_error": fine["global_hcurl_error"],
                "ratio": fine["global_hcurl_error"] / coarse["global_hcurl_error"],
                "coarse_seam_rms": coarse["seam"]["error_rms_mean"],
                "fine_seam_rms": fine["seam"]["error_rms_mean"],
                "coarse_prescribed_rms": coarse["outer_boundary"]["prescribed"][
                    "tangential_rms_error"
                ],
                "fine_prescribed_rms": fine["outer_boundary"]["prescribed"][
                    "tangential_rms_error"
                ],
                "coarse_free_rms": coarse["outer_boundary"]["unprescribed"][
                    "tangential_rms_error"
                ],
                "fine_free_rms": fine["outer_boundary"]["unprescribed"][
                    "tangential_rms_error"
                ],
            },
        )
        add_check(
            f"edge_trace_convergence_order_{order}",
            fine["seam"]["error_rms_mean"] < coarse["seam"]["error_rms_mean"]
            and fine["outer_boundary"]["prescribed"]["tangential_rms_error"]
            < coarse["outer_boundary"]["prescribed"]["tangential_rms_error"]
            and fine["outer_boundary"]["unprescribed"]["tangential_rms_error"]
            < coarse["outer_boundary"]["unprescribed"]["tangential_rms_error"],
            {
                "seam_rms": [
                    coarse["seam"]["error_rms_mean"],
                    fine["seam"]["error_rms_mean"],
                ],
                "prescribed_rms": [
                    coarse["outer_boundary"]["prescribed"]["tangential_rms_error"],
                    fine["outer_boundary"]["prescribed"]["tangential_rms_error"],
                ],
                "unprescribed_rms": [
                    coarse["outer_boundary"]["unprescribed"]["tangential_rms_error"],
                    fine["outer_boundary"]["unprescribed"]["tangential_rms_error"],
                ],
            },
        )

    for refine in refinements:
        low_order = next(
            case for case in cases if case["order"] == min(orders) and case["refine"] == refine
        )
        high_order = next(
            case for case in cases if case["order"] == max(orders) and case["refine"] == refine
        )
        add_check(
            f"order_switch_uses_current_edges_r{refine}",
            low_order["num_edges"] == high_order["num_edges"]
            and low_order["seam_edge_ids"] == high_order["seam_edge_ids"]
            and low_order["num_hcurl_dofs"] != high_order["num_hcurl_dofs"],
            {
                "edge_count": low_order["num_edges"],
                "seam_edge_ids": low_order["seam_edge_ids"],
                "low_order_dofs": low_order["num_hcurl_dofs"],
                "high_order_dofs": high_order["num_hcurl_dofs"],
            },
        )

    coarse_grid = next(
        case for case in cases if case["order"] == min(orders) and case["refine"] == min(refinements)
    )
    fine_grid = next(
        case for case in cases if case["order"] == min(orders) and case["refine"] == max(refinements)
    )
    add_check(
        "refinement_changes_actual_edge_ids",
            coarse_grid["num_edges"] < fine_grid["num_edges"]
            and coarse_grid["seam_edge_count"] < fine_grid["seam_edge_count"]
            and coarse_grid["seam_edge_ids"] != fine_grid["seam_edge_ids"],
        {
            "coarse_edges": coarse_grid["num_edges"],
            "fine_edges": fine_grid["num_edges"],
            "coarse_seam_ids": coarse_grid["seam_edge_ids"],
            "fine_seam_ids": fine_grid["seam_edge_ids"],
        },
    )

    return {"ok": ok, "checks": checks, "cases": cases}


def format_case_line(case: Dict[str, Any]) -> str:
    seam = case["seam"]
    outer = case["outer_boundary"]
    prescribed = outer["prescribed"]
    unprescribed = outer["unprescribed"]
    return (
        f"[seam-hcurl] o={case['order']} r={case['refine']} "
        f"edges={case['num_edges']} dofs={case['num_hcurl_dofs']} "
        f"hcurl={case['global_hcurl_error']:.6e} "
        f"self={case['self_consistency_error']:.3e} "
        f"seam_rms={seam['error_rms_mean']:.6e} "
        f"seam_jump_max={seam['jump_max']:.3e} "
        f"orientation_artifact_max={seam['orientation_artifact_jump_max']:.3e} "
        f"bc_dof_max={case['prescribed_constraint_error_max']:.3e} "
        f"outer_D_rms={prescribed['tangential_rms_error']:.6e} "
        f"outer_N_rms={unprescribed['tangential_rms_error']:.6e}"
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Coarse/fine tangential seam H(curl) manufactured test"
    )
    parser.add_argument("--mode", choices=("matrix", "case"), default="matrix")
    parser.add_argument("--mesh", default=str(DEFAULT_MESH))
    parser.add_argument("--order", type=int, default=1)
    parser.add_argument("--refine", type=int, default=1)
    parser.add_argument("--json-output", default=None)
    parser.add_argument(
        "--strict",
        action="store_true",
        help="return nonzero when a matrix acceptance check fails",
    )
    args = parser.parse_args(argv)

    if args.mode == "case":
        result = solve_seam_case(
            order=args.order, refine=args.refine, meshfile=args.mesh
        )
        print(format_case_line(result))
        payload: Dict[str, Any] = {"ok": True, "case": result}
    else:
        payload = run_matrix(meshfile=args.mesh)
        for case in payload["cases"]:
            print(format_case_line(case))
        for check in payload["checks"]:
            status = "PASS" if check["passed"] else "FAIL"
            print(f"[check] {status} {check['name']} detail={json.dumps(check['detail'], sort_keys=True)}")
        print(f"[seam-hcurl] acceptance={'PASS' if payload['ok'] else 'FAIL'}")

    if args.json_output:
        output_path = Path(args.json_output)
        output_path.write_text(
            json.dumps(jsonable(payload), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        print(f"[seam-hcurl] wrote {output_path}")

    if args.strict and not payload.get("ok", True):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
