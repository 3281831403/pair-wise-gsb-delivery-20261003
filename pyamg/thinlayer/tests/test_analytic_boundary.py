"""Analytic boundary-quantity checks on two coarse grid levels.

The straight narrow-layer case has a known piecewise-linear temperature, so
the two-sided normal flux and the conserved net flow can be compared directly
with the analytic boundary quantities on two deliberately coarse meshes, both
for an interface aligned with the grid and one cutting obliquely through it.
"""

import numpy as np

from pyamg.thinlayer import straight_layer_case, solve
from pyamg.thinlayer.flux import side_flux, net_normal_flux


def _check_boundary_quantities(theta):
    levels = (24, 48) if theta == 0.0 else (40, 72)
    for nx in levels:
        case = straight_layer_case(nx, half_width=0.05, theta=theta)
        sol = solve(case.problem, case.dirichlet_nodes,
                    case.dirichlet_values)
        probes = case.interface_probes[:41]
        _, flux_band = side_flux(case.problem, sol.temperature,
                                 probes, "band")
        _, flux_host = side_flux(case.problem, sol.temperature,
                                 probes, "host")
        exact_band = case.metadata["exact_flux_band"]
        exact_host = case.metadata["exact_flux_host"]
        assert abs(flux_band.mean() - exact_band) / abs(exact_band) < 1e-4
        assert abs(flux_host.mean() - exact_host) / abs(exact_host) < 1e-4

        net_band = net_normal_flux(case.problem, sol.temperature,
                                   probes, "band")
        net_host = net_normal_flux(case.problem, sol.temperature,
                                   probes, "host")
        assert abs(net_band - net_host) / abs(net_band) < 1e-4


def test_aligned_boundary_flux_on_two_levels():
    _check_boundary_quantities(0.0)


def test_oblique_boundary_flux_on_two_levels():
    _check_boundary_quantities(np.pi / 6.0)
