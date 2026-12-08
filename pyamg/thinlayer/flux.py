"""Two-sided normal heat flux and recovered element/nodal gradients.

Raw P1 gradients are piecewise constant and jump across a material interface,
which is why a single probe gives a discontinuous flux even when the global
residual is small.  This module builds a side-aware nodal patch recovery: only
elements belonging to the same material side of an interface contribute to a
node's recovered gradient.  The result converges to the one-sided analytical
flux and keeps the two sides separately available.
"""

import numpy as np


def element_gradients(V, E, temperature):
    """Constant P1 gradient of ``temperature`` on every background triangle."""
    grad = np.empty((E.shape[0], 2))
    for e, tri in enumerate(E):
        p0, p1, p2 = V[tri[0]], V[tri[1]], V[tri[2]]
        area2 = (p1[0] - p0[0]) * (p2[1] - p0[1]) \
            - (p1[1] - p0[1]) * (p2[0] - p0[0])
        t0, t1, t2 = temperature[tri]
        grad[e, 0] = ((p1[1] - p2[1]) * t0
                      + (p2[1] - p0[1]) * t1
                      + (p0[1] - p1[1]) * t2) / area2
        grad[e, 1] = ((p2[0] - p1[0]) * t0
                      + (p0[0] - p2[0]) * t1
                      + (p1[0] - p0[0]) * t2) / area2
    return grad


def element_areas(V, E):
    """Area of every background triangle."""
    p0 = V[E[:, 0]]
    p1 = V[E[:, 1]]
    p2 = V[E[:, 2]]
    return 0.5 * np.abs((p1[:, 0] - p0[:, 0]) * (p2[:, 1] - p0[:, 1])
                        - (p1[:, 1] - p0[:, 1]) * (p2[:, 0] - p0[:, 0]))


def recovered_gradient(V, E, temperature, side_elements):
    """Area-weighted nodal patch recovery restricted to one material side.

    Parameters
    ----------
    V, E : ndarray
        Mesh vertices and triangles.
    temperature : ndarray
        Nodal temperature.
    side_elements : ndarray of int
        Indices of the triangles that belong to the requested material side.

    Returns
    -------
    grad_nodes : ndarray, shape (nv, 2)
        Recovered gradient at every node.  Nodes with no element on the
        requested side are set to zero; use :func:`side_flux` only at probes
        that have a non-empty patch.
    """
    nv = V.shape[0]
    grad_elem = element_gradients(V, E, temperature)
    areas = element_areas(V, E)
    accum = np.zeros((nv, 2))
    weight = np.zeros(nv)
    for e in side_elements:
        tri = E[e]
        accum[tri] += areas[e] * grad_elem[e]
        weight[tri] += areas[e]
    valid = weight > 0.0
    grad_nodes = np.zeros((nv, 2))
    grad_nodes[valid] = accum[valid] / weight[valid, None]
    return grad_nodes


def _evaluate_on_side(V, grad_nodes, side_nodes, points):
    """Evaluate recovered nodal data at interface probes.

    Probes sit on the material interface, where a generic background-triangle
    interpolation would mix gradients from both sides.  Instead the value is
    taken from the closest node that belongs to the requested side's patch, so
    the one-sided recovered field is never contaminated by the other material.
    """
    points = np.atleast_2d(points)
    side_nodes = np.asarray(side_nodes)
    patch_points = V[side_nodes]
    out = np.zeros((points.shape[0], grad_nodes.shape[1]))
    for i, probe in enumerate(points):
        nearest = side_nodes[np.argmin(np.sum((patch_points - probe) ** 2,
                                               axis=1))]
        out[i] = grad_nodes[nearest]
    return out


def side_flux(problem, temperature, probes, side):
    """One-sided normal heat flux at interface probe points.

    Parameters
    ----------
    problem : :class:`InterfaceProblem`
        Problem carrying the mesh and level sets.
    temperature : ndarray
        Solved nodal temperature.
    probes : ndarray, shape (nprobe, 2)
        Points lying on the material interface.
    side : {"host", "band"}
        Material side whose recovered gradient is evaluated.

    Returns
    -------
    normal : ndarray, shape (nprobe, 2)
        Outward unit normal of the band at each probe.
    flux : ndarray, shape (nprobe,)
        Normal component of ``-K grad T`` on the requested side, signed along
        the band outward normal.
    """
    V, E = problem.V, problem.E
    inside_elem = _classify_elements(problem)
    if side == "band":
        side_elements = np.flatnonzero(inside_elem)
        K = problem.K_band
    elif side == "host":
        side_elements = np.flatnonzero(~inside_elem)
        K = problem.K_host
    else:
        raise ValueError('side must be "host" or "band"')

    grad_nodes = recovered_gradient(V, E, temperature, side_elements)
    # Restrict eligible sample nodes to the requested geometric side so an
    # interface probe cannot borrow the other material's recovered gradient.
    side_nodes = np.unique(E[side_elements])
    level = problem.level_sets[0]
    node_level = level(V[side_nodes])
    if side == "band":
        eligible = side_nodes[node_level <= 1e-12]
    else:
        eligible = side_nodes[node_level >= -1e-12]
    grad_at = _evaluate_on_side(V, grad_nodes, eligible, probes)
    normal = interface_normal(problem, probes)
    flux = -np.sum(normal * (grad_at @ K.T), axis=1)
    return normal, flux


def interface_normal(problem, points):
    """Outward unit normal of the first band level set at ``points``."""
    points = np.atleast_2d(points).astype(float)
    eps = 1e-7 * np.maximum(1.0, np.abs(points).max(axis=1))
    normals = np.zeros_like(points)
    level = problem.level_sets[0]
    for d in range(2):
        step = np.zeros_like(points)
        step[:, d] = np.maximum(eps, 1e-8)
        normals[:, d] = (level(points + step) - level(points - step)) \
            / (2.0 * step[:, d])
    norms = np.linalg.norm(normals, axis=1, keepdims=True)
    norms[norms == 0.0] = 1.0
    return normals / norms


def _classify_elements(problem):
    """Mark each background triangle whose centroid lies inside the band."""
    centroids = problem.V[problem.E].mean(axis=1)
    inside = np.ones(problem.E.shape[0], dtype=bool)
    for level in problem.level_sets:
        inside &= level(centroids) <= 0.0
    return inside


def net_normal_flux(problem, temperature, probes, side):
    """Integrated normal flux over an interface sampled by ``probes``.

    Probes are assumed ordered along the interface; the trapezoid rule is
    applied to the arc-length spacing.
    """
    normal, flux = side_flux(problem, temperature, probes, side)
    probes = np.atleast_2d(probes)
    arc = np.linalg.norm(np.diff(probes, axis=0), axis=1)
    weights = np.zeros(probes.shape[0])
    weights[0] = 0.5 * arc[0]
    weights[-1] = 0.5 * arc[-1]
    weights[1:-1] = 0.5 * (arc[:-1] + arc[1:])
    return float(np.sum(weights * flux))
