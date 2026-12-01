from __future__ import annotations

import http.client
import json
import typing
from io import BytesIO
from unittest.mock import Mock

import pytest

from urllib3.connection import HTTPConnection
from urllib3.connectionpool import HTTPConnectionPool
from urllib3.response import DrainDiagnostics, DrainStatus, HTTPResponse
from urllib3.util.retry import Retry


class ScriptedRaw:
    def __init__(self, script: list[bytes | BaseException]) -> None:
        self._script = list(script)
        self._index = 0
        self.read_count = 0
        self.closed = False

    def read(self, amt: int = -1) -> bytes:
        self.read_count += 1
        if self._index >= len(self._script):
            return b""
        item = self._script[self._index]
        self._index += 1
        if isinstance(item, BaseException):
            raise item
        return item

    def readline(self, limit: int = -1) -> bytes:
        return self.read(limit)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class ChunkedRaw:
    def __init__(self, framed: bytes) -> None:
        self._buffer = framed
        self.closed = False

    def read(self, amt: int | None = -1) -> bytes:
        if amt is None or amt < 0:
            data, self._buffer = self._buffer, b""
        else:
            data, self._buffer = self._buffer[:amt], self._buffer[amt:]
        return data

    def readline(self, limit: int = -1) -> bytes:
        newline = self._buffer.find(b"\n")
        end = len(self._buffer) if newline == -1 else newline + 1
        if limit >= 0:
            end = min(end, limit)
        line, self._buffer = self._buffer[:end], self._buffer[end:]
        return line

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def response_over_httplib(
    raw: typing.Any,
    *,
    headers: typing.Mapping[str, str],
    status: int = 200,
    length: int | None = None,
    chunked: bool = False,
) -> HTTPResponse:
    httplib_response = http.client.HTTPResponse(Mock())  # type: ignore[arg-type]
    httplib_response.fp = raw  # type: ignore[assignment]
    httplib_response._method = "GET"
    if chunked:
        httplib_response.chunked = True
        httplib_response.chunk_left = None
    else:
        httplib_response.chunked = False
        httplib_response.length = length

    return HTTPResponse(
        body=httplib_response,
        headers=headers,
        status=status,
        preload_content=False,
        original_response=httplib_response,
        request_method="GET",
    )


