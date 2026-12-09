"""
Add, subtract, multiply, and fuse floating point numbers.

Several standard ``Float`` formats like :class:`Float16` and :class:`Float32` are
predefined. Users may also define custom floating point formats.

The main operators are :func:`add`, :func:`sub`, :func:`mult`, and :func:`fma`.
Separate arithmetic operators normally use one common ``Float`` format.  The fused
multiply-add and :func:`convert` accept mixed formats and an explicitly selected
result format.  ``add(mult(a, b), c)`` is recognized as a fused multiply-add.
"""

from .add_sub import add, sub
from .fma import FloatFMAStatus, convert, fma
from .multiplication import mult
from .types import BFloat16, Float16, Float32, Float64, RoundingMode
from .utils import get_default_rounding_mode, set_default_rounding_mode

__all__ = [
    "BFloat16",
    "Float16",
    "Float32",
    "Float64",
    "FloatFMAStatus",
    "RoundingMode",
    "add",
    "convert",
    "fma",
    "get_default_rounding_mode",
    "mult",
    "sub",
    "set_default_rounding_mode",
]
