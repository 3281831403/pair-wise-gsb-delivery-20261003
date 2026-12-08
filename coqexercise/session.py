"""A persistent real ``coqtop`` session with framed queries.

The session keeps a single long-lived Coq toplevel process.  Every query is a
plain Coq command group followed by a unique fence (a query-only ``Check`` of
a unique string once ``String`` is loaded, with a ``Definition``+``Check``
fallback); the fence lets us delimit exactly the stdout produced by the query
without relying on interactive prompts (which Coq writes to stderr).

Design properties required by the exercise lab:

* repeated short command groups reuse the same process (no per-confirmation
  project/session startup);
* each query has a controllable timeout and reports measured latency;
* stdout (goals / command results) and stderr (prompts / ``Error:`` blocks)
  are captured separately, which is what makes before/after goal snapshots
  and failure detection come from real Coq.
"""

from __future__ import annotations

import itertools
import queue
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .discovery import CoqToolchain, discover_toolchain


@dataclass
class ExecResult:
    """Result of sending one command group to the Coq session."""

    text: str
    diagnostics: str
    ok: bool
    timed_out: bool
    elapsed_ms: int
    pid: Optional[int]
    error_lines: list[str] = field(default_factory=list)
    fence: str = ""

    @property
    def has_error(self) -> bool:
        return bool(self.error_lines)


