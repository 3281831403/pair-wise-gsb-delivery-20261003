"""Errors raised from this package."""


class InstallerError(Exception):
    """All exceptions raised from this package's code."""


class InvalidWheelSource(InstallerError):
    """When a wheel source violates a contract, or is not supported."""


class NonRelocatableLayoutError(InstallerError):
    """When the configured install layout cannot be expressed as relocatable.

    This is raised when files of a scheme live under a different filesystem
    anchor than the scheme the ``RECORD`` file is written to (on Windows, a
    different drive), and no explicit external anchor was provided for that
    scheme. Building a relative path across anchors would produce a value that
    looks valid but can never be resolved back to the real file, so the
    installation is refused before anything is written.
    """
