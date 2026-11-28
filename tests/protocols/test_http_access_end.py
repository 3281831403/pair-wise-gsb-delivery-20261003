from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from tests.response import Response
from uvicorn._types import ASGIReceiveCallable, ASGISendCallable, Scope
from uvicorn.config import Config
from uvicorn.lifespan.off import LifespanOff
from uvicorn.protocols.http.flow_control import (
    REQUEST_END_APPLICATION_ERROR,
    REQUEST_END_COMPLETE,
    REQUEST_END_DISCONNECTED,
    ClientDisconnect,
)
from uvicorn.protocols.http.h11_impl import H11Protocol
from uvicorn.server import ServerState

try:
    from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol
except ModuleNotFoundError:  # pragma: no cover
    HttpToolsProtocol = None  # type: ignore[assignment]


pytestmark = pytest.mark.anyio

SIMPLE_GET_REQUEST = b"\r\n".join([b"GET / HTTP/1.1", b"Host: example.org", b"", b""])

PROTOCOL_PARAMS = [
    pytest.param(H11Protocol, id="h11"),
    pytest.param(HttpToolsProtocol, id="httptools"),
]


class _ListHandler(logging.Handler):
    """Dedicated handler so each test counts exactly what the logger emitted.

    The shared ``uvicorn.access`` logger can accumulate handlers across the
    suite, which would otherwise duplicate records under caplog.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def access_records() -> Any:
    logger = logging.getLogger("uvicorn.access")
    handler = _ListHandler()
    saved_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        yield handler.records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(saved_level)


class BackpressureTransport:
    """Transport that can hold the write side under backpressure and lose the peer.

    While the write side is paused, ``write()`` raises :class:`BlockingIOError`,
    mirroring a socket whose kernel buffer is full: a well-behaved protocol only
    calls ``write()`` once the ``FlowControl`` drain event has been awaited.
    """

    def __init__(self) -> None:
        self.sockname = ("127.0.0.1", 8000)
        self.peername = ("127.0.0.1", 8001)
        self.sslcontext = False
        self.closed = False
        self.buffer = b""
        self.read_paused = False
        self.write_paused = False
        self.protocol: asyncio.Protocol | None = None

    def get_extra_info(self, key: Any) -> Any:
        return {"sockname": self.sockname, "peername": self.peername, "sslcontext": self.sslcontext}.get(key)

    def write(self, data: bytes) -> None:
        if self.write_paused:
            # The protocol must not get here: it should be awaiting drain().
            raise BlockingIOError("write side is paused by backpressure")
        self.buffer += data

    def close(self) -> None:
        self.closed = True

    def pause_reading(self) -> None:
        self.read_paused = True

    def resume_reading(self) -> None:
        self.read_paused = False

    def is_closing(self) -> bool:
        return self.closed

    def set_protocol(self, protocol: asyncio.Protocol) -> None:
        self.protocol = protocol

    # Test helpers ---------------------------------------------------------
    def pause_writing_side(self, protocol: asyncio.Protocol) -> None:
        if not self.write_paused:
            self.write_paused = True
            protocol.pause_writing()

    def resume_writing_side(self, protocol: asyncio.Protocol) -> None:
        if self.write_paused:
            self.write_paused = False
            protocol.resume_writing()

    def disconnect_peer(self, protocol: asyncio.Protocol) -> None:
        # Simulate the transport reporting a lost connection before resuming writes.
        protocol.connection_lost(None)


async def _get_live_protocol(app: Any, http_protocol_cls: type[Any], **kwargs: Any) -> Any:
    """Build a protocol wired to the running loop and a backpressure transport."""
    transport = BackpressureTransport()
    config = Config(app=app, log_config=None, access_log_end=True, **kwargs)
    lifespan = LifespanOff(config)
    server_state = ServerState()
    protocol = http_protocol_cls(
        config=config,
        server_state=server_state,
        app_state=lifespan.state,
        _loop=asyncio.get_running_loop(),
    )
    transport.set_protocol(protocol)
    protocol.connection_made(transport)
    return protocol


def _end_records(records: list[logging.LogRecord]) -> list[logging.LogRecord]:
    return [record for record in records if record.name == "uvicorn.access" and len(record.args) == 7]


def _start_records(records: list[logging.LogRecord]) -> list[logging.LogRecord]:
    return [record for record in records if record.name == "uvicorn.access" and len(record.args) == 5]


@pytest.mark.parametrize("http_protocol_cls", PROTOCOL_PARAMS)
async def test_end_access_log_disabled_by_default(
    http_protocol_cls: type[Any], access_records: list[logging.LogRecord]
) -> None:
    if http_protocol_cls is None:
        pytest.skip("httptools is not installed")
    from tests.protocols.test_http import get_connected_protocol

    app = Response("Hello, world", media_type="text/plain")
    # No `access_log_end` flag: behaviour must stay identical to the original logger.
    protocol = get_connected_protocol(app, http_protocol_cls, log_config=None)
    assert protocol.config.access_log_end is False
    protocol.data_received(SIMPLE_GET_REQUEST)
    await protocol.loop.run_one()

    # Only the original header-time access line, no end-of-request entry.
    assert [len(record.args) for record in _start_records(access_records)] == [5]
    assert _end_records(access_records) == []


@pytest.mark.parametrize("http_protocol_cls", PROTOCOL_PARAMS)
async def test_end_access_log_complete_request(
    http_protocol_cls: type[Any], access_records: list[logging.LogRecord]
) -> None:
    if http_protocol_cls is None:
        pytest.skip("httptools is not installed")

    app = Response("Hello, world", media_type="text/plain")
    protocol = await _get_live_protocol(app, http_protocol_cls)
    protocol.data_received(SIMPLE_GET_REQUEST)
    # Let the ASGI task run to completion.
    await asyncio.sleep(0)

    end_records = _end_records(access_records)
    assert len(end_records) == 1
    _, method, _, version, status, elapsed, reason = end_records[0].args
    assert status == 200
    assert reason == REQUEST_END_COMPLETE
    assert isinstance(elapsed, float)
    assert elapsed >= 0.0
    assert method == "GET"
    assert version == "1.1"
    assert b"HTTP/1.1 200 OK" in protocol.transport.buffer

    # Closing the keep-alive connection must not append another end record.
    protocol.connection_lost(None)
    await asyncio.sleep(0)
    assert len(_end_records(access_records)) == 1


@pytest.mark.parametrize("http_protocol_cls", PROTOCOL_PARAMS)
async def test_end_access_log_peer_disconnect_during_backpressure(
    http_protocol_cls: type[Any], access_records: list[logging.LogRecord]
) -> None:
    """Headers (200) go out, the final chunk blocks on backpressure, then the peer leaves."""
    if http_protocol_cls is None:
        pytest.skip("httptools is not installed")

    last_chunk = b"final chunk"
    send_error: Exception | None = None
    parked = asyncio.Event()

    async def app(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        nonlocal send_error
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"first", "more_body": True})
        # Arm write-side backpressure while this final chunk is about to be sent.
        protocol.transport.pause_writing_side(protocol)
        parked.set()
        try:
            await send({"type": "http.response.body", "body": last_chunk, "more_body": False})
        except Exception as exc:  # noqa: BLE001
            send_error = exc
            raise

    protocol = await _get_live_protocol(app, http_protocol_cls)
    transport: BackpressureTransport = protocol.transport
    protocol.data_received(SIMPLE_GET_REQUEST)

    # Wait until the app has armed backpressure and parked on drain().
    await parked.wait()
    await asyncio.sleep(0)
    assert transport.write_paused

    # Peer disconnects while the final chunk is still stuck on the write side.
    # connection_lost() resumes the flow, waking the parked drain().
    transport.disconnect_peer(protocol)
    # Let the parked ASGI task resume and observe the disconnect.
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert isinstance(send_error, ClientDisconnect)
    # The blocked chunk never reached the wire.
    assert last_chunk not in transport.buffer
    assert b"HTTP/1.1 200" in transport.buffer

    end_records = _end_records(access_records)
    assert len(end_records) == 1
    _, _, _, _, status, _, reason = end_records[0].args
    assert status == 200
    assert reason == REQUEST_END_DISCONNECTED
    # The original header-time access line is untouched.
    assert len(_start_records(access_records)) == 1


@pytest.mark.parametrize("http_protocol_cls", PROTOCOL_PARAMS)
async def test_end_access_log_completed_then_keepalive_close(
    http_protocol_cls: type[Any], access_records: list[logging.LogRecord]
) -> None:
    """Backpressure is relieved, the full body is sent, then the keep-alive connection closes."""
    if http_protocol_cls is None:
        pytest.skip("httptools is not installed")

    last_chunk = b"final chunk"
    parked = asyncio.Event()

    async def app(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"first", "more_body": True})
        protocol.transport.pause_writing_side(protocol)
        parked.set()
        await send({"type": "http.response.body", "body": last_chunk, "more_body": False})

    protocol = await _get_live_protocol(app, http_protocol_cls)
    transport: BackpressureTransport = protocol.transport
    protocol.data_received(SIMPLE_GET_REQUEST)

    await parked.wait()
    await asyncio.sleep(0)
    assert transport.write_paused

    # Relieve backpressure: the parked write completes and the response finishes.
    transport.resume_writing_side(protocol)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert last_chunk in transport.buffer
    assert not transport.write_paused

    end_records = _end_records(access_records)
    assert len(end_records) == 1
    _, _, _, _, status, _, reason = end_records[0].args
    assert status == 200
    assert reason == REQUEST_END_COMPLETE

    # A subsequent keep-alive connection close must not add another result.
    protocol.connection_lost(None)
    await asyncio.sleep(0)
    assert len(_end_records(access_records)) == 1
    assert _end_records(access_records)[0].args[6] == REQUEST_END_COMPLETE


@pytest.mark.parametrize("http_protocol_cls", PROTOCOL_PARAMS)
async def test_end_access_log_application_exception_before_headers(
    http_protocol_cls: type[Any], access_records: list[logging.LogRecord]
) -> None:
    if http_protocol_cls is None:
        pytest.skip("httptools is not installed")

    async def app(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        raise RuntimeError("boom before headers")

    protocol = await _get_live_protocol(app, http_protocol_cls)
    protocol.data_received(SIMPLE_GET_REQUEST)
    await asyncio.sleep(0)

    assert b"HTTP/1.1 500 Internal Server Error" in protocol.transport.buffer

    end_records = _end_records(access_records)
    assert len(end_records) == 1
    _, _, _, _, status, _, reason = end_records[0].args
    assert status == 500
    assert reason == REQUEST_END_APPLICATION_ERROR


@pytest.mark.parametrize("http_protocol_cls", PROTOCOL_PARAMS)
async def test_end_access_log_disconnect_when_app_raises_before_headers(
    http_protocol_cls: type[Any], access_records: list[logging.LogRecord]
) -> None:
    """The peer is already gone when a pre-header app failure tries to synthesize a 500."""
    if http_protocol_cls is None:
        pytest.skip("httptools is not installed")

    app_ready = asyncio.Event()

    async def app(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        app_ready.set()
        await asyncio.sleep(0)
        raise RuntimeError("boom after disconnect")

    protocol = await _get_live_protocol(app, http_protocol_cls)
    transport: BackpressureTransport = protocol.transport
    protocol.data_received(SIMPLE_GET_REQUEST)
    await app_ready.wait()

    # Peer leaves before the application raises.
    transport.disconnect_peer(protocol)
    # Let the app raise and the 500 attempt observe the disconnect.
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    # No 500 could be written to a closed connection.
    assert b"HTTP/1.1 500" not in transport.buffer
    end_records = _end_records(access_records)
    assert len(end_records) == 1
    _, _, _, _, status, _, reason = end_records[0].args
    assert status == 0
    assert reason == REQUEST_END_DISCONNECTED


@pytest.mark.parametrize("http_protocol_cls", PROTOCOL_PARAMS)
async def test_end_access_log_disconnect_during_synthesized_500(
    http_protocol_cls: type[Any], access_records: list[logging.LogRecord]
) -> None:
    """Backpressure parks the synthesized 500, then the peer disconnects."""
    if http_protocol_cls is None:
        pytest.skip("httptools is not installed")

    app_ready = asyncio.Event()

    async def app(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        # Return without starting a response, forcing a synthesized 500.
        app_ready.set()
        await asyncio.sleep(0)

    protocol = await _get_live_protocol(app, http_protocol_cls)
    transport: BackpressureTransport = protocol.transport
    protocol.data_received(SIMPLE_GET_REQUEST)
    await app_ready.wait()

    # Arm backpressure so the 500 write parks on drain().
    transport.pause_writing_side(protocol)
    # Let the app return and run_asgi start sending the 500.
    await asyncio.sleep(0)
    assert transport.write_paused

    # Disconnecting resumes the flow and the parked 500 write fails.
    transport.disconnect_peer(protocol)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert b"HTTP/1.1 500" not in transport.buffer
    end_records = _end_records(access_records)
    assert len(end_records) == 1
    _, _, _, _, status, _, reason = end_records[0].args
    assert status == 0
    assert reason == REQUEST_END_DISCONNECTED


@pytest.mark.parametrize("http_protocol_cls", PROTOCOL_PARAMS)
async def test_end_access_log_silent_when_access_log_disabled(
    http_protocol_cls: type[Any], access_records: list[logging.LogRecord]
) -> None:
    if http_protocol_cls is None:
        pytest.skip("httptools is not installed")

    app = Response("Hello, world", media_type="text/plain")
    protocol = await _get_live_protocol(app, http_protocol_cls, access_log=False)
    protocol.data_received(SIMPLE_GET_REQUEST)
    await asyncio.sleep(0)

    assert _start_records(access_records) == []
    assert _end_records(access_records) == []


SIMPLE_POST_REQUEST = b"\r\n".join(
    [
        b"POST / HTTP/1.1",
        b"Host: example.org",
        b"Content-Type: application/json",
        b"Content-Length: 18",
        b"",
        b"",
    ]
)


@pytest.mark.parametrize("http_protocol_cls", PROTOCOL_PARAMS)
async def test_end_access_log_early_disconnect_before_response(
    http_protocol_cls: type[Any], access_records: list[logging.LogRecord]
) -> None:
    """The peer leaves before any response header is sent: status 0, one end record."""
    if http_protocol_cls is None:
        pytest.skip("httptools is not installed")

    async def app(scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable) -> None:
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                break

    protocol = await _get_live_protocol(app, http_protocol_cls)
    transport: BackpressureTransport = protocol.transport
    protocol.data_received(SIMPLE_POST_REQUEST)
    # Peer disconnects while the application is still waiting on the request body.
    protocol.eof_received()
    transport.disconnect_peer(protocol)
    await asyncio.sleep(0)

    assert _start_records(access_records) == []
    end_records = _end_records(access_records)
    assert len(end_records) == 1
    _, _, _, _, status, _, reason = end_records[0].args
    assert status == 0
    assert reason == REQUEST_END_DISCONNECTED
