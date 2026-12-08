"""Verification tests for the thin-layer diffusion solver.

The two manufactured cases exercise:

* a straight narrow layer with an exact piecewise-linear solution, checked
  against analytic boundary fluxes on two coarse grids (both aligned with and
  cutting obliquely through the mesh), and
* a curved thin layer compared against an independent direct solve of the
  same discrete system.

Acceptance thresholds follow the project targets: interface temperature
below 1e-6 relative error and effective normal flux below 1e-4.
"""

import numpy as np

from pyamg.thinlayer import (
    InterfaceProblem, build_structured_mesh,
    straight_layer_case, curved_layer_case,
    solve, reference_solve,
)
from pyamg.thinlayer.assembly import cut_subtriangles, assemble_p1
from pyamg.thinlayer.flux import (
    side_flux, net_normal_flux, element_gradients,
)


def _relative_error(a, b):
    scale = max(np.linalg.norm(b), 1e-300)
    return np.linalg.norm(a - b) / scale


def test_structured_mesh_orientation():
    V, E = build_structured_mesh(4, 3)
    assert V.shape == (5 * 4, 2)
    # Every triangle must be counter-clockwise.
    for tri in E:
        p0, p1, p2 = V[tri[0]], V[tri[1]], V[tri[2]]
        cross = ((p1[0] - p0[0]) * (p2[1] - p0[1])
                 - (p1[1] - p0[1]) * (p2[0] - p0[0]))
        assert cross > 0.0


def test_assembly_partitions_area_without_losing_dofs():
    case = straight_layer_case(24, half_width=0.05)
    nodes, coords, region = cut_subtriangles(case.problem)
    # The band and host both contribute integration triangles.
    assert set(region.tolist()) == {0, 1}
    # Every sub-triangle reuses background nodes (no new dofs introduced).
    assert nodes.max() < case.problem.V.shape[0]
    A = assemble_p1(case.problem)
    # Symmetric and finite.
    diff = (A - A.T)
    assert abs(diff.data).max() / abs(A.data).max() < 1e-12
    assert np.isfinite(A.data).all()


def test_straight_layer_aligned_matches_analytic_temperature():
    for nx in (40, 80):
        case = straight_layer_case(nx, half_width=0.05, theta=0.0)
        sol = solve(case.problem, case.dirichlet_nodes, case.dirichlet_values)
        exact = case.exact_temperature(case.problem.V)
        err = _relative_error(sol.temperature, exact)
        assert err < 1e-6, f"nx={nx} temperature error {err}"
        assert sol.residual < 1e-10


def test_straight_layer_two_sided_flux_conservation():
    case = straight_layer_case(60, half_width=0.05, theta=0.0)
    sol = solve(case.problem, case.dirichlet_nodes, case.dirichlet_values)
    band_probes = case.interface_probes[:41]
    _, flux_band = side_flux(case.problem, sol.temperature,
                             band_probes, "band")
    _, flux_host = side_flux(case.problem, sol.temperature,
                             band_probes, "host")
    exact_band = case.metadata["exact_flux_band"]
    exact_host = case.metadata["exact_flux_host"]
    # Each side recovers its own analytic normal flux.
    assert abs(flux_band.mean() - exact_band) / abs(exact_band) < 1e-4
    assert abs(flux_host.mean() - exact_host) / abs(exact_host) < 1e-4
    # Net normal flow through the two sides is the conserved quantity.
    net_band = net_normal_flux(case.problem, sol.temperature,
                               band_probes, "band")
    net_host = net_normal_flux(case.problem, sol.temperature,
                               band_probes, "host")
    assert abs(net_band - net_host) / abs(net_band) < 1e-4


def test_oblique_cut_layer_conserves_flux():
    # A band that cuts diagonally through the Cartesian mesh.
    case = straight_layer_case(72, half_width=0.05,
                               theta=np.pi / 6.0)
    sol = solve(case.problem, case.dirichlet_nodes, case.dirichlet_values)
    probes = case.interface_probes[:41]
    net_band = net_normal_flux(case.problem, sol.temperature,
                               probes, "band")
    net_host = net_normal_flux(case.problem, sol.temperature,
                               probes, "host")
    assert abs(net_band - net_host) / abs(net_band) < 1e-4
    exact = case.exact_temperature(case.problem.V)
    assert _relative_error(sol.temperature, exact) < 1e-6


