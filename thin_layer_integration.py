"""Top-level compatibility entry point for the thin-layer integrator."""

from ngsolve.thin_layer_integration import *
from ngsolve.thin_layer_integration import __all__ as __all__

from ngsolve.thin_layer_integration import (
    ElementRecord,
    FluxProbe,
    LayerGeometry,
    QuadraturePlan,
    QuadraturePlanCache,
    ThinLayer,
    ThinLayerIntegrator,
    ThinLayerResult,
    ThinLayerStudy,
    build_band_plan,
    build_partition_plan,
    clip_halfplane,
    clip_strip,
    evaluate_plan,
    integrate_layer,
    integrate_thin_layer,
    integrate_whole_mesh,
    mesh_signature,
    robust_integrate,
    split_polygon_line,
    triangulate_polygon,
)
