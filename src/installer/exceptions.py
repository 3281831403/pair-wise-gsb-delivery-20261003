"""Errors raised from this package."""

from collections.abc import Iterable
from dataclasses import dataclass


class InstallerError(Exception):
    """All exceptions raised from this package's code."""


class InvalidWheelSource(InstallerError):
    """When a wheel source violates a contract, or is not supported."""


@dataclass(frozen=True)
class BytecodeCompilationFailure:
    """A requested bytecode cache that was not produced successfully."""

    source_path: str
    """Path of the source file, relative to its scheme."""

    optimization_level: int
    """Optimization level requested for the cache."""

    reason: str
    """Why the cache could not be produced."""


class BytecodeCompilationError(InstallerError, RuntimeError):
    """Raised when a strict installation cannot produce all its bytecode caches."""

    def __init__(self, failures: Iterable[BytecodeCompilationFailure]) -> None:
        self.diagnostics = tuple(failures)
        details = "; ".join(
            (
                f"{failure.source_path} at optimization level "
                f"{failure.optimization_level}: {failure.reason}"
            )
            for failure in self.diagnostics
        )
        super().__init__(
            "Bytecode compilation failed; installation was not finalized: "
            f"{details}"
        )
