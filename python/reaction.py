"""Boundary reaction forces and residual attribution.

A high order diffusion or elasticity solve drives the residual on the free
degrees of freedom down to machine rounding, while the constrained
(Dirichlet) degrees of freedom carry a non-trivial reaction.  Reading only
the global residual norm hides this reaction and gives no information about
which fixed boundary performed the corresponding work.

This module keeps the three contributions of one successful solve separate
and correctly attributed:

1. the internal residual on the unconstrained equations,
2. the real reaction force carried by each fixed boundary,
3. the actual body (and natural Neumann) response integrated over the domain.

Method
------
The discrete equilibrium identity tested with the constant function ``1``
states that the integrated reaction balances the applied load.  In a high
order *hierarchical* basis the coefficient vector of the constant function is
not the all-ones vector, so a plain sum of residual entries is wrong.
Instead a partition of unity on the constrained degrees of freedom is built:

* a boundary indicator is projected on every fixed boundary through the
  correct finite element dual basis (``GridFunction.Set``),
* indicators are divided at shared corner/edge nodes so their weights add up
  to one on every constrained node.

The reaction only lives on constrained nodes, because the interior equations
are solved and their residual is zero up to machine rounding.  The partition
weights therefore need no harmonic extension into the interior: multiplying an
interior weight by the (vanishing) interior residual would contribute nothing.
This keeps the post-processing cheaper than a full reassembly.  Boundaries
that are not constrained carry no reaction by construction, and the weighted
reactions sum exactly to the total reaction without double counting.

The already solved displacement field is only read, never modified, so its
degrees of freedom and their coordinate meaning are preserved.
"""

import numpy as np
import weakref

from ngsolve import BND, VOL, CoefficientFunction, GridFunction, \
    Integrate, ProductSpace


# Boundary masks and constant grid functions are cheap to reuse but mildly
# expensive to build, so they are memoised per finite element space.
# NGSolve spaces and forms support weak references but are not hashable, so a
# plain id()-keyed dictionary paired with weak references is used instead of a
# WeakKeyDictionary.  Entries are dropped automatically when their owner dies.
_BOUNDARY_MASK_CACHE = {}
_CONSTANT_GF_CACHE = {}


def _cache_get(cache, owner):
    entry = cache.get(id(owner))
    if entry is None:
        return None
    reference, value = entry
    if reference() is None:
        del cache[id(owner)]
        return None
    return value


def _cache_set(cache, owner, value):
    cache[id(owner)] = (weakref.ref(owner), value)


class ReactionResult:
    """Attributed pieces of a solved equilibrium problem.

    Attributes
    ----------
    internal_residual : float
        Maximum absolute residual on the free (unconstrained) degrees of
        freedom.  It is zero up to machine rounding for a converged solve.
    internal_residual_relative : float
        ``internal_residual`` divided by the largest right hand side entry.
    total_reaction : float or numpy.ndarray
        Sum of the reaction over all fixed boundaries.  A scalar for a scalar
        field and a per-spatial-component vector for a vector field.
    boundary_reactions : dict
        Mapping of boundary name to the reaction force attributed to that
        boundary.  Free (Neumann) boundaries report zero.
    body_load : float or numpy.ndarray
        Integrated body load over the volume, per spatial component.
    neumann_load : dict
        Integrated natural (Neumann) boundary load per boundary name.
    residual : ngsolve.la.BaseVector
        An independent copy of the discrete residual ``f - A u``; the solver
        vector is untouched.
    fixed_boundaries : tuple
        Names of the boundaries that actually carry a constrained reaction.
    """

    def __init__(self, internal_residual, internal_residual_relative,
                 total_reaction, boundary_reactions, body_load,
                 neumann_load, residual, fixed_boundaries):
        self.internal_residual = internal_residual
        self.internal_residual_relative = internal_residual_relative
        self.total_reaction = total_reaction
        self.boundary_reactions = boundary_reactions
        self.body_load = body_load
        self.neumann_load = neumann_load
        self.residual = residual
        self.fixed_boundaries = tuple(fixed_boundaries)

    def _applied_load(self):
        body = np.atleast_1d(np.asarray(self.body_load, dtype=float))
        if self.neumann_load:
            neumann = np.sum(
                [np.atleast_1d(np.asarray(value, dtype=float))
                 for value in self.neumann_load.values()],
                axis=0)
        else:
            neumann = np.zeros_like(body)
        return body + neumann

    @property
    def equilibrium_defect(self):
        """Relative mismatch between total reaction and applied load."""
        reaction = np.atleast_1d(np.asarray(self.total_reaction, dtype=float))
        applied = self._applied_load()
        scale = np.maximum(np.abs(applied), 1e-300)
        return float(np.max(np.abs(reaction - applied) / scale))

    def __repr__(self):
        reactions = "\n".join(
            f"    {name!r}: {np.asarray(value).ravel()},"
            for name, value in self.boundary_reactions.items())
        return (
            "ReactionResult(\n"
            f"  internal_residual_relative = {self.internal_residual_relative:.3e},\n"
            f"  total_reaction = {np.asarray(self.total_reaction).ravel()},\n"
            f"  equilibrium_defect = {self.equilibrium_defect:.3e},\n"
            f"  fixed_boundaries = {self.fixed_boundaries},\n"
            "  boundary_reactions = {\n"
            f"{reactions}\n"
            "  })")


