from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from hypercorn.middleware.lifespan_dispatcher import (
    LifespanDispatcher,
    MountSpec,
    MountStatus,
)
from hypercorn.typing import HTTPScope

LIFESPAN_SCOPE = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
HTTP_SCOPE: HTTPScope = {
    "type": "http",
    "asgi": {},
    "http_version": "1.1",
    "method": "GET",
    "scheme": "http",
    "path": "/",
    "raw_path": b"/",
    "query_string": b"",
    "root_path": "",
    "headers": [],
    "client": None,
    "server": None,
    "extensions": {},
    "state": {},
}


class RecordingApp:
    """A local ASGI lifespan implementation with scripted behaviour."""

    def __init__(
        self,
        *,
        fail_startup: str | None = None,
        startup_delay: float = 0.0,
        shutdown_delay: float = 0.0,
        emit_late_startup_complete: bool = False,
        raise_in_startup: bool = False,
    ) -> None:
        self.fail_startup = fail_startup
        self.startup_delay = startup_delay
        self.shutdown_delay = shutdown_delay
        self.emit_late_startup_complete = emit_late_startup_complete
        self.raise_in_startup = raise_in_startup
        self.received: list[str] = []
        self.shutdown_seen = False

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        startup = await receive()
        assert startup["type"] == "lifespan.startup"
        self.received.append("lifespan.startup")
        if self.startup_delay:
            await asyncio.sleep(self.startup_delay)
        if self.raise_in_startup:
            raise RuntimeError("boom during startup")
        if self.fail_startup is not None:
            await send({"type": "lifespan.startup.failed", "message": self.fail_startup})
            if self.emit_late_startup_complete:
                # A misbehaving mount answering again after the verdict is fixed.
                await send({"type": "lifespan.startup.complete"})
            return
        await send({"type": "lifespan.startup.complete"})

        shutdown = await receive()
        assert shutdown["type"] == "lifespan.shutdown"
        self.received.append("lifespan.shutdown")
        self.shutdown_seen = True
        if self.shutdown_delay:
            await asyncio.sleep(self.shutdown_delay)
        await send({"type": "lifespan.shutdown.complete"})


class LifespanHarness:
    """Mimics the ASGI server side of a single outer lifespan invocation.

    The shutdown control intent is only delivered once the startup
    verdict has been observed, matching the ordering Hypercorn uses.
    """

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._started = asyncio.Event()
        self._startup_verdict = asyncio.Event()

    async def receive(self) -> dict[str, Any]:
        if not self._started.is_set():
            self._started.set()
            return {"type": "lifespan.startup"}
        await self._startup_verdict.wait()
        return {"type": "lifespan.shutdown"}

    async def send(self, message: dict[str, Any]) -> None:
        self.sent.append(message)
        if message["type"] in {
            "lifespan.startup.complete",
            "lifespan.startup.failed",
        }:
            self._startup_verdict.set()

    async def shutdown(self) -> None:
        await self._startup_verdict.wait()


class _HttpAndLifespan:
    """Expose one lifespan behaviour and a separate HTTP handler."""

    def __init__(self, lifespan_app: Any, http_handler: Any) -> None:
        self._lifespan_app = lifespan_app
        self._http_handler = http_handler

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan_app(scope, receive, send)
        else:
            await self._http_handler(scope, receive, send)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


async def _run_lifespan(dispatcher: LifespanDispatcher, harness: LifespanHarness) -> None:
    task = asyncio.create_task(dispatcher(LIFESPAN_SCOPE, harness.receive, harness.send))
    await harness.shutdown()
    await task


def test_optional_failure_keeps_required_mount_serving() -> None:
    app_a = RecordingApp()
    app_b = RecordingApp(fail_startup="status page db is down")
    dispatcher = LifespanDispatcher(
        {
            "/a": MountSpec(app_a, required=True),
            "/b": MountSpec(app_b, required=False),
        }
    )
    harness = LifespanHarness()

    run(_run_lifespan(dispatcher, harness))

    assert harness.sent == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    report = dispatcher.report
    assert report.ok is True
    assert report.mounts["/a"].status is MountStatus.SHUTDOWN_COMPLETE
    assert report.mounts["/b"].status is MountStatus.DEGRADED
    assert report.mounts["/b"].reason == "status page db is down"
    # Exactly one startup intent per mount; B never receives shutdown.
    assert report.mounts["/a"].control_intents == [
        {"type": "lifespan.startup"},
        {"type": "lifespan.shutdown"},
    ]
    assert report.mounts["/b"].control_intents == [{"type": "lifespan.startup"}]
    assert app_a.shutdown_seen is True
    assert app_b.shutdown_seen is False


