"""Scaling, auxiliary-memory and coefficient-cache isolation guarantees.

These checks run on the pure-Python cut-cell stack so they execute even when
the native MFEM wheel is built without LAPACK.  They mirror the scaling audit
performed by ``test_levelset_cut_degenerate.py`` on the moment-fitting path.
"""

import time

import numpy as np

from cutcell.integrate import CutIntegrator
from cutcell.levelset import CircleLevelSet, PlaneLevelSet
from cutcell.mesh import structured_quad_mesh
from cutcell.snapshot import GeometricState


def _circle_state(refinement: int):
    base = 8
    cells, _ = structured_quad_mesh(
        base * (2 ** refinement), base * (2 ** refinement),
        (-2.0, 2.0, -2.0, 2.0))
    circle = CircleLevelSet(center=(0.0, 0.0), radius=0.75)
    return GeometricState(cells, circle, tag=f"r{refinement}"), circle


def test_runtime_and_memory_track_actual_cut_cells():
    reports = []
    for refinement in range(3):
        state, circle = _circle_state(refinement)
        start = time.perf_counter()
        integrator = CutIntegrator(state, circle, quad_order=4)
        area = integrator.retained_area()
        surface = integrator.surface_measure()
        elapsed = time.perf_counter() - start
        reports.append({
            "refinement": refinement,
            "total": state.num_cells,
            "cut": state.num_cut_cells,
            "elapsed": elapsed,
            "area": area,
            "surface": surface,
            "arrays": state.auxiliary_arrays(),
        })

    cut_counts = [report["cut"] for report in reports]
    assert cut_counts[0] > 0
    # A 2D interface doubles the ring of cut cells on each uniform refinement.
    assert cut_counts[1] >= 1.5 * cut_counts[0]
    assert cut_counts[2] >= 1.5 * cut_counts[1]

    # Total cells grow 4x per refinement while cut cells grow ~2x; the work
    # per cut cell must not explode, which is the interpretable scaling claim.
    time_per_cut = [
        report["elapsed"] / max(report["cut"], 1) for report in reports
    ]
    assert time_per_cut[-1] <= 25.0 * time_per_cut[0] + 1e-3

    reference_area = np.pi * 0.75 ** 2
    errors = [abs(report["area"] - reference_area) for report in reports]
    # Piecewise-linear clipping converges like O(h): the error must shrink
    # monotonically and the finest grid must reach the geometric tolerance.
    assert errors[1] < errors[0]
    assert errors[2] < errors[1]
    assert errors[2] < 2e-2
    for report in reports:
        assert report["arrays"] == 0


def test_swap_of_nearby_cut_positions_keeps_caches_isolated():
    cells, _ = structured_quad_mesh(20, 20, (-1.0, 1.0, -1.0, 1.0))
    epsilon = 1e-5

    left = PlaneLevelSet(normal=(1.0, 0.0), point=(epsilon, 0.0))
    right = PlaneLevelSet(normal=(1.0, 0.0), point=(-epsilon, 0.0))

    state_left = GeometricState(cells, left, tag="left")
    state_right = GeometricState(cells, right, tag="right")

    integrator_id = 7
    state_left.coefficient(integrator_id, "rule", lambda: "left-coeff")
    state_right.coefficient(integrator_id, "rule", lambda: "right-coeff")

    # Each state only ever sees its own coefficient; nothing leaks across the
    # swap even though the integrator id is identical.
    assert state_left.cached_keys(integrator_id) == ("rule",)
    assert state_right.cached_keys(integrator_id) == ("rule",)
    assert state_left.coefficient(integrator_id, "rule", lambda: None) == \
        "left-coeff"
    assert state_right.coefficient(integrator_id, "rule", lambda: None) == \
        "right-coeff"
    assert state_left.fingerprint != state_right.fingerprint

    left_area = CutIntegrator(state_left, left, 4).retained_area()
    right_area = CutIntegrator(state_right, right, 4).retained_area()
    # The two half-planes differ by a strip of width 2*epsilon across the box.
    assert abs((right_area - left_area) - 2.0 * 2.0 * epsilon) < 1e-8
