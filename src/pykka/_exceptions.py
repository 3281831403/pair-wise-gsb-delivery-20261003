from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from pykka import ActorRef

__all__ = [
    "ActorDeadError",
    "ActorRegistryDependencyError",
    "Timeout",
]


class ActorDeadError(Exception):
    """Exception raised when trying to use a dead or unavailable actor."""


class ActorRegistryDependencyError(ValueError):
    """Exception raised when a dependency graph given to a shutdown is invalid.

    This is raised by [`ActorRegistry.stop_all()`][pykka.ActorRegistry.stop_all]
    when the optional consumer-to-dependee relations cannot be used to order the
    shutdown, and is always raised *before* any stop request is sent to any
    actor.

    The exception is a [`ValueError`][ValueError], and carries the details of
    the problems in the attributes below so that the caller can point at the
    exact actors and relations that need to be fixed.

    /// note | Version added: Pykka 4.6
    ///
    """

    unknown_members: tuple[Any, ...]
    """The relations' members that are not among the actors being stopped."""

    cycles: tuple[tuple[ActorRef[Any], ...], ...]
    """Dependency cycles, each given as the actors along the cycle.

    The cycle is closed by going from the last actor back to the first actor.
    """

    conflicts: tuple[tuple[ActorRef[Any], ActorRef[Any]], ...]
    """The relations that describe the same relationship in conflicting ways.

    Typically an actor that is described as depending on itself, or a consumer
    and a dependee that are described as depending on each other.
    """

    def __init__(
        self,
        message: str,
        *,
        unknown_members: Iterable[Any] = (),
        cycles: Iterable[Sequence[ActorRef[Any]]] = (),
        conflicts: Iterable[tuple[ActorRef[Any], ActorRef[Any]]] = (),
    ) -> None:
        super().__init__(message)
        self.unknown_members = tuple(unknown_members)
        self.cycles = tuple(tuple(cycle) for cycle in cycles)
        self.conflicts = tuple(conflicts)


class Timeout(Exception):  # noqa: N818
    """Exception raised at future timeout."""
