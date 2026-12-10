"""Tests for boundary reaction force and residual attribution."""

import numpy as np
import pytest

from ngsolve import (BilinearForm, BND, GridFunction, H1, HDiv, LinearForm,
                     Mesh, VectorH1, CalcReaction, CoefficientFunction,
                     Integrate, dx, ds, grad, InnerProduct, specialcf, x, y, z)
from netgen.geom2d import unit_square
from netgen.csg import unit_cube


def _solve(bfa, lf, fes):
    """Solve while preserving Dirichlet values of a zero-initialised field."""
    gfu = GridFunction(fes)
    rhs = lf.vec.CreateVector()
    rhs.data = lf.vec - bfa.mat * gfu.vec
    gfu.vec.data += bfa.mat.Inverse(fes.FreeDofs()) * rhs
    return gfu


def test_internal_residual_machine_rounding():
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.4))
    fes = H1(mesh, order=7, dirichlet=".*")
    u, v = fes.TnT()
    a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
    f = LinearForm(32 * v * dx).Assemble()
    gfu = _solve(a, f, fes)

    result = CalcReaction(a, f, gfu, body_cf=CoefficientFunction(32))

    assert result.internal_residual_relative < 1e-12


def test_total_reaction_balances_body_load():
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.4))
    fes = H1(mesh, order=7, dirichlet=".*")
    u, v = fes.TnT()
    a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
    f = LinearForm(32 * v * dx).Assemble()
    gfu = _solve(a, f, fes)

    result = CalcReaction(a, f, gfu, body_cf=CoefficientFunction(32))

    assert result.equilibrium_defect < 1e-12
    assert abs(result.total_reaction - 32.0) < 1e-10


def test_per_boundary_attribution_sums_to_total():
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.4))
    fes = H1(mesh, order=7, dirichlet=".*")
    u, v = fes.TnT()
    a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
    f = LinearForm(32 * v * dx).Assemble()
    gfu = _solve(a, f, fes)

    result = CalcReaction(a, f, gfu)
    per_boundary = sum(result.boundary_reactions.values())

    assert abs(per_boundary - result.total_reaction) < 1e-10
    # Symmetric problem: the four fixed boundaries share the load equally.
    for name, value in result.boundary_reactions.items():
        assert abs(value - 8.0) < 1e-7, name


def test_free_boundaries_report_zero_reaction():
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.4))
    fes = H1(mesh, order=6, dirichlet="left|bottom")
    u, v = fes.TnT()
    a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
    f = LinearForm(32 * v * dx).Assemble()
    gfu = _solve(a, f, fes)

    result = CalcReaction(a, f, gfu)

    assert set(result.fixed_boundaries) == {"bottom", "left"}
    assert result.boundary_reactions["right"] == 0.0
    assert result.boundary_reactions["top"] == 0.0
    assert abs(result.boundary_reactions["left"]
               + result.boundary_reactions["bottom"] - 32.0) < 1e-9


def test_load_change_changes_boundary_sharing():
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.35))

    def run(cx, cy):
        fes = H1(mesh, order=6, dirichlet=".*")
        u, v = fes.TnT()
        a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
        body = CoefficientFunction(cx) * x + CoefficientFunction(cy) * y
        f = LinearForm(body * v * dx).Assemble()
        gfu = _solve(a, f, fes)
        return CalcReaction(a, f, gfu, body_cf=body)

    x_driven = run(10, 0)
    y_driven = run(0, 10)

    assert (x_driven.boundary_reactions["left"]
            != y_driven.boundary_reactions["left"])
    assert x_driven.equilibrium_defect < 1e-12
    assert y_driven.equilibrium_defect < 1e-12


def test_solution_field_is_not_modified():
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.4))
    fes = H1(mesh, order=6, dirichlet=".*")
    u, v = fes.TnT()
    a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
    f = LinearForm(32 * v * dx).Assemble()
    gfu = _solve(a, f, fes)
    snapshot = gfu.vec.FV().NumPy().copy()

    CalcReaction(a, f, gfu)

    assert np.array_equal(snapshot, gfu.vec.FV().NumPy())