def test_required_failure_aborts_and_shuts_ready_mount_down() -> None:
    app_a = RecordingApp()
    app_b = RecordingApp(fail_startup="critical dependency missing")
    dispatcher = LifespanDispatcher(
        {
            "/a": MountSpec(app_a, required=True),
            "/b": MountSpec(app_b, required=True),
        }
    )
    harness = LifespanHarness()

    run(_run_lifespan(dispatcher, harness))

    assert [message["type"] for message in harness.sent] == ["lifespan.startup.failed"]
    failed_message = harness.sent[0]
    assert "/b" in failed_message["message"]
    assert "critical dependency missing" in failed_message["message"]

    report = dispatcher.report
    assert report.ok is False
    assert "required mount(s) failed" in report.verdict_reason
    assert report.mounts["/a"].status is MountStatus.SHUTDOWN_COMPLETE
    assert report.mounts["/b"].status is MountStatus.FAILED
    # A went through the proper shutdown sequence before the outer failure.
    assert app_a.received == ["lifespan.startup", "lifespan.shutdown"]
    assert app_a.shutdown_seen is True
    assert report.mounts["/a"].control_intents == [
        {"type": "lifespan.startup"},
        {"type": "lifespan.shutdown"},
    ]
    assert report.mounts["/b"].control_intents == [{"type": "lifespan.startup"}]


def test_late_duplicate_success_cannot_flip_failure_verdict() -> None:
    app_a = RecordingApp()
    # B fails first, then emits another startup.complete afterwards.
    app_b = RecordingApp(fail_startup="late failure", emit_late_startup_complete=True)
    dispatcher = LifespanDispatcher(
        {
            "/a": MountSpec(app_a, required=True),
            "/b": MountSpec(app_b, required=True),
        }
    )
    harness = LifespanHarness()

    run(_run_lifespan(dispatcher, harness))

    assert [message["type"] for message in harness.sent] == ["lifespan.startup.failed"]
    report = dispatcher.report
    assert report.ok is False
    assert report.mounts["/b"].status is MountStatus.FAILED
    kinds = [event.kind for event in report.mounts["/b"].events]
    assert "ignored" in kinds
    assert report.mounts["/a"].status is MountStatus.SHUTDOWN_COMPLETE


def test_startup_deadline_is_per_mount_and_does_not_block_cleanup() -> None:
    app_a = RecordingApp()
    # C never answers; its own deadline retires it without cancelling A's cleanup.
    app_c = RecordingApp(startup_delay=5.0, shutdown_delay=0.05)
    dispatcher = LifespanDispatcher(
        {
            "/a": MountSpec(app_a, required=True),
            "/c": MountSpec(app_c, required=False, startup_timeout=0.1),
        }
    )
    harness = LifespanHarness()

    elapsed: dict[str, float] = {}

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        begin = loop.time()
        await _run_lifespan(dispatcher, harness)
        elapsed["seconds"] = loop.time() - begin

    run(scenario())
    assert elapsed["seconds"] < 1.0

    report = dispatcher.report
    assert harness.sent == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    assert report.mounts["/a"].status is MountStatus.SHUTDOWN_COMPLETE
    assert report.mounts["/c"].status is MountStatus.DEGRADED
    assert "deadline" in report.mounts["/c"].reason
    assert app_a.shutdown_seen is True


def test_no_degradation_config_matches_plain_startup_and_shutdown() -> None:
    app_a = RecordingApp()
    app_b = RecordingApp()
    # Bare apps default to required mounts with no startup deadline.
    dispatcher = LifespanDispatcher({"/a": app_a, "/b": app_b})
    harness = LifespanHarness()

    run(_run_lifespan(dispatcher, harness))

    assert harness.sent == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    report = dispatcher.report
    assert report.ok is True
    assert report.mounts["/a"].status is MountStatus.SHUTDOWN_COMPLETE
    assert report.mounts["/b"].status is MountStatus.SHUTDOWN_COMPLETE
    for mount in ("/a", "/b"):
        assert report.mounts[mount].required is True
        assert report.mounts[mount].control_intents == [
            {"type": "lifespan.startup"},
            {"type": "lifespan.shutdown"},
        ]


def test_exception_during_startup_is_reported_with_traceback() -> None:
    app_a = RecordingApp()
    app_b = RecordingApp(raise_in_startup=True)
    dispatcher = LifespanDispatcher(
        {"/a": MountSpec(app_a), "/b": MountSpec(app_b, required=True)}
    )
    harness = LifespanHarness()

    run(_run_lifespan(dispatcher, harness))

    assert [message["type"] for message in harness.sent] == ["lifespan.startup.failed"]
    report_b = dispatcher.report.mounts["/b"]
    assert report_b.status is MountStatus.FAILED
    assert "RuntimeError" in report_b.reason
    assert report_b.traceback_text is not None
    assert "RuntimeError: boom during startup" in report_b.traceback_text


