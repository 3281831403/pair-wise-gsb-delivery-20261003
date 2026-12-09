import os


__all__ = [
    "DEFAULT_GDB_TIMEOUT_SEC",
    "DEFAULT_TIME_TO_CHECK_FOR_ADDITIONAL_OUTPUT_SEC",
    "DEFAULT_INTERRUPT_TIMEOUT_SEC",
    "DEFAULT_READER_IDLE_TIMEOUT_SEC",
    "GdbTimeoutError",
    "USING_WINDOWS",
]


DEFAULT_GDB_TIMEOUT_SEC = 1
DEFAULT_TIME_TO_CHECK_FOR_ADDITIONAL_OUTPUT_SEC = 0.2
DEFAULT_INTERRUPT_TIMEOUT_SEC = 2
DEFAULT_READER_IDLE_TIMEOUT_SEC = 0.1
USING_WINDOWS = os.name == "nt"


class GdbTimeoutError(ValueError):
    """Raised when no response is recieved from gdb after the timeout has been triggered"""

    pass
