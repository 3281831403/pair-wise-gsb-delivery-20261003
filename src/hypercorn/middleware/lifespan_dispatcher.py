from __future__ import annotations

import asyncio
import json
import traceback
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from ..typing import ASGIFramework, Scope

MAX_QUEUE_SIZE = 10


class MountStatus(str, Enum):
    """The last known state of a single mounted application's lifespan."""

    PENDING = "pending"
    READY = "ready"
    DEGRADED = "degraded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    SHUTDOWN_COMPLETE = "shutdown_complete"
    SHUTDOWN_FAILED = "shutdown_failed"

    @property
    def startup_succeeded(self) -> bool:
        return self in {MountStatus.READY, MountStatus.DEGRADED}


@dataclass(frozen=True)
class MountSpec:
    """Per-mount lifespan policy.

    ``required`` mounts abort the whole startup when they do not become
    ready. Optional mounts are instead retired (``DEGRADED``) and the
    remaining applications keep serving. ``startup_timeout`` bounds the
    wait for the mount's own ``lifespan.startup.complete``; ``None``
    means wait indefinitely, matching the plain dispatcher behaviour.
    """

    app: ASGIFramework
    required: bool = True
    startup_timeout: float | None = None


@dataclass
class MountEvent:
    kind: str
    detail: str = ""


@dataclass
class MountReport:
    path: str
    required: bool
    startup_timeout: float | None
    status: MountStatus = MountStatus.PENDING
    reason: str = ""
    traceback_text: str | None = None
    events: list[MountEvent] = field(default_factory=list)
    control_intents: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "required": self.required,
            "startup_timeout": self.startup_timeout,
            "status": self.status.value,
            "reason": self.reason,
            "traceback": self.traceback_text,
            "events": [{"kind": event.kind, "detail": event.detail} for event in self.events],
            "control_intents": list(self.control_intents),
        }


@dataclass
class LifespanReport:
    """The single, authoritative startup verdict and its evidence."""

    ok: bool = False
    verdict_reason: str = ""
    mounts: dict[str, MountReport] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "verdict_reason": self.verdict_reason,
            "mounts": {path: report.to_dict() for path, report in self.mounts.items()},
        }

    def save_json(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
        )


