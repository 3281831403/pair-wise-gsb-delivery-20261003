"""A deterministic, in-process fake of the GDB MI side of a session.

It replaces the GDB subprocess with byte streams the test controls, so the
interrupt/stop races can be exercised without relying on OS scheduling.
"""

import re
import threading
from typing import Any, Dict, List, Optional


class FakeStream:
    """A small bidirectional byte stream with a blocking reader and a writer."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._condition = threading.Condition()
        self._closed = False

    def write(self, data: bytes) -> int:
        with self._condition:
            if self._closed:
                raise ValueError("stream closed")
            self._buffer.extend(data)
            self._condition.notify_all()
            return len(data)

    def flush(self) -> None:
        return None

    def read(self, size: Optional[int] = None) -> bytes:
        with self._condition:
            while not self._buffer and not self._closed:
                self._condition.wait(timeout=0.05)
            if self._closed and not self._buffer:
                return b""
            if size is None:
                data = bytes(self._buffer)
                self._buffer.clear()
            else:
                data = bytes(self._buffer[:size])
                del self._buffer[:size]
            return data

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    def fileno(self) -> int:
        raise OSError("fake stream has no fileno")


class FakeProcess:
    """Mimics the small slice of subprocess.Popen ManagedGdb uses."""

    def __init__(self) -> None:
        self.stdin = FakeStream()
        self.stdout = FakeStream()
        self._poll: Optional[int] = None
        self.signals: List[Any] = []
        self._lock = threading.Lock()

    def poll(self) -> Optional[int]:
        return self._poll

    def send_signal(self, sig: Any) -> None:
        with self._lock:
            self.signals.append(sig)

    def terminate(self) -> None:
        self._poll = -15
        self.stdout.close()

    def kill(self) -> None:
        self._poll = -9
        self.stdout.close()

    def wait(self, timeout: Optional[float] = None) -> int:
        self._poll = self._poll if self._poll is not None else 0
        return self._poll


_TOKEN_RE = re.compile(rb"^(\d+)(.*)$", re.DOTALL)


class FakeGdb:
    """Scripted GDB MI peer.

    The test feeds MI lines via :meth:`emit` and inspects sent commands via
    :meth:`commands`. Every token-tagged command automatically gets a matching
    ``^done`` result unless the test emitted one itself.
    """

    def __init__(self) -> None:
        self.process = FakeProcess()
        self._lock = threading.Lock()
        self._commands: List[str] = []
        self.running_commands = {
            "-exec-continue",
            "-exec-run",
            "-exec-step",
            "-exec-next",
        }
        self._reader_thread = threading.Thread(
            target=self._read_commands, daemon=True
        )
        self._reader_thread.start()

    @property
    def commands(self) -> List[str]:
        with self._lock:
            return list(self._commands)

    def _read_commands(self) -> None:
        stream = self.process.stdin
        pending = b""
        while True:
            chunk = stream.read()
            if chunk == b"":
                return
            pending += chunk
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                match = _TOKEN_RE.match(line)
                if match:
                    token, command = match.groups()
                    command_text = command.decode()
                    with self._lock:
                        self._commands.append(command_text)
                    if command_text in self.running_commands:
                        self.emit("%d^running" % int(token))
                    else:
                        self.emit("%d^done" % int(token))
                else:
                    with self._lock:
                        self._commands.append(line.decode())

    def emit(self, line: str) -> None:
        """Send one MI line (without trailing newline) to the session."""
        self.process.stdout.write((line + "\n").encode())

    def emit_running(self, thread_id: str = "all") -> None:
        self.emit('*running,thread-id="%s"' % thread_id)

    def emit_stopped_breakpoint(
        self, thread_id: str = "1", bkptno: str = "1"
    ) -> None:
        self.emit(
            '*stopped,reason="breakpoint-hit",disp="keep",bkptno="%s",'
            'frame={addr="0x1",func="main",args=[],file="app.c",'
            'fullname="/src/app.c",line="7",arch="i386:x86-64"},'
            'thread-id="%s",stopped-threads="all"' % (bkptno, thread_id)
        )

    def emit_stopped_signal(self, thread_id: str = "1") -> None:
        self.emit(
            '*stopped,reason="signal-received",signal-name="0",'
            'signal-meaning="Signal 0",frame={addr="0x2",func="sleep",'
            'args=[]},thread-id="%s",stopped-threads="all"' % thread_id
        )

    def emit_stopped_exit(self) -> None:
        self.emit('*stopped,reason="exited-normally"')

    def emit_stopped_generic(self, thread_id: str = "1") -> None:
        """A stop with a reason GDB did not clearly tie to an interrupt."""
        self.emit(
            '*stopped,frame={addr="0x3",func="unknown",args=[]},'
            'thread-id="%s",stopped-threads="all"' % thread_id
        )

    def close(self) -> None:
        self.process.stdout.close()
        self.process.stdin.close()
