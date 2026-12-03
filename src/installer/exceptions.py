"""Errors raised from this package."""

from __future__ import annotations


class InstallerError(Exception):
    """All exceptions raised from this package's code."""


class InvalidWheelSource(InstallerError):
    """When a wheel source violates a contract, or is not supported."""


class WheelInternalCollision(InstallerError):
    """When two members of a single wheel map to the same installed location.

    Unlike a collision with a file that already exists on the filesystem (which
    the caller may explicitly allow via ``overwrite_existing``), this always
    represents an ambiguous or invalid wheel: the two archive members cannot
    both occupy one destination.

    The exception reports every pair of colliding source members together with
    the location they would both be written to, so that no directory or file has
    to be created before the conflict is surfaced.
    """

    def __init__(self, collisions: list[tuple[str, str, str]]) -> None:
        self.collisions = collisions

        lines = [
            f"{source_a!r} and {source_b!r} would both be installed to {target!r}"
            for source_a, source_b, target in collisions
        ]
        super().__init__(
            "Wheel members resolve to overlapping installation locations:\n"
            + "\n".join(f"  - {line}" for line in lines)
        )
