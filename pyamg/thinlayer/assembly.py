"""P1 diffusion assembly with cut-element treatment of material interfaces.

The conductivity field is described by a set of signed level sets.  Every
background triangle is clipped against the material half-spaces and the
piecewise-constant conductivity is integrated exactly on the convex polygons
that result.  No new degrees of freedom are introduced: the cut only
partitions the integration domain, so the discrete temperature stays a single
globally continuous P1 function while the coefficient jump is preserved.
"""

import numpy as np
from scipy import sparse


def _clip_polygon(polygon, level_values):
    """Clip a convex polygon against the half-plane ``level <= 0``.

    Sutherland-Hodgman clipping using already-evaluated level-set values at
    each vertex.
    """
    out = []
    n = len(polygon)
    for i in range(n):
        a = polygon[i]
        b = polygon[(i + 1) % n]
        sa = level_values[i]
        sb = level_values[(i + 1) % n]
        a_in = sa <= 1e-300
        b_in = sb <= 1e-300
        if a_in:
            if not out or np.linalg.norm(out[-1] - a) > 1e-12:
                out.append(a)
        if a_in != b_in:
            t = sa / (sa - sb)
            point = a + t * (b - a)
            if not out or np.linalg.norm(out[-1] - point) > 1e-12:
                out.append(point)
    # Drop a duplicated closing vertex so the polygon stays simple.
    if len(out) > 1 and np.linalg.norm(out[0] - out[-1]) <= 1e-12:
        out.pop()
    return out


def _triangulate_convex(polygon):
    """Fan triangulation of a convex polygon into local vertex index lists."""
    if len(polygon) < 3:
        return []
    anchor = polygon[0]
    return [[anchor, polygon[i], polygon[i + 1]]
            for i in range(1, len(polygon) - 1)]


def _region_pieces(vertices, level_sets, region_signs):
    """Return integration polygons for one material region.

    Parameters
    ----------
    vertices : list of ndarray
        Background triangle vertices.
    level_sets : sequence of callable
        Signed level-set functions.
    region_signs : sequence of int
        For each level set, ``-1`` keeps ``level <= 0`` and ``+1`` keeps
        ``level >= 0``.
    """
    # region_signs[k] is +1 to keep level_k <= 0 (band side) and -1 to keep
    # level_k >= 0 (host side).  Multiplying by -1 for the host reuses the
    # single "keep value <= 0" clipping primitive.
    polygon = list(vertices)
    for level, sign in zip(level_sets, region_signs):
        if len(polygon) < 3:
            return []
        vals = [sign * float(level(np.atleast_2d(p))[0]) for p in polygon]
        polygon = _clip_polygon(polygon, vals)
    return polygon


def _p1_stiffness(coords, K):
    """Exact P1 element diffusion matrix for one physical triangle."""
    p0, p1, p2 = coords
    area2 = (p1[0] - p0[0]) * (p2[1] - p0[1]) \
        - (p1[1] - p0[1]) * (p2[0] - p0[0])
    if abs(area2) < 1e-300:
        return None, 0.0
    # Rows of B are the gradients of the three nodal basis functions.
    grad = np.empty((3, 2))
    grad[0] = np.array([p1[1] - p2[1], p2[0] - p1[0]]) / area2
    grad[1] = np.array([p2[1] - p0[1], p0[0] - p2[0]]) / area2
    grad[2] = np.array([p0[1] - p1[1], p1[0] - p0[0]]) / area2
    area = 0.5 * abs(area2)
    ke = area * (grad @ K @ grad.T)
    return ke, area


def _background_gradients(vertices):
    """Constant P1 basis gradients on a background triangle.

    The cut sub-polygons introduce no new degrees of freedom, so the basis
    functions remain the three affine functions defined by the background
    triangle's vertices.  Their gradients are therefore constant over every
    integration sub-polygon of that triangle.
    """
    p0, p1, p2 = vertices
    area2 = (p1[0] - p0[0]) * (p2[1] - p0[1]) \
        - (p1[1] - p0[1]) * (p2[0] - p0[0])
    grad = np.empty((3, 2))
    grad[0] = np.array([p1[1] - p2[1], p2[0] - p1[0]]) / area2
    grad[1] = np.array([p2[1] - p0[1], p0[0] - p2[0]]) / area2
    grad[2] = np.array([p0[1] - p1[1], p1[0] - p0[0]]) / area2
    return grad, area2


