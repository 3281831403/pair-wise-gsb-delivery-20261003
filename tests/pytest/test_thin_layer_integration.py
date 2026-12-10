import math

import numpy as np
import pytest
from scipy.integrate import dblquad, quad

import ngsolve as ngs
from ngsolve import IfPos, cos, pi, sin, x, y
from ngsolve.meshes import MakeStructured2DMesh
from ngsolve.thin_layer_integration import (
    FluxProbe,
    LayerGeometry,
    ThinLayer,
    ThinLayerStudy,
    ThinLayerIntegrator,
    integrate_layer,
    integrate_whole_mesh,
    robust_integrate,
)


NX = 12
NY = 12
HALF_THICKNESS = 0.004
COEFFICIENT = 2.5
POINT_BUDGET = 90_000


@pytest.fixture(scope="module")
def mesh():
    return MakeStructured2DMesh(quads=True, nx=NX, ny=NY)


@pytest.fixture(scope="module")
def smooth_flux():
    return (
        1.0
        + 0.7 * sin(2.0 * pi * x) * cos(3.0 * pi * y)
        + 0.15 * x * y
        + 0.2 * (x**2 + y**2)
    )


def _smooth_value(xv, yv):
    return (
        1.0
        + 0.7 * math.sin(2.0 * math.pi * xv) * math.cos(3.0 * math.pi * yv)
        + 0.15 * xv * yv
        + 0.2 * (xv * xv + yv * yv)
    )


def _horizontal_reference(position, half_width=HALF_THICKNESS, coefficient=COEFFICIENT):
    def y_integral(xv):
        lower = position - half_width
        upper = position + half_width
        value, _ = quad(
            lambda yv: coefficient * _smooth_value(xv, yv),
            lower,
            upper,
            epsabs=1e-13,
            epsrel=1e-13,
            limit=200,
        )
        return value

    return quad(y_integral, 0.0, 1.0, epsabs=1e-13, epsrel=1e-13, limit=200)[0]


def _oblique_reference(center, half_width=HALF_THICKNESS):
    normal_scale = math.sqrt(2.0)

    def y_interval(xv):
        lower = normal_scale * (center - half_width) - xv
        upper = normal_scale * (center + half_width) - xv
        lower = max(0.0, lower)
        upper = min(1.0, upper)
        if upper <= lower:
            return 0.0
        value, _ = quad(
            lambda yv: COEFFICIENT * _smooth_value(xv, yv),
            lower,
            upper,
            epsabs=1e-12,
            epsrel=1e-12,
            limit=200,
        )
        return value

    return quad(y_interval, 0.0, 1.0, epsabs=1e-12, epsrel=1e-12, limit=200)[0]


@pytest.mark.parametrize(
    "position,topology",
    [
        (0.420, "inside-element"),
        (0.499, "near-shared-edge"),
        (0.500, "shared-edge-and-grid-corners"),
        (0.501, "other-side-of-shared-edge"),
        (1.0 / 12.0, "mesh-edge"),
    ],
)
def test_horizontal_layer_positions_and_local_consistency(
    mesh, smooth_flux, position, topology
):
    integrator = ThinLayerIntegrator(order=22, point_budget=POINT_BUDGET)
    layer = ThinLayer.horizontal(
        position,
        2.0 * HALF_THICKNESS,
        coefficient=COEFFICIENT,
        group="material-group",
        name=f"layer-{topology}",
    )

    result = integrator.integrate_layer(smooth_flux, mesh, layer)
    reference = _horizontal_reference(position)

    assert abs(result.total - reference) < 1e-9
    assert result.point_count < POINT_BUDGET
    assert result.consistency_error < 1e-12
    assert math.isclose(
        float(np.sum(np.asarray(result.element_values, dtype=float))),
        float(result.total),
        rel_tol=1e-14,
        abs_tol=1e-14,
    )
    assert sum(record.point_count for record in result.element_records) == result.point_count

    cached = integrator.integrate_layer(smooth_flux, mesh, layer)
    assert cached.cache_hits == 1
    assert cached.total == pytest.approx(result.total, rel=1e-14, abs=1e-14)
    assert cached.point_count == result.point_count


def test_opposite_components_remain_visible_with_cancellation(mesh, smooth_flux):
    position = 0.43
    layer = ThinLayer.horizontal(
        position,
        2.0 * HALF_THICKNESS,
        coefficient=1.0,
        group="paired-coefficient-group",
    )
    positive = FluxProbe("positive_local_flux", smooth_flux, layer, sign=1.0)
    negative = FluxProbe("negative_local_flux", smooth_flux, layer, sign=-1.0)
    study = ThinLayerStudy(mesh, order=22, point_budget=POINT_BUDGET)

    result = study.measure([positive, negative], background=ngs.CF(0.2))
    reference = _horizontal_reference(position, coefficient=1.0)

    assert result.components["positive_local_flux"] == pytest.approx(reference, abs=1e-9)
    assert result.components["negative_local_flux"] == pytest.approx(-reference, abs=1e-9)
    assert result.remainder == pytest.approx(0.2, abs=1e-14)
    assert result.total == pytest.approx(0.2, abs=1e-12)
    assert result.residual == pytest.approx(0.0, abs=1e-12)
    assert result.point_count < POINT_BUDGET


