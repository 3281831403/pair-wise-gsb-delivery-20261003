"""Manufactured verification cases with independently known solutions."""

from dataclasses import dataclass

import numpy as np

from .mesh import build_structured_mesh, material_tensors, rotate_points
from .assembly import InterfaceProblem
from .conform import build_conforming_cut_mesh


@dataclass
class Case:
    """Bundle of everything needed to run and judge a verification case."""

    problem: InterfaceProblem
    dirichlet_nodes: np.ndarray
    dirichlet_values: np.ndarray
    exact_temperature: object
    interface_probes: np.ndarray
    interface_normals: np.ndarray
    metadata: dict


def _boundary_nodes(V, tol=1e-12):
    """Indices of nodes lying on the rectangle boundary."""
    xmin, xmax = V[:, 0].min(), V[:, 0].max()
    ymin, ymax = V[:, 1].min(), V[:, 1].max()
    on = (np.isclose(V[:, 0], xmin, atol=tol)
          | np.isclose(V[:, 0], xmax, atol=tol)
          | np.isclose(V[:, 1], ymin, atol=tol)
          | np.isclose(V[:, 1], ymax, atol=tol))
    return np.flatnonzero(on)


def _conforming_problem(V, E, level_sets, K_host, K_band, source=None):
    """Build a problem on a conforming cut mesh with material tags."""
    Vc, Ec, tags = build_conforming_cut_mesh(V, E, level_sets)
    problem = InterfaceProblem(Vc, Ec, level_sets, K_host, K_band, source)
    problem.element_tags = tags
    return problem


def straight_layer_case(nx, ny=None, *, contrast=1e6, half_width=0.025,
                        theta=0.0, rotate_mesh=False, box=(0.0, 1.0,
                                                            0.0, 1.0)):
    """Straight narrow layer with an exact piecewise-linear temperature.

    The layer occupies ``|n . (x - c)| <= half_width`` where ``n`` is the
    band normal.  Inside it carries conductivity ``contrast`` times the host
    value along the band direction.  The manufactured field

        T(x) = T0 + g (n . (x - c))

    is linear, so ``-div(K grad T) = 0`` holds in every region and the normal
    flux ``-n.K.grad T`` is exactly conserved across both interfaces.  A P1
    discretization therefore reproduces the boundary quantities to solver
    precision on a conforming mesh, giving an analytic anchor for the flux
    reconstruction.

    Parameters
    ----------
    nx, ny : int
        Background mesh resolution.
    contrast : float
        Ratio of band to host conductivity.
    half_width : float
        Half thickness of the narrow layer.
    theta : float
        Orientation of the band.  ``theta = 0`` aligns the band with the
        vertical grid lines; a non-zero value produces a band that cuts
        obliquely through the mesh.
    rotate_mesh : bool
        When ``True`` rotate both the mesh and the material by ``theta`` (the
        rotated problem must reproduce the same physical solution).
    """
    if ny is None:
        ny = nx
    V, E = build_structured_mesh(nx, ny, box)
    boundary = _boundary_nodes(V)
    center = np.array([0.5 * (box[0] + box[1]),
                       0.5 * (box[2] + box[3])])
    Q = np.array([[np.cos(theta), -np.sin(theta)],
                  [np.sin(theta), np.cos(theta)]])
    normal = Q @ np.array([1.0, 0.0])
    tangent = Q @ np.array([0.0, 1.0])

    if rotate_mesh:
        # Rigidly rotate the mesh about the domain centre.  The level set and
        # conductivity are expressed in the co-rotated material frame, so the
        # whole configuration is a rigid transform of the unrotated problem.
        V = rotate_points(V, theta, center)

        def signed(points):
            points = np.atleast_2d(points)
            material = (points - center) @ Q.T
            return np.abs(material @ np.array([1.0, 0.0])) - half_width
    else:

        def signed(points):
            points = np.atleast_2d(points)
            d = (points - center) @ normal
            return np.abs(d) - half_width

    k_host = material_tensors(theta, 1.0, 1.0)
    k_band = material_tensors(theta, contrast, contrast)

    def normal_coordinate(points):
        """Signed coordinate along the band normal in the active frame."""
        points = np.atleast_2d(points)
        if rotate_mesh:
            material = (points - center) @ Q.T
            return material @ np.array([1.0, 0.0])
        return (points - center) @ normal

    # Flux-continuous piecewise-linear manufactured solution.  With a constant
    # normal heat flux q0, the temperature gradient in each region satisfies
    # q0 = -K_n dT/dn, so the high-conductivity band carries a gradient that is
    # smaller by the conductivity ratio (it is nearly isothermal) while the
    # normal flux -K grad T is identical on both sides of every interface.
    q0 = 1.0
    host_grad = q0 / float(k_host[0, 0])
    band_grad = q0 / float(k_band[0, 0])

    # Integrate T along the normal coordinate n = (x - c) . normal, enforcing
    # continuity at n = +/- edge.  Anchor T(0) = 0 inside the band.
    edge = half_width
    t_edge = band_grad * edge                       # T at n = +edge

    def exact_temperature(points):
        points = np.atleast_2d(points)
        ncoord = normal_coordinate(points)
        result = np.empty_like(ncoord)
        left = ncoord < -edge
        inside = np.abs(ncoord) <= edge
        right = ncoord > edge
        result[inside] = band_grad * ncoord[inside]
        # Continue from the band-edge values with the host gradient.
        result[left] = -t_edge + host_grad * (ncoord[left] + edge)
        result[right] = t_edge + host_grad * (ncoord[right] - edge)
        return result

    problem = _conforming_problem(V, E, [signed], k_host, k_band)

    nodes = boundary
    values = exact_temperature(V[nodes])

    # Probe both interfaces on a line across the domain's central span.
    span = np.linspace(-0.4, 0.4, 41)
    probes_plus = center[None, :] + half_width * normal[None, :] \
        + span[:, None] * tangent[None, :]
    probes_minus = center[None, :] - half_width * normal[None, :] \
        + span[:, None] * tangent[None, :]
    probes = np.vstack((probes_plus, probes_minus))

    exact_flux_host = -float(normal @ k_host @ (host_grad * normal))
    exact_flux_band = -float(normal @ k_band @ (band_grad * normal))
    metadata = {
        'case': 'straight',
        'theta': theta,
        'contrast': contrast,
        'half_width': half_width,
        'normal': normal,
        'tangent': tangent,
        'host_gradient': host_grad * normal,
        'band_gradient': band_grad * normal,
        'exact_flux_host': exact_flux_host,
        'exact_flux_band': exact_flux_band,
        'temperature_peak': float(np.max(np.abs(exact_temperature(V)))),
    }
    return Case(problem, nodes, values, exact_temperature, probes,
                np.tile(normal, (probes.shape[0], 1)), metadata)


