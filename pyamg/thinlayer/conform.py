"""Conforming cut-mesh generation.

A background triangle crossed by a material interface is split by inserting
the intersection points as real mesh nodes and re-triangulating the host and
band polygons.  Every resulting triangle carries a material tag and uses only
real degrees of freedom, so standard P1 assembly is exact for piecewise
linear manufactured solutions even when the interface runs obliquely (or
curves) through the background grid.
"""

import numpy as np


def _intersect(a, b, level):
    """Point where segment a-b crosses the zero level set."""
    sa = float(level(a[None, :])[0])
    sb = float(level(b[None, :])[0])
    t = sa / (sa - sb)
    return a + t * (b - a)


def _fan(polygon, tag):
    """Fan triangulation of a convex node-index polygon."""
    # Drop consecutive duplicate indices (vertices that lie exactly on the
    # interface produce zero-length intersections).
    dedup = []
    for idx in polygon:
        if not dedup or dedup[-1] != idx:
            dedup.append(idx)
    if len(dedup) > 1 and dedup[0] == dedup[-1]:
        dedup.pop()
    if len(dedup) < 3:
        return [], []
    anchor = dedup[0]
    tris, tags = [], []
    for k in range(1, len(dedup) - 1):
        tris.append((anchor, dedup[k], dedup[k + 1]))
        tags.append(tag)
    return tris, tags


def build_conforming_cut_mesh(V, E, level_sets):
    """Return a conforming triangulation with per-element material tags.

    Parameters
    ----------
    V : ndarray, shape (nv, 2)
        Background mesh vertices.
    E : ndarray, shape (ntri, 3)
        Background triangles.
    level_sets : sequence of callable
        Band level sets.  A point is inside the band when every level set is
        non-positive.  A single band with one level set is handled directly.

    Returns
    -------
    Vc : ndarray
        Vertices including inserted interface nodes.
    Ec : ndarray, shape (ntri_c, 3), dtype int
        Counter-clockwise triangles referencing ``Vc``.
    tags : ndarray, shape (ntri_c,), dtype int
        ``1`` for band triangles, ``0`` for host triangles.
    """
    if len(level_sets) != 1:
        raise NotImplementedError("conforming cut mesh supports one band")
    level = level_sets[0]

    vertices = [np.asarray(v, dtype=float) for v in V]
    vertex_index = {}
    for idx, point in enumerate(vertices):
        key = (round(float(point[0]), 10), round(float(point[1]), 10))
        vertex_index[key] = idx
    triangles = []
    tags = []

    def add_vertex(point):
        point = np.asarray(point, dtype=float)
        key = (round(float(point[0]), 10), round(float(point[1]), 10))
        if key in vertex_index:
            return vertex_index[key]
        vertices.append(np.asarray(point, dtype=float))
        idx = len(vertices) - 1
        vertex_index[key] = idx
        return idx

    for tri in E:
        pts = [V[tri[0]], V[tri[1]], V[tri[2]]]
        vals = [float(level(p[None, :])[0]) for p in pts]
        inside = [v <= 0.0 for v in vals]
        if all(inside):
            triangles.append(tuple(tri))
            tags.append(1)
            continue
        if not any(inside):
            triangles.append(tuple(tri))
            tags.append(0)
            continue

        # Straddling triangle: collect the two region polygons as ordered
        # chains of global node indices around the triangle boundary.
        band_chain = []
        host_chain = []
        for k in range(3):
            a, b = k, (k + 1) % 3
            node_a = int(tri[a])
            (band_chain if inside[a] else host_chain).append(node_a)
            if inside[a] != inside[b] and vals[a] != 0.0 and vals[b] != 0.0:
                xidx = add_vertex(_intersect(pts[a], pts[b], level))
                band_chain.append(xidx)
                host_chain.append(xidx)

        t_band, g_band = _fan(band_chain, 1)
        t_host, g_host = _fan(host_chain, 0)
        triangles.extend(t_band)
        tags.extend(g_band)
        triangles.extend(t_host)
        tags.extend(g_host)

    Vc = np.vstack(vertices)
    Ec = np.asarray(triangles, dtype=np.int64)
    tags = np.asarray(tags, dtype=np.int64)
    return Vc, Ec, tags
