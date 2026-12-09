"""Degenerate geometry, continuity and no-double-counting guarantees."""

import numpy as np
import pytest

from cutcell.geometry import CellClass, classify_cell, polygon_area
from cutcell.levelset import CircleLevelSet, PlaneLevelSet
from cutcell.mesh import single_quad, structured_quad_mesh
from cutcell.snapshot import GeometricState, CutReport


def unit_quad():
    return single_quad()


def test_vertex_only_touch_returns_explicit_empty_contribution():
    plane = PlaneLevelSet(normal=(1.0, 0.0), point=(1.0, 0.0), offset=0.0)
    state = GeometricState(unit_quad(), plane, tag="vertex-touch")
    result = state.results()[0]

    assert result.kind is CellClass.VERTEX_TOUCH
    assert result.is_empty
    assert result.area == 0.0
    assert "empty" in result.reason
    text = CutReport(state).as_text()
    assert "empty contribution" in text


def test_equidistant_positions_on_both_sides_do_not_double_count():
    epsilon = 1e-6
    inside_sliver = PlaneLevelSet(normal=(1.0, 0.0),
                                  point=(1.0 - epsilon, 0.0))
    outside_sliver = PlaneLevelSet(normal=(1.0, 0.0),
                                   point=(1.0 + epsilon, 0.0))

    left = GeometricState(unit_quad(), inside_sliver, tag="left")
    right = GeometricState(unit_quad(), outside_sliver, tag="right")

    assert left.results()[0].kind is CellClass.CUT
    assert right.results()[0].kind is CellClass.OUTSIDE
    assert left.retained_area() == pytest.approx(epsilon, abs=1e-14)
    assert right.retained_area() == 0.0
    # Each state owns independent geometry: the second sampling cannot reuse
    # the sliver polygon computed for the first one.
    assert left.fingerprint != right.fingerprint


def test_real_sliver_area_is_continuous_under_perturbation():
    widths = np.geomspace(1e-2, 1e-9, 20)
    previous = None
    for width in widths:
        plane = PlaneLevelSet(normal=(1.0, 0.0), point=(1.0 - width, 0.0))
        state = GeometricState(unit_quad(), plane)
        result = state.results()[0]
        assert result.kind is CellClass.CUT
        assert result.area == pytest.approx(width, rel=1e-12, abs=1e-15)
        if previous is not None:
            assert result.area < previous
        previous = result.area


def test_exact_zero_vertex_is_not_counted_as_cut():
    # Three negative corners, one exactly zero corner: contact without volume.
    vertices = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])
    values = np.array([-1.0, -1.0, -1.0, 0.0])
    result = classify_cell(0, vertices, values)
    assert result.kind is CellClass.VERTEX_TOUCH
    assert result.is_empty


def test_circle_classification_matches_corner_signs():
    cells, _ = structured_quad_mesh(12, 12, (-1.0, 1.0, -1.0, 1.0))
    circle = CircleLevelSet(radius=0.5)
    state = GeometricState(cells, circle)
    for result in state.results():
        values = [circle(vertex) for vertex in cells[result.cell_id]]
        has_pos = any(value > 0.0 for value in values)
        has_neg = any(value < 0.0 for value in values)
        if has_pos and has_neg and any(a * b < 0.0 for a, b in
                                       zip(values, values[1:] + values[:1])):
            assert result.kind is CellClass.CUT
    assert state.num_cut_cells > 0
    assert polygon_area(state.cut_cells[0].polygon) > 0.0
