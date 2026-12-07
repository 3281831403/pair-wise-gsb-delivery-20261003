"""This module contains all custom exceptions in the `cloudpathlib` library. All exceptions
subclass the [`CloudPathException` base exception][cloudpathlib.exceptions.CloudPathException] to
facilitate catching any exception from this library.
"""


class CloudPathException(Exception):
    """Base exception for all cloudpathlib custom exceptions."""


class AnyPathTypeError(CloudPathException, TypeError):
    pass


class ClientMismatchError(CloudPathException, ValueError):
    pass


class CloudPathFileExistsError(CloudPathException, FileExistsError):
    pass


class CloudPathNotExistsError(CloudPathException):
    pass


class CloudPathFileNotFoundError(CloudPathException, FileNotFoundError):
    pass


class CloudPathIsADirectoryError(CloudPathException, IsADirectoryError):
    pass


class CloudPathNotADirectoryError(CloudPathException, NotADirectoryError):
    pass


class CloudPathNotImplementedError(CloudPathException, NotImplementedError):
    pass


class CloudPathStreamingError(CloudPathException, OSError):
    """A streaming read or write (`FileCacheMode.streaming`) could not be completed."""


class DirectoryNotEmptyError(CloudPathException):
    pass


class IncompleteImplementationError(CloudPathException, NotImplementedError):
    pass


class InvalidPrefixError(CloudPathException, ValueError):
    pass


class CloudPathLocalPathTraversalError(CloudPathException, ValueError):
    """Raised when a cloud object key contains ``..`` (parent-directory) segments that would map
    the cloud path to a local path outside its intended base directory — i.e. outside the local
    cache directory or the download destination. Blocked to prevent path traversal."""


class InvalidConfigurationException(CloudPathException, ValueError):
    pass


class MissingCredentialsError(CloudPathException):
    pass


class MissingDependenciesError(CloudPathException, ModuleNotFoundError):
    pass


class NoStatError(CloudPathException):
    """Used if stats cannot be retrieved; e.g., file does not exist
    or for some backends path is a directory (which doesn't have
    stats available).
    """


class OverwriteDirtyFileError(CloudPathException):
    pass


class OverwriteNewerCloudError(CloudPathException):
    pass


class OverwriteNewerLocalError(CloudPathException):
    pass


class InvalidGlobArgumentsError(CloudPathException):
    pass


class CloudPathPublishError(CloudPathException):
    """Raised when a grouped publish cannot be completed.

    The exception carries the :class:`~cloudpathlib.publish.PublishResult` that describes
    committed, pending, and rolled-back entries, plus the token needed to resume the same plan.
    """

    def __init__(self, message: str, *, result=None, plan=None) -> None:
        super().__init__(message)
        self.result = result
        self.plan = plan

    @property
    def rollback(self):
        return None if self.result is None else self.result.rollback

    @property
    def resume_token(self):
        return None if self.result is None else self.result.resume_token

    @property
    def committed(self):
        return () if self.result is None else self.result.committed

    @property
    def pending(self):
        return () if self.result is None else self.result.pending

    @property
    def state(self):
        return None if self.result is None else self.result.state

    def resume(self):
        """Resume the plan attached to this failure."""

        if self.result is None:
            raise CloudPathPublishError("This publish failure has no resumable result.")
        return self.result.resume()


class CloudPathPublishConflictError(CloudPathPublishError, FileExistsError):
    """Raised when a publish plan conflicts with, or is stale relative to, its destination."""

    def __init__(
        self,
        message: str,
        *,
        conflicts=(),
        changed=(),
        changed_sources=(),
        result=None,
        plan=None,
    ) -> None:
        super().__init__(message, result=result, plan=plan)
        self.conflicts = tuple(conflicts)
        self.changed = tuple(changed)
        self.changed_sources = tuple(changed_sources)

    @property
    def changed_paths(self):
        return tuple(entry.relative for entry in self.changed)

    @property
    def conflict_paths(self):
        return tuple(entry.relative for entry in self.conflicts)


class CloudPathPublishGuaranteeError(CloudPathPublishError, CloudPathNotImplementedError):
    """Raised before a publish if the backend cannot honor the requested guarantee."""

    def __init__(
        self,
        message: str,
        *,
        requested=None,
        supported=(),
        result=None,
        plan=None,
    ) -> None:
        super().__init__(message, result=result, plan=plan)
        self.requested = requested
        self.supported = tuple(supported)


PublishError = CloudPathPublishError
PublishConflictError = CloudPathPublishConflictError
PublishGuaranteeError = CloudPathPublishGuaranteeError
PublishGuaranteeUnavailableError = CloudPathPublishGuaranteeError
