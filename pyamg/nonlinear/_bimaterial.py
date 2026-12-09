"""Conservative finite-volume model of a two-material thin plate.

The model is the one-dimensional steady heat equation with a nonlinear
reaction on two joined materials::

    -(k_m u')' + s_m(u) = f_m,  x in zone m,  m in {0, 1},

with Dirichlet values at the ends, continuity of temperature and flux at the
joint, and a per-material admissible temperature interval ``[lb_m, ub_m]``.

The node-centered finite-volume scheme uses the harmonic mean of adjacent
conductivities on every edge, so a single shared flux sits on each side of
the interface edge and local conservation is exact at the discrete level.
Every diagnostic (residual, flux, zone heat source) is recomputed from the
one discrete state handed back to the caller.
"""

import numpy as np
from scipy.sparse import diags

from ._status import AT_LIMIT, CONVERGED, NOT_CONVERGED

__all__ = ['BimaterialPlate1D', 'CONVERGED', 'AT_LIMIT', 'NOT_CONVERGED']


def _default_reaction(alpha, u_ref):
    """Build the exponential source and its derivative."""
    alpha = np.asarray(alpha, dtype=float)

    def source(u, material):
        return alpha[material] * (np.exp(u / u_ref) - 1.0)

    def derivative(u, material):
        return alpha[material] / u_ref * np.exp(u / u_ref)

    return source, derivative


