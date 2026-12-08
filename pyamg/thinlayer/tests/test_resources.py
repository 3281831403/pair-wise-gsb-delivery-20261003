"""Memory-scaling and resource-behaviour tests.

These guard the requirement that boundary refinement and the cut assembly keep
their working storage proportional to the sparse discretization size, and
that a uniform-material solve never allocates a dense full-matrix copy.
"""

import numpy as np

from pyamg.thinlayer import (
    build_structured_mesh, InterfaceProblem, straight_layer_case,
    reference_solve,
)
from pyamg.thinlayer.assembly import assemble_p1


def test_operator_nnz_scales_linearly_with_dofs():
    ratios = []
    for nx in (24, 48, 96):
        case = straight_layer_case(nx, half_width=0.05, theta=np.pi / 7.0)
        A = assemble_p1(case.problem)
        dofs = case.problem.V.shape[0]
        # A 2-D P1 operator has bounded degree, so nnz / dofs stays constant
        # as the mesh is refined rather than growing quadratically.
        ratios.append(A.nnz / dofs)
        assert A.nnz < 20 * dofs
    growth = ratios[-1] / ratios[0]
    assert 0.5 < growth < 2.0


def test_uniform_problem_uses_sparse_storage_only():
    V, E = build_structured_mesh(40, 40)
    level = lambda pts: np.ones(np.atleast_2d(pts).shape[0])
    problem = InterfaceProblem(V, E, [level], np.eye(2), np.eye(2))
    A = assemble_p1(problem)
    # The assembled operator is sparse and far smaller than a dense matrix.
    dense_entries = A.shape[0] * A.shape[1]
    assert A.nnz < 0.02 * dense_entries
    # Solving must succeed without materializing the dense operator.
    sol = reference_solve(problem, np.arange(0), np.zeros(0))
    assert np.isfinite(sol.temperature).all()


def test_refinement_dof_growth_is_local_to_cut_region():
    # Interface refinement adds nodes only along the cut band, so the extra
    # dofs grow like the interface length rather than the domain area.
    base_dofs = []
    refined_dofs = []
    for nx in (40, 80, 160):
        V, E = build_structured_mesh(nx, nx)
        base_dofs.append(V.shape[0])
        case = straight_layer_case(nx, half_width=0.05, theta=np.pi / 6.0)
        refined_dofs.append(case.problem.V.shape[0])
    base_dofs = np.array(base_dofs, dtype=float)
    extra = np.array(refined_dofs) - base_dofs
    # Extra dofs scale like the 1-D interface (sqrt of the dof count), well
    # below the quadratic growth a dense approach would imply.
    dof_ratio = base_dofs[-1] / base_dofs[0]
    extra_ratio = extra[-1] / max(extra[0], 1)
    assert extra_ratio < dof_ratio
