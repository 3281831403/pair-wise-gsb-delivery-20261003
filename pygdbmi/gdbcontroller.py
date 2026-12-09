"""This module defines the `GdbController` class
which runs gdb as a subprocess and can write to it and read from it to get
structured output.
"""

import logging
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional, Union

from pygdbmi.constants import (
    DEFAULT_GDB_TIMEOUT_SEC,
    DEFAULT_TIME_TO_CHECK_FOR_ADDITIONAL_OUTPUT_SEC,
    GdbTimeoutError,
)
from pygdbmi.IoManager import IoManager


__all__ = ["GdbController"]


DEFAULT_GDB_LAUNCH_COMMAND = ["gdb", "--nx", "--quiet", "--interpreter=mi3"]
logger = logging.getLogger(__name__)


class GdbController:
    def __init__(
        self,
        command: Optional[List[str]] = None,
        time_to_check_for_additional_output_sec: float = DEFAULT_TIME_TO_CHECK_FOR_ADDITIONAL_OUTPUT_SEC,
    ) -> None:
        """
        Run gdb as a subprocess. Send commands and receive structured output.
        Create new object, along with a gdb subprocess

        Args:
            command: Command to run in shell to spawn new gdb subprocess
            time_to_check_for_additional_output_sec: When parsing responses, wait this amout of time before exiting (exits before timeout is reached to save time). If <= 0, full timeout time is used.
        Returns:
            New GdbController object
        """

        if command is None:
            command = DEFAULT_GDB_LAUNCH_COMMAND

        if not any([("--interpreter=mi" in c) for c in command]):
            logger.warning(
                "Adding `--interpreter=mi3` (or similar) is recommended to get structured output. "
                + "See https://sourceware.org/gdb/onlinedocs/gdb/Mode-Options.html#Mode-Options."
            )
        self.abs_gdb_path = None  # abs path to gdb executable
        self.command: List[str] = command
        self.time_to_check_for_additional_output_sec = (
            time_to_check_for_additional_output_sec
        )
        self.gdb_process: Optional[subprocess.Popen] = None
        self._allow_overwrite_timeout_times = (
            self.time_to_check_for_additional_output_sec > 0
        )
        gdb_path = command[0]
        if not gdb_path:
            raise ValueError("a valid path to gdb must be specified")

        else:
            abs_gdb_path = shutil.which(gdb_path)
            if abs_gdb_path is None:
                raise ValueError(
                    'gdb executable could not be resolved from "%s"' % gdb_path
                )

            else:
                self.abs_gdb_path = abs_gdb_path

        self.spawn_new_gdb_subprocess()

    def spawn_new_gdb_subprocess(self) -> int:
        """Spawn a new gdb subprocess with the arguments supplied to the object
        during initialization. If gdb subprocess already exists, terminate it before
        spanwing a new one.
        Return int: gdb process id
        """
        if self.gdb_process:
            logger.debug(
                "Killing current gdb subprocess (pid %d)" % self.gdb_process.pid
            )
            self.exit()

        logger.debug(f'Launching gdb: {" ".join(self.command)}')

        # Use pipes to the standard streams
        self.gdb_process = subprocess.Popen(
            self.command,
            shell=False,
            stdout=subprocess.PIPE,
            stdin=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )

        assert self.gdb_process.stdin is not None
        assert self.gdb_process.stdout is not None
        self.io_manager = IoManager(
            self.gdb_process.stdin,
            self.gdb_process.stdout,
            self.gdb_process.stderr,
            self.time_to_check_for_additional_output_sec,
        )
        return self.gdb_process.pid

    def get_gdb_response(
        self,
        timeout_sec: float = DEFAULT_GDB_TIMEOUT_SEC,
        raise_error_on_timeout: bool = True,
    ) -> List[Dict]:
        """Get gdb response. See IoManager.get_gdb_response() for details"""
        return self.io_manager.get_gdb_response(timeout_sec, raise_error_on_timeout)

    def write(
        self,
        mi_cmd_to_write: Union[str, List[str]],
        timeout_sec: float = DEFAULT_GDB_TIMEOUT_SEC,
        raise_error_on_timeout: bool = True,
        read_response: bool = True,
    ) -> List[Dict]:
        """Write command to gdb. See IoManager.write() for details"""
        return self.io_manager.write(
            mi_cmd_to_write, timeout_sec, raise_error_on_timeout, read_response
        )

    def wait_for_stop(
        self,
        timeout_sec: float = DEFAULT_GDB_TIMEOUT_SEC,
        poll_timeout_sec: float = 1.0,
    ) -> Dict[str, Any]:
        """Continue the inferior and return the next MI ``stopped`` event.

        This is a small synchronous helper for scripts that drive breakpoints
        one stop at a time. It does not add breakpoints or change inferior
        state beyond issuing ``-exec-continue``.
        """
        responses = self.write("-exec-continue", timeout_sec=timeout_sec)
        deadline = time.monotonic() + timeout_sec

        while True:
            stopped = next(
                (
                    response
                    for response in responses
                    if response.get("type") == "notify"
                    and response.get("message") == "stopped"
                ),
                None,
            )
            if stopped is not None:
                return stopped

            remaining_sec = deadline - time.monotonic()
            if remaining_sec <= 0:
                raise GdbTimeoutError(
                    "GDB did not report a stopped inferior before timeout"
                )

            responses.extend(
                self.get_gdb_response(
                    timeout_sec=min(poll_timeout_sec, remaining_sec),
                    raise_error_on_timeout=False,
                )
            )

    def read_memory_bytes(
        self,
        address: int,
        size: int,
        timeout_sec: float = DEFAULT_GDB_TIMEOUT_SEC,
    ) -> bytes:
        """Read exactly ``size`` bytes from ``address`` at the current stop."""
        if size <= 0:
            raise ValueError("size must be positive")

        command = f"-data-read-memory-bytes 0x{address:x} {size}"
        responses = self.write(command, timeout_sec=timeout_sec)
        result = next(
            (
                response
                for response in responses
                if response.get("type") == "result"
                and response.get("message") == "done"
            ),
            None,
        )
        if result is None:
            error = next(
                (
                    response
                    for response in responses
                    if response.get("message") == "error"
                    or response.get("type") == "error"
                ),
                None,
            )
            error_payload = (error or {}).get("payload")
            error_message = (
                error_payload.get("msg")
                if isinstance(error_payload, dict)
                else error_payload
            )
            raise RuntimeError(
                f"Could not read {size} bytes at 0x{address:x}: "
                f"{error_message or 'no successful MI response'}"
            )

        memory_chunks = (result.get("payload") or {}).get("memory") or []
        data = b"".join(
            bytes.fromhex(chunk.get("contents", "")) for chunk in memory_chunks
        )
        if len(data) != size:
            raise RuntimeError(
                f"Requested {size} bytes at 0x{address:x}; received {len(data)}"
            )
        return data

    def exit(self) -> None:
        """Terminate gdb process"""
        if self.gdb_process:
            self.gdb_process.terminate()
            self.gdb_process.wait()
            self.gdb_process.communicate()
        self.gdb_process = None
        return None
