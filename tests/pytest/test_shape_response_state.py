import time

import pytest
from netgen.geom2d import SplineGeometry
from ngsolve import (
    CF,
    GridFunction,
    Mesh,
    VectorH1,
    Integrate,
    sin,
    pi,
    x,
    y,
    dx,
    ds,
)
from ngsolve.shape_response import ShapeResponseService, ShapeTrialRejected


pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


LENGTH = 2.0
HEIGHT = 0.12


@pytest.fixture
def scene():
    geometry = SplineGeometry()
    geometry.AddRectangle(
        (0.0, 0.0),
        (LENGTH, HEIGHT),
        bcs=["left", "bottom", "right", "top"],
    )
    mesh = Mesh(geometry.GenerateMesh(maxh=0.05))
    mesh.Curve(2)

    space = VectorH1(mesh, order=2)
    direction_a = GridFunction(space)
    direction_b = GridFunction(space)
    direction_a.Set(CF((0.0, sin(pi * x / LENGTH))))
    direction_b.Set(
        CF(
            (
                0.15 * sin(2.0 * pi * x / LENGTH),
                sin(2.0 * pi * x / LENGTH) + 0.3 * (y / HEIGHT - 0.5),
            )
        )
    )

    def make_state(kind):
        state = GridFunction(space)
        if kind == 0:
            state.Set(CF((0.0, 0.004 * sin(pi * x / LENGTH))))
        elif kind == 1:
            base = GridFunction(space)
            base.Set(CF((0.0, 0.004 * sin(pi * x / LENGTH))))
            state.vec.data = base.vec
            state.vec.data += 0.018 * direction_a.vec - 0.012 * direction_b.vec
        else:
            state.Set(
                CF(
                    (
                        0.002 * sin(2.0 * pi * x / LENGTH),
                        0.006 * sin(2.0 * pi * x / LENGTH)
                        + 0.0015 * (y / HEIGHT - 0.5),
                    )
                )
            )
        return state

    states = [make_state(i) for i in range(3)]
    volume = (x + 0.2 * y) ** 2 * dx
    boundary = (2.0 * y + 0.1 * x) ** 2 * ds

    def integrate_parts(state):
        previous = mesh.deformation
        mesh.SetDeformation(state)
        try:
            return (
                float(Integrate(volume, mesh)),
                float(Integrate(boundary, mesh)),
            )
        finally:
            if previous is None:
                mesh.UnsetDeformation()
            else:
                mesh.SetDeformation(previous)

    def central_mixed(state, step):
        def shifted(a_coefficient, b_coefficient):
            candidate = GridFunction(space)
            candidate.vec.data = (
                state.vec
                + a_coefficient * step * direction_a.vec
                + b_coefficient * step * direction_b.vec
            )
            return candidate

        j_pp = sum(integrate_parts(shifted(1, 1)))
        j_pm = sum(integrate_parts(shifted(1, -1)))
        j_mp = sum(integrate_parts(shifted(-1, 1)))
        j_mm = sum(integrate_parts(shifted(-1, -1)))
        return (j_pp - j_pm - j_mp + j_mm) / (4.0 * step**2)

    def reference_mixed(state):
        coarse = central_mixed(state, 2.0e-3)
        fine = central_mixed(state, 1.0e-3)
        return fine + (fine - coarse) / 3.0

    service = ShapeResponseService(
        mesh, volume, boundary, space, cache_size=8
    )
    return {
        "mesh": mesh,
        "space": space,
        "a": direction_a,
        "b": direction_b,
        "zero": GridFunction(space),
        "states": states,
        "volume": volume,
        "boundary": boundary,
        "service": service,
        "parts": integrate_parts,
        "reference": reference_mixed,
    }


def test_volume_boundary_and_three_mixed_responses_match(scene):
    service = scene["service"]
    for index, state in enumerate(scene["states"]):
        result = service.evaluate(
            scene["a"],
            scene["b"],
            state,
            label=f"active-shape-{index}",
            parameters={"display_value": f"0.{index}"},
        )
        volume_ref, boundary_ref = scene["parts"](state)
        reference = scene["reference"](state)

        assert result.volume == pytest.approx(volume_ref, rel=1e-12, abs=1e-12)
        assert result.boundary == pytest.approx(boundary_ref, rel=1e-12, abs=1e-12)
        assert result.total == pytest.approx(volume_ref + boundary_ref, abs=1e-12)
        assert result.mixed == pytest.approx(reference, rel=1e-6, abs=1e-8)
        assert result.mixed_volume + result.mixed_boundary == pytest.approx(
            result.mixed, rel=1e-14, abs=1e-12
        )


