"""NGSolve-package compatibility entry point for thin-layer flux API."""

from .thin_layer_integration import *
from .thin_layer_integration import (
    FluxProbe,
    LayerFluxIntegrator,
    ThinLayer,
    ThinLayerStudy,
    integrate_layer,
    integrate_thin_layer_flux,
    measure_thin_layer_fluxes,
)
