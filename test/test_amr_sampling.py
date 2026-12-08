"""
Tests for the lifecycle-aware AMR sampling entry point.

These tests exercise the serial MFEM build directly (no -p flag).  They focus
on the validity window of solution snapshots across adaptive refinement:
deep-copy stability, explicit expiration, bounded memory and the no-change
control round.
"""
import gc
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mfem.ser as mfem  # noqa: E402
from mfem.common.amr_diffusion import (  # noqa: E402
    DiffusionAMR,
    InvalidMeshError,
    load_mesh,
    validate_mesh,
)
from mfem.common.amr_sampling import (  # noqa: E402
    AdaptiveSampler,
    RoundSnapshot,
    SnapshotExpiredError,
    SnapshotState,
)


DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")


@pytest.fixture
def driver():
    return DiffusionAMR(mfem, order=1, history=2, refine_fraction=0.25)


def test_two_refinements_keep_old_observation(driver):
    """Low-order solution captured between refinements keeps its values."""
    report0 = driver.run_round(label="r0")
    first = driver.sampler.latest()
    first_values = first.values().copy()
    first_identity = first.identity
    assert first_values.shape == (report0.num_dofs,)

    report1 = driver.run_round(label="r1")
    middle = driver.sampler.latest()
    middle_values = middle.values().copy()

    # The first round is still the previous snapshot after one refinement...
    assert driver.sampler.previous().sequence == first.sequence
    assert np.array_equal(first.values(), first_values)
    assert first.identity == first_identity
    assert first.mesh_sequence < middle.mesh_sequence

    report2 = driver.run_round(label="r2")
    # ...and a second refinement evicts it from the two-slot history.
    assert driver.sampler.get(first.sequence) is None
    with pytest.raises(SnapshotExpiredError):
        first.values()
    with pytest.raises(SnapshotExpiredError):
        first.error_at(0)

    assert report2.num_dofs > report1.num_dofs > report0.num_dofs
    assert report2.num_elements > report1.num_elements > report0.num_elements
    # The middle round is now the previous, retained snapshot.
    assert np.array_equal(driver.sampler.previous().values(), middle_values)


def test_snapshot_is_deep_copy_independent_of_refinement(driver):
    """Values captured before refinement must not alias the new FE storage."""
    driver.capture_round(label="base")
    snapshot = driver.sampler.latest()
    observed = snapshot.values().copy()
    observed_errors = snapshot.element_errors().copy()

    driver.refine_marked()
    driver.capture_round(label="refined")

    # The live FE space changed size but the old snapshot did not.
    assert driver.sampler.latest().shape != snapshot.shape
    assert np.array_equal(snapshot.values(), observed)
    assert np.array_equal(snapshot.element_errors(), observed_errors)
    # Returned arrays are read-only and distinct objects on every call.
    assert not snapshot.values().flags.writeable
    assert not snapshot.element_errors().flags.writeable
    # The exposed array is the snapshot's own storage, never the live buffer.
    live_values = driver.last_snapshot().values()
    assert snapshot.values() is not live_values
    with pytest.raises(ValueError):
        snapshot.values()[0] = 999.0
    assert np.shares_memory(snapshot.values(), driver.last_snapshot().values()) is False


def test_explicit_release_is_an_explicit_failure(driver):
    """Releasing a snapshot makes later reads fail deterministically."""
    driver.capture_round()
    snapshot = driver.sampler.latest()
    assert snapshot.state == SnapshotState.ACTIVE
    snapshot.release()
    assert snapshot.state == SnapshotState.RELEASED
    assert not snapshot.is_active
    with pytest.raises(SnapshotExpiredError):
        snapshot.values()
    with pytest.raises(SnapshotExpiredError):
        snapshot.load_integral
    # Releasing twice is harmless.
    snapshot.release()


def test_bounded_history_memory_does_not_grow_with_refinements():
    """With history=2, long runs keep a fixed memory footprint."""
    driver = DiffusionAMR(mfem, order=1, history=2)
    snapshots = []
    for index in range(6):
        report = driver.run_round(label="long-%d" % index)
        snapshots.append(driver.sampler.latest())
        assert len(driver.sampler) <= 2
        assert driver.sampler.retained_sequences() == list(
            range(max(0, index - 1), index + 1)
        )

    # Every evicted snapshot is expired, not silently overwritten.
    for evicted in snapshots[:-2]:
        assert evicted.state == SnapshotState.RELEASED
        with pytest.raises(SnapshotExpiredError):
            evicted.values()

    expected_bytes = sum(
        round_snapshot.nbytes for round_snapshot in snapshots[-2:]
    )
    assert driver.sampler.history_bytes() == expected_bytes
    # Released rounds cost nothing, so the long-run footprint is the two-slot
    # history rather than the cumulative size of all six captured rounds.
    active_cost = sum(item.nbytes for item in snapshots if item.is_active)
    assert active_cost == expected_bytes
    assert all(item.nbytes == 0 for item in snapshots[:-2])


def test_retained_cost_is_visible(driver):
    """nbytes / history_bytes communicate the cost of full old rounds."""
    report = driver.capture_round()
    snapshot = driver.sampler.latest()
    expected = report.num_dofs * 8 + report.num_elements * 8
    assert snapshot.nbytes == expected
    assert driver.sampler.history_bytes() == expected

    driver.refine_marked()
    driver.capture_round()
    assert driver.sampler.history_bytes() == sum(
        item.nbytes for item in (driver.sampler.previous(), driver.sampler.latest())
    )


