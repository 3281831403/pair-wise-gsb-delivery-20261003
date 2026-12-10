import tracemalloc

import numpy as np
import pytest

import ngsolve as ng
from ngsolve import (
    LocalFieldUpdater,
    WindowUpdateError,
    observe_windows,
    update_local_fields,
)
from netgen.geom2d import unit_square


def _reference_sequential(original, specs, corrections):
    expected = original.copy()
    for (left, right), correction in zip(specs, corrections):
        expected[left:right] = correction(original[left:right].copy())
    return expected


@pytest.mark.parametrize(
    "specs",
    [
        [(2, 8), (5, 11)],
        [(0, 12), (3, 8)],
        [(0, 4), (8, 12)],
        [(1, 7), (6, 13), (10, 15)],
    ],
)
def test_overlapping_windows_match_common_original_reference(specs):
    n = max(right for _, right in specs) + 2
    original = np.linspace(-2.0, 2.0, n)
    vector = ng.BaseVector(n)
    vector[:] = original

    corrections = [
        lambda values, index=i: 2.0 * values + 0.25 * index + np.sin(values)
        for i, _ in enumerate(specs)
    ]
    results = [correction(original[left:right]) for (left, right), correction in zip(specs, corrections)]
    expected = _reference_sequential(original, specs, corrections)

    windows = [vector.Range(left, right) for left, right in specs]
    update_local_fields(windows, results, chunk_bytes=37)

    assert np.array_equal(np.asarray(vector), expected)


def test_untouched_boundary_dofs_remain_in_place():
    original = np.arange(20.0)
    vector = ng.BaseVector(20)
    vector[:] = original

    update_local_fields(
        [vector.Range(2, 6), vector.Range(10, 14)],
        [np.array([100.0, 101, 102, 103]), np.array([200.0, 201, 202, 203])],
    )

    expected = original.copy()
    expected[2:6] = [100, 101, 102, 103]
    expected[10:14] = [200, 201, 202, 203]
    assert np.array_equal(np.asarray(vector), expected)


def test_reverse_stride_window_uses_current_view_order():
    vector = ng.BaseVector(10)
    vector[:] = np.arange(10.0)
    reverse_view = np.asarray(vector)[::-1]
    result = np.arange(100.0, 110.0)

    update_local_fields([reverse_view], [result])

    expected = np.empty(10)
    expected[::-1] = result
    assert np.array_equal(np.asarray(vector), expected)


def test_invalid_batch_does_not_touch_vector_or_returned_observation():
    pass


def test_chunkwise_callback_sees_common_original_chunks():
    original = np.arange(20.0)
    vector = ng.BaseVector(20)
    vector[:] = original
    windows = [vector.Range(2, 10), vector.Range(8, 16)]

    def correction(chunk):
        return chunk * 3.0 + 1.0

    update_local_fields(windows, correction=correction, chunk_bytes=16)

    expected = original.copy()
    expected[2:10] = 3.0 * original[2:10] + 1.0
    expected[8:16] = 3.0 * original[8:16] + 1.0
    assert np.array_equal(np.asarray(vector), expected)


def test_range_descriptors_resolve_against_target_vector():
    vector = ng.BaseVector(12)
    vector[:] = np.arange(12.0)
    first = np.array([7.0, 7, 7, 7])
    second = np.array([9.0, 9, 9, 9])

    update_local_fields(vector, [(1, 5), (6, 10)], [first, second])

    expected = np.arange(12.0)
    expected[1:5] = first
    expected[6:10] = second
    assert np.array_equal(np.asarray(vector), expected)

    method_vector = ng.BaseVector(12)
    method_vector[:] = np.arange(12.0)
    method_vector.update_local_fields(
        [(2, 8), (5, 11)],
        [np.arange(100.0, 106.0), np.arange(200.0, 206.0)],
        chunk_bytes=16,
    )
    method_expected = np.arange(12.0)
    method_expected[2:8] = np.arange(100.0, 106.0)
    method_expected[5:11] = np.arange(200.0, 206.0)
    assert np.array_equal(np.asarray(method_vector), method_expected)


def test_invalid_batch_does_not_touch_vector_or_returned_observation():
    vector = ng.BaseVector(10)
    vector[:] = np.arange(10.0)
    window = vector.Range(2, 8)
    observation = observe_windows([window])[0]
    before = np.asarray(vector).copy()

    with pytest.raises(WindowUpdateError):
        update_local_fields(
            [vector.Range(0, 4), vector.Range(4, 10)],
            [np.ones(4), np.ones(5)],
        )

    with pytest.raises(WindowUpdateError):
        update_local_fields(
            updates=[
                (vector.Range(0, 4), np.ones(4)),
                (vector.Range(4, 10), np.ones(5)),
            ]
        )

    assert np.array_equal(np.asarray(vector), before)
    assert np.array_equal(observation, np.arange(2.0, 8.0))


