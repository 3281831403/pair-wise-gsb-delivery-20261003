from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from enum import Enum
from pathlib import Path
from socket import socket
from types import FrameType

from uvicorn._ansi import style
from uvicorn.config import STARTUP_FAILURE, Config
from uvicorn.supervisors.multiprocess import Process

HANDLED_SIGNALS = (
    signal.SIGINT,  # Unix signal 2. Sent by Ctrl+C.
    signal.SIGTERM,  # Unix signal 15. Sent by `kill <pid>`.
)

logger = logging.getLogger("uvicorn.error")


class StartupStatus(str, Enum):
    """The startup phase of the child process currently supervised by the reloader.

    * `STARTING` - a new child process has been spawned and has not finished startup yet.
    * `READY` - the child process has finished startup and is serving.
    * `STARTUP_FAILED` - the child process exited before finishing startup, e.g. the
      config or the application failed to load.
    * `EXITED` - the child process exited after it had finished startup.

    `STARTUP_FAILED` and `EXITED` can carry the same exit code (a ready process may
    still exit with `STARTUP_FAILURE`); they are told apart by the phase the child
    was in when it exited.
    """

    STARTING = "starting"
    READY = "ready"
    STARTUP_FAILED = "startup_failed"
    EXITED = "exited"


class BaseReload:
    def __init__(
        self,
        config: Config,
        target: Callable[[list[socket] | None], None],
        sockets: list[socket],
    ) -> None:
        self.config = config
        self.target = target
        self.sockets = sockets
        self.should_exit = threading.Event()
        self.pid = os.getpid()
        self.is_restarting = False
        self.reloader_name: str | None = None
        self.process: Process | None = None

    def signal_handler(self, sig: int, frame: FrameType | None) -> None:  # pragma: full coverage
        """
        A signal handler that is registered with the parent process.
        """
        if sys.platform == "win32" and self.is_restarting:
            self.is_restarting = False
        else:
            self.should_exit.set()

    def run(self) -> None:
        self.startup()
        for changes in self:
            if changes:
                logger.warning(
                    "%s detected changes in %s. Reloading...",
                    self.reloader_name,
                    ", ".join(map(_display_path, changes)),
                )
                self.restart()

        self.shutdown()

    def pause(self) -> None:
        if self.should_exit.wait(self.config.reload_delay):
            raise StopIteration()

    def __iter__(self) -> Iterator[list[Path] | None]:
        return self

    def __next__(self) -> list[Path] | None:
        return self.should_restart()

    def startup(self) -> None:
        message = f"Started reloader process [{self.pid}] using {self.reloader_name}"
        color_message = "Started reloader process [{}] using {}".format(
            style(str(self.pid), fg="cyan", bold=True),
            style(str(self.reloader_name), fg="cyan", bold=True),
        )
        logger.info(message, extra={"color_message": color_message})

        for sig in HANDLED_SIGNALS:
            signal.signal(sig, self.signal_handler)

        self.process = self._spawn_process()

    def _spawn_process(self) -> Process:
        # The listening sockets are always the ones bound by this (parent) process;
        # they are handed down to every child generation unchanged.
        process = Process(self.config, self.sockets, target=self.target)
        process.start()
        # Track the child's startup in the background, so that `startup_status`
        # reflects the child even when the caller is not polling at the time.
        threading.Thread(target=self._track_startup, args=(process,), daemon=True).start()
        return process

    def _track_startup(self, process: Process) -> None:
        # Ping the child until it reports ready, it exits, or the reloader shuts
        # down. Readiness is latched on the `Process` itself, so a child that
        # exits afterwards is reported as `EXITED` rather than `STARTUP_FAILED`.
        while not self.should_exit.is_set() and process.process.is_alive():
            if process.is_ready(timeout=0.5):
                return
            time.sleep(0.1)
        if not self.should_exit.is_set() and not process.was_ready and process.exitcode == STARTUP_FAILURE:
            logger.error(f"Child process [{process.pid}] failed to start")

    def restart(self) -> None:
        assert self.process is not None
        if sys.platform == "win32":  # pragma: py-not-win32
            self.is_restarting = True
            assert self.process.pid is not None
            os.kill(self.process.pid, signal.CTRL_C_EVENT)

            # This is a workaround to ensure the Ctrl+C event is processed
            sys.stdout.write(" ")  # This has to be a non-empty string
            sys.stdout.flush()
        else:  # pragma: py-win32
            self.process.terminate()
        self.process.join()

        self.process = self._spawn_process()

    def shutdown(self) -> None:
        assert self.process is not None
        if sys.platform == "win32":
            self.should_exit.set()  # pragma: py-not-win32
        else:
            self.process.terminate()  # pragma: py-win32
        self.process.join()

        for sock in self.sockets:
            sock.close()

        message = f"Stopping reloader process [{str(self.pid)}]"
        color_message = "Stopping reloader process [{}]".format(style(str(self.pid), fg="cyan", bold=True))
        logger.info(message, extra={"color_message": color_message})

    @property
    def startup_status(self) -> StartupStatus:
        """The startup result of the child process the reloader is currently supervising.

        Each (re)start spawns a child with its own notification pipe, and the status
        only ever describes the current child: a late notification from a previous
        child cannot leak into the current one's result.
        """
        process = self.process
        if process is None:
            return StartupStatus.STARTING
        if process.exitcode is None:
            return StartupStatus.READY if process.was_ready else StartupStatus.STARTING
        return StartupStatus.EXITED if process.was_ready else StartupStatus.STARTUP_FAILED

    def should_restart(self) -> list[Path] | None:
        raise NotImplementedError("Reload strategies should override should_restart()")


def _display_path(path: Path) -> str:
    try:
        return f"'{path.relative_to(Path.cwd())}'"
    except ValueError:
        return f"'{path}'"