class TestDrainDiagnostics:
    def test_completed_fixed_length(self) -> None:
        response = HTTPResponse(
            body=BytesIO(b"abcde"),
            headers={"Content-Length": "5"},
            status=200,
            preload_content=False,
        )
        assert response.read(1) == b"a"

        diagnostics = response.drain_conn()

        assert isinstance(diagnostics, DrainDiagnostics)
        assert diagnostics.status is DrainStatus.COMPLETED
        assert diagnostics.body_complete is True
        assert diagnostics.reusable is True
        assert diagnostics.bytes_drained == 4
        assert diagnostics.bytes_read_total == 5
        assert diagnostics.length_remaining == 0
        assert diagnostics.failure_stage is None
        assert diagnostics.error_type is None
        assert response.status == 200
        assert response.headers["Content-Length"] == "5"
        assert response.drain_diagnostics is diagnostics

    def test_truncated_content_length(self) -> None:
        response = HTTPResponse(
            body=BytesIO(b"abc"),
            headers={"Content-Length": "5"},
            status=200,
            preload_content=False,
        )
        assert response.read(1) == b"a"

        diagnostics = response.drain_conn()

        assert diagnostics.status is DrainStatus.TRUNCATED
        assert diagnostics.body_complete is False
        assert diagnostics.reusable is False
        assert diagnostics.failure_stage == "content_length"
        assert diagnostics.length_remaining == 2
        assert diagnostics.error_type == "IncompleteRead"
        assert diagnostics.error_message is not None
        assert response.status == 200
        assert response.headers["Content-Length"] == "5"

    def test_underlying_read_error_is_distinct_from_truncation(self) -> None:
        raw = ScriptedRaw([b"a", b"bc", ConnectionResetError("socket reset")])
        response = response_over_httplib(
            raw, headers={"Content-Length": "5"}, length=5
        )
        assert response.read(1) == b"a"

        diagnostics = response.drain_conn()

        assert diagnostics.status is DrainStatus.READ_ERROR
        assert diagnostics.reusable is False
        assert diagnostics.failure_stage == "socket_read"
        assert diagnostics.error_type == "ConnectionResetError"
        assert diagnostics.error_message is not None
        assert "socket reset" in diagnostics.error_message
        assert response.status == 200
        assert response.headers["Content-Length"] == "5"

    def test_no_remaining_content(self) -> None:
        response = HTTPResponse(
            body=BytesIO(b"abcde"),
            headers={"Content-Length": "5"},
            status=200,
            preload_content=False,
        )
        assert response.read() == b"abcde"

        diagnostics = response.drain_conn()

        assert diagnostics.status is DrainStatus.NO_REMAINING_CONTENT
        assert diagnostics.reusable is True
        assert diagnostics.bytes_drained == 0

    def test_chunked_completion_requires_terminal_chunk(self) -> None:
        raw = ChunkedRaw(b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n")
        response = response_over_httplib(
            raw, headers={"Transfer-Encoding": "chunked"}, chunked=True
        )
        assert response.read(1) == b"a"

        diagnostics = response.drain_conn()

        assert diagnostics.status is DrainStatus.COMPLETED
        assert diagnostics.reusable is True
        assert diagnostics.failure_stage is None
        assert diagnostics.length_remaining is None
        original = response._original_response
        assert original is not None
        assert original.isclosed()
        assert original.chunk_left is None

    def test_truncated_chunked_response(self) -> None:
        raw = ChunkedRaw(b"3\r\nabc")
        response = response_over_httplib(
            raw, headers={"Transfer-Encoding": "chunked"}, chunked=True
        )
        assert response.read(1) == b"a"

        diagnostics = response.drain_conn()

        assert diagnostics.status is DrainStatus.TRUNCATED
        assert diagnostics.reusable is False
        assert diagnostics.failure_stage is not None
        assert diagnostics.failure_stage.startswith("chunked")

    def test_repeated_drain_keeps_first_result(self) -> None:
        raw = ScriptedRaw([b"a", b"bcde"])
        response = response_over_httplib(
            raw, headers={"Content-Length": "5"}, length=5
        )
        response.read(1)

        first = response.drain_conn()
        reads_after_first = raw.read_count
        second = response.drain_conn()

        assert second is first
        assert response.drain_diagnostics is first
        assert raw.read_count == reads_after_first

    def test_to_dict_is_json_friendly(self) -> None:
        response = HTTPResponse(
            body=BytesIO(b"abc"),
            headers={"Content-Length": "5"},
            status=200,
            preload_content=False,
        )
        response.read(1)

        payload = json.loads(json.dumps(response.drain_conn().to_dict()))

        assert payload["status"] == "truncated"
        assert payload["content_length"] == "5"


class ScriptedConnection(HTTPConnection):
    def __init__(
        self,
        *args: typing.Any,
        scripts: list[dict[str, typing.Any]] | None = None,
        **kwargs: typing.Any,
    ) -> None:
        self._script_queue = scripts if scripts is not None else []
        super().__init__(*args, **kwargs)
        self._scripted_connected = False
        self.connect_count = 0

    @property
    def is_connected(self) -> bool:
        return self._scripted_connected

    @property
    def is_closed(self) -> bool:
        return not self._scripted_connected

    def connect(self) -> None:
        self.connect_count += 1
        self.sock = Mock()  # type: ignore[assignment]
        self._scripted_connected = True

    def close(self) -> None:
        self._scripted_connected = False
        super().close()

    def request(self, *args: typing.Any, **kwargs: typing.Any) -> None:
        if not self._scripted_connected:
            self.connect()

    def getresponse(self) -> HTTPResponse:
        spec = self._script_queue.pop(0)
        if spec.get("chunked"):
            return response_over_httplib(
                ChunkedRaw(spec["framed"]),
                headers=spec["headers"],
                status=spec["status"],
                chunked=True,
            )
        return response_over_httplib(
            ScriptedRaw(spec["script"]),
            headers=spec["headers"],
            status=spec["status"],
            length=spec["length"],
        )


class ScriptedPool(HTTPConnectionPool):
    ConnectionCls = ScriptedConnection  # type: ignore[assignment]

    def __init__(
        self, scripts: list[dict[str, typing.Any]], **kwargs: typing.Any
    ) -> None:
        self._script_scripts = scripts
        super().__init__("scripted.test", 80, maxsize=1, retries=Retry(0), **kwargs)

    def _new_conn(self) -> HTTPConnection:
        conn = super()._new_conn()
        conn._script_queue = self._script_scripts  # type: ignore[attr-defined]
        return conn


FOLLOW_UP = {
    "status": 200,
    "headers": {"Content-Length": "2"},
    "length": 2,
    "script": [b"ok"],
}


@pytest.mark.parametrize(
    ("spec", "expected_status", "expected_stage", "new_transport"),
    [
        pytest.param(
            {
                "status": 200,
                "headers": {"Content-Length": "5"},
                "length": 5,
                "script": [b"a", b"bcde"],
            },
            DrainStatus.COMPLETED,
            None,
            False,
            id="normal",
        ),
        pytest.param(
            {
                "status": 200,
                "headers": {"Content-Length": "5"},
                "length": 5,
                "script": [b"a", b"bc", b""],
            },
            DrainStatus.TRUNCATED,
            "content_length",
            True,
            id="truncated",
        ),
        pytest.param(
            {
                "status": 200,
                "headers": {"Content-Length": "5"},
                "length": 5,
                "script": [b"a", b"bc", ConnectionResetError("reset")],
            },
            DrainStatus.READ_ERROR,
            "socket_read",
            True,
            id="read-error",
        ),
        pytest.param(
            {
                "status": 200,
                "headers": {"Transfer-Encoding": "chunked"},
                "chunked": True,
                "framed": b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n",
            },
            DrainStatus.COMPLETED,
            None,
            False,
            id="chunked",
        ),
    ],
)
def test_pool_recycle_and_connection_identity(
    spec: dict[str, typing.Any],
    expected_status: DrainStatus,
    expected_stage: str | None,
    new_transport: bool,
) -> None:
    pool = ScriptedPool([spec, FOLLOW_UP])
    put_calls: list[HTTPConnection | None] = []
    original_put = pool._put_conn

    def counting_put(conn: HTTPConnection | None) -> None:
        put_calls.append(conn)
        original_put(conn)

    pool._put_conn = counting_put  # type: ignore[method-assign]

    try:
        response = pool.urlopen("GET", "/", preload_content=False)
        connection = response.connection
        assert connection is not None
        assert response.read(1) == b"a"

        diagnostics = response.drain_conn()

        assert diagnostics.status is expected_status
        assert diagnostics.failure_stage == expected_stage
        assert diagnostics.response_status == 200
        assert diagnostics.reusable is (expected_status is DrainStatus.COMPLETED)
        assert diagnostics.connection_released is True
        assert diagnostics.connection_connected is (not new_transport)
        assert diagnostics.connection_identity == id(connection)
        assert response.status == 200
        if "Content-Length" in spec["headers"]:
            content_length = spec["headers"]["Content-Length"]
            assert response.headers["Content-Length"] == content_length
            assert diagnostics.content_length == content_length
        else:
            assert response.headers["Transfer-Encoding"] == "chunked"
            assert diagnostics.content_length is None

        assert response.drain_conn() is diagnostics
        assert len(put_calls) == 1
        assert connection in pool.pool.queue

        next_response = pool.urlopen("GET", "/next", preload_content=False)
        assert next_response.connection is connection
        assert next_response.status == 200
        assert next_response.read() == b"ok"
        assert (
            next_response.drain_conn().status is DrainStatus.NO_REMAINING_CONTENT
        )
        assert connection.is_connected is True
        assert connection.connect_count == (2 if new_transport else 1)
    finally:
        pool.close()
