from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, TypeAlias

import httpx2
import pytest

from tests.protocols.test_http import SIMPLE_GET_REQUEST, MockLoop, MockTransport
from tests.utils import run_server
from uvicorn import Config
from uvicorn._types import ASGIApplication, ASGIReceiveCallable, ASGISendCallable, Scope
from uvicorn.lifespan.off import LifespanOff
from uvicorn.protocols.http.h11_impl import H11Protocol
from uvicorn.server import Server, ServerState

try:
    from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol
except ModuleNotFoundError:  # pragma: no cover
    HttpToolsProtocol = None  # type: ignore[assignment,misc]

if TYPE_CHECKING:
    HTTPProtocol: TypeAlias = H11Protocol | HttpToolsProtocol

pytestmark = pytest.mark.anyio


http_backends = [
    pytest.param(H11Protocol, id="h11"),
    pytest.param(
        HttpToolsProtocol,
        id="httptools",
        marks=pytest.mark.skipif(HttpToolsProtocol is None, reason="httptools is not installed."),
    ),
]

DEFAULT_HEADERS_DATE = b"Sun, 09 Sep 2001 01:46:40 GMT"
UPDATED_HEADERS_DATE = b"Sun, 09 Sep 2001 01:47:40 GMT"


async def app(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
    assert scope["type"] == "http"
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"", "more_body": False})


async def test_default_default_headers(unused_tcp_port: int):
    config = Config(app=app, loop="asyncio", limit_max_requests=1, port=unused_tcp_port)
    async with run_server(config):
        async with httpx2.AsyncClient() as client:
            response = await client.get(f"http://127.0.0.1:{unused_tcp_port}")
            assert response.headers["server"] == "uvicorn" and response.headers["date"]


async def test_override_server_header(unused_tcp_port: int):
    headers: list[tuple[str, str]] = [("Server", "over-ridden")]
    config = Config(app=app, loop="asyncio", limit_max_requests=1, headers=headers, port=unused_tcp_port)
    async with run_server(config):
        async with httpx2.AsyncClient() as client:
            response = await client.get(f"http://127.0.0.1:{unused_tcp_port}")
            assert response.headers["server"] == "over-ridden" and response.headers["date"]


async def test_disable_default_server_header(unused_tcp_port: int):
    config = Config(app=app, loop="asyncio", limit_max_requests=1, server_header=False, port=unused_tcp_port)
    async with run_server(config):
        async with httpx2.AsyncClient() as client:
            response = await client.get(f"http://127.0.0.1:{unused_tcp_port}")
            assert "server" not in response.headers


async def test_override_server_header_multiple_times(unused_tcp_port: int):
    headers: list[tuple[str, str]] = [("Server", "over-ridden"), ("Server", "another-value")]
    config = Config(app=app, loop="asyncio", limit_max_requests=1, headers=headers, port=unused_tcp_port)
    async with run_server(config):
        async with httpx2.AsyncClient() as client:
            response = await client.get(f"http://127.0.0.1:{unused_tcp_port}")
            assert response.headers["server"] == "over-ridden, another-value" and response.headers["date"]


async def test_add_additional_header(unused_tcp_port: int):
    headers: list[tuple[str, str]] = [("X-Additional", "new-value")]
    config = Config(app=app, loop="asyncio", limit_max_requests=1, headers=headers, port=unused_tcp_port)
    async with run_server(config):
        async with httpx2.AsyncClient() as client:
            response = await client.get(f"http://127.0.0.1:{unused_tcp_port}")
            assert response.headers["x-additional"] == "new-value"
            assert response.headers["server"] == "uvicorn"
            assert response.headers["date"]


async def test_disable_default_date_header(unused_tcp_port: int):
    config = Config(app=app, loop="asyncio", limit_max_requests=1, date_header=False, port=unused_tcp_port)
    async with run_server(config):
        async with httpx2.AsyncClient() as client:
            response = await client.get(f"http://127.0.0.1:{unused_tcp_port}")
            assert "date" not in response.headers


def _raw_headers(protocol: Any) -> list[str]:
    return [
        line.strip().decode("latin1")
        for line in protocol.transport.buffer.split(b"\r\n")
        if line.lower().startswith((b"x-fixed:", b"date:"))
    ]


def _get_protocol(app_: ASGIApplication, backend: type[HTTPProtocol], server_state: ServerState) -> Any:
    loop = MockLoop()
    transport = MockTransport()
    config = Config(app=app_, loop="asyncio")
    lifespan = LifespanOff(config)
    protocol = backend(  # type: ignore[arg-type]
        config=config, server_state=server_state, app_state=lifespan.state, _loop=loop
    )
    transport.set_protocol(protocol)
    protocol.connection_made(transport)  # type: ignore[arg-type]
    return protocol