def curved_layer_case(nx, ny=None, *, contrast=1e6, half_width=0.03,
                      amplitude=0.12, wave_number=2.0,
                      box=(0.0, 1.0, 0.0, 1.0)):
    """Wavy thin layer whose interface curves through a Cartesian mesh.

    The band centreline is ``x2 = 0.5 + amplitude sin(k pi x1)`` and the band
    is the set of points within ``half_width`` measured in the vertical
    direction.  No closed-form temperature is available, so the high-accuracy
    answer is produced independently by a direct solve of the same discrete
    system (see :func:`pyamg.thinlayer.solver.reference_solve`).
    """
    if ny is None:
        ny = nx
    V, E = build_structured_mesh(nx, ny, box)

    def centreline(x1):
        return 0.5 + amplitude * np.sin(wave_number * np.pi * x1)

    def signed(points):
        points = np.atleast_2d(points)
        return np.abs(points[:, 1] - centreline(points[:, 0])) \
            - half_width

    k_host = np.eye(2)
    k_band = contrast * np.eye(2)

    # Source-free problem with non-homogeneous Dirichlet data.  The high
    # conductivity band distorts the field and creates a measurable peak; the
    # direct solver provides the reference value of that peak.
    def boundary_data(points):
        points = np.atleast_2d(points)
        x1, x2 = points[:, 0], points[:, 1]
        return np.sin(np.pi * x1) * np.sinh(np.pi * x2) / np.sinh(np.pi)

    problem = _conforming_problem(V, E, [signed], k_host, k_band)
    nodes = _boundary_nodes(V)
    values = boundary_data(V[nodes])

    x1 = np.linspace(0.05, 0.95, 61)
    probes = np.column_stack((x1, centreline(x1) + half_width))
    normals = np.zeros_like(probes)
    eps = 1e-6
    dxdx = (centreline(x1 + eps) - centreline(x1 - eps)) / (2 * eps)
    normals[:, 0] = -dxdx
    normals[:, 1] = 1.0
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)

    metadata = {
        'case': 'curved',
        'contrast': contrast,
        'half_width': half_width,
        'amplitude': amplitude,
        'wave_number': wave_number,
    }
    return Case(problem, nodes, values, boundary_data, probes, normals,
                metadata)