def _component_blocks(fes):
    """``(offset, scalar_component_space)`` for every component block."""
    if isinstance(fes, ProductSpace):
        blocks = []
        offset = 0
        for component in fes.components:
            blocks.append((offset, component))
            offset += component.ndof
        return blocks
    return [(0, fes)]


def _space_order(fes):
    if isinstance(fes, ProductSpace):
        return max(int(space.globalorder) for space in fes.components)
    return int(fes.globalorder)


def _boundary_dof_masks(fes):
    """Vector of boundary dof masks, evaluated once per call."""
    cached = _cache_get(_BOUNDARY_MASK_CACHE, fes)
    if cached is not None:
        return cached
    mesh = fes.mesh
    masks = {
        name: np.asarray(fes.GetDofs(mesh.Boundaries(name)), dtype=bool)
        for name in mesh.GetBoundaries()}
    _cache_set(_BOUNDARY_MASK_CACHE, fes, masks)
    return masks


def _constant_gridfunction(fes, n_components):
    """Cached grid function representing the constant function one."""
    cached = _cache_get(_CONSTANT_GF_CACHE, fes)
    if cached is not None:
        return cached
    constant = GridFunction(fes)
    if n_components == 1:
        constant.Set(CoefficientFunction(1.0))
    else:
        constant.Set(CoefficientFunction(tuple([1.0] * n_components)))
    _cache_set(_CONSTANT_GF_CACHE, fes, constant)
    return constant


def _build_partition_weights(bfa, fes, fixed_boundaries):
    """Partition-of-unity weights on the constrained degrees of freedom.

    Returns one weight vector per fixed boundary.  Boundary indicators are
    projected with the correct (dual) basis via ``Set`` and shared corner or
    edge nodes are split evenly, so the weights add up to one on every
    constrained node.

    No harmonic extension into interior degrees of freedom is needed: those
    equations are solved, hence their residual is zero up to machine rounding,
    and any interior weight would be multiplied by a vanishing residual.
    Keeping the weights on constrained nodes only is what makes the
    post-processing cheaper than a full reassembly.
    """
    n_components = (
        len(fes.components) if isinstance(fes, ProductSpace) else 1)

    # Boundary indicators are written directly into pre-allocated vectors to
    # avoid repeated grid function construction inside the boundary loop.
    coverage = np.zeros(fes.ndof, dtype=float)
    indicator_values = []
    for name in fixed_boundaries:
        indicator = GridFunction(fes)
        indicator.vec[:] = 0.0
        indicator.Set(_scalar_cf(fes, 1.0), BND,
                      definedon=fes.mesh.Boundaries(name))
        values = indicator.vec.FV().NumPy()
        indicator_values.append(values)
        coverage += (
            np.abs(values) > 0.0).astype(float)

    free_mask = np.asarray(fes.FreeDofs(), dtype=bool)
    weights = []
    for raw in indicator_values[:-1]:
        values = np.zeros(fes.ndof, dtype=float)
        shared = coverage > 0.0
        # Split shared corner/edge nodes evenly among incident boundaries.
        values[shared] = raw[shared] / coverage[shared]
        # Interior dofs carry a vanishing residual; exclude them explicitly.
        values[free_mask] = 0.0
        weights.append(values)

    if indicator_values:
        # The last boundary completes the partition: every constrained node
        # receives whatever weight is left, again split by its coverage.
        last_raw = indicator_values[-1]
        last = np.zeros(fes.ndof, dtype=float)
        shared = coverage > 0.0
        last[shared] = last_raw[shared] / coverage[shared]
        last[free_mask] = 0.0
        weights.append(last)
    return weights


def _scalar_cf(fes, value):
    n_components = (
        len(fes.components) if isinstance(fes, ProductSpace) else 1)
    if n_components == 1:
        return CoefficientFunction(float(value))
    return CoefficientFunction(tuple([float(value)] * n_components))


def _integrate_volume(mesh, cf, component, n_components, order):
    if n_components == 1:
        return float(Integrate(cf, mesh, VOL, order))
    return float(Integrate(cf[component], mesh, VOL, order))


