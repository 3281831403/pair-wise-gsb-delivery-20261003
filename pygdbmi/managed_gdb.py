"""A thread-safe, event-driven GDB session with interruptible waits.

The lower level :class:`~pygdbmi.gdbcontroller.GdbController` exposes GDB's
output destructively: whichever call reads a record consumes it, so a stop
notification can be stolen by an unrelated query and there is no way to tell an
interrupt-driven stop apart from a natural one.

:class:`ManagedGdb` owns a single background thread that reads *all* GDB
output. Parsed records are fanned out to:

- command callers, matched by the MI token they were sent with;
- the latest-stop cache, fed by ``*stopped`` notifications;
- any :class:`StopWaiter` currently waiting on a run of the target.

The reader blocks on the GDB pipe when nothing is happening, so an idle
session does not spin a CPU core. Each ``*stopped`` notification is converted
into exactly one :class:`~pygdbmi.stop.StopPoint`, so the same stop can never
be reported twice.
"""

import logging
import queue
import select
import shutil
import signal
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Sequence

from pygdbmi import gdbmiparser
from pygdbmi.constants import (
    DEFAULT_GDB_TIMEOUT_SEC,
    DEFAULT_INTERRUPT_TIMEOUT_SEC,
    DEFAULT_READER_IDLE_TIMEOUT_SEC,
    USING_WINDOWS,
    GdbTimeoutError,
)
from pygdbmi.gdbcontroller import DEFAULT_GDB_LAUNCH_COMMAND
from pygdbmi.stop import StopAttribution, StopPoint, WaitOutcome

if USING_WINDOWS:
    import msvcrt


__all__ = ["ManagedGdb", "GdbProcessExitedError"]


logger = logging.getLogger(__name__)


class GdbProcessExitedError(OSError):
    """Raised when a command is sent but the GDB process no longer exists."""


# Reasons GDB itself reports when a stop was requested by the user.
_INTERRUPT_REASONS = frozenset(
    ["signal-received", "interrupted", "requested-interrupt"]
)
# Reasons that always originate from the program rather than the operator.
_NATURAL_REASONS = frozenset(
    [
        "breakpoint-hit",
        "watchpoint-trigger",
        "access-watchpoint-trigger",
        "read-watchpoint-trigger",
        "function-finished",
        "location-reached",
        "exited-normally",
        "exited",
        "exited-signalled",
    ]
)


class _PendingCommand:
    """A token-tagged MI command awaiting its result record."""

    def __init__(self, token: int) -> None:
        self.token = token
        self.event = threading.Event()
        self.records: List[Dict[str, Any]] = []
        self.error: Optional[BaseException] = None


class StopWaiter:
    """A consumer waiting for the target to stop.

    A waiter is bound to a generation: every resume of the target starts a new
    generation, so a waiter created for one run can never consume the stop of a
    later, rapid continue/interrupt cycle.
    """

    def __init__(self, generation: int, interrupt_sent: bool = False) -> None:
        self.generation = generation
        self.event = threading.Event()
        self.interrupt_sent = interrupt_sent
        self.stop: Optional[StopPoint] = None
        # The most recent *running notification seen while this waiter was
        # registered. It proves the target was actually running.
        self.saw_running = False
        # Whether the target was already running when the waiter was created.
        # This lets a waiter registered just after a resume still receive the
        # stop of that same run.
        self.registered_while_running = False
        # Number of stops already observed at registration time: any stop with
        # a strictly greater sequence belongs to this waiter's future.
        self.stop_sequence_at_registration = -1