def _polygon_area(polygon):
    """Area of a convex polygon via its fan triangulation."""
    total = 0.0
    for sub in _triangulate_convex(polygon):
        coords = np.asarray(sub)
        total += 0.5 * abs(
            (coords[1, 0] - coords[0, 0])
            * (coords[2, 1] - coords[0, 1])
            - (coords[1, 1] - coords[0, 1])
            * (coords[2, 0] - coords[0, 0]))
    return total


class InterfaceProblem:
    """Description of a piecewise-anisotropic thin-layer diffusion problem.

    Parameters
    ----------
    V : ndarray, shape (nv, 2)
        Mesh vertices.
    E : ndarray, shape (ntri, 3)
        Background triangle connectivity.
    level_sets : sequence of callable
        Signed level sets defining the thin band.  The band material applies
        where every level set is non-positive; otherwise the host material is
        used.
    K_host : ndarray, shape (2, 2)
        Conductivity tensor outside the band.
    K_band : ndarray, shape (2, 2)
        Conductivity tensor inside the band.
    source : callable, optional
        Right-hand side density ``f(x)``.
    """

    def __init__(self, V, E, level_sets, K_host, K_band, source=None):
        self.V = np.ascontiguousarray(V, dtype=float)
        self.E = np.ascontiguousarray(E, dtype=np.int64)
        self.level_sets = list(level_sets)
        self.K_host = np.asarray(K_host, dtype=float)
        self.K_band = np.asarray(K_band, dtype=float)
        self.source = source
        # Optional per-element material tags from a conforming cut mesh.
        # When present, assembly uses them directly instead of re-clipping.
        self.element_tags = None

    def region_tensors(self):
        """Conductivity tensor for each (level-set) sign combination."""
        nset = len(self.level_sets)
        tensors = {}
        for code in range(2 ** nset):
            signs = [(1 if (code >> k) & 1 == 0 else -1)
                     for k in range(nset)]
            inside = all(s == 1 for s in signs)
            tensors[tuple(signs)] = self.K_band if inside else self.K_host
        return tensors


def assemble_p1(problem):
    """Assemble the global P1 diffusion matrix by cut-element integration.

    Returns a CSR matrix whose entries accumulate the exact integral of
    ``grad phi_i K grad phi_j`` over every material region.  Storage scales
    linearly with the number of background elements.
    """
    V, E = problem.V, problem.E
    if getattr(problem, "element_tags", None) is not None:
        return _assemble_tagged(problem)
    tensors = problem.region_tensors()
    nset = len(problem.level_sets)
    ndof = V.shape[0]

    rows = []
    cols = []
    vals = []
    for tri in E:
        verts = [V[tri[a]] for a in range(3)]
        grad, _ = _background_gradients(verts)
        for code in range(2 ** nset):
            signs = [(1 if (code >> k) & 1 == 0 else -1)
                     for k in range(nset)]
            polygon = _region_pieces(verts, problem.level_sets, signs)
            if len(polygon) < 3:
                continue
            K = tensors[tuple(signs)]
            area = _polygon_area(polygon)
            ke = area * (grad @ K @ grad.T)
            for a in range(3):
                for b in range(3):
                    rows.append(tri[a])
                    cols.append(tri[b])
                    vals.append(ke[a, b])
    A = sparse.coo_matrix((vals, (rows, cols)),
                          shape=(ndof, ndof)).tocsr()
    return A


def _assemble_tagged(problem):
    """Standard P1 assembly on a conforming, material-tagged triangulation."""
    V, E, tags = problem.V, problem.E, problem.element_tags
    ndof = V.shape[0]
    rows, cols, vals = [], [], []
    for e, tri in enumerate(E):
        K = problem.K_band if tags[e] == 1 else problem.K_host
        ke, _ = _p1_stiffness([V[tri[0]], V[tri[1]], V[tri[2]]], K)
        for a in range(3):
            for b in range(3):
                rows.append(tri[a])
                cols.append(tri[b])
                vals.append(ke[a, b])
    return sparse.coo_matrix((vals, (rows, cols)),
                             shape=(ndof, ndof)).tocsr()