def test_direction_swap_and_zero_directions(scene):
    state = scene["states"][0]
    service = scene["service"]
    forward = service.evaluate(scene["a"], scene["b"], state)
    swapped = service.evaluate(scene["b"], scene["a"], state)
    zero_first = service.evaluate(scene["zero"], scene["b"], state)
    zero_second = service.evaluate(scene["a"], scene["zero"], state)

    assert forward.mixed == pytest.approx(swapped.mixed, rel=1e-12, abs=1e-12)
    assert zero_first.mixed == 0.0
    assert zero_first.mixed_volume == 0.0
    assert zero_first.mixed_boundary == 0.0
    assert zero_second.mixed == 0.0


def test_equal_display_label_but_different_geometry_is_not_shared(scene):
    service = scene["service"]
    first = scene["states"][0]
    second = scene["states"][2]

    first_result = service.evaluate(
        scene["a"], scene["b"], first, label="plate-height=0.10",
        parameters={"display": "0.10"},
    )
    second_result = service.evaluate(
        scene["a"], scene["b"], second, label="plate-height=0.10",
        parameters={"display": "0.10"},
    )
    first_again = service.evaluate(
        scene["a"], scene["b"], first, label="plate-height=0.10",
        parameters={"display": "0.10"},
    )

    assert first_result.geometry.key.digest != second_result.geometry.key.digest
    assert first_result.volume != pytest.approx(second_result.volume, rel=1e-8)
    assert first_result.boundary != pytest.approx(second_result.boundary, rel=1e-8)
    assert first_again.geometry.key == first_result.geometry.key
    assert first_again.mixed == pytest.approx(first_result.mixed, rel=1e-14)

    first_volume, first_boundary = scene["parts"](first)
    second_volume, second_boundary = scene["parts"](second)
    assert first_result.volume == pytest.approx(first_volume, rel=1e-12)
    assert first_result.boundary == pytest.approx(first_boundary, rel=1e-12)
    assert second_result.volume == pytest.approx(second_volume, rel=1e-12)
    assert second_result.boundary == pytest.approx(second_boundary, rel=1e-12)


def test_rejected_trial_keeps_last_good_shape_and_result(scene):
    service = scene["service"]
    good = scene["states"][0]
    bad = scene["states"][1]
    good_result = service.publish(good, scene["a"], scene["b"], label="good")
    good_key = good_result.geometry.key
    good_mixed = good_result.mixed

    with pytest.raises(ShapeTrialRejected):
        service.publish(
            bad,
            scene["a"],
            scene["b"],
            label="unacceptable",
            accept=lambda record: record.total < good_result.total + 0.001,
        )

    assert service.current.key == good_key
    assert service.last_good.key == good_key
    assert service.last_rejection is not None
    from ngsolve.shape_response import geometry_key

    bad_key = geometry_key(scene["mesh"], bad)
    assert service.last_rejection["key"] == bad_key.as_tuple()
    assert service.last_good_response(scene["a"], scene["b"]).mixed == pytest.approx(
        good_mixed, rel=1e-14
    )
    assert service.mesh.deformation is not None
    assert geometry_key(scene["mesh"], scene["mesh"].deformation) == good_key

    rolled_back = service.rollback()
    assert rolled_back.key == good_key
    assert geometry_key(scene["mesh"], scene["mesh"].deformation) == good_key


def test_repeated_geometry_uses_cache_within_budget(scene):
    service = scene["service"]
    state = scene["states"][0]
    first = service.evaluate(scene["a"], scene["b"], state)
    assert first.cache_hit is False

    started = time.perf_counter()
    for _ in range(100):
        repeated = service.evaluate(scene["a"], scene["b"], state)
    elapsed = time.perf_counter() - started

    assert repeated.cache_hit is True
    assert repeated.mixed == pytest.approx(first.mixed, rel=1e-14)
    assert elapsed < 1.0
    assert service.cache_info()["entries"] <= service.cache_size

    small_cache = ShapeResponseService(
        scene["mesh"], scene["volume"], scene["boundary"], scene["space"],
        cache_size=2,
    )
    for state in scene["states"]:
        small_cache.evaluate(scene["a"], scene["b"], state)
    assert small_cache.cache_info()["entries"] == 2