def test_transaction_commits_only_after_successful_body():
    vector = ng.BaseVector(6)
    vector[:] = np.arange(6.0)
    before = np.arange(6.0)

    with pytest.raises(RuntimeError, match="rollback"):
        with ng.local_field_transaction(vector) as transaction:
            transaction.add(vector.Range(1, 4), np.array([9.0, 8, 7]))
            raise RuntimeError("rollback")

    assert np.array_equal(np.asarray(vector), before)

    with LocalFieldUpdater(vector) as transaction:
        transaction.add(vector.Range(1, 4), np.array([9.0, 8, 7]))

    expected = before.copy()
    expected[1:4] = [9, 8, 7]
    assert np.array_equal(np.asarray(vector), expected)


def test_previous_observation_is_independent_of_next_round():
    vector = ng.BaseVector(8)
    vector[:] = np.arange(8.0)
    first_window = vector.Range(2, 6)
    first_observation = observe_windows([first_window])[0]

    update_local_fields([first_window], [np.array([20.0, 21, 22, 23])])
    assert np.array_equal(first_observation, np.arange(2.0, 6.0))

    update_local_fields([first_window], [np.array([70.0, 71, 72, 73])])
    assert np.array_equal(np.asarray(vector)[2:6], [70, 71, 72, 73])
    assert np.array_equal(first_observation, np.arange(2.0, 6.0))


def test_mixed_component_views_keep_dof_order():
    mesh = ng.Mesh(unit_square.GenerateMesh(maxh=2))
    fes = ng.FESpace([ng.H1(mesh, order=2), ng.H1(mesh, order=2)])
    gridfunction = ng.GridFunction(fes)
    total = len(gridfunction.vec.FV().NumPy())
    gridfunction.vec.FV().NumPy()[:] = np.arange(total, dtype=float)

    component_0 = gridfunction.components[0]
    component_1 = gridfunction.components[1]
    assert component_0.vec.size == component_1.vec.size
    ndof_component = component_0.vec.size

    window_0 = component_0.vec.Range(1, min(6, ndof_component))
    window_1 = component_1.vec.Range(0, min(5, ndof_component))
    result_0 = np.full(len(np.asarray(window_0)), 100.0)
    result_1 = np.full(len(np.asarray(window_1)), 200.0)

    update_local_fields([window_0, window_1], [result_0, result_1])

    flat = gridfunction.vec.FV().NumPy()
    comp_0_values = component_0.vec.FV().NumPy()
    comp_1_values = component_1.vec.FV().NumPy()
    assert np.all(comp_0_values[1:6] == 100.0)
    assert np.all(comp_1_values[0:5] == 200.0)
    assert flat[0] == 0.0
    assert flat[ndof_component + 5] == ndof_component + 5

    proxy_0 = fes.TrialFunction()[0]
    proxy_component = gridfunction.ComponentFromProxy(proxy_0)
    proxy_window = proxy_component.vec.Range(0, 2)
    proxy_component.update_local_fields(
        [proxy_window], [np.array([-1.0, -2.0])]
    )
    assert np.all(proxy_component.vec.FV().NumPy()[:2] == [-1.0, -2.0])


def test_500000_item_multiple_windows_remain_precise_and_bounded():
    n = 500_000
    original = np.linspace(-1e-4, 1e-4, n)
    vector = ng.BaseVector(n)
    vector[:] = original

    edges = [0, 60_000, 120_000, 190_000, 260_000, 330_000, 400_000, 470_000, n]
    overlap = 256
    specs = []
    for i in range(len(edges) - 1):
        left = edges[i] - (overlap if i > 0 else 0)
        right = edges[i + 1] + (overlap if i < len(edges) - 2 else 0)
        specs.append((left, right))

    windows = [vector.Range(left, right) for left, right in specs]
    results = [
        (1.0 + 1e-12 * i) * original[left:right]
        + np.sin(np.arange(right - left)) * 1e-14
        for i, (left, right) in enumerate(specs)
    ]
    expected = original.copy()
    for (left, right), result in zip(specs, results):
        expected[left:right] = result

    tracemalloc.start(1)
    try:
        update_local_fields(windows, results, chunk_bytes=65_536)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    actual = np.asarray(vector)
    assert np.array_equal(actual, expected)
    assert peak < 1024 * 1024
