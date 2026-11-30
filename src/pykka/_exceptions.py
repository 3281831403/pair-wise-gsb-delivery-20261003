from __future__ import annotations

from typing import TYPE_CHECKING, Generic, TypeVar

if TYPE_CHECKING:
    from pykka._deadline import Deadline
    from pykka._future import Future

__all__ = ["ActorDeadError", "DeadlineExceeded", "Timeout"]

T = TypeVar("T")


class ActorDeadError(Exception):
    """Exception raised when trying to use a dead or unavailable actor."""


class Timeout(Exception):  # noqa: N818
    """Exception raised at future timeout."""


class DeadlineExceeded(Timeout, Generic[T]):
    """Exception raised when an absolute deadline is reached while collecting futures.

    It is a subclass of [`Timeout`][pykka.Timeout], so existing code catching
    `Timeout` keeps working, while callers that need to tell the end of a
    shared waiting budget apart from a future that itself failed with a
    [`Timeout`][pykka.Timeout] can catch this class specifically.

    Raising this exception ends only the current collection. The futures that
    had already yielded a value are exposed as
    [`results`][pykka.DeadlineExceeded.results], in the order the futures were
    passed in up to the point where the budget ran out, and the futures that
    were still incomplete are exposed as
    [`unfinished`][pykka.DeadlineExceeded.unfinished]. None of the underlying
    futures are cancelled or modified, so the original caller can keep reading
    them afterwards.

    /// note | Version added: Pykka 4.6
    ///
    """

    deadline: Deadline
    results: list[T]
    unfinished: list[Future[T]]

    def __init__(
        self,
        deadline: Deadline,
        results: list[T],
        unfinished: list[Future[T]],
    ) -> None:
        self.deadline = deadline
        self.results = results
        self.unfinished = unfinished
        super().__init__(
            f"deadline of {deadline.when} reached while waiting for "
            f"{len(unfinished)} future(s); {len(results)} result(s) collected"
        )