async def test_update_default_headers_replaces_duplicates_in_order():
    state = ServerState()
    state.default_headers = [
        (b"date", DEFAULT_HEADERS_DATE),
        (b"x-fixed", b"old1"),
        (b"x-fixed", b"old2"),
        (b"server", b"uvicorn"),
    ]

    state.update_default_headers([(b"x-fixed", b"new1"), (b"x-fixed", b"new2")])

    assert state.default_headers == [
        (b"date", DEFAULT_HEADERS_DATE),
        (b"x-fixed", b"new1"),
        (b"x-fixed", b"new2"),
        (b"server", b"uvicorn"),
    ]


async def test_update_default_headers_keeps_date_across_refresh():
    state = ServerState()
    state.refresh_default_headers([(b"date", DEFAULT_HEADERS_DATE), (b"x-fixed", b"old1"), (b"x-fixed", b"old2")])

    state.update_default_headers([(b"x-fixed", b"new1"), (b"x-fixed", b"new2")])
    state.refresh_default_headers([(b"date", UPDATED_HEADERS_DATE), (b"x-fixed", b"old1"), (b"x-fixed", b"old2")])

    assert state.default_headers == [
        (b"date", UPDATED_HEADERS_DATE),
        (b"x-fixed", b"new1"),
        (b"x-fixed", b"new2"),
    ]


async def test_update_default_headers_adds_new_names_in_order():
    state = ServerState()
    state.default_headers = [(b"date", DEFAULT_HEADERS_DATE), (b"x-fixed", b"old1"), (b"x-fixed", b"old2")]

    state.update_default_headers([(b"x-other", b"a"), (b"x-other", b"b")])

    assert state.default_headers == [
        (b"date", DEFAULT_HEADERS_DATE),
        (b"x-fixed", b"old1"),
        (b"x-fixed", b"old2"),
        (b"x-other", b"a"),
        (b"x-other", b"b"),
    ]


async def test_update_default_headers_with_no_entries_is_a_noop():
    state = ServerState()
    state.refresh_default_headers([(b"date", DEFAULT_HEADERS_DATE), (b"x-fixed", b"old1")])

    state.update_default_headers([])

    assert state.default_headers == [(b"date", DEFAULT_HEADERS_DATE), (b"x-fixed", b"old1")]


async def test_refresh_keeps_headers_written_directly_on_the_shared_list():
    state = ServerState()
    state.refresh_default_headers([(b"date", DEFAULT_HEADERS_DATE), (b"x-fixed", b"old1"), (b"x-fixed", b"old2")])

    # An administrator writing the shared list directly is honoured...
    state.default_headers = [(b"date", DEFAULT_HEADERS_DATE), (b"x-fixed", b"new1"), (b"x-fixed", b"new2")]
    state.refresh_default_headers([(b"date", UPDATED_HEADERS_DATE), (b"x-fixed", b"old1"), (b"x-fixed", b"old2")])

    # ...and survives the next Date refresh.
    state.refresh_default_headers([(b"date", UPDATED_HEADERS_DATE), (b"x-fixed", b"old1"), (b"x-fixed", b"old2")])

    assert state.default_headers == [
        (b"date", UPDATED_HEADERS_DATE),
        (b"x-fixed", b"new1"),
        (b"x-fixed", b"new2"),
    ]


async def test_refresh_without_updates_rebuilds_from_config():
    state = ServerState()

    state.refresh_default_headers([(b"date", DEFAULT_HEADERS_DATE), (b"server", b"uvicorn")])

    assert state.default_headers == [(b"date", DEFAULT_HEADERS_DATE), (b"server", b"uvicorn")]


@pytest.mark.parametrize("backend", http_backends)
async def test_default_headers_are_snapshotted_at_asgi_admission(backend: type[HTTPProtocol]):
    """A started request keeps its headers even when B finishes first."""

    entered_a = asyncio.Event()
    entered_b = asyncio.Event()
    release_b = asyncio.Event()
    release_a = asyncio.Event()

    async def application(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        if scope["path"] == "/a":
            entered_a.set()
            await release_a.wait()
            await send({"type": "http.response.start", "status": 200, "headers": []})
        else:
            entered_b.set()
            await release_b.wait()
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"x-fixed", b"app")],
                }
            )
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    request_a = SIMPLE_GET_REQUEST.replace(b"GET / ", b"GET /a ", 1)
    request_b = SIMPLE_GET_REQUEST.replace(b"GET / ", b"GET /b ", 1)

    server_state = ServerState()
    server_state.default_headers = [(b"date", DEFAULT_HEADERS_DATE), (b"x-fixed", b"old1"), (b"x-fixed", b"old2")]

    protocol_a = _get_protocol(application, backend, server_state)
    protocol_a.data_received(request_a)
    task_a = asyncio.create_task(protocol_a.loop.run_one())
    await asyncio.wait_for(entered_a.wait(), timeout=3)

    # Runtime update plus a Date refresh while A is parked in the app.
    server_state.update_default_headers([(b"x-fixed", b"new1"), (b"x-fixed", b"new2")])
    server_state.refresh_default_headers([(b"date", UPDATED_HEADERS_DATE)])

    protocol_b = _get_protocol(application, backend, server_state)
    protocol_b.data_received(request_b)
    task_b = asyncio.create_task(protocol_b.loop.run_one())
    await asyncio.wait_for(entered_b.wait(), timeout=3)

    # B finishes first, then A.
    release_b.set()
    await asyncio.wait_for(task_b, timeout=3)
    release_a.set()
    await asyncio.wait_for(task_a, timeout=3)

    assert _raw_headers(protocol_a) == [f"date: {DEFAULT_HEADERS_DATE.decode()}", "x-fixed: old1", "x-fixed: old2"]
    assert _raw_headers(protocol_b) == [
        f"date: {UPDATED_HEADERS_DATE.decode()}",
        "x-fixed: new1",
        "x-fixed: new2",
        "x-fixed: app",
    ]


