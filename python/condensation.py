"""High-level static condensation helpers for NGSolve.

The routines in this module assemble the condensed solve around the
``condense=True`` BilinearForm operators.  They never build or retain a full
global matrix: the active linear system is the Schur complement stored in
``BilinearForm.mat``, while harmonic extension and local inverses are
element-by-element operators created during assembly.
"""

from typing import Any, Dict, Optional, Union

from ngsolve import BND, GridFunction, Norm, Projector


def _safe_nze(matrix: Any) -> Optional[int]:
    try:
        return int(matrix.nze)
    except Exception:
        return None


class CondensedSolver:
    """Solve a condensed linear system and reconstruct the full solution.

    Parameters
    ----------
    bf:
        An assembled ``BilinearForm`` created with ``condense=True``.
    inverse:
        Inverse type passed to the Schur-complement matrix.  The default is
        the same direct solver used by :func:`ngsolve.solvers.BVP`.
    cache_factorization:
        Keep the Schur-complement factorization between calls to
        :meth:`solve`.  Only the matrix factorization is cached; every solve
        creates fresh right-hand-side and Dirichlet work vectors.
    """

    def __init__(
        self,
        bf: Any,
        inverse: str = "umfpack",
        cache_factorization: bool = True,
    ) -> None:
        if not bool(getattr(bf, "condense", False)):
            raise ValueError(
                "CondensedSolver requires a BilinearForm created with "
                "condense=True (or eliminate_internal=True)."
            )

        self.bf = bf
        self.space = bf.space
        self.inverse_name = inverse
        self.cache_factorization = bool(cache_factorization)
        self._inverse: Any = None
        self.last_info: Dict[str, Any] = {}

        self.all_free_dofs = self.space.FreeDofs(False)
        self.external_free_dofs = self.space.FreeDofs(True)
        self.dirichlet_dofs = ~self.all_free_dofs
        self.internal_dofs = self.all_free_dofs & ~self.external_free_dofs

    def _get_inverse(self) -> Any:
        if self._inverse is None:
            self._inverse = self.bf.mat.Inverse(
                self.external_free_dofs,
                inverse=self.inverse_name,
            )
        return self._inverse

    @staticmethod
    def _set_dirichlet(gfu: GridFunction, boundary_values: Any) -> None:
        if hasattr(boundary_values, "cf") and hasattr(boundary_values, "region"):
            gfu.Set(boundary_values.cf, definedon=boundary_values.region)
        else:
            gfu.Set(boundary_values, BND)

    def scale_info(self) -> Dict[str, Any]:
        return {
            "ndof": int(self.space.ndof),
            "all_free_dofs": int(sum(self.all_free_dofs)),
            "external_free_dofs": int(sum(self.external_free_dofs)),
            "condensed_internal_dofs": int(sum(self.internal_dofs)),
            "dirichlet_dofs": int(sum(self.dirichlet_dofs)),
            "schur_nze": _safe_nze(self.bf.mat),
            "harmonic_extension_nze": _safe_nze(self.bf.harmonic_extension),
            "harmonic_extension_trans_nze": _safe_nze(
                self.bf.harmonic_extension_trans
            ),
            "inner_solve_nze": _safe_nze(self.bf.inner_solve),
            "cache_factorization": self.cache_factorization,
            "factorization_cached": (
                self.cache_factorization and self._inverse is not None
            ),
        }

    def _residual_info(
        self, load_vector: Any, solution: GridFunction
    ) -> Dict[str, Any]:
        info = self.scale_info()
        condensed_load = load_vector.CreateVector()
        condensed_load.data = load_vector
        condensed_load.data += (
            self.bf.harmonic_extension_trans * condensed_load
        )

        residual = solution.vec.CreateVector()
        residual.data = self.bf.mat * solution.vec - condensed_load

        free_residual = residual.CreateVector()
        free_residual.data = residual
        Projector(self.external_free_dofs, True).Project(free_residual)

        load_scale = Norm(condensed_load)
        residual_norm = float(Norm(free_residual))
        info["schur_free_residual_norm"] = residual_norm
        info["schur_relative_residual"] = residual_norm / max(
            float(load_scale), 1.0e-300
        )
        info["solution_norm"] = float(Norm(solution.vec))
        return info

    def solve(
        self,
        rhs: Any,
        gfu: Optional[GridFunction] = None,
        *,
        dirichlet: Any = None,
        assemble_rhs: bool = False,
        return_info: bool = False,
    ) -> Union[GridFunction, tuple[GridFunction, Dict[str, Any]]]:
        """Solve one load and return the complete reconstructed GF.

        ``rhs`` can be an assembled :class:`~ngsolve.LinearForm` or a
        ``BaseVector`` with the same size as the space.  The input RHS is
        never modified.  A fresh work vector is created for every call, so
        repeated loads cannot reuse coefficients from an earlier solve.
        """
        if assemble_rhs and hasattr(rhs, "Assemble"):
            rhs.Assemble()

        load_vector = getattr(rhs, "vec", rhs)
        if gfu is None:
            gfu = GridFunction(self.space)

        if dirichlet is not None:
            self._set_dirichlet(gfu, dirichlet)

        load = load_vector.CreateVector()
        load.data = load_vector
        load.data += self.bf.harmonic_extension_trans * load

        dirichlet_values = gfu.vec.CreateVector()
        dirichlet_values.data = gfu.vec
        Projector(self.dirichlet_dofs, True).Project(dirichlet_values)

        load.data -= self.bf.mat * dirichlet_values
        correction = self._get_inverse() * load

        gfu.vec.data = dirichlet_values
        gfu.vec.data += correction

        gfu.vec.data += self.bf.harmonic_extension * gfu.vec
        gfu.vec.data += self.bf.inner_solve * load_vector

        if return_info:
            info = self._residual_info(load_vector, gfu)
        else:
            info = self.scale_info()
        self.last_info = info

        if return_info:
            return gfu, info
        return gfu

    def close(self) -> None:
        """Release the cached Schur factorization."""
        self._inverse = None

    def __enter__(self) -> "CondensedSolver":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def condensed_solve(
    bf: Any,
    rhs: Any,
    gfu: Optional[GridFunction] = None,
    *,
    dirichlet: Any = None,
    inverse: str = "umfpack",
    return_info: bool = False,
) -> Union[GridFunction, tuple[GridFunction, Dict[str, Any]]]:
    """One-shot static-condensation solve returning a full high-order GF."""
    solver = CondensedSolver(bf, inverse=inverse, cache_factorization=False)
    try:
        return solver.solve(
            rhs,
            gfu,
            dirichlet=dirichlet,
            return_info=return_info,
        )
    finally:
        solver.close()


solve_condensed = condensed_solve
static_condensation_solve = condensed_solve
