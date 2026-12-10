"""Top-level entry point for the mask-aware coverage sampling line.

The canonical implementation lives in
:mod:`pyrtl.rtllib.coverage_sampler`.  This module keeps a short import path
available for standalone scripts and task harnesses.
"""

from pyrtl.rtllib.coverage_sampler import (
    READ_CONSUMED,
    READ_NEVER_OBSERVED,
    READ_PENDING,
    CoverageSamplerModel,
    CoverageSamplerOutputs,
    CoverageSamplerPorts,
    build_coverage_sampler,
    write_verilog,
)

__all__ = [
    "READ_CONSUMED",
    "READ_NEVER_OBSERVED",
    "READ_PENDING",
    "CoverageSamplerModel",
    "CoverageSamplerOutputs",
    "CoverageSamplerPorts",
    "build_coverage_sampler",
    "write_verilog",
]