def test_matches_hdiv_flux_reference():
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.18))
    order = 6
    fes = H1(mesh, order=order, dirichlet=".*")
    u, v = fes.TnT()
    a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
    f = LinearForm(32 * v * dx).Assemble()
    gfu = _solve(a, f, fes)

    result = CalcReaction(a, f, gfu)
    # The algebraic attribution closes the discrete equilibrium exactly.
    assert result.equilibrium_defect < 1e-12

    # Independent double-precision reference: H(div) flux projection and a
    # physical boundary integral of the normal flux.  The conforming H(div)
    # projection introduces an approximation of its own, so the two methods
    # are compared at the accuracy of the weaker reference.
    flux = GridFunction(HDiv(mesh, order=order))
    flux.Set(grad(gfu))
    normal = specialcf.normal(2)
    for name in mesh.GetBoundaries():
        reference = Integrate(
            -flux * normal, mesh, BND, 2 * order + 6,
            definedon=mesh.Boundaries(name))
        # Relative agreement: both quantify the same physical boundary force.
        assert abs(result.boundary_reactions[name] - reference) / 8.0 < 2e-3


def test_vector_elasticity_3d_reaction():
    mesh = Mesh(unit_cube.GenerateMesh(maxh=0.6))
    fes = VectorH1(mesh, order=4, dirichlet="bottom")
    u, v = fes.TnT()
    a = BilinearForm(InnerProduct(grad(u), grad(v)) * dx).Assemble()
    body = CoefficientFunction((1.0, 2.0, 3.0))
    traction = CoefficientFunction((0.1, 0.2, 0.4))
    f = LinearForm(
        body * v * dx
        + traction * v * ds(definedon=mesh.Boundaries("top"))).Assemble()
    gfu = _solve(a, f, fes)

    result = CalcReaction(
        a, f, gfu, body_cf=body,
        neumann_boundaries=["top"], neumann_cf=traction)

    assert result.internal_residual_relative < 1e-12
    assert result.equilibrium_defect < 1e-12
    np.testing.assert_allclose(
        result.boundary_reactions["bottom"], [1.1, 2.2, 3.4], atol=1e-10)
    for name in ("top", "left", "right", "front", "back"):
        np.testing.assert_allclose(
            np.atleast_1d(result.boundary_reactions[name]), 0.0, atol=1e-12)


def test_repeated_calls_are_stable():
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.4))
    fes = H1(mesh, order=6, dirichlet=".*")
    u, v = fes.TnT()
    a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
    f = LinearForm(32 * v * dx).Assemble()
    gfu = _solve(a, f, fes)

    first = CalcReaction(a, f, gfu)
    for _ in range(5):
        again = CalcReaction(a, f, gfu)
        assert again.total_reaction == first.total_reaction
        assert again.equilibrium_defect < 1e-12


def test_hierarchical_basis_rejected_only_if_unusable():
    # The implementation must work on the default (hierarchical) high order
    # space; no nodal basis requirement is exposed to the user.
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.4))
    fes = H1(mesh, order=5, dirichlet=".*")
    u, v = fes.TnT()
    a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
    f = LinearForm(v * dx).Assemble()
    gfu = _solve(a, f, fes)

    result = CalcReaction(a, f, gfu)

    assert result.equilibrium_defect < 1e-12


def test_no_fixed_boundary_reports_zero_reaction():
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.5))
    fes = H1(mesh, order=4)
    u, v = fes.TnT()
    a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
    f = LinearForm(32 * v * dx).Assemble()
    gfu = GridFunction(fes)

    result = CalcReaction(a, f, gfu)

    assert result.fixed_boundaries == ()
    assert result.total_reaction == 0.0
    assert all(value == 0.0
               for value in result.boundary_reactions.values())


def test_complex_space_is_rejected_explicitly():
    mesh = Mesh(unit_square.GenerateMesh(maxh=0.4))
    fes = H1(mesh, order=5, dirichlet=".*", complex=True)
    u, v = fes.TnT()
    a = BilinearForm(grad(u) * grad(v) * dx).Assemble()
    f = LinearForm(CoefficientFunction(32) * v * dx).Assemble()
    gfu = GridFunction(fes)

    with pytest.raises(NotImplementedError):
        CalcReaction(a, f, gfu)