def test_degraded_mount_returns_503_with_deactivation_reason() -> None:
    app_a = RecordingApp()
    app_b = RecordingApp(fail_startup="db unavailable")

    async def echo_http(scope: Any, receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-length", b"2")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    dispatcher = LifespanDispatcher(
        {
            "/a": MountSpec(app_a, required=True),
            "/b": MountSpec(app_b, required=False),
        }
    )
    dispatcher.mount_specs["/a"] = MountSpec(
        _HttpAndLifespan(app_a, echo_http), required=True
    )
    harness = LifespanHarness()
    run(_run_lifespan(dispatcher, harness))

    class Collector:
        def __init__(self) -> None:
            self.events: list[dict[str, Any]] = []

        async def __call__(self, message: dict[str, Any]) -> None:
            self.events.append(message)

    async def scenario() -> tuple[Collector, Collector]:
        ready_collector = Collector()
        await dispatcher({**HTTP_SCOPE, "path": "/a/x"}, None, ready_collector)
        degraded_collector = Collector()
        await dispatcher({**HTTP_SCOPE, "path": "/b/x"}, None, degraded_collector)
        return ready_collector, degraded_collector

    ready_collector, degraded_collector = run(scenario())
    ready_events = ready_collector.events
    degraded_events = degraded_collector.events
    assert ready_events[0]["status"] == 200
    assert ready_events[1]["body"] == b"ok"
    assert degraded_events[0]["status"] == 503
    headers = dict(degraded_events[0]["headers"])
    assert headers[b"x-lifespan-mount-status"] == b"degraded"
    assert b"db unavailable" in degraded_events[1]["body"]


def test_report_is_persisted_with_full_course_of_events() -> None:
    app_a = RecordingApp()
    app_b = RecordingApp(fail_startup="persist me")
    report_path = Path(__file__).with_name("lifespan-report.json")
    if report_path.exists():
        report_path.unlink()
    dispatcher = LifespanDispatcher(
        {
            "/a": MountSpec(app_a, required=True),
            "/b": MountSpec(app_b, required=False),
        },
        report_path=report_path,
    )
    harness = LifespanHarness()

    run(_run_lifespan(dispatcher, harness))

    try:
        payload = json.loads(report_path.read_text(encoding="utf-8"))
    finally:
        report_path.unlink(missing_ok=True)
    assert payload["ok"] is True
    assert payload["mounts"]["/b"]["status"] == "degraded"
    assert payload["mounts"]["/b"]["reason"] == "persist me"
    assert payload["mounts"]["/a"]["control_intents"] == [
        {"type": "lifespan.startup"},
        {"type": "lifespan.shutdown"},
    ]
    assert any(
        event["kind"] == "degraded" for event in payload["mounts"]["/b"]["events"]
    )


def test_real_hypercorn_lifespan_driver_two_rounds() -> None:
    from hypercorn.app_wrappers import ASGIWrapper
    from hypercorn.asyncio.lifespan import Lifespan
    from hypercorn.config import Config
    from hypercorn.utils import LifespanFailureError

    async def round(required_b: bool) -> tuple[Any, Any, Any, LifespanDispatcher]:
        config = Config()
        config.startup_timeout = 5
        config.shutdown_timeout = 5
        app_a = RecordingApp()
        app_b = RecordingApp(fail_startup="B broken")
        dispatcher = LifespanDispatcher(
            {
                "/a": MountSpec(app_a, required=True),
                "/b": MountSpec(app_b, required=required_b),
            }
        )
        lifespan = Lifespan(
            ASGIWrapper(dispatcher), config, asyncio.get_running_loop(), {}
        )
        task = asyncio.create_task(lifespan.handle_lifespan())
        try:
            await lifespan.wait_for_startup()
        except LifespanFailureError:
            pass
        if not task.done():
            # Startup succeeded: the server now drives the normal shutdown.
            await lifespan.wait_for_shutdown()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        startup_error: Exception | None = None
        if task.cancelled():
            return startup_error, app_a, app_b, dispatcher
        task_exception = task.exception()
        if task_exception is not None:
            assert isinstance(task_exception, LifespanFailureError)
            startup_error = task_exception
        return startup_error, app_a, app_b, dispatcher

    # Round 1: B optional -> one successful outer startup, B retired.
    error, app_a, app_b, dispatcher = run(round(required_b=False))
    assert error is None
    assert app_a.received == ["lifespan.startup", "lifespan.shutdown"]
    assert app_b.received == ["lifespan.startup"]
    assert dispatcher.report.ok is True
    assert dispatcher.report.mounts["/b"].status is MountStatus.DEGRADED
    assert dispatcher.report.mounts["/a"].status is MountStatus.SHUTDOWN_COMPLETE

    # Round 2: B required -> one outer failure, A shut down correctly.
    error, app_a, app_b, dispatcher = run(round(required_b=True))
    assert isinstance(error, LifespanFailureError)
    assert app_a.received == ["lifespan.startup", "lifespan.shutdown"]
    assert app_b.received == ["lifespan.startup"]
    assert dispatcher.report.ok is False
    assert dispatcher.report.mounts["/a"].status is MountStatus.SHUTDOWN_COMPLETE
    assert dispatcher.report.mounts["/b"].status is MountStatus.FAILED
