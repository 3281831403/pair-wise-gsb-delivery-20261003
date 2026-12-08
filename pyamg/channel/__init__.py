"""Budgeted directional AMG for thin-channel convection-diffusion problems.

This package pairs a small channel-grid discretization library with a
budgeted reduction-based algebraic multigrid hierarchy.  The hierarchy keeps
the directional transport behavior of approximate ideal restriction (AIR)
while capping the per-row restriction width so that near-neighbor storage
grows linearly with the channel length.

The main entry point is :func:`solve_channel`, which returns a
:class:`ChannelSolveResult` whose ``status`` distinguishes a converged
within-budget solve, an inaccurate solve and an input that cannot be
coarsened.
"""

from .grid import (ChannelGrid, ChannelProblem, bent_channel, discretize,
                   face_flux, outflow_cells, reference_solve,
                   reverse_channel, straight_channel)
from .hierarchy import (BudgetedSetup, SetupStatus, budgeted_air_hierarchy,
                        directional_restriction, directional_transfer_budget,
                        truncate_restriction_rows)
from .solver import (ChannelSolveResult, SolveStatus, accuracy_report,
                     probe_values, solve_channel)
from .degenerate import make_sink_problem, make_degenerate_row_problem

__all__ = [
    'BudgetedSetup',
    'ChannelGrid',
    'ChannelProblem',
    'ChannelSolveResult',
    'SetupStatus',
    'SolveStatus',
    'accuracy_report',
    'bent_channel',
    'budgeted_air_hierarchy',
    'directional_restriction',
    'directional_transfer_budget',
    'discretize',
    'face_flux',
    'make_degenerate_row_problem',
    'make_sink_problem',
    'outflow_cells',
    'probe_values',
    'reference_solve',
    'reverse_channel',
    'solve_channel',
    'straight_channel',
    'truncate_restriction_rows',
]