def cut_subtriangles(problem):
    """Enumerate every integration sub-triangle produced by the cuts.

    This is the geometry boundary shared with the native C++ assembler: all
    level-set clipping stays in Python, while the element-matrix evaluation
    and global accumulation can be delegated to C++ on plain numeric arrays.

    Returns
    -------
    nodes : ndarray, shape (nsub, 3), dtype int
        Global node indices of each sub-triangle (reusing background nodes).
    coords : ndarray, shape (nsub, 3, 2)
        Physical coordinates of the same sub-triangles.
    region : ndarray, shape (nsub,), dtype int
        ``1`` for band sub-triangles, ``0`` for host sub-triangles.
    """
    V, E = problem.V, problem.E
    nset = len(problem.level_sets)
    nodes, coords, region = [], [], []
    for tri in E:
        verts = [V[tri[a]] for a in range(3)]
        for code in range(2 ** nset):
            signs = [(1 if (code >> k) & 1 == 0 else -1)
                     for k in range(nset)]
            polygon = _region_pieces(verts, problem.level_sets, signs)
            if len(polygon) < 3:
                continue
            inside = all(s == 1 for s in signs)
            for sub in _triangulate_convex(polygon):
                nodes.append(tri)
                coords.append(np.asarray(sub, dtype=float))
                region.append(1 if inside else 0)
    return (np.asarray(nodes, dtype=np.int64),
            np.asarray(coords, dtype=float),
            np.asarray(region, dtype=np.int64))


def assemble_rhs(problem):
    """Assemble the load vector ``(f, phi_i)`` by exact sub-polygon integrals.

    The source is evaluated at the centroid of each integration sub-triangle
    (exact for a constant source; second-order accurate otherwise).
    """
    V, E = problem.V, problem.E
    nset = len(problem.level_sets)
    b = np.zeros(V.shape[0])
    if problem.source is None:
        return b
    for tri in E:
        verts = [V[tri[a]] for a in range(3)]
        for code in range(2 ** nset):
            signs = [(1 if (code >> k) & 1 == 0 else -1)
                     for k in range(nset)]
            polygon = _region_pieces(verts, problem.level_sets, signs)
            if len(polygon) < 3:
                continue
            for sub in _triangulate_convex(polygon):
                coords = np.asarray(sub)
                area2 = (coords[1, 0] - coords[0, 0]) * \
                        (coords[2, 1] - coords[0, 1]) \
                    - (coords[1, 1] - coords[0, 1]) * \
                        (coords[2, 0] - coords[0, 0])
                area = 0.5 * abs(area2)
                if area == 0.0:
                    continue
                centroid = coords.mean(axis=0)
                fval = float(problem.source(centroid))
                for a in range(3):
                    b[tri[a]] += fval * area / 3.0
    return b


def apply_dirichlet(A, b, node_ids, values):
    """Symmetric elimination of essential (Dirichlet) boundary conditions.

    The operation stays in sparse CSR storage and only touches the rows and
    columns of the constrained nodes, so the extra working memory scales with
    the number of non-zeros (never a copy of the full matrix).
    """
    A = A.tocsr(copy=True)
    node_ids = np.asarray(node_ids, dtype=np.int64)
    values = np.asarray(values, dtype=float)
    is_fixed = np.zeros(A.shape[0], dtype=bool)
    is_fixed[node_ids] = True
    fixed_value = np.zeros(A.shape[0])
    fixed_value[node_ids] = values

    # Move the known-temperature contribution to the right-hand side.
    A = A.tocoo()
    mask_fixed_row = is_fixed[A.row]
    free_cols = ~is_fixed[A.col]
    contribution = np.where(mask_fixed_row & free_cols,
                            A.data * fixed_value[A.row], 0.0)
    np.add.at(b, A.col, -contribution)

    # Zero off-diagonal entries touching constrained nodes, then set the
    # diagonal to one and prescribe the boundary value.
    diagonal = A.row == A.col
    keep = (~mask_fixed_row & ~is_fixed[A.col]) | diagonal
    A = sparse.coo_matrix((A.data[keep], (A.row[keep], A.col[keep])),
                          shape=A.shape).tocsr()
    A[node_ids, node_ids] = 1.0
    b[node_ids] = values
    A.eliminate_zeros()
    return A, b
