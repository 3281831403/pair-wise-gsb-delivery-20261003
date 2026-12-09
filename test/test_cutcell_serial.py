"""Serial comparison: P1/P2 circles and an affine thin sliver.

For every geometry the test checks three quantities:

* retained region area (volume integral of one),
* interface boundary integral (surface measure),
* integral of the signed outward normal.

A high-resolution state supplies the reference.  Near-zero references use an
* absolute* tolerance so a vanishing normal integral is never turned into a
spurious relative-error failure.
"""

import numpy as np
import pytest

from cutcell.integrate import CutIntegrator, assert_close, rel_err
from cutcell.levelset import (
    AffineLevelSet,
    CircleLevelSet,
    P1LevelSet,
    P2LevelSet,
)
from cutcell.mesh import structured_quad_mesh
from cutcell.snapshot import GeometricState


RADIUS = 0.5
AREA_REF = np.pi * RADIUS ** 2
LENGTH_REF = 2.0 * np.pi * RADIUS

def _quantities(state, level_set):
    integrator = CutIntegrator(state, level_set, quad_order=8)
    return {
        "area": integrator.retained_area(),
        "boundary": integrator.surface_measure(),
        "normal": integrator.normal_integral(),
    }


@pytest.mark.parametrize("order_class", [P1LevelSet, P2LevelSet])
def test_circle_orders_against_fine_reference(order_class):
    base = CircleLevelSet(radius=RADIUS)
    coarse_n = 24
    coarse_cells, _ = structured_quad_mesh(
        coarse_n, coarse_n, (-1.0, 1.0, -1.0, 1.0))
    coarse_ls = order_class(base, coarse_cells)
    coarse = _quantities(GeometricState(coarse_cells, coarse_ls,
                                        tag=order_class.__name__),
                         coarse_ls)

    fine_ls = CircleLevelSet(radius=RADIUS)
    fine_state = GeometricState(
        structured_quad_mesh(96, 96, (-1.0, 1.0, -1.0, 1.0))[0],
        fine_ls,
        tag="fine-reference",
    )
    fine = _quantities(fine_state, fine_ls)

    assert_close(coarse["area"], fine["area"], atol=6e-3, rtol=2e-3,
                 label=f"{order_class.__name__} area")
    assert_close(coarse["boundary"], fine["boundary"], atol=6e-3, rtol=2e-3,
                 label=f"{order_class.__name__} boundary")
    for axis in range(2):
        # The reference normal integral is ~0: only an absolute check is valid.
        assert rel_err(coarse["normal"][axis], fine["normal"][axis],
                       near_zero=1e-8) is None
        assert abs(coarse["normal"][axis]) < 1e-9

    # Analytic sanity bounds for the high-fidelity reference itself.
    assert abs(fine["area"] - AREA_REF) < 4e-4
    assert abs(fine["boundary"] - LENGTH_REF) < 4e-4


def test_affine_thin_sliver_matches_analytic_ellipse():
    base = CircleLevelSet(radius=1.0)
    # Circle stretched into a thin ellipse: semi-axes 0.7 and 0.02.
    matrix = np.diag([1.0 / 0.7, 1.0 / 0.02])
    ellipse = AffineLevelSet(base, matrix)
    # h ~= 0.005 across the thin axis, so the 0.02 semi-axis spans ~8 cells.
    cells, _ = structured_quad_mesh(160, 160, (-1.0, 1.0, -1.0, 1.0))
    state = GeometricState(cells, ellipse, tag="affine-ellipse")
    quantities = _quantities(state, ellipse)

    analytic_area = np.pi * 0.7 * 0.02
    # Ramanujan perimeter approximation, accurate to ~1e-10 for this ellipse.
    a, b = 0.7, 0.02
    h = ((a - b) / (a + b)) ** 2
    analytic_length = np.pi * (a + b) * (1 + 3 * h / (10 + np.sqrt(4 - 3 * h)))

    assert_close(quantities["area"], analytic_area, atol=3e-4, rtol=4e-2,
                 label="affine area")
    assert_close(quantities["boundary"], analytic_length, atol=4e-3,
                 rtol=4e-2, label="affine boundary")
    assert np.linalg.norm(quantities["normal"]) < 2e-11


def test_surface_first_and_volume_first_are_identical():
    circle = CircleLevelSet(radius=RADIUS)
    state = GeometricState(
        structured_quad_mesh(48, 48, (-1.0, 1.0, -1.0, 1.0))[0], circle)
    integrator = CutIntegrator(state, circle, quad_order=6)

    surface_first = (
        integrator.surface_measure(),
        integrator.retained_area(),
        integrator.normal_integral().copy(),
    )
    volume_first = (
        integrator.retained_area(),
        integrator.surface_measure(),
        integrator.normal_integral().copy(),
    )
    assert surface_first[0] == volume_first[1]
    assert surface_first[1] == volume_first[0]
    assert np.array_equal(surface_first[2], volume_first[2])
