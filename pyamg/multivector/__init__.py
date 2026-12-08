"""Batched (multi right-hand-side) solves that reuse one AMG hierarchy.

The routines in this module solve many linear systems that share the same
operator ``A`` (and therefore the same multigrid hierarchy) but differ in
their right-hand side.  Each right-hand side is allowed to converge, fail,
or stop at a different iteration while still returning its result in the
same slot it occupied on input.

The work is organized in *chunks* so that machines which can only keep a
small number of length-``n`` work vectors resident at once stay within a
caller supplied memory budget.  Converged columns are dropped from a chunk
early, which is where the savings over independently rebuilding every
single-column solve come from.
"""

from ._batch import BatchResult, BlockMultigridSolver, solve_many

__all__ = ['BatchResult', 'BlockMultigridSolver', 'solve_many']