def _integrate_boundary(mesh, cf, name, component, n_components, order):
    region = mesh.Boundaries(name)
    if n_components == 1:
        return float(Integrate(cf, mesh, BND, order, definedon=region))
    return float(Integrate(
        cf[component], mesh, BND, order, definedon=region))


def CalcReaction(bfa, lf, gfu, body_cf=None, neumann_boundaries=None,
                 neumann_cf=None, bonus_intorder=0):
    """Attribute residual, boundary reactions and body response of a solve.

    Parameters
    ----------
    bfa : ngsolve.comp.BilinearForm
        Assembled bilinear form ``A`` of the linear diffusion or elasticity
        problem.
    lf : ngsolve.comp.LinearForm
        Assembled linear form ``f`` holding the applied loads.
    gfu : ngsolve.comp.GridFunction
        Already solved displacement field.  It is read only and left
        unchanged so the original degrees of freedom and coordinates keep
        their meaning.
    body_cf : ngsolve.fem.CoefficientFunction, optional
        Body load coefficient used to report the integrated body response.
        When omitted, the body response is taken from the assembled linear
        form projected on the constant test function.
    neumann_boundaries : sequence of str, optional
        Names of boundaries carrying a natural (Neumann) traction.
    neumann_cf : ngsolve.fem.CoefficientFunction, optional
        Neumann traction integrated on ``neumann_boundaries``.
    bonus_intorder : int, optional
        Extra integration order for the independent body/Neumann integrals.

    Returns
    -------
    ReactionResult
        Separately attributed internal residual, per-boundary reactions and
        body/Neumann response.
    """
    fes = gfu.space
    mesh = fes.mesh
    blocks = _component_blocks(fes)
    n_components = len(blocks)

    if getattr(fes, "is_complex", False):
        raise NotImplementedError(
            "CalcReaction currently supports real-valued diffusion and "
            "elasticity problems; complex-valued spaces are not handled.")

    residual = lf.vec.CreateVector()
    residual.data = lf.vec - bfa.mat * gfu.vec
    residual_np = residual.FV().NumPy()

    free_mask = np.asarray(fes.FreeDofs(), dtype=bool)
    rhs_np = lf.vec.FV().NumPy()
    rhs_scale = max(float(np.max(np.abs(rhs_np))), 1e-300)
    internal_residual = (
        float(np.max(np.abs(residual_np[free_mask])))
        if free_mask.any() else 0.0)
    internal_relative = internal_residual / rhs_scale

    boundary_masks = _boundary_dof_masks(fes)
    fixed_mask_all = ~free_mask
    fixed_boundaries = [
        name for name, mask in boundary_masks.items()
        if mask.any() and np.all(fixed_mask_all[mask])]
    weights = (
        _build_partition_weights(bfa, fes, fixed_boundaries)
        if fixed_boundaries else [])

    boundary_reactions = {name: 0.0 for name in mesh.GetBoundaries()}
    component_reaction = np.zeros(n_components, dtype=float)
    for name, weight in zip(fixed_boundaries, weights):
        weight_np = weight
        per_component = np.array([
            float(weight_np[offset:offset + space.ndof]
                  @ residual_np[offset:offset + space.ndof])
            for offset, space in blocks
        ])
        boundary_reactions[name] = (
            float(per_component[0]) if n_components == 1 else per_component)
        component_reaction += per_component
    total_reaction = (
        float(component_reaction[0]) if n_components == 1
        else component_reaction)

    if body_cf is None:
        # Constant functional of the assembled load.  In a hierarchical high
        # order basis the all-ones coefficient vector is not the constant
        # function, so the load is projected with an explicit constant grid
        # function rather than summed from raw entries.
        constant = _constant_gridfunction(fes, n_components)
        body_load = np.array([
            float(np.sum(
                constant.vec.FV().NumPy()[offset:offset + space.ndof]
                * rhs_np[offset:offset + space.ndof]))
            for offset, space in blocks
        ])
    else:
        order = 2 * _space_order(fes) + 6 + bonus_intorder
        body_load = np.array([
            _integrate_volume(mesh, body_cf, k, n_components, order)
            for k in range(n_components)
        ])

    neumann_load = {}
    if neumann_boundaries and neumann_cf is not None:
        order = 2 * _space_order(fes) + 6 + bonus_intorder
        for name in neumann_boundaries:
            values = np.array([
                _integrate_boundary(
                    mesh, neumann_cf, name, k, n_components, order)
                for k in range(n_components)
            ])
            neumann_load[name] = (
                float(values[0]) if n_components == 1 else values)

    return ReactionResult(
        internal_residual=internal_residual,
        internal_residual_relative=internal_relative,
        total_reaction=total_reaction,
        boundary_reactions=boundary_reactions,
        body_load=(float(body_load[0]) if n_components == 1 else body_load),
        neumann_load=neumann_load,
        residual=residual,
        fixed_boundaries=fixed_boundaries)
