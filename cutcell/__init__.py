"""Level-set cut-cell integration on small meshes.

The package separates an immutable *geometric state* (the mesh, the sampled
level set and every clipped polygon / interface segment) from the numerical
integration performed on top of it.  Surface and volume integration therefore
always consume the same geometry, and re-sampling the level set produces a
fresh state with fresh caches.
"""

from .geometry import (
    CellClass,
    CutCell,
    classify_cell,
    clip_polygon,
    cut_cell,
    polygon_area,
    unique_vertices,
)
from .levelset import (
    AnalyticLevelSet,
    P1LevelSet,
    P2LevelSet,
    AffineLevelSet,
    CircleLevelSet,
    PlaneLevelSet,
    unit_normal,
)
from .snapshot import GeometricState, CutReport
from .integrate import (
    CutIntegrator,
    gauss_legendre_segment,
    polygon_triangulate,
    abs_err,
    rel_err,
    assert_close,
)
from .mesh import structured_quad_mesh, single_quad

__all__ = [
    "CellClass",
    "CutCell",
    "classify_cell",
    "clip_polygon",
    "cut_cell",
    "polygon_area",
    "unique_vertices",
    "AnalyticLevelSet",
    "P1LevelSet",
    "P2LevelSet",
    "AffineLevelSet",
    "CircleLevelSet",
    "PlaneLevelSet",
    "unit_normal",
    "GeometricState",
    "CutReport",
    "CutIntegrator",
    "gauss_legendre_segment",
    "polygon_triangulate",
    "abs_err",
    "rel_err",
    "assert_close",
    "structured_quad_mesh",
    "single_quad",
]
