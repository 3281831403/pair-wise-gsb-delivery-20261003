import gc
import math
import random

import numpy as np
import pytest
from netgen.geom2d import unit_square

from ngsolve import (
    BND,
    BilinearForm,
    CondensedSolver,
    GridFunction,
    H1,
    LinearForm,
    Mesh,
    Norm,
    Projector,
    SymbolicBFI,
    SymbolicLFI,
    condensed_solve,
    exp,
    grad,
    ngsglobals,
    sin,
    x,
    y,
)
from ngsolve.bvp import BVP
from ngsolve.meshes import MakeQuadMesh

ngsglobals.msg_level = 0


def make_mesh(kind, maxh):
    if kind == "unstructured":
        return Mesh(unit_square.GenerateMesh(maxh=maxh))

    def graded_mapping(px, py):
        return (
            px + 0.06 * math.sin(math.pi * px) * math.sin(math.pi * py),
            py + 0.05 * math.sin(math.pi * px) * math.sin(math.pi * py),
        )

    return MakeQuadMesh(nx=8, ny=8, mapping=graded_mapping)


def coefficient_cf(kind):
    if kind == "constant":
        return 1.0
    if kind == "graded":
        return 1.0 + 2.0 * x + 0.5 * y
    return 1.0 + 0.4 * sin(2.0 * math.pi * x) * sin(2.0 * math.pi * y)


def load_cf(kind):
    if kind == "smooth":
        return sin(math.pi * x) * sin(math.pi * y)
    if kind == "harmonic":
        return sin(3.0 * math.pi * x) * sin(2.0 * math.pi * y)
    if kind == "constant":
        return 1.0
    return (
        120.0
        * exp(-((x - 0.5) * (x - 0.5) + (y - 0.5) * (y - 0.5)) / 0.015)
        * x
        * (1.0 - x)
        * y
        * (1.0 - y)
    )


def assemble_diffusion(fes, kappa, load, condense):
    trial, test = fes.TnT()
    bilinear = BilinearForm(fes, symmetric=True, condense=condense)
    bilinear += SymbolicBFI(kappa * grad(trial) * grad(test))
    linear = LinearForm(fes)
    linear += SymbolicLFI(load * test)
    bilinear.Assemble()
    linear.Assemble()
    return bilinear, linear


def direct_reference(fes, bilinear, linear, boundary=0.0):
    solution = GridFunction(fes)
    solution.Set(boundary, BND)
    rhs = linear.vec.CreateVector()
    rhs.data = linear.vec
    rhs.data -= bilinear.mat * solution.vec
    inverse = bilinear.mat.Inverse(
        fes.FreeDofs(False), inverse="umfpack"
    )
    solution.vec.data += inverse * rhs
    return solution


def vector_relative_difference(first, second):
    difference = first.vec.CreateVector()
    difference.data = first.vec - second.vec
    return Norm(difference) / max(Norm(second.vec), 1.0e-300)


def scalar_at(grid_function, mesh, px, py):
    value = grid_function(mesh(px, py))
    if hasattr(value, "__len__"):
        return float(np.asarray(value).reshape(-1)[0])
    return float(value)


def interior_points(count=96, seed=76748):
    rng = random.Random(seed)
    points = [
        ((index + 0.371) / 16.0, (index + 0.613) / 16.0)
        for index in range(1, 16)
        for _ in range(1)
    ]
    points.extend(
        (rng.uniform(0.035, 0.965), rng.uniform(0.035, 0.965))
        for _ in range(count)
    )
    return points


def boundary_points():
    values = np.linspace(0.0, 1.0, 17)
    points = [(float(t), 0.0) for t in values]
    points.extend((float(t), 1.0) for t in values)
    points.extend((0.0, float(t)) for t in values[1:-1])
    points.extend((1.0, float(t)) for t in values[1:-1])
    return points


def free_residual_relative(fes, bilinear, linear, solution):
    residual = solution.vec.CreateVector()
    residual.data = bilinear.mat * solution.vec - linear.vec
    free_residual = residual.CreateVector()
    free_residual.data = residual
    Projector(fes.FreeDofs(False), True).Project(free_residual)
    return Norm(free_residual) / max(Norm(linear.vec), 1.0e-300)