class _MountRunner:
    """Drives one mounted application over its private control queue."""

    def __init__(self, path: str, spec: MountSpec, scope: Scope) -> None:
        self.path = path
        self.spec = spec
        self.scope = scope
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(MAX_QUEUE_SIZE)
        self.report = MountReport(
            path=path, required=spec.required, startup_timeout=spec.startup_timeout
        )
        self.startup_event = asyncio.Event()
        self.shutdown_event = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        self._watchdog: asyncio.Task[None] | None = None

    @property
    def status(self) -> MountStatus:
        return self.report.status

    async def send_control(self, message: dict[str, Any]) -> None:
        self.report.control_intents.append(dict(message))
        await self.queue.put(message)

    def start_watchdog(self) -> None:
        if self.spec.startup_timeout is not None:
            self._watchdog = asyncio.create_task(self._watch_startup())

    async def _watch_startup(self) -> None:
        assert self.spec.startup_timeout is not None
        try:
            await asyncio.wait_for(self.startup_event.wait(), timeout=self.spec.startup_timeout)
        except asyncio.TimeoutError:
            if self.report.status is MountStatus.PENDING:
                self._settle_startup(
                    MountStatus.TIMEOUT,
                    f"startup deadline of {self.spec.startup_timeout}s elapsed without an answer",
                )
                if self.task is not None:
                    self.task.cancel()

    async def run(self) -> None:
        try:
            await self.spec.app(self.scope, self.queue.get, self._on_send)
        except asyncio.CancelledError:
            if self.report.status is MountStatus.PENDING:
                self._settle_startup(MountStatus.TIMEOUT, "lifespan task cancelled before startup")
            raise
        except Exception as error:
            if self.report.status is MountStatus.PENDING:
                self._settle_startup(
                    MountStatus.FAILED,
                    f"{type(error).__name__}: {error}",
                    traceback_text=traceback.format_exc(),
                )
            else:
                self.report.status = MountStatus.SHUTDOWN_FAILED
                self.report.reason = f"{type(error).__name__}: {error}"
                self.report.traceback_text = traceback.format_exc()
        finally:
            if self.report.status is MountStatus.PENDING:
                self._settle_startup(
                    MountStatus.FAILED,
                    "lifespan ended without sending lifespan.startup.complete",
                )
            if self._watchdog is not None:
                self._watchdog.cancel()
            self.startup_event.set()
            self.shutdown_event.set()

    async def _on_send(self, message: dict[str, Any]) -> None:
        message_type = message["type"]
        if message_type == "lifespan.startup.complete":
            if self.report.status is MountStatus.PENDING:
                self._settle_startup(MountStatus.READY)
            else:
                self._ignore(message_type)
        elif message_type == "lifespan.startup.failed":
            if self.report.status is MountStatus.PENDING:
                self._settle_startup(
                    MountStatus.FAILED,
                    message.get("message", "application reported startup failure"),
                )
            else:
                self._ignore(message_type)
        elif message_type == "lifespan.shutdown.complete":
            if self.report.status is MountStatus.READY:
                self.report.status = MountStatus.SHUTDOWN_COMPLETE
                self.report.events.append(MountEvent("shutdown.complete"))
            else:
                self._ignore(message_type)
            self.shutdown_event.set()
        elif message_type == "lifespan.shutdown.failed":
            if self.report.status is MountStatus.READY:
                self.report.status = MountStatus.SHUTDOWN_FAILED
                self.report.reason = message.get("message", "application reported shutdown failure")
                self.report.events.append(MountEvent("shutdown.failed", self.report.reason))
            else:
                self._ignore(message_type)
            self.shutdown_event.set()
        else:
            self.report.events.append(MountEvent("unexpected", message_type))

    def _settle_startup(
        self, status: MountStatus, reason: str = "", traceback_text: str | None = None
    ) -> None:
        self.report.status = status
        self.report.reason = reason
        if traceback_text is not None:
            self.report.traceback_text = traceback_text
        self.report.events.append(MountEvent(status.value, reason))
        self.startup_event.set()

    def _ignore(self, message_type: str) -> None:
        self.report.events.append(
            MountEvent("ignored", f"{message_type} after {self.report.status.value}")
        )