def test_parameter_changes_do_not_reuse_stale_results(mesh, smooth_flux):
    integrator = ThinLayerIntegrator(order=18, point_budget=POINT_BUDGET)

    first = integrator.integrate_layer(
        smooth_flux,
        mesh,
        ThinLayer.horizontal(0.42, 0.008, coefficient=2.0),
    )
    thinner = integrator.integrate_layer(
        smooth_flux,
        mesh,
        ThinLayer.horizontal(0.42, 0.012, coefficient=2.0),
    )
    stronger = integrator.integrate_layer(
        smooth_flux,
        mesh,
        ThinLayer.horizontal(0.42, 0.008, coefficient=3.0),
    )
    moved = integrator.integrate_layer(
        smooth_flux,
        mesh,
        ThinLayer.horizontal(0.421, 0.008, coefficient=2.0),
    )

    assert abs(first.total - _horizontal_reference(0.42, 0.004, 2.0)) < 1e-9
    assert abs(thinner.total - _horizontal_reference(0.42, 0.006, 2.0)) < 1e-9
    assert abs(stronger.total - _horizontal_reference(0.42, 0.004, 3.0)) < 1e-9
    assert abs(moved.total - _horizontal_reference(0.421, 0.004, 2.0)) < 1e-9
    assert thinner.total != pytest.approx(first.total, rel=1e-8)
    assert stronger.total == pytest.approx(1.5 * first.total, rel=1e-12)
    assert moved.total != pytest.approx(first.total, abs=1e-10)


def test_independent_replay_of_adjacent_positions(mesh, smooth_flux):
    study = ThinLayerStudy(mesh, order=18, point_budget=POINT_BUDGET)
    previous = FluxProbe(
        "previous-near-edge",
        smooth_flux,
        ThinLayer.horizontal(0.499, 0.008),
    )
    current = FluxProbe(
        "current-near-edge",
        smooth_flux,
        ThinLayer.horizontal(0.501, 0.008),
    )

    previous_result = study.measure_probe(previous)
    current_result = study.measure_probe(current)

    assert previous_result.run_id != current_result.run_id
    assert abs(previous_result.total - _horizontal_reference(0.499, 0.004, 1.0)) < 1e-9
    assert abs(current_result.total - _horizontal_reference(0.501, 0.004, 1.0)) < 1e-9

    replayed = study.replay(previous_result.run_id)
    assert replayed.total == pytest.approx(previous_result.total, rel=1e-14, abs=1e-14)
    assert study.runs[current_result.run_id] is current_result
    assert previous_result.total == pytest.approx(
        _horizontal_reference(0.499, 0.004, 1.0), abs=1e-9
    )


def test_oblique_layer_crosses_elements_edges_and_corners(mesh, smooth_flux):
    center = 1.0 / math.sqrt(2.0)
    geometry = LayerGeometry(
        normal=(1.0 / math.sqrt(2.0), 1.0 / math.sqrt(2.0)),
        position=center,
        thickness=0.006,
        name="diagonal-corner-layer",
    )
    result = integrate_layer(
        smooth_flux,
        mesh,
        ThinLayer(geometry=geometry, coefficient=COEFFICIENT),
        order=22,
    )
    reference = _oblique_reference(center, half_width=0.003)

    assert abs(result.total - reference) < 1e-9
    assert result.point_count < POINT_BUDGET
    assert result.consistency_error < 1e-12
    assert sum(record.point_count for record in result.element_records) == result.point_count
    assert result.metadata["layer_key"][0] == "layer-geometry-v1"


def test_triangle_mesh_layer_is_accurate(smooth_flux):
    triangle_mesh = MakeStructured2DMesh(quads=False, nx=10, ny=10)
    layer = ThinLayer.horizontal(0.5, 0.008, coefficient=COEFFICIENT)
    result = integrate_layer(smooth_flux, triangle_mesh, layer, order=22)
    reference = _horizontal_reference(0.5, half_width=0.004)
    assert abs(result.total - reference) < 1e-9
    assert result.point_count < POINT_BUDGET
    assert result.consistency_error < 1e-12


def test_smooth_call_without_layer_uses_native_precision(mesh, smooth_flux):
    native = ngs.Integrate(smooth_flux, mesh, order=5)
    result = robust_integrate(smooth_flux, mesh, order=5)

    assert result.method == "ngsolve-native"
    assert result.total == pytest.approx(native, rel=1e-14, abs=1e-14)
    assert result.point_count > 0


def test_whole_mesh_total_keeps_layer_partition_consistent(mesh, smooth_flux):
    position = 0.5
    half_width = HALF_THICKNESS
    material_ratio = COEFFICIENT
    indicator = IfPos(
        y - (position - half_width),
        IfPos((position + half_width) - y, 1.0, 0.0),
        0.0,
    )
    total_cf = smooth_flux * (1.0 + (material_ratio - 1.0) * indicator)
    layer = LayerGeometry.horizontal(position, 2.0 * half_width)

    result = integrate_whole_mesh(
        total_cf,
        mesh,
        [layer],
        order=22,
        base_order=5,
    )

    whole_reference = dblquad(
        _smooth_value,
        0.0,
        1.0,
        0.0,
        1.0,
        epsabs=1e-13,
        epsrel=1e-13,
    )[0]
    band_reference = _horizontal_reference(
        position,
        half_width=half_width,
        coefficient=1.0,
    )
    reference = whole_reference + (material_ratio - 1.0) * band_reference

    assert abs(result.total - reference) < 1e-9
    assert result.point_count < POINT_BUDGET
    assert result.consistency_error < 1e-12
    assert sum(record.point_count for record in result.element_records) == result.point_count

    native_low_order = ngs.Integrate(total_cf, mesh, order=5)
    assert abs(native_low_order - reference) > 1e-3