def test_adjacent_element_error_evolution(driver):
    """Callers can still compare the error evolution across rounds."""
    driver.run_round()
    previous = driver.sampler.latest()
    previous_errors = previous.element_errors().copy()
    driver.run_round()
    current = driver.sampler.latest()

    evolution = current.error_evolution(previous)
    common = min(previous_errors.size, current.element_errors().size)
    assert evolution.shape == (common,)
    assert np.allclose(
        evolution,
        current.element_errors()[:common] - previous_errors[:common],
    )
    # A caller can track one shared element across the adjacent rounds.
    shared_element = 0
    delta = current.error_at(shared_element) - previous.error_at(shared_element)
    assert evolution[shared_element] == pytest.approx(delta)
    with pytest.raises(ValueError):
        previous.error_evolution(current)


def test_early_stop_keeps_last_successful_round():
    """A stop callback ends the run without losing captured rounds."""
    driver = DiffusionAMR(mfem, history=2)

    def stop_after_two(report, sampler):
        return report.sequence == 1

    reports, stopped_early = driver.run(max_rounds=5, stop_callback=stop_after_two)
    assert stopped_early is True
    assert len(reports) == 2
    latest = driver.sampler.latest()
    assert latest.sequence == 1
    assert latest.is_active
    assert latest.values().size == reports[-1].num_dofs


def test_invalid_mesh_input_preserves_last_good_round(driver):
    """Bad mesh construction fails explicitly and leaves history intact."""
    driver.run_round()
    good = driver.sampler.latest()
    good_values = good.values().copy()

    with pytest.raises(InvalidMeshError):
        validate_mesh(object())

    missing = os.path.join(DATA_DIR, "no-such-mesh-xyz.mesh")
    with pytest.raises(InvalidMeshError):
        load_mesh(mfem, missing)

    bad_mesh_path = os.path.join(DATA_DIR, "invalid-quad.mesh")
    with pytest.raises(InvalidMeshError):
        load_mesh(mfem, bad_mesh_path)

    # The last successful round remains fully readable.
    assert driver.sampler.latest().sequence == good.sequence
    assert np.array_equal(driver.sampler.latest().values(), good_values)


def test_control_round_same_size_does_not_overwrite(driver):
    """A re-solve on an unchanged mesh is stored as a separate snapshot."""
    driver.capture_round(label="before")
    before = driver.sampler.latest()
    before_values = before.values().copy()
    revision_before = before.mesh_sequence

    # No refine_marked(): the mesh is intentionally unchanged.
    control = driver.run_control_round()
    after = driver.sampler.latest()

    assert after.sequence == before.sequence + 1
    assert after.mesh_sequence == revision_before
    assert after.identity.num_elements == before.identity.num_elements
    assert after.identity.num_dofs == before.identity.num_dofs
    # Same deterministic solve, same observed values, but distinct storage.
    assert np.allclose(after.values(), before_values)
    assert after.values() is not before.values()
    assert driver.sampler.mesh_changed_at(after.sequence) is False
    # Earlier snapshot is not overwritten by the equal-sized new round.
    assert np.array_equal(before.values(), before_values)
    # Both rounds remain independently addressable in the bounded history.
    assert driver.sampler.get(before.sequence) is before
    assert driver.sampler.get(after.sequence) is after
    assert before.identity.num_dofs == after.identity.num_dofs
    assert before.sequence != after.sequence


def test_snapshot_validates_its_own_shape():
    """Constructor guards against mismatched copies of round data."""
    from mfem.common.amr_sampling import MeshIdentity

    fingerprint = MeshIdentity(
        sequence=0, revision=0, num_elements=2, num_vertices=4,
        num_dofs=3, dim=2, sdim=2,
    )
    with pytest.raises(ValueError):
        RoundSnapshot(fingerprint, np.zeros(4), np.zeros(2), 0.0)
    with pytest.raises(ValueError):
        RoundSnapshot(fingerprint, np.zeros(3), np.zeros(5), 0.0)


def test_sampler_requires_positive_history():
    with pytest.raises(ValueError):
        AdaptiveSampler(history=0)
    with pytest.raises(ValueError):
        AdaptiveSampler(history=-1)


def test_load_integral_and_dofs_are_deterministic(driver):
    """Repeated solves on identical meshes give identical observations."""
    driver.capture_round()
    first = driver.sampler.latest()
    driver.run_control_round()
    second = driver.sampler.latest()
    assert first.identity.num_dofs == second.identity.num_dofs
    assert first.load_integral == pytest.approx(second.load_integral, abs=1e-14)
    assert np.allclose(first.values(), second.values(), atol=1e-14)


def test_dropping_driver_keeps_independent_snapshot_readable():
    """The snapshot owns its data, so it outlives the driver that made it."""
    driver = DiffusionAMR(mfem, history=2)
    driver.capture_round()
    snapshot = driver.sampler.latest()
    values = snapshot.values().copy()
    del driver
    gc.collect()
    assert np.array_equal(snapshot.values(), values)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