class LifespanDispatcher:
    """Dispatch HTTP/websocket scopes to mounts with policy driven lifespans.

    Each mount is declared with a :class:`MountSpec` (or a bare ASGI app,
    which defaults to a required mount without a startup deadline). The
    outer lifespan produces exactly one startup verdict: required mount
    failures terminate startup after the already ready mounts have been
    shut down cleanly; optional mount failures retire that mount and the
    rest keep serving. The full per-mount course of events is retained in
    :attr:`report`, optionally persisted as JSON via ``report_path``.
    """

    def __init__(
        self,
        mounts: Mapping[str, ASGIFramework | MountSpec],
        *,
        shutdown_timeout: float | None = None,
        report_path: str | Path | None = None,
    ) -> None:
        self.mount_specs = {
            path: spec if isinstance(spec, MountSpec) else MountSpec(spec)
            for path, spec in mounts.items()
        }
        self.shutdown_timeout = shutdown_timeout
        self.report_path = None if report_path is None else Path(report_path)
        self.report = LifespanReport(mounts={})

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self._handle_lifespan(scope, receive, send)
        else:
            await self._route(scope, receive, send)

    async def _handle_lifespan(self, scope: Scope, receive: Any, send: Any) -> None:
        runners = {
            path: _MountRunner(path, spec, scope) for path, spec in self.mount_specs.items()
        }
        report = LifespanReport(mounts={path: runner.report for path, runner in runners.items()})
        self.report = report
        for runner in runners.values():
            runner.task = asyncio.create_task(runner.run())
        background: set[asyncio.Task[Any]] = set()
        try:
            # The outer startup control arrives only after this callable
            # yields to the server, so wait for it without blocking the loop.
            outer_startup = asyncio.create_task(receive())
            background.add(outer_startup)
            initial = await outer_startup
            if initial["type"] != "lifespan.startup":
                return

            for runner in runners.values():
                await runner.send_control({"type": "lifespan.startup"})
                runner.start_watchdog()

            await asyncio.gather(*(runner.startup_event.wait() for runner in runners.values()))

            failed = [
                runner for runner in runners.values() if not runner.status.startup_succeeded
            ]
            required_failures = [runner for runner in failed if runner.spec.required]
            for runner in failed:
                if not runner.spec.required:
                    runner.report.status = MountStatus.DEGRADED
                    runner.report.events.append(MountEvent("degraded", runner.report.reason))

            if required_failures:
                reasons = ", ".join(
                    f"{runner.path} ({runner.status.value}: {runner.report.reason})"
                    for runner in required_failures
                )
                report.ok = False
                report.verdict_reason = f"required mount(s) failed startup: {reasons}"
                await self._shutdown_ready(runners)
                # Strict servers (e.g. Hypercorn) raise out of this send and
                # never deliver a shutdown control intent; a background drain
                # keeps compatibility with servers that still send one.
                drain = asyncio.create_task(self._drain_until_shutdown(receive))
                background.add(drain)
                await send({"type": "lifespan.startup.failed", "message": report.verdict_reason})
                drain.cancel()
                return

            report.ok = True
            await send({"type": "lifespan.startup.complete"})
            shutdown_signal = asyncio.create_task(self._drain_until_shutdown(receive))
            background.add(shutdown_signal)
            await self._shutdown_ready(runners)
            await shutdown_signal
            await send({"type": "lifespan.shutdown.complete"})
        finally:
            for task in background:
                if not task.done():
                    task.cancel()
            for runner in runners.values():
                if runner.task is not None and not runner.task.done():
                    runner.task.cancel()
            await asyncio.gather(
                *(runner.task for runner in runners.values() if runner.task is not None),
                *background,
                return_exceptions=True,
            )
            if self.report_path is not None:
                report.save_json(self.report_path)

    async def _drain_until_shutdown(self, receive: Any) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.shutdown":
                return

    async def _shutdown_ready(self, runners: dict[str, _MountRunner]) -> None:
        ready = [runner for runner in runners.values() if runner.status is MountStatus.READY]

        async def stop(runner: _MountRunner) -> None:
            await runner.send_control({"type": "lifespan.shutdown"})
            try:
                if self.shutdown_timeout is None:
                    await runner.shutdown_event.wait()
                else:
                    await asyncio.wait_for(
                        runner.shutdown_event.wait(), timeout=self.shutdown_timeout
                    )
            except asyncio.TimeoutError:
                runner.report.status = MountStatus.SHUTDOWN_FAILED
                runner.report.reason = (
                    f"shutdown deadline of {self.shutdown_timeout}s elapsed without an answer"
                )
                runner.report.events.append(MountEvent("shutdown.timeout", runner.report.reason))
                if runner.task is not None:
                    runner.task.cancel()

        await asyncio.gather(*(stop(runner) for runner in ready))

    async def _route(self, scope: Scope, receive: Any, send: Any) -> None:
        match = self._match(scope["path"])
        if match is None:
            await send(
                {
                    "type": "http.response.start",
                    "status": 404,
                    "headers": [(b"content-length", b"0")],
                }
            )
            await send({"type": "http.response.body"})
            return

        path, runner_spec = match
        mount_report = self.report.mounts.get(path)
        if (
            mount_report is not None
            and mount_report.status
            in {MountStatus.FAILED, MountStatus.TIMEOUT, MountStatus.DEGRADED}
        ):
            body = f"mount {path} is unavailable: {mount_report.reason}".encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 503,
                    "headers": [
                        (b"content-type", b"text/plain; charset=utf-8"),
                        (b"content-length", str(len(body)).encode()),
                        (b"x-lifespan-mount", path.encode()),
                        (b"x-lifespan-mount-status", mount_report.status.value.encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        local_scope = scope.copy()
        local_scope["root_path"] += path
        await runner_spec.app(local_scope, receive, send)

    def _match(self, path: str) -> tuple[str, MountSpec] | None:
        matches = [
            (mount_path, spec)
            for mount_path, spec in self.mount_specs.items()
            if path.startswith(mount_path)
        ]
        if not matches:
            return None
        return max(matches, key=lambda item: len(item[0]))
