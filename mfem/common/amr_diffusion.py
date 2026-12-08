"""
Adaptive diffusion driver with a small-area concentrated source.

The driver solves the Poisson problem ``-div(grad u) = f`` with homogeneous
Dirichlet boundary conditions on a 2-D quadrilateral mesh, where ``f`` is a
piecewise constant hot spot of a small circular support.  After every solve it
estimates a per-element Kelly error indicator, marks the worst elements and
applies non-conforming quadrilateral refinement.

Native object lifetime is handled explicitly.  The long-lived source and
diffusion coefficients are kept on the instance, while per-round integrators,
forms and FE spaces live in one scope and are torn down in reverse
construction order by :meth:`DiffusionAMR.close`.  Two rounds never share an
integrator (each form owns and frees its own), and passing a temporary into a
SWIG wrapper is avoided because the garbage collector could free it while
native code still holds a pointer.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Sequence

import numpy as np

from mfem.common.amr_sampling import AdaptiveSampler


class InvalidMeshError(ValueError):
    """Raised when the input mesh cannot be used by the diffusion driver."""


class HotSpotCoefficient:
    """Factory for the concentrated source coefficient used by the driver."""

    def __new__(cls, mfem, center=(0.5, 0.5), radius=0.05, amplitude=1000.0):
        class _HotSpot(mfem.PyCoefficient):
            def __init__(self):
                super().__init__()
                self.center = (float(center[0]), float(center[1]))
                self.radius = float(radius)
                self.amplitude = float(amplitude)

            def EvalValue(self, x):
                dx = x[0] - self.center[0]
                dy = x[1] - self.center[1]
                return self.amplitude if dx * dx + dy * dy <= self.radius ** 2 else 0.0

        return _HotSpot()


@dataclass
class RoundReport:
    """Summary of one completed solve/refinement cycle."""

    sequence: int
    num_elements: int
    num_vertices: int
    num_dofs: int
    mesh_revision: int
    load_integral: float
    max_solution: float
    max_error: float
    marked_elements: int
    mesh_changed: bool


def load_mesh(mfem, meshfile: str, generate_edges: int = 1):
    """Load a mesh file, translating native failures into InvalidMeshError."""
    if not isinstance(meshfile, str) or not meshfile:
        raise InvalidMeshError("meshfile must be a non-empty path string")
    if not os.path.isfile(meshfile):
        raise InvalidMeshError("mesh file does not exist: %s" % meshfile)
    try:
        mesh = mfem.Mesh(meshfile, 1, int(generate_edges))
    except Exception as exc:  # MFEM aborts are re-raised as RuntimeError
        raise InvalidMeshError("failed to load mesh %s: %s" % (meshfile, exc)) from exc
    validate_mesh(mesh)
    return mesh


def validate_mesh(mesh) -> None:
    """Reject meshes the 2-D quadrilateral driver cannot handle."""
    if mesh is None:
        raise InvalidMeshError("mesh is None")
    try:
        dim = int(mesh.Dimension())
        sdim = int(mesh.SpaceDimension())
        num_elements = int(mesh.GetNE())
        num_vertices = int(mesh.GetNV())
    except Exception as exc:
        raise InvalidMeshError("mesh does not implement the expected API: %s" % exc) from exc
    if dim != 2 or sdim != 2:
        raise InvalidMeshError(
            "the diffusion driver expects a 2-D mesh (got dim=%d sdim=%d)" % (dim, sdim)
        )
    if num_elements <= 0 or num_vertices <= 0:
        raise InvalidMeshError("mesh has no elements or vertices")


class DiffusionAMR:
    """Stateful adaptive diffusion solve paired with an AdaptiveSampler."""

    def __init__(
        self,
        mfem,
        mesh=None,
        order: int = 1,
        history: int = 2,
        refine_fraction: float = 0.25,
        source_center=(0.5, 0.5),
        source_radius: float = 0.05,
        source_amplitude: float = 1000.0,
    ):
        if order < 1:
            raise ValueError("only positive polynomial orders are supported")
        if not 0.0 < refine_fraction <= 1.0:
            raise ValueError("refine_fraction must lie in (0, 1]")
        self.mfem = mfem
        self.order = int(order)
        self.refine_fraction = float(refine_fraction)
        if mesh is None:
            mesh = mfem.Mesh.MakeCartesian2D(
                8, 8, mfem.Element.QUADRILATERAL, True, 1.0, 1.0
            )
        validate_mesh(mesh)
        self.mesh = mesh
        # Long-lived native objects: coefficients and integrators must not be
        # garbage collected while MFEM still references them.
        self.diffusion_coeff = mfem.ConstantCoefficient(1.0)
        self.source = HotSpotCoefficient(
            mfem, source_center, source_radius, source_amplitude
        )
        self.sampler = AdaptiveSampler(history=history)
        self._last_snapshot = None
        self._active_scope = []
        self._closed = False

    @property
    def history(self) -> int:
        return self.sampler.capacity

    def _make_fespace(self):
        fec = self.mfem.H1_FECollection(self.order, self.mesh.Dimension())
        fes = self.mfem.FiniteElementSpace(self.mesh, fec)
        return fec, fes

    def solve(self):
        """Assemble and solve one round on the current mesh."""
        fec, fes = self._make_fespace()
        # All mesh-bound objects of this round are kept in one local holder.
        # They must NOT outlive a refinement: the next round rebuilds the FE
        # space on the updated mesh, and keeping the old one around dangles.
        scope = []
        scope.extend((fec, fes))
        ess = self.mfem.intArray()
        bdr = self.mfem.intArray(self.mesh.bdr_attributes.Max())
        bdr.Assign(1)
        fes.GetEssentialTrueDofs(bdr, ess)

        # Integrators are owned by their form/linear form: build fresh ones
        # per round so two rounds never share (and double-free) an integrator.
        diffusion_integ = self.mfem.DiffusionIntegrator(self.diffusion_coeff)
        source_integ = self.mfem.DomainLFIntegrator(self.source)
        form = self.mfem.BilinearForm(fes)
        form.AddDomainIntegrator(diffusion_integ)
        rhs = self.mfem.LinearForm(fes)
        rhs.AddDomainIntegrator(source_integ)
        solution = self.mfem.GridFunction(fes)
        solution.Assign(0.0)
        scope.extend(
            (ess, bdr, diffusion_integ, source_integ, form, rhs, solution)
        )
        form.Assemble()
        rhs.Assemble()

        operator = self.mfem.OperatorPtr()
        rhs_vec = self.mfem.Vector()
        sol_vec = self.mfem.Vector()
        scope.extend((operator, rhs_vec, sol_vec))
        # PyMFEM signature order is (ess, x, b, A, X, B).
        form.FormLinearSystem(ess, solution, rhs, operator, sol_vec, rhs_vec)
        matrix = operator.AsSparseMatrix()
        scope.append(matrix)
        self._round_matrix = matrix
        self.mfem.PCG(
            matrix,
            self.mfem.GSSmoother(matrix),
            rhs_vec,
            sol_vec,
            1,
            300,
            1e-12,
            0.0,
        )
        form.RecoverFEMSolution(sol_vec, rhs, solution)

        load_integral = float(np.sum(rhs.GetDataArray()))
        flux_fec = self.mfem.L2_FECollection(self.order, self.mesh.Dimension())
        flux_fes = self.mfem.FiniteElementSpace(
            self.mesh, flux_fec, self.mesh.Dimension()
        )
        kelly_integ = self.mfem.DiffusionIntegrator(self.diffusion_coeff)
        estimator = self.mfem.KellyErrorEstimator(
            kelly_integ, solution, flux_fes
        )
        scope.extend((flux_fec, flux_fes, kelly_integ, estimator))
        error_vector = estimator.GetLocalErrors()
        element_errors = np.array(
            [error_vector[i] for i in range(error_vector.Size())], dtype=np.float64
        )
        # Keep the scope reachable until the NumPy copies above are finished;
        # the returned arrays and snapshots own their data afterwards.
        self._active_scope = scope
        return fes, solution, element_errors, load_integral

    def close(self) -> None:
        """Release native round objects before the mesh is destroyed.

        MFEM objects built on a refined mesh must be torn down while the mesh
        is still alive and in a well-defined order.  Relying on interpreter
        shutdown can run destructors in an order that dereferences updated
        internal state, so long-lived drivers call this explicitly (or use the
        class as a context manager).
        """
        if self._closed:
            return
        # Drop native objects in reverse construction order so dependents
        # (estimators, grid functions, forms) die before the FE spaces and
        # collections they reference.
        while self._active_scope:
            self._active_scope.pop()
        self._active_scope = []
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False

    def __del__(self):
        # Best-effort cleanup if the caller forgot close(); guard against
        # partially initialized objects and interpreter shutdown.
        try:
            self.close()
        except Exception:
            pass

    def mark_elements(self, element_errors: np.ndarray):
        """Return element indices whose indicator is in the worst fraction."""
        if element_errors.size == 0:
            return np.empty(0, dtype=np.int64)
        positive = element_errors[element_errors > 0.0]
        if positive.size == 0:
            return np.empty(0, dtype=np.int64)
        threshold = float(np.quantile(positive, 1.0 - self.refine_fraction))
        return np.flatnonzero(element_errors >= threshold).astype(np.int64)

    def refine(self, marked: Sequence[int]) -> int:
        """Apply quadrilateral refinement (type 7) to marked elements."""
        if len(marked) == 0:
            return 0
        refinements = self.mfem.RefinementArray()
        for index in marked:
            refinements.Append(self.mfem.Refinement(int(index), 7))
        self.mesh.GeneralRefinement(refinements)
        return len(marked)

    def refine_uniform(self) -> int:
        """Refine every element once (used for the C++ cross-check)."""
        num_elements = self.mesh.GetNE()
        self.mesh.UniformRefinement()
        return num_elements

    def capture_round(self, label: str = "") -> RoundReport:
        """Solve on the current mesh and capture an immutable snapshot.

        No refinement happens here; call :meth:`refine_marked` afterwards to
        advance the mesh.  A control round therefore just calls this method
        twice without refining.
        """
        fes, solution, element_errors, load_integral = self.solve()
        snapshot = self.sampler.capture(
            self.mesh,
            fes,
            solution,
            element_errors,
            load_integral=load_integral,
            label=label,
        )
        self._last_snapshot = snapshot
        marked = self.mark_elements(element_errors)
        self._pending_marked = marked
        return RoundReport(
            sequence=snapshot.sequence,
            num_elements=snapshot.identity.num_elements,
            num_vertices=snapshot.identity.num_vertices,
            num_dofs=snapshot.identity.num_dofs,
            mesh_revision=snapshot.mesh_sequence,
            load_integral=load_integral,
            max_solution=float(solution.Max()),
            max_error=float(element_errors.max()) if element_errors.size else 0.0,
            marked_elements=int(marked.size),
            mesh_changed=self.sampler.mesh_changed_at(snapshot.sequence),
        )

    def refine_marked(self) -> int:
        """Refine the elements marked by the most recent captured round."""
        marked = getattr(self, "_pending_marked", None)
        if marked is None:
            raise RuntimeError("call capture_round before refine_marked")
        return self.refine(marked)

    def run_uniform_round(self, label: str = "uniform") -> RoundReport:
        """Capture one round then refine all elements uniformly."""
        report = self.capture_round(label=label)
        self.refine_uniform()
        return report

    def run_round(self, label: str = "") -> RoundReport:
        """Capture one round and immediately refine for the next mesh."""
        report = self.capture_round(label=label)
        self.refine_marked()
        return report

    def run_control_round(self, label: str = "control") -> RoundReport:
        """Re-solve the unchanged mesh without refining.

        The new snapshot gets a fresh sequence number but the same mesh
        revision / dimensions as the previous round, proving equal-sized
        rounds are stored independently and never overwrite each other.
        """
        return self.capture_round(label=label)

    def run(
        self,
        max_rounds: int,
        stop_callback=None,
    ):
        """Run up to ``max_rounds`` rounds.

        ``stop_callback(report, sampler)`` may return ``True`` to stop early;
        the already captured rounds stay readable through ``self.sampler``.
        """
        if max_rounds < 1:
            raise ValueError("max_rounds must be positive")
        reports = []
        stopped_early = False
        for index in range(max_rounds):
            report = self.run_round(label="round-%d" % index)
            reports.append(report)
            if stop_callback is not None and stop_callback(report, self.sampler):
                stopped_early = True
                break
        return reports, stopped_early

    def last_snapshot(self):
        return self._last_snapshot