class ManagedGdb:
    """Manage a GDB subprocess with non-destructive, thread-safe I/O.

    Args:
        command: argv used to spawn GDB. Defaults to a MI3 GDB on ``$PATH``.
        reader_idle_timeout_sec: Upper bound on how long the reader thread may
            stay inside one blocking wait before re-checking its shutdown
            flag. It does not cause polling while idle: the thread is blocked,
            not spinning.
    """

    def __init__(
        self,
        command: Optional[Sequence[str]] = None,
        reader_idle_timeout_sec: float = DEFAULT_READER_IDLE_TIMEOUT_SEC,
    ) -> None:
        if command is None:
            command = list(DEFAULT_GDB_LAUNCH_COMMAND)
        gdb_path = shutil.which(command[0])
        if gdb_path is None:
            raise ValueError(
                'gdb executable could not be resolved from "%s"' % command[0]
            )
        self.command: List[str] = list(command)

        popen_kwargs: Dict[str, Any] = dict(
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        # On Windows a new process group lets us deliver CTRL_BREAK to GDB
        # alone; GDB translates it into an interrupt of its target.
        if USING_WINDOWS:
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        self.gdb_process: Optional[subprocess.Popen] = subprocess.Popen(
            self.command, **popen_kwargs
        )
        assert self.gdb_process.stdin is not None
        assert self.gdb_process.stdout is not None
        self._init_io(
            self.gdb_process,
            self.gdb_process.stdin,
            self.gdb_process.stdout,
            reader_idle_timeout_sec,
        )

    def _init_io(
        self,
        process: Any,
        stdin: Any,
        stdout: Any,
        reader_idle_timeout_sec: float,
    ) -> None:
        """Wire up the event pump around already-open streams.

        Kept separate from ``__init__`` so tests can drive a deterministic fake
        GDB instead of spawning a real subprocess.
        """
        self.gdb_process = process
        self.reader_idle_timeout_sec = reader_idle_timeout_sec
        self._stdin = stdin
        self._stdout = stdout

        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._next_token = 1
        self._pending: Dict[int, _PendingCommand] = {}
        self._waiters: List[StopWaiter] = []
        self._stops: List[StopPoint] = []
        self._latest_stop: Optional[StopPoint] = None
        self._running = False
        self._generation = 0
        self._process_exited = False
        self._incomplete_output: Optional[bytes] = None
        self._shutdown = threading.Event()
        # On Windows real pipes are kept blocking and drained by a dedicated
        # raw-read thread into this queue. Non-blocking named-pipe reads were
        # found to drop bytes under load, corrupting token-matched responses.
        self._raw_queue: "queue.Queue[Optional[bytes]]" = queue.Queue()
        self._raw_reader_thread: Optional[threading.Thread] = None

        self._stdout_handle = None
        self._uses_blocking_raw_reader = False
        if USING_WINDOWS:
            # Injected fake streams (tests) have no real OS handle and use the
            # simple file-like read path.
            try:
                self._stdout_handle = msvcrt.get_osfhandle(self._stdout.fileno())
            except (OSError, ValueError):
                self._stdout_handle = None
            else:
                self._uses_blocking_raw_reader = True
                self._raw_reader_thread = threading.Thread(
                    target=self._blocking_raw_reader_loop,
                    name="pygdbmi-managed-gdb-raw-reader",
                    daemon=True,
                )
                self._raw_reader_thread.start()

        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name="pygdbmi-managed-gdb-reader",
            daemon=True,
        )
        self._reader_thread.start()

    @classmethod
    def _from_streams(
        cls,
        process: Any,
        stdin: Any,
        stdout: Any,
        reader_idle_timeout_sec: float = DEFAULT_READER_IDLE_TIMEOUT_SEC,
    ) -> "ManagedGdb":
        """Construct a session over caller-provided streams (used by tests)."""
        session = cls.__new__(cls)
        session.command = []
        session._init_io(
            process, stdin, stdout, reader_idle_timeout_sec
        )
        return session

    # ------------------------------------------------------------------
    # Process and pipe plumbing
    # ------------------------------------------------------------------
    def _blocking_raw_reader_loop(self) -> None:
        """Drain the blocking GDB pipe into ``_raw_queue``.

        Blocking reads on a dedicated thread are the only way found to read a
        Windows named pipe without dropping bytes. The thread parks inside the
        read when idle, so it consumes no CPU while GDB is silent.
        """
        while not self._shutdown.is_set():
            try:
                chunk = self._stdout.read(4096)
            except (OSError, ValueError):
                self._raw_queue.put(None)
                return
            if chunk == b"":
                self._raw_queue.put(None)
                return
            if chunk:
                self._raw_queue.put(chunk)

    def _read_raw_chunk(self) -> Optional[bytes]:
        """Block until GDB emits data, then return one raw chunk.

        Returns None when the GDB pipe has been closed.
        """
        if USING_WINDOWS:
            return self._read_raw_chunk_windows()
        return self._read_raw_chunk_unix()

    def _read_raw_chunk_windows(self) -> Optional[bytes]:
        if not self._uses_blocking_raw_reader:
            return self._read_fake_stream()
        try:
            return self._raw_queue.get(
                timeout=self.reader_idle_timeout_sec
            )
        except queue.Empty:
            return b""

    def _read_fake_stream(self) -> Optional[bytes]:
        """Read from an injected, blocking file-like stream (tests only)."""
        while not self._shutdown.is_set():
            try:
                chunk = self._stdout.read()
            except (OSError, ValueError):
                return None
            if chunk == b"":
                return None
            if chunk:
                return chunk
            self._shutdown.wait(self.reader_idle_timeout_sec)
        return None

    def _read_raw_chunk_unix(self) -> Optional[bytes]:
        while True:
            remaining = self.reader_idle_timeout_sec
            events, _, _ = select.select([self._stdout], [], [], remaining)
            if events:
                try:
                    chunk = self._stdout.read()
                except OSError:
                    chunk = b""
                if chunk == b"":
                    return None
                return chunk
            if self._shutdown.is_set():
                return None

    # ------------------------------------------------------------------
    # Reader thread
    # ------------------------------------------------------------------
    def _reader_loop(self) -> None:
        try:
            while not self._shutdown.is_set():
                chunk = self._read_raw_chunk()
                if chunk is None:
                    break
                if chunk:
                    for record in self._parse_chunk(chunk):
                        self._dispatch(record)
        finally:
            self._mark_process_exited()

    def _parse_chunk(self, raw_output: bytes) -> List[Dict[str, Any]]:
        if self._incomplete_output:
            raw_output = self._incomplete_output + raw_output
            self._incomplete_output = None
        if b"\n" not in raw_output:
            self._incomplete_output = raw_output
            return []
        if not raw_output.endswith(b"\n"):
            cut = raw_output.rindex(b"\n") + 1
            self._incomplete_output = raw_output[cut:]
            raw_output = raw_output[:cut]
        records: List[Dict[str, Any]] = []
        for line in raw_output.decode(errors="replace").split("\n"):
            if not line or gdbmiparser.response_is_finished(line):
                continue
            records.append(gdbmiparser.parse_response(line))
        return records

    def _dispatch(self, record: Dict[str, Any]) -> None:
        with self._condition:
            token = record.get("token")
            if token is not None and token in self._pending:
                pending = self._pending[token]
                pending.records.append(record)
                if record.get("type") == "result":
                    self._pending.pop(token, None)
                    pending.event.set()

            message = record.get("message")
            if record.get("type") == "notify" and message == "running":
                self._handle_running(record)
            elif record.get("type") == "notify" and message == "stopped":
                self._handle_stopped(record)
            self._condition.notify_all()

    def _handle_running(self, record: Dict[str, Any]) -> None:
        # A resume only starts a new run (generation) when the target was
        # previously stopped. GDB may emit *running while the target is already
        # considered running (per-thread notifications), which must not bump
        # the generation or orphan waiters registered for the current run.
        new_run = not self._running
        if new_run:
            self._generation += 1
        self._running = True
        for waiter in list(self._waiters):
            waiter.saw_running = True
            if new_run:
                # This waiter is now observing the run that just started, so
                # bind it to the new generation. A waiter from a previous run
                # has already timed out and been unregistered by this point.
                waiter.generation = self._generation

    def _handle_stopped(self, record: Dict[str, Any]) -> None:
        payload = record.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        stop = StopPoint(payload, record, len(self._stops))
        self._stops.append(stop)
        self._latest_stop = stop
        self._running = False
        # A stop satisfies a waiter when the stop is new for that waiter:
        #
        # - The stop sequence must be greater than the sequence at registration
        #   time, so a waiter created just after a resume still receives the
        #   stop of that same run, while a waiter created after the stop does
        #   not re-observe it.
        # - No new resume (generation bump) may have happened between the
        #   waiter's registration and this stop, otherwise the waiter belongs
        #   to an older run and must not consume the new run's signal.
        for waiter in list(self._waiters):
            if (
                waiter.stop is None
                and stop.sequence >= waiter.stop_sequence_at_registration
                and waiter.generation == self._generation
            ):
                waiter.stop = stop
                waiter.event.set()

    def _mark_process_exited(self) -> None:
        with self._condition:
            self._process_exited = True
            self._running = False
            for pending in self._pending.values():
                pending.error = GdbProcessExitedError("the GDB process exited")
                pending.event.set()
            for waiter in self._waiters:
                waiter.event.set()
            self._condition.notify_all()

    # ------------------------------------------------------------------
    # Public command API
    # ------------------------------------------------------------------
    @property
    def is_running(self) -> bool:
        """Whether GDB currently considers the target running."""
        with self._condition:
            return self._running

    @property
    def process_alive(self) -> bool:
        """Whether the GDB subprocess is still around."""
        return self.gdb_process.poll() is None

    @property
    def generation(self) -> int:
        """Monotonic counter incremented on every target resume."""
        with self._condition:
            return self._generation

    def send(
        self,
        mi_command: str,
        timeout_sec: float = DEFAULT_GDB_TIMEOUT_SEC,
    ) -> List[Dict[str, Any]]:
        """Send one MI command and return every record up to its result.

        Records are matched by MI token, so concurrent commands (for instance a
        breakpoint query while another thread waits for a stop) never steal
        each other's output. Stop notifications are cached regardless of which
        command was in flight.

        Raises:
            GdbTimeoutError: no result record arrived within ``timeout_sec``.
            GdbProcessExitedError: GDB exited before answering.
        """
        with self._condition:
            if self._process_exited or self.gdb_process.poll() is not None:
                raise GdbProcessExitedError("the GDB process exited")
            token = self._next_token
            self._next_token += 1
            pending = _PendingCommand(token)
            self._pending[token] = pending

        # GDB/MI prefixes the command with an optional numeric token. Keeping
        # the token directly before the command is valid for both MI commands
        # (``-exec-run``) and CLI commands (``run``).
        wire = ("%d%s" % (token, mi_command)).encode()
        if not wire.endswith(b"\n"):
            wire += b"\n"
        try:
            self._stdin.write(wire)
            self._stdin.flush()
        except (OSError, ValueError) as exc:
            with self._condition:
                self._pending.pop(token, None)
            raise GdbProcessExitedError(str(exc)) from exc

        if not pending.event.wait(timeout_sec):
            with self._condition:
                self._pending.pop(token, None)
            raise GdbTimeoutError(
                "No response to %r after %s seconds" % (mi_command, timeout_sec)
            )
        if pending.error is not None:
            raise pending.error
        return list(pending.records)

    def get_stop(self) -> Optional[StopPoint]:
        """Return the most recent stop without consuming or creating one.

        Calling this any number of times while the target is stopped returns
        the same object. It is the entry point operators use to learn which
        thread (and file/line) they should inspect after a wait.
        """
        with self._condition:
            return self._latest_stop

    def current_state(self) -> Dict[str, Any]:
        """Return a snapshot of the target's state from cached MI events.

        Unlike :meth:`send`, this never talks to GDB, so it returns instantly
        even while the target is running (a remote GDB blocks ordinary MI
        commands in that state). It is the safe call to make immediately after
        a timed-out wait.
        """
        with self._condition:
            latest = self._latest_stop
            return {
                "running": self._running,
                "generation": self._generation,
                "process_alive": self._process_exited is False,
                "stop": latest,
                "reason": latest.reason if latest is not None else None,
                "thread_id": latest.thread_id if latest is not None else None,
                "frame": latest.frame if latest is not None else None,
            }

    def get_stop_by_sequence(self, sequence: int) -> Optional[StopPoint]:
        """Fetch a previously observed stop by its 0-based sequence number."""
        with self._condition:
            if 0 <= sequence < len(self._stops):
                return self._stops[sequence]
            return None

    @property
    def all_stops(self) -> List[StopPoint]:
        """Every distinct stop observed since the session started."""
        with self._condition:
            return list(self._stops)

    # ------------------------------------------------------------------
    # Interrupt and wait
    # ------------------------------------------------------------------
    def interrupt(self, timeout_sec: float = DEFAULT_INTERRUPT_TIMEOUT_SEC) -> bool:
        """Ask GDB to stop a running target.

        Returns True if an interrupt was delivered, False if the target was
        already stopped (nothing to interrupt). The method does not wait for
        the resulting stop; pair it with :meth:`wait_for_stop`, or use
        :meth:`interrupt_and_wait`.
        """
        with self._condition:
            if not self._running:
                return False
        self._deliver_interrupt(timeout_sec)
        return True

    def _deliver_interrupt(self, timeout_sec: float) -> None:
        if USING_WINDOWS:
            # -exec-interrupt is unreliable for some Windows targets, and a
            # CTRL_BREAK delivered to GDB's own process group makes GDB stop
            # its inferior without touching this Python process.
            assert self.gdb_process is not None
            self.gdb_process.send_signal(signal.CTRL_BREAK_EVENT)
            return
        try:
            self.send("-exec-interrupt", timeout_sec=timeout_sec)
        except GdbTimeoutError:
            # Fall back to a POSIX signal to GDB itself.
            assert self.gdb_process is not None
            self.gdb_process.send_signal(signal.SIGINT)

    def _register_waiter(
        self, accept_current_stop: bool
    ) -> StopWaiter:
        with self._condition:
            waiter = StopWaiter(self._generation)
            waiter.registered_while_running = self._running
            # Count of stops already observed. A stop is new for this waiter
            # only when it is appended after registration, i.e. its index in
            # the stop list is >= this count.
            waiter.stop_sequence_at_registration = len(self._stops)
            # Only an interrupt-style wait may adopt a stop that already
            # happened, because its job is "make sure the target is stopped and
            # tell me where". A plain observation wait must not re-report an
            # old stop; it waits for a stop of a new run instead.
            if (
                accept_current_stop
                and not self._running
                and self._latest_stop is not None
            ):
                waiter.stop = self._latest_stop
            self._waiters.append(waiter)
            return waiter

    def _unregister_waiter(self, waiter: StopWaiter) -> None:
        with self._condition:
            if waiter in self._waiters:
                self._waiters.remove(waiter)

    def wait_for_stop(
        self,
        timeout_sec: float,
        interrupt: bool = False,
    ) -> WaitOutcome:
        """Wait for the target to stop, optionally interrupting it first.

        Args:
            timeout_sec: Caller's total time budget. On expiry control is
                returned immediately and the session stays queryable.
            interrupt: When True, interrupt the target if it is still running
                when the wait begins. When False, simply observe a natural
                stop (breakpoint, exit, ...).

        Returns:
            A :class:`WaitOutcome`. Its attribution distinguishes a natural
            stop, a confirmed interrupt stop and an unresolvable race.
        """
        start = time.monotonic()
        # Register the observer first so no stop can slip through in the window
        # between deciding to interrupt and starting to wait. An interrupt-style
        # wait is also allowed to adopt a stop that already happened.
        waiter = self._register_waiter(accept_current_stop=interrupt)
        try:
            interrupt_sent = False
            if interrupt and waiter.stop is None:
                with self._condition:
                    target_running = self._running
                if target_running:
                    # Re-check under the lock: a stop landing here means there
                    # is nothing left to interrupt.
                    with self._condition:
                        still_running = self._running
                    if still_running:
                        interrupt_budget = timeout_sec - (
                            time.monotonic() - start
                        )
                        self._deliver_interrupt(
                            max(
                                interrupt_budget,
                                DEFAULT_INTERRUPT_TIMEOUT_SEC,
                            )
                        )
                        interrupt_sent = True
                        waiter.interrupt_sent = True
                        waiter.saw_running = True
            # A stop already present when called (e.g. a natural breakpoint hit
            # moments before the interrupt) is handed over, not re-reported.
            if waiter.stop is not None:
                return self._build_outcome(waiter, False, interrupt_sent)

            deadline = start + timeout_sec
            while True:
                with self._condition:
                    if waiter.stop is not None:
                        return self._build_outcome(waiter, False, interrupt_sent)
                    if self._process_exited:
                        return WaitOutcome(True, None, None, interrupt_sent)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return WaitOutcome(True, None, None, interrupt_sent)
                    self._condition.wait(remaining)
        finally:
            self._unregister_waiter(waiter)

    def interrupt_and_wait(
        self, timeout_sec: float = DEFAULT_INTERRUPT_TIMEOUT_SEC
    ) -> WaitOutcome:
        """Interrupt a running target and wait for the resulting stop.

        If the target already stopped naturally before the interrupt could be
        delivered, that stop is reported with its natural (or uncertain)
        attribution rather than being mislabelled or re-reported.
        """
        return self.wait_for_stop(timeout_sec, interrupt=True)

    def resume_and_wait(
        self,
        timeout_sec: float = DEFAULT_GDB_TIMEOUT_SEC,
        resume_command: str = "-exec-continue",
    ) -> WaitOutcome:
        """Resume the target and wait for its next stop.

        The observer is registered *before* the resume command is sent, which
        guarantees the resulting stop is observed even when GDB reports it in
        the same output batch as the resume acknowledgement. This is the
        recommended way to run to a breakpoint deterministically.
        """
        start = time.monotonic()
        waiter = self._register_waiter(accept_current_stop=False)
        try:
            self.send(resume_command, timeout_sec=timeout_sec)
            deadline = start + timeout_sec
            while True:
                with self._condition:
                    if waiter.stop is not None:
                        return self._build_outcome(waiter, False, False)
                    if self._process_exited:
                        return WaitOutcome(True, None, None, False)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return WaitOutcome(True, None, None, False)
                    self._condition.wait(remaining)
        finally:
            self._unregister_waiter(waiter)

    def _build_outcome(
        self,
        waiter: StopWaiter,
        timed_out: bool,
        interrupt_sent: bool,
    ) -> WaitOutcome:
        stop = waiter.stop
        if stop is None:
            return WaitOutcome(timed_out, None, None, interrupt_sent)
        attribution = self._attribute(waiter, stop)
        return WaitOutcome(False, attribution, stop, interrupt_sent)

    def _attribute(
        self, waiter: StopWaiter, stop: StopPoint
    ) -> StopAttribution:
        reason = stop.reason
        # Program-originated reasons are never caused by an interrupt.
        if reason in _NATURAL_REASONS:
            return StopAttribution.NATURAL
        if not waiter.interrupt_sent:
            # No interrupt was requested during this wait at all.
            return StopAttribution.NATURAL
        if reason in _INTERRUPT_REASONS:
            # An interrupt was sent and GDB credits the stop to a signal.
            if waiter.saw_running:
                return StopAttribution.INTERRUPT
            # The interrupt raced a stop we never observed a running state for:
            # the stream alone cannot order them.
            return StopAttribution.UNCERTAIN
        # An interrupt was sent but the reason is something GDB did not label
        # as an interrupt signal (remote targets often give generic reasons).
        return StopAttribution.UNCERTAIN

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def exit(self) -> None:
        """Terminate GDB and stop the background reader."""
        if self.gdb_process is None:
            return
        if self.gdb_process.poll() is None:
            try:
                self.gdb_process.terminate()
            except OSError:
                pass
        self._shutdown.set()
        if (
            self._raw_reader_thread is not None
            and self._raw_reader_thread.is_alive()
            and self._raw_reader_thread is not threading.current_thread()
        ):
            self._raw_reader_thread.join(timeout=2.0)
        if self._reader_thread.is_alive() and (
            self._reader_thread is not threading.current_thread()
        ):
            self._reader_thread.join(timeout=2.0)
        try:
            self.gdb_process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            self.gdb_process.kill()
            self.gdb_process.wait()
        self.gdb_process = None  # type: ignore
