"""
Adaptive diffusion with bounded, lifecycle-aware solution snapshots.

This example solves -Delta u = f with a small concentrated source and refines
the worst elements twice.  Every round is handed to a Python post-processing
loop through an AdaptiveSampler that keeps only the two most recent rounds:

* each RoundSnapshot is a deep copy tagged with a mesh sequence number, so an
  array captured before refinement stays readable afterwards;
* evicted or explicitly released snapshots raise SnapshotExpiredError instead
  of aliasing storage that now belongs to a different FE space;
* RoundSnapshot.nbytes and AdaptiveSampler.history_bytes expose the memory
  cost of retaining full old rounds.

Run with the serial MFEM build::

    python ex_amr_sampling.py
"""
import numpy as np

import mfem.ser as mfem
from mfem.common.amr_diffusion import DiffusionAMR, InvalidMeshError
from mfem.common.amr_sampling import SnapshotExpiredError


def main():
    with DiffusionAMR(
        mfem,
        order=1,
        history=2,
        refine_fraction=0.25,
        source_center=(0.5, 0.5),
        source_radius=0.05,
        source_amplitude=1000.0,
    ) as driver:
        print("=== two adaptive refinements on the concentrated source ===")
        held_snapshots = []
        for index in range(2):
            report = driver.run_round(label="round-%d" % index)
            snapshot = driver.sampler.latest()
            held_snapshots.append(snapshot)
            print(
                "round %d: mesh_rev=%d NE=%d NV=%d dofs=%d load=%.6f "
                "errmax=%.3e marked=%d changed=%s nbytes=%d"
                % (
                    report.sequence,
                    report.mesh_revision,
                    report.num_elements,
                    report.num_vertices,
                    report.num_dofs,
                    report.load_integral,
                    report.max_error,
                    report.marked_elements,
                    report.mesh_changed,
                    snapshot.nbytes,
                )
            )
        # Capture the second-refinement round without adding a third refine.
        report2 = driver.capture_round(label="round-2")
        held_snapshots.append(driver.sampler.latest())
        print(
            "round %d: mesh_rev=%d NE=%d NV=%d dofs=%d load=%.6f "
            "errmax=%.3e marked=%d changed=%s nbytes=%d"
            % (
                report2.sequence,
                report2.mesh_revision,
                report2.num_elements,
                report2.num_vertices,
                report2.num_dofs,
                report2.load_integral,
                report2.max_error,
                report2.marked_elements,
                report2.mesh_changed,
                driver.sampler.latest().nbytes,
            )
        )

        print("\nretained sequences:", driver.sampler.retained_sequences())
        print("history memory: %d bytes" % driver.sampler.history_bytes())

        # The oldest snapshot was evicted by the bounded history: reading it
        # must fail explicitly rather than return values from a different FE.
        oldest = held_snapshots[0]
        try:
            oldest.values()
        except SnapshotExpiredError as exc:
            print("\nevicted round read rejected:", exc)

        # The two retained rounds can still be compared element-wise.
        previous = driver.sampler.previous()
        latest = driver.sampler.latest()
        evolution = latest.error_evolution(previous)
        print(
            "adjacent error evolution over %d shared elements: "
            "min=%.3e max=%.3e"
            % (evolution.size, evolution.min(), evolution.max())
        )

        print("\n=== control round: mesh does not change ===")
        before = driver.sampler.latest()
        control = driver.run_control_round()
        after = driver.sampler.latest()
        print(
            "control round %d keeps mesh_rev=%d NE=%d dofs=%d (prev rev=%d)"
            % (
                control.sequence,
                control.mesh_revision,
                control.num_elements,
                control.num_dofs,
                before.mesh_sequence,
            )
        )
        print(
            "control values identical to re-solve:",
            np.allclose(before.values(), after.values()),
        )

        print("\n=== invalid mesh input keeps the last good round ===")
        try:
            DiffusionAMR(mfem, mesh=object())
        except InvalidMeshError as exc:
            print("invalid mesh rejected:", exc)
        print(
            "last good round still readable: sequence",
            driver.sampler.latest().sequence,
        )


if __name__ == "__main__":
    main()
