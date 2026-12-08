"""
Continuous sampling of solutions across adaptive mesh refinement (AMR) rounds.

Adaptive refinement changes the finite element space: the number of degrees of
freedom, the mesh connectivity and the underlying MFEM storage all change once
``Mesh.GeneralRefinement`` has run.  A GridFunction vector handed out before a
refinement therefore cannot be interpreted on the new mesh.

This module makes that validity range explicit.  Every time the driving code
finishes a solve it calls :meth:`AdaptiveSampler.capture`, which deep-copies the
observable data of that round into an immutable :class:`RoundSnapshot`.  Each
snapshot carries the mesh identity (a monotonically increasing mesh sequence
number), the mesh dimensions at capture time and the per-element error
indicators, so callers can:

* read the exact observed values back as long as the snapshot is retained;
* compare the error evolution of adjacent refinement rounds;
* see an explicit, typed failure once a snapshot has been released instead of
  silently reading storage that now belongs to a different FE space.

Only the most recent ``history`` snapshots are kept by the sampler (the default
is two rounds).  The cost of retaining a full round is visible to the caller
through :attr:`RoundSnapshot.nbytes` and :meth:`AdaptiveSampler.history_bytes`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Deque, Optional
from collections import deque

import numpy as np


class SnapshotExpiredError(RuntimeError):
    """Raised when a released snapshot is read after its validity window.

    The error is deterministic rather than undefined: instead of dereferencing
    MFEM storage that has been reused by a later refinement round, the snapshot
    reports that it no longer holds the observed round.
    """


class SnapshotState:
    """Lifecycle states of a :class:`RoundSnapshot`."""

    ACTIVE = "active"
    RELEASED = "released"


@dataclass(frozen=True)
class MeshIdentity:
    """Immutable mesh fingerprint captured with every round.

 Attributes
    ----------
    sequence:
        Zero-based index of the AMR round.  Refinement increments the sequence,
        so two rounds on an unchanged (control) mesh keep distinct identities.
    revision:
        Value of ``Mesh.GetSequence`` at capture time.  It changes whenever the
        mesh is refined and stays constant on a no-change control round.
    num_elements, num_vertices, num_dofs, dim, sdim:
        Structural dimensions of the mesh / FE space at capture time.
    """

    sequence: int
    revision: int
    num_elements: int
    num_vertices: int
    num_dofs: int
    dim: int
    sdim: int

    def matches_mesh(self, mesh, fespace) -> bool:
        """Return whether ``mesh``/``fespace`` still have this identity."""
        return (
            mesh.GetSequence() == self.revision
            and mesh.GetNE() == self.num_elements
            and mesh.GetNV() == self.num_vertices
            and fespace.GetVSize() == self.num_dofs
            and mesh.Dimension() == self.dim
            and mesh.SpaceDimension() == self.sdim
        )


class RoundSnapshot:
    """Immutable, self-contained observation of one AMR round.

    The snapshot owns NumPy copies of the solution and error arrays, never
    references to live MFEM buffers.  It therefore stays valid across
    refinements until :meth:`release` is called or the owning sampler drops it.
    """

    __slots__ = (
        "_state",
        "_identity",
        "_values",
        "_element_errors",
        "_load_integral",
        "_label",
        "__weakref__",
    )

    def __init__(self, identity, values, element_errors, load_integral, label=""):
        values = np.ascontiguousarray(np.array(values, dtype=np.float64, copy=True))
        element_errors = np.ascontiguousarray(
            np.array(element_errors, dtype=np.float64, copy=True)
        )
        if values.ndim != 1:
            raise ValueError("RoundSnapshot values must be a 1-D array")
        if element_errors.shape != (identity.num_elements,):
            raise ValueError(
                "element_errors length %d does not match %d mesh elements"
                % (element_errors.size, identity.num_elements)
            )
        if values.shape[0] != identity.num_dofs:
            raise ValueError(
                "values length %d does not match %d FE dofs"
                % (values.size, identity.num_dofs)
            )
        values.setflags(write=False)
        element_errors.setflags(write=False)
        self._state = SnapshotState.ACTIVE
        self._identity = identity
        self._values = values
        self._element_errors = element_errors
        self._load_integral = float(load_integral)
        self._label = str(label)

    @property
    def state(self) -> str:
        return self._state

    @property
    def is_active(self) -> bool:
        return self._state == SnapshotState.ACTIVE

    @property
    def sequence(self) -> int:
        return self._identity.sequence

    @property
    def mesh_sequence(self) -> int:
        """Mesh revision (``Mesh.GetSequence``) at capture time."""
        return self._identity.revision

    @property
    def identity(self) -> MeshIdentity:
        return self._identity

    @property
    def label(self) -> str:
        return self._label

    @property
    def nbytes(self) -> int:
        """Bytes consumed by the copied round data (cost visible to callers)."""
        if self._state == SnapshotState.RELEASED:
            return 0
        return int(self._values.nbytes + self._element_errors.nbytes)

    @property
    def shape(self) -> tuple:
        return (self._identity.num_dofs,)

    def _require_active(self, what: str):
        if self._state != SnapshotState.ACTIVE:
            raise SnapshotExpiredError(
                "Round %d snapshot (%s) was released at mesh revision %d; "
                "the observed %s are no longer available"
                % (
                    self._identity.sequence,
                    self._label or "unlabeled",
                    self._identity.revision,
                    what,
                )
            )

    def values(self) -> np.ndarray:
        """Return the read-only captured solution array.

        The returned array is the owned, write-protected storage itself (not a
        live MFEM buffer): callers cannot mutate it, and a refinement cannot
        change it.  Use ``np.array(snapshot.values(), copy=True)`` if an
        independent writable copy is required.
        """
        self._require_active("solution values")
        return self._values

    def element_errors(self) -> np.ndarray:
        """Return the read-only per-element error indicators of this round."""
        self._require_active("element errors")
        return self._element_errors

    @property
    def load_integral(self) -> float:
        self._require_active("load integral")
        return self._load_integral

    def value_at(self, dof: int) -> float:
        """Read one observed degree of freedom by index."""
        self._require_active("degree of freedom")
        if not 0 <= dof < self._values.size:
            raise IndexError(
                "dof %d out of range for round %d (%d dofs)"
                % (dof, self._identity.sequence, self._values.size)
            )
        return float(self._values[dof])

    def error_at(self, element: int) -> float:
        """Read the error indicator of one element at this round."""
        self._require_active("element error")
        if not 0 <= element < self._element_errors.size:
            raise IndexError(
                "element %d out of range for round %d (%d elements)"
                % (element, self._identity.sequence, self._element_errors.size)
            )
        return float(self._element_errors[element])

    def error_evolution(self, previous: "RoundSnapshot") -> np.ndarray:
        """Element-wise error change relative to an earlier snapshot.

        Element indices are compared on the *earlier* mesh; refinement may
        split elements, so this helper is intentionally limited to the common
        element range and returns ``current - previous`` there.
        """
        self._require_active("element errors")
        previous._require_active("element errors")
        if previous.sequence >= self.sequence:
            raise ValueError(
                "error_evolution expects an earlier snapshot (got sequences "
                "%d then %d)" % (previous.sequence, self.sequence)
            )
        common = min(self._element_errors.size, previous._element_errors.size)
        return np.array(
            self._element_errors[:common] - previous._element_errors[:common],
            dtype=np.float64,
        )

    def matches_current(self, mesh, fespace) -> bool:
        """Whether the live mesh/FE space still has this snapshot's dimensions."""
        return self._identity.matches_mesh(mesh, fespace)

    def release(self) -> None:
        """Drop the copied data and mark the snapshot as explicitly expired."""
        if self._state == SnapshotState.RELEASED:
            return
        self._state = SnapshotState.RELEASED
        self._values = None
        self._element_errors = None

    def __repr__(self) -> str:
        return (
            "RoundSnapshot(sequence=%d, mesh_revision=%d, ne=%d, dofs=%d, "
            "state=%s, nbytes=%d)"
            % (
                self._identity.sequence,
                self._identity.revision,
                self._identity.num_elements,
                self._identity.num_dofs,
                self._state,
                0 if self._values is None else self.nbytes,
            )
        )


