"""High-accuracy anisotropic diffusion through thin, high-contrast layers.

This subpackage solves the steady-state boundary value problem

    -div(K grad T) = f           on a 2-D domain,

where the symmetric positive-definite conductivity tensor ``K`` varies
piecewise across one or more thin material layers.  The layer diffusivities
may differ by many orders of magnitude and the material orientation is
allowed to run obliquely (or curve) through a fixed background mesh.

Two discretizations share a single serial entry point:

* a conforming path for interfaces that follow grid edges, and
* a cut-element path for interfaces that cross the mesh, where each cut
  triangle is split against the material level set and integrated exactly on
  the resulting linear-geometry polygons.

The module deliberately keeps every large object in sparse/linear-sized
storage and exposes the same problem through an independent native C++
solver (see :mod:`pyamg.amg_core.thinlayer`) for cross-validation and an
AddressSanitizer-clean memory path.
"""

from .mesh import (build_structured_mesh, rotate_points, rotation_matrix,
                   material_tensors, band_regions)
from .assembly import (assemble_p1, assemble_rhs, apply_dirichlet,
                       InterfaceProblem)
from .flux import side_flux, net_normal_flux, recovered_gradient
from .solver import solve, reference_solve, Solution
from .cases import straight_layer_case, curved_layer_case

__all__ = [
    'build_structured_mesh', 'rotate_points', 'rotation_matrix',
    'material_tensors', 'band_regions',
    'assemble_p1', 'assemble_rhs', 'apply_dirichlet', 'InterfaceProblem',
    'side_flux', 'net_normal_flux', 'recovered_gradient',
    'solve', 'reference_solve', 'Solution',
    'straight_layer_case', 'curved_layer_case',
]