@pytest.mark.parametrize("backend", http_backends)
async def test_runtime_update_keeps_duplicate_headers_visible(backend: type[HTTPProtocol]):
    server = Server(Config(app=app, headers=[("x-fixed", "old1"), ("x-fixed", "old2")]))
    server.config.encoded_headers = [(b"x-fixed", b"old1"), (b"x-fixed", b"old2")]
    server.server_state.refresh_default_headers(server.config.encoded_headers)

    server.update_default_headers([("x-fixed", "new1"), ("x-fixed", "new2")])
    server.server_state.refresh_default_headers(server.config.encoded_headers)

    protocol = _get_protocol(app, backend, server.server_state)
    protocol.data_received(SIMPLE_GET_REQUEST)
    await asyncio.wait_for(protocol.loop.run_one(), timeout=3)

    assert [line for line in _raw_headers(protocol) if line.startswith("x-fixed:")] == [
        "x-fixed: new1",
        "x-fixed: new2",
    ]


async def _read_response(reader: asyncio.StreamReader) -> list[str]:
    head = await reader.readuntil(b"\r\n\r\n")
    lines = head.decode("latin1").split("\r\n")
    assert lines[0] == "HTTP/1.1 200 OK"
    return [line for line in lines[1:] if line]


@pytest.mark.parametrize("backend", http_backends)
async def test_runtime_update_isolates_queued_requests_end_to_end(
    backend: type[HTTPProtocol], unused_tcp_port: int, monkeypatch: pytest.MonkeyPatch
):
    """A/B over real sockets: B finishes first and still gets the updated set."""

    release_a = asyncio.Event()
    entered_a = asyncio.Event()
    release_b = asyncio.Event()
    entered_b = asyncio.Event()

    async def application(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        if scope["path"] == "/a":
            entered_a.set()
            await release_a.wait()
            await send({"type": "http.response.start", "status": 200, "headers": []})
        else:
            entered_b.set()
            await release_b.wait()
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"x-fixed", b"app")],
                }
            )
        await send({"type": "http.response.body", "body": b""})

    clock = [1_000_000_000.0]
    monkeypatch.setattr("uvicorn.server.time.time", lambda: clock[0])

    config = Config(
        app=application,
        loop="asyncio",
        http=backend,
        headers=[("x-fixed", "old1"), ("x-fixed", "old2")],
        port=unused_tcp_port,
    )
    async with run_server(config) as server:
        reader_a, writer_a = await asyncio.open_connection("127.0.0.1", unused_tcp_port)
        writer_a.write(b"GET /a HTTP/1.1\r\nHost: example.org\r\n\r\n")
        await writer_a.drain()
        await asyncio.wait_for(entered_a.wait(), timeout=3)

        server.update_default_headers([(b"x-fixed", b"new1"), (b"x-fixed", b"new2")])
        clock[0] += 60
        await server.on_tick(10)

        reader_b, writer_b = await asyncio.open_connection("127.0.0.1", unused_tcp_port)
        writer_b.write(b"GET /b HTTP/1.1\r\nHost: example.org\r\n\r\n")
        await writer_b.drain()
        await asyncio.wait_for(entered_b.wait(), timeout=3)

        release_b.set()
        headers_b = await asyncio.wait_for(_read_response(reader_b), timeout=3)
        release_a.set()
        headers_a = await asyncio.wait_for(_read_response(reader_a), timeout=3)

        assert [line for line in headers_a if line.lower().startswith(("x-fixed:", "date:"))] == [
            "date: Sun, 09 Sep 2001 01:46:40 GMT",
            "x-fixed: old1",
            "x-fixed: old2",
        ]
        assert [line for line in headers_b if line.lower().startswith(("x-fixed:", "date:"))] == [
            "date: Sun, 09 Sep 2001 01:47:40 GMT",
            "x-fixed: new1",
            "x-fixed: new2",
            "x-fixed: app",
        ]

        writer_a.close()
        writer_b.close()
        await writer_a.wait_closed()
        await writer_b.wait_closed()
