__all__ = ["ActorDeadError", "RequestCancelled", "Timeout"]


class ActorDeadError(Exception):
    """Exception raised when trying to use a dead or unavailable actor."""


class RequestCancelled(Exception):  # noqa: N818
    """Exception raised when a request was cancelled before it was handled.

    A request can only be cancelled as long as the receiving actor has not
    started handling it. If the request is cancelled, the actor never sees the
    message, and reading the future returned by
    [`ask()`][pykka.ActorRef.ask] raises this exception.

    /// note | Version added: Pykka 4.6
    ///
    """


class Timeout(Exception):  # noqa: N818
    """Exception raised at future timeout."""