class AdaptiveSampler:
    """Bounded history of AMR round snapshots with explicit lifecycle control.

    Parameters
    ----------
    history:
        Number of completed rounds retained in memory.  The default of two
        keeps the current and previous round, which is enough for adjacent
        error comparison while guaranteeing memory stays bounded regardless of
        the total number of refinements.
    """

    def __init__(self, history: int = 2):
        if not isinstance(history, int) or history < 1:
            raise ValueError("history must be a positive integer")
        self._capacity = history
        self._rounds: Deque[RoundSnapshot] = deque(maxlen=history)
        self._capture_count = 0
        self._last_mesh_revision: Optional[int] = None
        self._mesh_changed_flags: Deque[bool] = deque(maxlen=history)

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def rounds_captured(self) -> int:
        return self._capture_count

    def __len__(self) -> int:
        return len(self._rounds)

    def history_bytes(self) -> int:
        """Total bytes currently held by retained snapshots."""
        return sum(
            snapshot.nbytes for snapshot in self._rounds if snapshot.is_active
        )

    def capture(
        self,
        mesh,
        fespace,
        grid_function,
        element_errors,
        load_integral: float,
        label: str = "",
    ) -> RoundSnapshot:
        """Deep-copy one solved round and append it to the bounded history.

        The returned :class:`RoundSnapshot` is independent of the MFEM objects
        and may be read after the next refinement.  If appending evicts an older
        round, the evicted snapshot is released and fails loudly on later reads.
        """
        revision = int(mesh.GetSequence())
        mesh_changed = (
            self._last_mesh_revision is None
            or revision != self._last_mesh_revision
        )
        identity = MeshIdentity(
            sequence=self._capture_count,
            revision=revision,
            num_elements=int(mesh.GetNE()),
            num_vertices=int(mesh.GetNV()),
            num_dofs=int(fespace.GetVSize()),
            dim=int(mesh.Dimension()),
            sdim=int(mesh.SpaceDimension()),
        )
        values = np.array(grid_function.GetDataArray(), dtype=np.float64, copy=True)
        snapshot = RoundSnapshot(
            identity=identity,
            values=values,
            element_errors=element_errors,
            load_integral=load_integral,
            label=label,
        )
        evicted: Optional[RoundSnapshot] = None
        if len(self._rounds) == self._capacity:
            evicted = self._rounds[0]
        self._rounds.append(snapshot)
        self._mesh_changed_flags.append(mesh_changed)
        self._last_mesh_revision = revision
        self._capture_count += 1
        if evicted is not None and evicted.is_active:
            evicted.release()
        return snapshot

    def latest(self) -> RoundSnapshot:
        """Return the most recent retained snapshot."""
        if not self._rounds:
            raise IndexError("No AMR round has been captured yet")
        return self._rounds[-1]

    def previous(self) -> Optional[RoundSnapshot]:
        """Return the second most recent retained snapshot, if present."""
        if len(self._rounds) < 2:
            return None
        return self._rounds[-2]

    def get(self, sequence: int) -> Optional[RoundSnapshot]:
        """Look up a retained round by its sequence number."""
        for snapshot in self._rounds:
            if snapshot.sequence == sequence:
                return snapshot
        return None

    def mesh_changed_at(self, sequence: int) -> bool:
        """Whether the mesh was refined immediately before this capture.

        A control round that re-solves an unchanged mesh reports ``False``.
        """
        for snapshot, changed in zip(self._rounds, self._mesh_changed_flags):
            if snapshot.sequence == sequence:
                return changed
        raise KeyError("sequence %d is not retained" % sequence)

    def release_all(self) -> None:
        """Release every retained snapshot (used on early stop / shutdown)."""
        for snapshot in self._rounds:
            snapshot.release()

    def retained_sequences(self) -> list:
        """Sequence numbers currently held, oldest first."""
        return [snapshot.sequence for snapshot in self._rounds]