class BimaterialPlate1D:
    """Two-material 1D plate with per-material temperature bounds.

    Parameters
    ----------
    n : int
        Number of finite-volume cells; there are ``n + 1`` nodes.
    x_interface : float, optional
        Location of the material joint, snapped to the nearest grid node.
        The snapped location is stored in ``x_interface``.
    conductivity : tuple of float, optional
        Conductivity ``(k_0, k_1)`` of the two materials.
    reaction_alpha : tuple of float, optional
        Reaction strength ``(alpha_0, alpha_1)``.  Zero gives a linear plate.
    u_ref : float, optional
        Reference temperature in the exponential reaction.
    forcing : tuple of float, optional
        Constant forcing ``(f_0, f_1)`` in each material.
    lower_bound, upper_bound : tuple of float, optional
        Admissible temperature interval of each material.
    dirichlet : tuple of float, optional
        Fixed temperature at the left and right ends.
    source, dsource : callable, optional
        Custom reaction ``source(u, material)`` and its derivative.  When
        omitted, the exponential reaction is used.
    """

    def __init__(self, n, x_interface=0.4, conductivity=(1.0, 0.25),
                 reaction_alpha=(2.0, 40.0), u_ref=1.0, forcing=(1.0, 1.0),
                 lower_bound=(0.0, 0.0), upper_bound=(3.0, 3.0),
                 dirichlet=(0.0, 1.0), source=None, dsource=None):
        if int(n) < 4:
            raise ValueError('n must be at least 4')
        self.n = int(n)
        self.h = 1.0 / self.n
        self.x = np.linspace(0.0, 1.0, self.n + 1)
        self.x_interface_requested = float(x_interface)
        iface = int(round(self.x_interface_requested / self.h))
        self.interface = int(min(max(iface, 1), self.n - 1))
        self.x_interface = self.interface * self.h

        self.conductivity = np.asarray(conductivity, dtype=float)
        self.forcing = np.asarray(forcing, dtype=float)
        self.lower_bound = np.asarray(lower_bound, dtype=float)
        self.upper_bound = np.asarray(upper_bound, dtype=float)
        self.dirichlet = tuple(float(v) for v in dirichlet)
        if self.conductivity.shape != (2,):
            raise ValueError('conductivity must hold two values')
        if np.any(self.conductivity <= 0.0):
            raise ValueError('conductivity must be positive')
        if np.any(self.lower_bound > self.upper_bound):
            raise ValueError('lower_bound exceeds upper_bound')

        if source is None or dsource is None:
            source, dsource = _default_reaction(reaction_alpha, u_ref)
        self._source = source
        self._dsource = dsource

        # The interface node belongs to the right material.  Its dual cell is
        # split through cell_weight so both zone sources stay well defined.
        self.material = np.where(np.arange(self.n + 1) < self.interface, 0, 1)
        self.material[0] = 0

        k = self.conductivity
        self.edge_conductivity = np.array([
            2.0 * k[self.material[j]] * k[self.material[j + 1]]
            / (k[self.material[j]] + k[self.material[j + 1]])
            for j in range(self.n)])

        self.cell_weight = np.ones(self.n + 1)
        self.cell_weight[0] = 0.5
        self.cell_weight[-1] = 0.5

    # ------------------------------------------------------------------
    # physical terms and box constraints
    # ------------------------------------------------------------------
    def reaction(self, u):
        """Reaction source ``s_m(u)`` evaluated at every node."""
        u = np.asarray(u, dtype=float)
        return self._source(u, self.material)

    def reaction_jacobian(self, u):
        """Pointwise derivative ``ds_m/du`` at every node."""
        u = np.asarray(u, dtype=float)
        return self._dsource(u, self.material)

    def net_source(self, u):
        """Reaction source minus the external forcing, node by node."""
        return self.reaction(u) - self.forcing[self.material]

    def bounds(self):
        """Return the ``(lower, upper)`` admissible temperature arrays."""
        return (self.lower_bound[self.material].copy(),
                self.upper_bound[self.material].copy())

    def initial_state(self, strategy='linear'):
        """Build a feasible initial temperature field.

        Parameters
        ----------
        strategy : {'linear', 'cold'}
            ``'linear'`` interpolates the Dirichlet values; ``'cold'`` uses
            the lower bound (a cold start).
        """
        lo, hi = self.bounds()
        if strategy == 'linear':
            u = np.linspace(self.dirichlet[0], self.dirichlet[1], self.n + 1)
        elif strategy == 'cold':
            u = lo.copy()
        else:
            raise ValueError("strategy must be 'linear' or 'cold'")
        u = np.clip(u, lo, hi)
        u[0], u[-1] = self.dirichlet
        return u

    # ------------------------------------------------------------------
    # conservative discrete operators
    # ------------------------------------------------------------------
    def edge_flux(self, u):
        """Flux ``q_j = -k_j (u_{j+1} - u_j) / h`` on every edge."""
        u = np.asarray(u, dtype=float)
        return -self.edge_conductivity * np.diff(u) / self.h

    def residual(self, u):
        """Dual-cell residual, with Dirichlet identity rows at the ends."""
        u = np.asarray(u, dtype=float)
        q = self.edge_flux(u)
        r = np.empty_like(u)
        r[1:-1] = (q[1:] - q[:-1]) \
            + self.cell_weight[1:-1] * self.h * self.net_source(u)[1:-1]
        r[0] = u[0] - self.dirichlet[0]
        r[-1] = u[-1] - self.dirichlet[1]
        return r

    def jacobian(self, u):
        """Sparse tridiagonal Jacobian of :meth:`residual`."""
        u = np.asarray(u, dtype=float)
        n = self.n + 1
        h, ke = self.h, self.edge_conductivity
        main = np.zeros(n)
        main[1:-1] = (ke[:-1] + ke[1:]) / h \
            + self.cell_weight[1:-1] * h * self.reaction_jacobian(u)[1:-1]
        main[0] = 1.0
        main[-1] = 1.0
        off = -ke / h
        upper = np.r_[off[:-1], 0.0]
        jac = diags([off, main, upper], [-1, 0, 1], format='lil')
        jac[0, 1] = 0.0
        jac[-1, -2] = 0.0
        return jac.tocsr()

    # ------------------------------------------------------------------
    # diagnostics derived from one accepted discrete state
    # ------------------------------------------------------------------
    def cell_balance(self, u):
        """Integrated dual-cell balance ``flux jump + integrated source``.

        The Dirichlet end entries are ``nan`` because those nodes are
        prescribed rather than balanced.
        """
        u = np.asarray(u, dtype=float)
        q = self.edge_flux(u)
        balance = np.full_like(u, np.nan)
        balance[1:-1] = (q[1:] - q[:-1]) \
            + self.cell_weight[1:-1] * self.h * self.net_source(u)[1:-1]
        return balance

    def interface_flux(self, u):
        """Fluxes on the two edges touching the interface node.

        Returns
        -------
        q_left : float
            Flux on the edge immediately left of the interface, positive in
            the ``+x`` direction.
        q_right : float
            Flux on the edge immediately right of the interface.

        The two values differ only by the integrated source on the interface
        dual cell; see :meth:`interface_balance`.
        """
        u = np.asarray(u, dtype=float)
        q = self.edge_flux(u)
        i = self.interface
        return float(q[i - 1]), float(q[i])

    def interface_balance(self, u):
        """Flux jump plus source on the interface dual cell.

        This is the interface entry of :meth:`cell_balance` and vanishes at a
        converged state.
        """
        u = np.asarray(u, dtype=float)
        q_left, q_right = self.interface_flux(u)
        i = self.interface
        source = self.cell_weight[i] * self.h * self.net_source(u)[i]
        return float((q_right - q_left) + source)

    def zone_heat(self, u):
        """Integrated net heat source on each material zone."""
        u = np.asarray(u, dtype=float)
        integrated = self.net_source(u) * self.cell_weight * self.h
        return (float(integrated[self.material == 0].sum()),
                float(integrated[self.material == 1].sum()))

    def global_balance(self, u):
        """Global conservation identity over all dual cells.

        Summing the interior dual-cell residuals telescopes the flux jumps to
        the boundary edges.  The boundary nodes are prescribed rather than
        balanced, so only the interior dual-cell source is included; this then
        equals the sum of the interior residuals and vanishes at a solution.
        """
        u = np.asarray(u, dtype=float)
        q = self.edge_flux(u)
        interior_source = np.sum(
            self.net_source(u)[1:-1] * self.cell_weight[1:-1] * self.h)
        return float((q[-1] - q[0]) + interior_source)

    def within_bounds(self, u, tol=1e-10):
        """Whether every node is inside its material temperature interval."""
        u = np.asarray(u, dtype=float)
        lo, hi = self.bounds()
        return bool(np.all(u >= lo - tol) and np.all(u <= hi + tol))
