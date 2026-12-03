"""
Cross-specification, implementation-agnostic JSON referencing.
"""

from referencing._core import Anchor, Registry, Resource, Specification
from referencing.diagnostics import (
    DiagnosticResolver,
    ResolutionStep,
    ResolutionTrace,
)

__all__ = [
    "Anchor",
    "DiagnosticResolver",
    "Registry",
    "ResolutionStep",
    "ResolutionTrace",
    "Resource",
    "Specification",
]
