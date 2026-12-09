"""Compatibility alias for :mod:`leanclient.sampling`."""

from . import sampling as _sampling
from .sampling import *  # noqa: F403

__all__ = _sampling.__all__