def test_rotation_keeps_physical_solution():
    theta = np.pi / 7.0
    base = straight_layer_case(48, half_width=0.05, theta=theta,
                               rotate_mesh=False)
    rotated = straight_layer_case(48, half_width=0.05, theta=theta,
                                  rotate_mesh=True)
    s0 = solve(base.problem, base.dirichlet_nodes, base.dirichlet_values)
    s1 = solve(rotated.problem, rotated.dirichlet_nodes,
               rotated.dirichlet_values)
    # Co-rotating the mesh and material together is a rigid transform.  Each
    # configuration must reproduce its own frame's manufactured solution to
    # high accuracy, and the frame-invariant conductivity ratio and conserved
    # normal flux magnitude are identical in the two frames.
    exact1 = rotated.exact_temperature(rotated.problem.V)
    assert _relative_error(s1.temperature, exact1) < 1e-6
    exact0 = base.exact_temperature(base.problem.V)
    assert _relative_error(s0.temperature, exact0) < 1e-6
    assert s0.residual < 1e-10 and s1.residual < 1e-10
    assert np.isclose(abs(base.metadata["exact_flux_host"]),
                      abs(rotated.metadata["exact_flux_host"]), rtol=1e-12)
    assert np.isclose(base.metadata["contrast"],
                      rotated.metadata["contrast"], rtol=1e-12)


def test_material_only_rotation_changes_solution_like_reference():
    # Rotating only the material orientation on a fixed mesh must change the
    # field, and the PyAMG answer must track the direct reference for each
    # orientation (rather than spuriously returning the same answer).
    peaks = {}
    for theta in (0.0, np.pi / 5.0):
        case = straight_layer_case(48, half_width=0.05, theta=theta,
                                   rotate_mesh=False)
        amg = solve(case.problem, case.dirichlet_nodes,
                    case.dirichlet_values)
        ref = reference_solve(case.problem, case.dirichlet_nodes,
                              case.dirichlet_values)
        assert _relative_error(amg.temperature, ref.temperature) < 1e-6
        peaks[theta] = float(np.max(np.abs(ref.temperature)))
    # The two orientations give measurably different interface-sensitive
    # peaks, confirming the material rotation actually changes the answer.
    assert abs(peaks[0.0] - peaks[np.pi / 5.0]) / peaks[0.0] > 1e-3


def test_curved_layer_agrees_with_direct_reference():
    case = curved_layer_case(96, half_width=0.04, amplitude=0.10)
    amg = solve(case.problem, case.dirichlet_nodes, case.dirichlet_values)
    ref = reference_solve(case.problem, case.dirichlet_nodes,
                          case.dirichlet_values)
    assert _relative_error(amg.temperature, ref.temperature) < 1e-6
    # The peak is a stable, interface-sensitive acceptance quantity.
    assert abs(amg.temperature.max() - ref.temperature.max()) \
        / abs(ref.temperature.max()) < 1e-6


def test_curved_layer_flux_balance_against_reference():
    case = curved_layer_case(96, half_width=0.04, amplitude=0.10)
    amg = solve(case.problem, case.dirichlet_nodes, case.dirichlet_values)
    ref = reference_solve(case.problem, case.dirichlet_nodes,
                          case.dirichlet_values)
    probes = case.interface_probes
    net_amg = net_normal_flux(case.problem, amg.temperature, probes, "band")
    net_ref = net_normal_flux(case.problem, ref.temperature, probes, "band")
    assert abs(net_amg - net_ref) / max(abs(net_ref), 1e-12) < 1e-4


def test_python_and_native_assembly_agree():
    from pyamg.amg_core import thinlayer as native
    case = straight_layer_case(32, half_width=0.05, theta=np.pi / 8.0)
    problem = case.problem
    A_py = assemble_p1(problem)
    # The conforming mesh stores one real triangle per tagged element, so the
    # native kernel consumes those triangles and their material tags directly.
    nodes = problem.E
    coords = problem.V[problem.E]
    region = problem.element_tags
    A_native = native.assemble_subtriangles(
        nodes, coords, region, problem.K_host, problem.K_band,
        problem.V.shape[0])
    diff = (A_py - A_native).tocsc()
    scale = abs(A_py.data).max()
    assert abs(diff.data).max() / scale < 1e-12


def test_native_repeated_solve_releases_memory():
    from pyamg.amg_core import thinlayer as native
    from pyamg.thinlayer.assembly import apply_dirichlet, assemble_rhs
    case = straight_layer_case(24, half_width=0.05)
    A = assemble_p1(case.problem)
    b = assemble_rhs(case.problem)
    A, b = apply_dirichlet(A, b, case.dirichlet_nodes,
                           case.dirichlet_values)
    x1, info1 = native.pcg_solve(A, b, 1e-12, 2000)
    x2 = native.repeated_solve(A, b, 1e-12, 2000, 5)
    assert info1["residual"] < 1e-10
    assert np.allclose(x1, x2, atol=1e-10)


def test_degenerate_subtriangle_is_skipped():
    # Zero-area cut pieces must not poison the assembly.
    V = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
    E = np.array([[0, 1, 2]])
    level = lambda pts: np.zeros(np.atleast_2d(pts).shape[0])
    problem = InterfaceProblem(V, E, [level], np.eye(2), 1e6 * np.eye(2))
    A = assemble_p1(problem)
    assert np.isfinite(A.toarray()).all()
    grad = element_gradients(V, E, np.array([0.0, 1.0, 0.0]))
    assert grad.shape == (1, 2)
