"""Certified eight-bit sampling wrap reports.

The package separates the machine reading, carry status, and unbounded
natural-number total for addition of two eight-bit values.
"""

from .model import (
    ARCHIVE_LIMIT_BYTES,
    CASE_COUNT,
    MAX_VALUE,
    MODULUS,
    TIME_BUDGET_SECONDS,
    Observation,
    Region,
    observe,
    verify_observation_invariants,
)
from .runner import run_batch

__all__ = [
    "ARCHIVE_LIMIT_BYTES",
    "CASE_COUNT",
    "MAX_VALUE",
    "MODULUS",
    "TIME_BUDGET_SECONDS",
    "Observation",
    "Region",
    "observe",
    "run_batch",
    "verify_observation_invariants",
]

__version__ = "1.0.0"