@pytest.mark.parametrize(
    "order,mesh_kind,maxh,load_kind,kappa_kind",
    [
        (4, "unstructured", 0.28, "constant", "constant"),
        (6, "unstructured", 0.22, "smooth", "graded"),
        (8, "unstructured", 0.18, "harmonic", "oscillatory"),
        (6, "graded_quad", 0.12, "localized", "graded"),
        (5, "unstructured", 0.24, "localized", "oscillatory"),
    ],
)
def test_condensed_full_solution_matches_double_reference(
    order, mesh_kind, maxh, load_kind, kappa_kind
):
    mesh = make_mesh(mesh_kind, maxh)
    fes = H1(mesh, order=order, dirichlet="bottom|right|top|left")
    kappa = coefficient_cf(kappa_kind)
    load = load_cf(load_kind)

    full_a, full_f = assemble_diffusion(fes, kappa, load, condense=False)
    condensed_a, condensed_f = assemble_diffusion(
        fes, kappa, load, condense=True
    )
    reference = direct_reference(fes, full_a, full_f)
    condensed, info = condensed_solve(
        condensed_a,
        condensed_f,
        dirichlet=0.0,
        return_info=True,
    )

    dof_error = vector_relative_difference(condensed, reference)
    assert dof_error < 1.0e-10, (dof_error, info)

    points = interior_points()
    reference_values = np.array(
        [scalar_at(reference, mesh, px, py) for px, py in points]
    )
    condensed_values = np.array(
        [scalar_at(condensed, mesh, px, py) for px, py in points]
    )
    point_error = np.linalg.norm(condensed_values - reference_values)
    point_scale = max(np.linalg.norm(reference_values), 1.0e-300)
    assert point_error / point_scale < 1.0e-10

    value_scale = max(float(np.max(np.abs(reference_values))), 1.0e-300)
    significant = np.abs(reference_values) > 1.0e-7 * value_scale
    if np.any(significant):
        relative_point_errors = (
            np.abs(condensed_values[significant] - reference_values[significant])
            / np.abs(reference_values[significant])
        )
        assert float(np.max(relative_point_errors)) < 1.0e-10

    max_boundary_error = 0.0
    for px, py in boundary_points():
        reference_value = scalar_at(reference, mesh, px, py)
        condensed_value = scalar_at(condensed, mesh, px, py)
        max_boundary_error = max(
            max_boundary_error,
            abs(condensed_value),
            abs(condensed_value - reference_value),
        )
    assert max_boundary_error < 1.0e-11

    residual = free_residual_relative(fes, full_a, full_f, condensed)
    reference_residual = free_residual_relative(
        fes, full_a, full_f, reference
    )
    assert residual < 1.0e-10
    assert reference_residual < 1.0e-10

    assert info["external_free_dofs"] < info["all_free_dofs"]
    assert info["external_free_dofs"] < fes.ndof
    if order >= 6:
        assert info["schur_nze"] < full_a.mat.nze


def test_nonzero_dirichlet_is_reconstructed_inside_elements():
    mesh = make_mesh("unstructured", 0.22)
    order = 6
    fes = H1(mesh, order=order, dirichlet="bottom|right|top|left")
    boundary_value = 0.25 + 0.5 * x + 0.25 * sin(math.pi * y)
    load = sin(2.0 * math.pi * x) * sin(math.pi * y)
    kappa = coefficient_cf("graded")

    full_a, full_f = assemble_diffusion(fes, kappa, load, False)
    condensed_a, condensed_f = assemble_diffusion(fes, kappa, load, True)
    reference = direct_reference(fes, full_a, full_f, boundary_value)
    condensed = condensed_solve(
        condensed_a, condensed_f, dirichlet=boundary_value
    )

    assert vector_relative_difference(condensed, reference) < 1.0e-10

    max_error = 0.0
    for px, py in interior_points(count=64, seed=123):
        max_error = max(
            max_error,
            abs(
                scalar_at(condensed, mesh, px, py)
                - scalar_at(reference, mesh, px, py)
            ),
        )
    assert max_error < 1.0e-9

    for px, py in boundary_points():
        assert abs(
            scalar_at(condensed, mesh, px, py)
            - scalar_at(reference, mesh, px, py)
        ) < 1.0e-11


def test_repeated_loads_use_fresh_workspaces_and_release():
    mesh = make_mesh("unstructured", 0.26)
    fes = H1(mesh, order=5, dirichlet="bottom|right|top|left")
    kappa = coefficient_cf("oscillatory")
    loads = [load_cf("smooth"), load_cf("localized")]

    condensed_a, _ = assemble_diffusion(fes, kappa, loads[0], True)
    full_a, _ = assemble_diffusion(fes, kappa, loads[0], False)
    condensed_forms = []
    full_forms = []
    for load in loads:
        _, condensed_f = assemble_diffusion(fes, kappa, load, True)
        _, full_f = assemble_diffusion(fes, kappa, load, False)
        condensed_forms.append(condensed_f)
        full_forms.append((full_a, full_f))

    solver = CondensedSolver(condensed_a, inverse="umfpack")
    first = solver.solve(condensed_forms[0])
    assert solver.last_info["factorization_cached"] is True
    second_gfu = GridFunction(fes)
    second = solver.solve(condensed_forms[1], second_gfu)

    reference_first = direct_reference(fes, full_forms[0][0], full_forms[0][1])
    reference_second = direct_reference(
        fes, full_forms[1][0], full_forms[1][1]
    )
    assert vector_relative_difference(first, reference_first) < 1.0e-10
    assert vector_relative_difference(second, reference_second) < 1.0e-10
    assert vector_relative_difference(second, first) > 1.0e-6

    solver.close()
    del solver
    gc.collect()

    reused_gfu = GridFunction(fes)
    repeated = condensed_solve(
        condensed_a, condensed_forms[0], reused_gfu, dirichlet=0.0
    )
    assert repeated is reused_gfu
    assert vector_relative_difference(repeated, reference_first) < 1.0e-10
    gc.collect()

    for _ in range(8):
        transient = CondensedSolver(condensed_a)
        transient.solve(condensed_forms[0])
        transient.close()
        del transient
    gc.collect()


def test_existing_bvp_low_order_entry_remains_available():
    mesh = make_mesh("unstructured", 0.3)
    fes = H1(mesh, order=2, dirichlet="bottom|right|top|left")
    kappa = 1.0
    load = load_cf("constant")
    full_a, full_f = assemble_diffusion(fes, kappa, load, False)
    condensed_a, condensed_f = assemble_diffusion(fes, kappa, load, True)

    reference = GridFunction(fes)
    reference.Set(0.0, BND)
    BVP(full_a, full_f, reference, print=False)

    condensed = GridFunction(fes)
    condensed.Set(0.0, BND)
    BVP(condensed_a, condensed_f, condensed, print=False)

    assert vector_relative_difference(condensed, reference) < 1.0e-10