class CoqSession:
    """One persistent ``coqtop`` process."""

    def __init__(
        self,
        toolchain: Optional[CoqToolchain] = None,
        *,
        timeout: float = 30.0,
        startup_timeout: float = 20.0,
        idle_drain: float = 0.08,
        cwd: Optional[str | Path] = None,
        extra_args: tuple[str, ...] = (),
    ) -> None:
        self.toolchain = toolchain or discover_toolchain()
        self.timeout = timeout
        self.startup_timeout = startup_timeout
        self.idle_drain = idle_drain
        self.cwd = str(cwd) if cwd is not None else None
        self.extra_args = extra_args
        self._lock = threading.RLock()
        self._seq = itertools.count(1)
        self.query_count = 0
        self.restart_count = 0
        self.timings_ms: list[int] = []
        self.pid: Optional[int] = None
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._outq: "queue.Queue[str]" = queue.Queue()
        self._errq: "queue.Queue[str]" = queue.Queue()
        self._fence_style = "definition"
        self._start_process()
        self._bootstrap_fences()

    def _bootstrap_fences(self) -> None:
        """Load String and open its scope for query-only unique string fences.

        ``Require Import String`` alone does not make a typeless
        ``Check "token"`` parse as a string in the REPL; opening
        ``string_scope`` does (a ``string``-typed definition works by expected
        type instead).  The bootstrap itself still uses the definition fence;
        after it succeeds every later query uses a query-only ``Check`` fence
        that adds no undo point.
        """
        try:
            result = self.exec(
                "Require Import String.\nOpen Scope string_scope.",
                timeout=self.startup_timeout,
            )
        except Exception:
            self._fence_style = "definition"
            return
        self._fence_style = "string" if result.ok else "definition"

    # ------------------------------------------------------------------ process
    def _start_process(self) -> None:
        self._outq = queue.Queue()
        self._errq = queue.Queue()
        self._proc = subprocess.Popen(
            [str(self.toolchain.coqtop), *self.extra_args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self.toolchain.env,
            cwd=self.cwd,
            bufsize=0,
        )
        self.pid = self._proc.pid
        threading.Thread(target=self._reader, args=(self._proc.stdout, self._outq),
                         daemon=True).start()
        threading.Thread(target=self._reader, args=(self._proc.stderr, self._errq),
                         daemon=True).start()
        self._wait_for_banner()

    def _reader(self, stream, q: "queue.Queue[str]") -> None:
        try:
            while True:
                chunk = stream.readline()
                if chunk == b"":
                    return
                q.put(chunk.decode("utf-8", errors="replace").rstrip("\r\n"))
        except (OSError, ValueError):
            return

    def _wait_for_banner(self) -> None:
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            try:
                line = self._outq.get(timeout=0.5)
            except queue.Empty:
                if self._proc is not None and self._proc.poll() is not None:
                    raise RuntimeError("coqtop 进程在启动时退出")
                continue
            if "Welcome to Coq" in line or "Welcome to Rocq" in line:
                self._drain_queues(0.2)
                return
        raise TimeoutError("等待 coqtop 启动横幅超时")

    def _drain_queues(self, idle: float = 0.0) -> tuple[list[str], list[str]]:
        out: list[str] = []
        err: list[str] = []
        if idle:
            end = time.monotonic() + idle
            while time.monotonic() < end:
                try:
                    out.append(self._outq.get(timeout=0.05))
                except queue.Empty:
                    pass
                try:
                    err.append(self._errq.get_nowait())
                except queue.Empty:
                    pass
        while True:
            try:
                out.append(self._outq.get_nowait())
            except queue.Empty:
                break
        while True:
            try:
                err.append(self._errq.get_nowait())
            except queue.Empty:
                break
        return out, err

    # --------------------------------------------------------------------- query
    def exec(self, command: str, timeout: Optional[float] = None) -> ExecResult:
        """Execute one command group and return the framed real-Coq result."""
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                raise RuntimeError("CoqSession 已关闭或 coqtop 进程不存在")
            timeout = self.timeout if timeout is None else timeout
            fence_token = f"gsb_fence_{next(self._seq)}_{uuid.uuid4().hex[:8]}"
            if self._fence_style == "string":
                # Query-only fence: a Check of a unique string adds no undo point.
                fence_wire = f'Check "{fence_token}".'

                def _is_fence(line: str, token: str = fence_token) -> bool:
                    return token in line and not line.lstrip().startswith(":")
            else:
                fence_wire = (
                    f"Definition {fence_token} : nat := 0.\n"
                    f"Check {fence_token}."
                )

                def _is_fence(line: str, token: str = fence_token) -> bool:
                    return line.strip() == token
            payload = command if command.endswith("\n") else command + "\n"
            wire = (payload + fence_wire + "\n").encode("utf-8")

            # Drop any stale lines from a previous (abnormal) frame.
            self._drain_queues(0.0)

            started = time.monotonic()
            self._proc.stdin.write(wire)
            self._proc.stdin.flush()

            out_lines: list[str] = []
            err_lines: list[str] = []
            framed = False
            deadline = started + timeout
            while time.monotonic() < deadline:
                try:
                    line = self._outq.get(timeout=0.2)
                except queue.Empty:
                    line = None
                if line is not None:
                    if _is_fence(line):
                        framed = True
                        break
                    out_lines.append(line)
                while True:
                    try:
                        err_lines.append(self._errq.get_nowait())
                    except queue.Empty:
                        break

            # Let the fence's own " : nat" line and late diagnostics arrive.
            idle_end = time.monotonic() + self.idle_drain
            while time.monotonic() < idle_end:
                try:
                    line = self._outq.get(timeout=0.05)
                except queue.Empty:
                    pass
                else:
                    # The only stdout after the fence is the fence type line;
                    # discard it so result text contains only the payload.
                    if framed and line.strip().startswith(":"):
                        continue
                    out_lines.append(line)
                while True:
                    try:
                        err_lines.append(self._errq.get_nowait())
                    except queue.Empty:
                        break

            elapsed_ms = int((time.monotonic() - started) * 1000)
            self.query_count += 1
            self.timings_ms.append(elapsed_ms)

            error_lines = [
                line for line in err_lines
                if line.lstrip().startswith("Error:")
            ]
            timed_out = not framed
            result = ExecResult(
                text="\n".join(out_lines).strip("\n"),
                diagnostics="\n".join(err_lines),
                ok=not error_lines and not timed_out,
                timed_out=timed_out,
                elapsed_ms=elapsed_ms,
                pid=self.pid,
                error_lines=error_lines,
                fence=fence_token,
            )
            if timed_out:
                # The frame boundary is lost; the caller may restart+replay.
                self._mark_desynchronized()
            return result

    def show_goals(self, timeout: Optional[float] = None) -> ExecResult:
        return self.exec("Show.", timeout=timeout)

    def undo(self, times: int = 1, timeout: Optional[float] = None) -> list[ExecResult]:
        return [self.exec("Undo.", timeout=timeout) for _ in range(times)]

    # ----------------------------------------------------------------- lifecycle
    def _mark_desynchronized(self) -> None:
        # A timed-out frame cannot be reconciled safely; drop the process so a
        # subsequent restart (with prefix replay) recovers an exact state.
        try:
            if self._proc is not None:
                self._proc.kill()
        except OSError:
            pass

    def restart(self, prefix: Optional[list[str]] = None) -> None:
        """Restart the coqtop process and optionally replay committed sentences."""
        with self._lock:
            self.close()
            self.restart_count += 1
            self._fence_style = "definition"
            self._start_process()
            self._bootstrap_fences()
            for sentence in prefix or []:
                result = self.exec(sentence)
                if not result.ok:
                    raise RuntimeError(
                        "重启后重放前缀失败: " + result.diagnostics[-500:]
                    )

    def close(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(b"Quit.\n")
                proc.stdin.flush()
        except OSError:
            pass
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
        self._proc = None

    def __enter__(self) -> "CoqSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
