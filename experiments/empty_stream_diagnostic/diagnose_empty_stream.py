#!/usr/bin/env python3
"""
Reproducible protocol diagnostic for "streaming response handed straight to
``websockets.Connection.send``".

The diagnostic drives the library only through its public entries
(``websockets.serve`` / ``websockets.connect`` / ``send`` / async iteration of
incoming messages).  It never monkeypatches or reimplements library internals
to manufacture a conclusion.  The only extra observer is a transparent TCP
relay with a passive RFC 6455 frame parser, so the recorded opcode/FIN bits
are the real bytes on the loopback wire.

Topology (all loopback):

    adapter/client (public ``websockets.connect`` + ``send``)
        -> WireTap proxy (transparent relay + passive frame tap)
        -> ``websockets.serve`` server (public ``async for message in ws``)

On the ``main`` connection, in order:

    1. async iterator that yields nothing
    2. async iterator yielding exactly one ``b""``
    3. async iterator yielding exactly one ``""``
    4. explicit ``send(b"")`` control
    5. explicit ``send("")`` control
    6. ordinary boundary marker ``send("BOUNDARY-MARKER-001")``

On a second ``failure`` connection, an async iterator yields one real first
segment and then raises an application exception.  The case records the
sender exception, the resulting connection state/close code, the wire frames
(including the library-generated close), and the outcome of the next send,
for direct comparison with the zero-output case on the healthy connection.

Run from the repository root (or anywhere; the script bootstraps ``src``):

    python experiments/empty_stream_diagnostic/diagnose_empty_stream.py

It writes ``diagnostic_report.json`` and ``diagnostic_report.md`` next to this
script and prints a compact transcript to stdout.  Exit code is non-zero if
any self-check of the observed protocol facts fails.
"""

from __future__ import annotations

import asyncio
import json
import platform
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:  # pragma: no cover - non-text stdout
    pass

import websockets  # noqa: E402


OPCODE_NAMES = {
    0: "CONTINUATION",
    1: "TEXT",
    2: "BINARY",
    8: "CLOSE",
    9: "PING",
    10: "PONG",
}

MARKER_TEXT = "BOUNDARY-MARKER-001"
BOOM_FIRST_SEGMENT = b"first-segment-before-boom"
BOOM_REASON = "error in fragmented message"


class AppStreamError(Exception):
    """Application-level failure raised by a streaming response."""


# ---------------------------------------------------------------------------
# Streaming inputs used by the adapter under diagnosis
# ---------------------------------------------------------------------------


async def stream_yields_nothing():
    """Async iterator with zero outputs (the 'no message' case)."""
    if False:  # pragma: no cover - makes this an async generator function
        yield b""


async def stream_one_empty_bytes():
    """Async iterator yielding exactly one empty bytestring."""
    yield b""


async def stream_one_empty_text():
    """Async iterator yielding exactly one empty string."""
    yield ""


async def stream_boom_after_first_segment():
    """Yield one real first fragment, then fail with an app exception."""
    yield BOOM_FIRST_SEGMENT
    await asyncio.sleep(0)
    raise AppStreamError("upstream application failed after first segment")


# ---------------------------------------------------------------------------
# Passive wire observer: parses frames from the relayed byte stream only
# ---------------------------------------------------------------------------


@dataclass
class FrameRecord:
    conn: str
    direction: str  # "c->s" (client/adapter -> server) or "s->c"
    seq: int
    fin: bool
    opcode: int
    opcode_name: str
    masked: bool
    payload_len: int
    payload_preview: str
    close_code: int | None


def preview_payload(opcode: int, payload: bytes) -> str:
    if opcode == 1:  # TEXT
        text = payload.decode("utf-8", errors="replace")
        shown = repr(text[:80])
        return shown + ("..." if len(text) > 80 else "")
    if opcode == 8 and len(payload) >= 2:  # CLOSE
        code = int.from_bytes(payload[:2], "big")
        reason = payload[2:].decode("utf-8", errors="replace")
        return f"close code={code} reason={reason!r}"
    shown = repr(bytes(payload[:80]))
    return shown + ("..." if len(payload) > 80 else "")


class FrameTap:
    """Incremental RFC 6455 frame parser used as a read-only tap."""

    def __init__(self, conn: str, records: list[FrameRecord]) -> None:
        self.conn = conn
        self.records = records
        self.buffers: dict[str, bytearray] = {}
        self.next_seq = 0

    def feed(self, data: bytes, direction: str) -> None:
        buffer = self.buffers.setdefault(direction, bytearray())
        buffer.extend(data)
        while True:
            record = self._parse_one(direction, buffer)
            if record is None:
                return
            self.records.append(record)

    def _parse_one(self, direction: str, buf: bytearray) -> FrameRecord | None:
        if len(buf) < 2:
            return None

        fin = bool(buf[0] & 0x80)
        opcode = buf[0] & 0x0F
        masked = bool(buf[1] & 0x80)
        length = buf[1] & 0x7F
        index = 2

        if length == 126:
            if len(buf) < 4:
                return None
            length = int.from_bytes(buf[2:4], "big")
            index = 4
        elif length == 127:
            if len(buf) < 10:
                return None
            length = int.from_bytes(buf[2:10], "big")
            index = 10

        mask = b""
        if masked:
            if len(buf) < index + 4:
                return None
            mask = bytes(buf[index : index + 4])
            index += 4

        end = index + length
        if len(buf) < end:
            return None

        payload = bytes(buf[index:end])
        if masked:
            payload = bytes(value ^ mask[i % 4] for i, value in enumerate(payload))

        del buf[:end]
        self.next_seq += 1
        close_code = (
            int.from_bytes(payload[:2], "big")
            if opcode == 8 and len(payload) >= 2
            else None
        )
        return FrameRecord(
            conn=self.conn,
            direction=direction,
            seq=self.next_seq,
            fin=fin,
            opcode=opcode,
            opcode_name=OPCODE_NAMES.get(opcode, f"OPCODE_{opcode}"),
            masked=masked,
            payload_len=length,
            payload_preview=preview_payload(opcode, payload),
            close_code=close_code,
        )


class WireProxy:
    """Transparent TCP relay with a frame tap, one instance per scenario."""

    def __init__(self, label: str, backend_port: int, frames: list[FrameRecord]):
        self.label = label
        self.backend_port = backend_port
        self.frames = frames
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(
            self._handle_connection, "127.0.0.1", 0
        )
        sockets = self.server.sockets or ()
        self.port = sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def _handle_connection(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        server_reader, server_writer = await asyncio.open_connection(
            "127.0.0.1", self.backend_port
        )
        tap = FrameTap(self.label, self.frames)

        async def pump(
            reader: asyncio.StreamReader,
            writer: asyncio.StreamWriter,
            direction: str,
        ) -> None:
            # Skip the HTTP upgrade headers; only WebSocket frames are tapped.
            header_buffer = b""
            upgraded = False
            try:
                while True:
                    data = await reader.read(65536)
                    if not data:
                        break
                    if not upgraded:
                        header_buffer += data
                        cut = header_buffer.find(b"\r\n\r\n")
                        if cut == -1:
                            continue
                        header = header_buffer[: cut + 4]
                        remainder = header_buffer[cut + 4 :]
                        upgraded = True
                        writer.write(header)
                        if remainder:
                            tap.feed(remainder, direction)
                            writer.write(remainder)
                        await writer.drain()
                    else:
                        tap.feed(data, direction)
                        writer.write(data)
                        await writer.drain()
            except (ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError):
                pass
            finally:
                try:
                    if writer.can_write_eof():
                        writer.write_eof()
                except (OSError, NotImplementedError):
                    pass

        client_to_server = asyncio.create_task(
            pump(client_reader, server_writer, "c->s")
        )
        server_to_client = asyncio.create_task(
            pump(server_reader, client_writer, "s->c")
        )
        await asyncio.gather(client_to_server, server_to_client, return_exceptions=True)
        for writer in (client_writer, server_writer):
            try:
                writer.close()
            except OSError:
                pass
        await asyncio.gather(
            client_writer.wait_closed(),
            server_writer.wait_closed(),
            return_exceptions=True,
        )


# ---------------------------------------------------------------------------
# Server side: real websockets server, records completed messages + close
# ---------------------------------------------------------------------------


server_records: dict[str, dict] = {}
handler_done: dict[str, asyncio.Event] = {}


async def diagnostic_server_handler(ws: websockets.ServerConnection) -> None:
    parsed = urlsplit(ws.request.path)
    case = parse_qs(parsed.query).get("case", ["unknown"])[0]
    record: dict = {
        "case": case,
        "path": ws.request.path,
        "messages": [],
        "handler_ended_with": None,
        "handler_error_type": None,
        "handler_error": None,
        "exception_close_code": None,
        "close_code": None,
        "close_reason": None,
    }
    server_records[case] = record
    done = asyncio.Event()
    handler_done[case] = done
    try:
        async for message in ws:
            record["messages"].append(
                {
                    "seq": len(record["messages"]),
                    "repr": repr(message),
                    "python_type": type(message).__name__,
                    "length": len(message),
                }
            )
    except BaseException as exc:  # diagnostic: record whatever ends the loop
        record["handler_ended_with"] = "raised"
        record["handler_error_type"] = f"{type(exc).__module__}.{type(exc).__name__}"
        record["handler_error"] = str(exc)
        received_close = getattr(exc, "rcvd", None)
        record["exception_close_code"] = getattr(received_close, "code", None)
    else:
        record["handler_ended_with"] = "clean-iteration-end"
    finally:
        record["close_code"] = ws.close_code
        record["close_reason"] = ws.close_reason
        done.set()


# ---------------------------------------------------------------------------
# Client/adapter side: the adapter under diagnosis is one direct send() call
# ---------------------------------------------------------------------------


def input_kind(message: object) -> str:
    if isinstance(message, str):
        return "str (unfragmented)"
    if isinstance(message, (bytes, bytearray, memoryview)):
        return "bytes-like (unfragmented)"
    if hasattr(message, "__aiter__"):
        return "AsyncIterable"
    if hasattr(message, "__iter__"):
        return "Iterable"
    return type(message).__name__


async def observe_send(
    conn_label: str,
    case_id: str,
    description: str,
    message: object,
    ws: websockets.ClientConnection,
    frames: list[FrameRecord],
    sender_calls: list[dict],
    settle_seconds: float = 0.12,
) -> dict:
    frames_before = sum(1 for frame in frames if frame.conn == conn_label)
    entry: dict = {
        "conn": conn_label,
        "case": case_id,
        "description": description,
        "input_kind": input_kind(message),
        "state_before": ws.state.name,
    }
    started = time.perf_counter()
    try:
        await ws.send(message)  # the adapter hands the stream straight to send
    except BaseException as exc:  # record the sender-visible exception
        entry["send_outcome"] = "raised"
        entry["sender_exception_type"] = f"{type(exc).__module__}.{type(exc).__name__}"
        entry["sender_exception"] = str(exc)
    else:
        entry["send_outcome"] = "returned"
        entry["sender_exception_type"] = None
        entry["sender_exception"] = None
    entry["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)

    # Let the relay pumps tap the frames produced by this send.
    await asyncio.sleep(settle_seconds)
    conn_frames = [frame for frame in frames if frame.conn == conn_label]
    new_frames = conn_frames[frames_before:]
    entry["state_after"] = ws.state.name
    entry["close_code_after"] = ws.close_code
    entry["close_reason_after"] = ws.close_reason
    entry["wire_frames"] = [
        {
            "seq": frame.seq,
            "direction": frame.direction,
            "fin": frame.fin,
            "opcode": frame.opcode,
            "opcode_name": frame.opcode_name,
            "payload_len": frame.payload_len,
            "payload_preview": frame.payload_preview,
            "close_code": frame.close_code,
        }
        for frame in new_frames
    ]
    sender_calls.append(entry)
    return entry


async def wait_for_state_name(
    ws: websockets.ClientConnection, state_name: str, timeout: float = 3.0
) -> bool:
    deadline = time.monotonic() + timeout
    while ws.state.name != state_name:
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.02)
    return True


async def run_main_connection(
    proxy_port: int, frames: list[FrameRecord], sender_calls: list[dict]
) -> None:
    uri = f"ws://127.0.0.1:{proxy_port}/?case=main"
    async with websockets.connect(uri, close_timeout=5, compression=None) as ws:
        await observe_send(
            "main",
            "stream-none",
            "async iterator that produces no items",
            stream_yields_nothing(),
            ws,
            frames,
            sender_calls,
        )
        await observe_send(
            "main",
            "stream-one-empty-bytes",
            "async iterator yielding exactly one b''",
            stream_one_empty_bytes(),
            ws,
            frames,
            sender_calls,
        )
        await observe_send(
            "main",
            "stream-one-empty-text",
            "async iterator yielding exactly one ''",
            stream_one_empty_text(),
            ws,
            frames,
            sender_calls,
        )
        await observe_send(
            "main",
            "control-explicit-empty-bytes",
            "explicit control: await ws.send(b'')",
            b"",
            ws,
            frames,
            sender_calls,
        )
        await observe_send(
            "main",
            "control-explicit-empty-text",
            "explicit control: await ws.send('')",
            "",
            ws,
            frames,
            sender_calls,
        )
        await observe_send(
            "main",
            "boundary-marker",
            f"ordinary boundary marker: await ws.send({MARKER_TEXT!r})",
            MARKER_TEXT,
            ws,
            frames,
            sender_calls,
        )
    # Exiting the context performs a normal 1000 closing handshake.


async def run_failure_connection(
    proxy_port: int, frames: list[FrameRecord], sender_calls: list[dict],
    probes: list[dict],
) -> None:
    uri = f"ws://127.0.0.1:{proxy_port}/?case=failure"
    async with websockets.connect(uri, close_timeout=5, compression=None) as ws:
        await observe_send(
            "failure",
            "stream-boom-after-first-segment",
            "async iterator yields one real segment then raises AppStreamError",
            stream_boom_after_first_segment(),
            ws,
            frames,
            sender_calls,
            settle_seconds=0.25,
        )
        settled_closed = await wait_for_state_name(ws, "CLOSED", timeout=3.0)
        probe: dict = {
            "case": "next-send-after-application-exception",
            "settled_closed": settled_closed,
            "state_before_probe": ws.state.name,
            "close_code_before_probe": ws.close_code,
            "close_reason_before_probe": ws.close_reason,
        }
        try:
            await ws.send("NEXT-SEND-AFTER-BOOM")
        except BaseException as exc:
            probe["outcome"] = "raised"
            probe["exception_type"] = f"{type(exc).__module__}.{type(exc).__name__}"
            probe["exception"] = str(exc)
            received_close = getattr(exc, "rcvd", None)
            probe["exception_close_code"] = getattr(received_close, "code", None)
            sent_close = getattr(exc, "sent", None)
            probe["exception_sent_close_code"] = getattr(sent_close, "code", None)
        else:
            probe["outcome"] = "returned"
            probe["exception_type"] = None
            probe["exception"] = None
        probe["state_after_probe"] = ws.state.name
        probe["close_code_after_probe"] = ws.close_code
        probes.append(probe)


# ---------------------------------------------------------------------------
# Checks against the observed evidence
# ---------------------------------------------------------------------------


def evaluate_checks(report: dict) -> list[dict]:
    frames = report["wire_frames"]
    sender_calls = {call["case"]: call for call in report["sender_calls"]}
    server_main = report["server_observations"].get("main", {})
    server_failure = report["server_observations"].get("failure", {})
    probe = report["next_send_probe"]

    main_c2s = [f for f in frames if f["conn"] == "main" and f["direction"] == "c->s"]
    failure_c2s = [
        f for f in frames if f["conn"] == "failure" and f["direction"] == "c->s"
    ]
    failure_s2c = [
        f for f in frames if f["conn"] == "failure" and f["direction"] == "s->c"
    ]

    expected_main = [
        (False, 2, "BINARY", 0),   # one b"" first fragment, FIN=0
        (True, 0, "CONTINUATION", 0),  # library synthetic terminator
        (False, 1, "TEXT", 0),     # one "" first fragment, FIN=0
        (True, 0, "CONTINUATION", 0),
        (True, 2, "BINARY", 0),    # explicit send(b"")
        (True, 1, "TEXT", 0),      # explicit send("")
        (True, 1, "TEXT", len(MARKER_TEXT)),  # boundary marker
    ]
    actual_main = [(f["fin"], f["opcode"], f["opcode_name"], f["payload_len"])
                   for f in main_c2s]
    actual_main_data = [item for item in actual_main if item[1] != 8]
    main_close = [f for f in main_c2s if f["opcode"] == 8]

    main_messages = [m["repr"] for m in server_main.get("messages", [])]
    expected_messages = ["b''", "''", "b''", "''", repr(MARKER_TEXT)]
    main_types = [m["python_type"] for m in server_main.get("messages", [])]

    boom_call = sender_calls.get("stream-boom-after-first-segment", {})

    checks = [
        {
            "name": "main connection wire frame sequence matches the six sends",
            "ok": actual_main_data == expected_main
            and any(f["close_code"] == 1000 for f in main_close),
            "detail": f"data_frames={actual_main_data}; trailing_close={main_close}",
        },
        {
            "name": "zero-yield iterator emits zero frames (no frame before the empty-bytes case)",
            "ok": sender_calls["stream-none"]["wire_frames"] == [],
            "detail": f"wire_frames={sender_calls['stream-none']['wire_frames']}",
        },
        {
            "name": "receiver completes five messages in order with Python types bytes,str,bytes,str,str",
            "ok": main_messages == expected_messages
            and main_types == ["bytes", "str", "bytes", "str", "str"],
            "detail": f"reprs={main_messages} types={main_types}",
        },
        {
            "name": "zero-yield case leaves the connection OPEN and the marker is delivered",
            "ok": sender_calls["stream-none"]["state_after"] == "OPEN"
            and any(m["repr"] == repr(MARKER_TEXT) for m in server_main.get("messages", [])),
            "detail": f"state={sender_calls['stream-none']['state_after']}",
        },
        {
            "name": "boom stream sends BINARY FIN=0 with the first segment then CLOSE 1011",
            "ok": (
                len(failure_c2s) == 2
                and failure_c2s[0]["fin"] is False
                and failure_c2s[0]["opcode"] == 2
                and failure_c2s[0]["payload_len"] == len(BOOM_FIRST_SEGMENT)
                and failure_c2s[1]["fin"] is True
                and failure_c2s[1]["opcode"] == 8
                and failure_c2s[1]["close_code"] == 1011
            ),
            "detail": f"failure c->s frames={failure_c2s}",
        },
        {
            "name": "server answers close-mid-fragment with CLOSE 1002 incomplete fragmented message",
            "ok": any(
                f["direction"] == "s->c"
                and f["opcode"] == 8
                and f["close_code"] == 1002
                and "incomplete fragmented message" in (f["payload_preview"] or "")
                for f in frames
            ),
            "detail": f"failure s->c frames={failure_s2c}",
        },
        {
            "name": "sender sees the original application exception AppStreamError",
            "ok": boom_call.get("send_outcome") == "raised"
            and boom_call.get("sender_exception_type", "").endswith("AppStreamError"),
            "detail": f"call={boom_call.get('send_outcome')} "
            f"exc={boom_call.get('sender_exception_type')}: "
            f"{boom_call.get('sender_exception')}",
        },
        {
            "name": "failure connection reaches CLOSED state",
            "ok": probe.get("state_before_probe") == "CLOSED"
            or probe.get("state_after_probe") == "CLOSED",
            "detail": f"before={probe.get('state_before_probe')} "
            f"after={probe.get('state_after_probe')} "
            f"client_close_code={probe.get('close_code_after_probe')}",
        },
        {
            "name": "next send after the application exception raises ConnectionClosedError",
            "ok": probe.get("outcome") == "raised"
            and probe.get("exception_type", "").endswith("ConnectionClosedError"),
            "detail": f"outcome={probe.get('outcome')} "
            f"exc={probe.get('exception_type')}: {probe.get('exception')}",
        },
        {
            "name": "server never completes the interrupted first segment as a message",
            "ok": server_failure.get("messages", []) == []
            and "ConnectionClosed" in (server_failure.get("handler_error_type") or "")
            and "1002" in (server_failure.get("handler_error") or ""),
            "detail": f"messages={server_failure.get('messages')} "
            f"handler_error={server_failure.get('handler_error_type')}: "
            f"{server_failure.get('handler_error')}",
        },
    ]
    return checks


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------


def md_escape(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def md_table(headers: list[str], rows: list[list[object]]) -> str:
    lines = ["| " + " | ".join(headers) + " |"]
    lines.append("| " + " | ".join("---" for _ in headers) + " |")
    for row in rows:
        lines.append("| " + " | ".join(md_escape(cell) for cell in row) + " |")
    return "\n".join(lines)


def render_markdown(report: dict, checks: list[dict]) -> str:
    meta = report["meta"]
    frames = report["wire_frames"]
    calls = report["sender_calls"]
    probes = report["next_send_probe"]
    server = report["server_observations"]

    call_by_case = {call["case"]: call for call in calls}

    lines: list[str] = []
    lines.append("# websockets 空迭代器 / 空消息协议诊断报告")
    lines.append("")
    lines.append(f"- 生成时间（UTC）：{meta['generated_at_utc']}")
    lines.append(f"- Python：{meta['python']}（{meta['platform']}）")
    lines.append(f"- websockets：`{meta['websockets_version']}`")
    lines.append(f"- 库来源：`{meta['websockets_file']}`")
    if meta.get("git_commit"):
        lines.append(f"- 仓库快照：`{meta['git_commit']}`")
    lines.append("- 观测方式：仅使用库公开入口（`websockets.serve` / `connect` / `send` / 异步迭代 `recv`）；")
    lines.append("  另加一个透明 TCP 中继 + 被动 RFC 6455 帧解析器记录真实 opcode/FIN，未改写库内部状态。")
    lines.append("- 压缩：两端均显式 `compression=None` 关闭 permessage-deflate，tap 记录的 payload 即原始字节；")
    lines.append("  opcode/FIN/分片边界结论与压缩无关（库默认会协商 deflate，那时数据帧带 RSV1 且 payload 为压缩字节）。")
    lines.append("- 复跑：`python experiments/empty_stream_diagnostic/diagnose_empty_stream.py`")
    lines.append("")

    lines.append("## 1. 结论速览")
    lines.append("")
    lines.append(
        "三种被适配器当成同一业务信号的输入，在协议层是**三种不同事实**："
        "零产出迭代器让 `send` 在拉到第一个 item 前就 `return`，**一个帧都不发**；"
        "只产出一次 `b\"\"` 会发出 `BINARY(FIN=0,len=0)` + 库补的 `CONTINUATION(FIN=1,len=0)`，"
        "对端重组出 `b\"\"`（`bytes`）；只产出一次 `\"\"` 对应 `TEXT(FIN=0,len=0)` + "
        "`CONTINUATION(FIN=1,len=0)`，对端重组出 `\"\"`（`str`）。"
        "显式 `send(b\"\")` / `send(\"\")` 则各是**单个** `FIN=1` 的空数据帧。"
    )
    lines.append("")
    summary_rows = [
        ["stream-none（零产出）", "`send` 正常返回", "无帧（0 frames）",
         "对端无任何消息；连接保持 OPEN", "OPEN / close_code=None"],
        ["stream-one-empty-bytes（一次 `b\"\"`）", "`send` 正常返回",
         "BINARY FIN=0 len=0；CONT FIN=1 len=0", "`b''`（`bytes`，1 条）", "OPEN"],
        ["stream-one-empty-text（一次 `\"\"`）", "`send` 正常返回",
         "TEXT FIN=0 len=0；CONT FIN=1 len=0", "`''`（`str`，1 条）", "OPEN"],
        ["control `send(b\"\")`", "`send` 正常返回", "BINARY FIN=1 len=0（单帧）",
         "`b''`（`bytes`，1 条）", "OPEN"],
        ["control `send(\"\")`", "`send` 正常返回", "TEXT FIN=1 len=0（单帧）",
         "`''`（`str`，1 条）", "OPEN"],
        [f"boundary `send({MARKER_TEXT!r})`", "`send` 正常返回",
         f"TEXT FIN=1 len={len(MARKER_TEXT)}（单帧）", f"`{MARKER_TEXT}`（`str`）", "OPEN"],
        ["boom 流（第一段后抛 AppStreamError）", "调用方收到 `AppStreamError`",
         f"BINARY FIN=0 len={len(BOOM_FIRST_SEGMENT)}；CLOSE FIN=1 code=1011",
         "第一段**未完成**；server 收到 1011 时碎片未完成，回 `CLOSE 1002`；handler 抛 ConnectionClosedError（received 1011; sent 1002）",
         "CLOSED（客户端 `ws.close_code` 见第 5 节说明）"],
    ]
    lines.append(md_table(["用例", "sender 结果", "线上真实帧（c→s）", "接收方完成的消息/异常", "用例后连接状态"], summary_rows))
    lines.append("")

    lines.append("## 2. 主连接真实帧明细（同一条回环连接，按线上顺序）")
    lines.append("")
    main_frames = [f for f in frames if f["conn"] == "main"]
    rows = [
        [f["seq"], f["direction"], "FIN=1" if f["fin"] else "FIN=0",
         f"{f['opcode_name']}({f['opcode']})", f["payload_len"],
         f["payload_preview"], f["close_code"] or ""]
        for f in main_frames
    ]
    lines.append(md_table(["#", "方向", "FIN", "opcode", "payload 长度", "payload 预览", "close code"], rows))
    lines.append("")
    lines.append("各发送用例在 `send` 返回后、经中继 tap 关联到的帧：")
    lines.append("")
    case_rows = []
    for case_id in [
        "stream-none", "stream-one-empty-bytes", "stream-one-empty-text",
        "control-explicit-empty-bytes", "control-explicit-empty-text", "boundary-marker",
    ]:
        call = call_by_case[case_id]
        frame_desc = "; ".join(
            f"{f['direction']} {f['opcode_name']} FIN={'1' if f['fin'] else '0'} "
            f"len={f['payload_len']}" + (f" code={f['close_code']}" if f["close_code"] else "")
            for f in call["wire_frames"]
        ) or "（无帧）"
        case_rows.append([case_id, call["send_outcome"], call["state_after"],
                          call["close_code_after"] if call["close_code_after"] is not None else "",
                          frame_desc])
    lines.append(md_table(["用例", "send 结果", "send 后 state", "close_code", "关联到的真实帧"], case_rows))
    lines.append("")

    lines.append("## 3. 接收方完成的消息及其 Python 类型（库 `recv`/异步迭代观测）")
    lines.append("")
    main_server = server.get("main", {})
    msg_rows = [
        [m["seq"], m["repr"], f"`{m['python_type']}`", m["length"]]
        for m in main_server.get("messages", [])
    ]
    lines.append(f"连接 `main`（path `{main_server.get('path')}`）handler 正常结束方式："
                 f"`{main_server.get('handler_ended_with')}`，结束时 `ws.close_code={main_server.get('close_code')}`。")
    lines.append("")
    lines.append(md_table(["序号", "消息 repr", "Python 类型", "len"], msg_rows))
    lines.append("")
    failure_server = server.get("failure", {})
    lines.append(f"连接 `failure`（path `{failure_server.get('path')}`）：")
    lines.append("")
    lines.append(f"- 完成的消息数：{len(failure_server.get('messages', []))}（被第一段碎片挂起的组装从未等到 FIN）")
    lines.append(f"- handler 结束：`{failure_server.get('handler_ended_with')}`")
    lines.append(f"- 接收异常：`{failure_server.get('handler_error_type')}`：{failure_server.get('handler_error')}")
    lines.append(f"- 异常携带 close code：`{failure_server.get('exception_close_code')}`；"
                 f"handler 结束时 `ws.close_code={failure_server.get('close_code')}`")
    lines.append("")

    lines.append("## 4. 异常用例：sender 异常、连接状态与下一次发送")
    lines.append("")
    boom = call_by_case.get("stream-boom-after-first-segment", {})
    probe = probes
    fail_frames = [f for f in frames if f["conn"] == "failure"]
    rows = [
        ["boom 流式 `send()` 结果", boom.get("send_outcome", "")],
        ["sender 看到的异常", f"`{boom.get('sender_exception_type')}`: {boom.get('sender_exception')}"],
        ["`send()` 返回时 `ws.state`", boom.get("state_after", "")],
        ["`send()` 返回时 `ws.close_code`", boom.get("close_code_after")],
        ["settle 后是否到 CLOSED", probe.get("settled_closed")],
        ["下一次发送前 state / close_code", f"{probe.get('state_before_probe')} / {probe.get('close_code_before_probe')}"],
        ["下一次 `ws.send('NEXT-SEND-AFTER-BOOM')` 结果", probe.get("outcome", "")],
        ["下一次发送异常", f"`{probe.get('exception_type')}`: {probe.get('exception')}"],
        ["异常中的 close code（rcvd/sent）",
         f"rcvd={probe.get('exception_close_code')} sent={probe.get('exception_sent_close_code')}"],
        ["探针后 state / close_code", f"{probe.get('state_after_probe')} / {probe.get('close_code_after_probe')}"],
    ]
    lines.append(md_table(["观测点", "结果"], rows))
    lines.append("")
    lines.append("failure 连接全部真实帧：")
    lines.append("")
    rows = [
        [f["seq"], f["direction"], "FIN=1" if f["fin"] else "FIN=0",
         f"{f['opcode_name']}({f['opcode']})", f["payload_len"],
         f["payload_preview"], f["close_code"] or ""]
        for f in fail_frames
    ]
    lines.append(md_table(["#", "方向", "FIN", "opcode", "payload 长度", "payload 预览", "close code"], rows))
    lines.append("")

    lines.append("## 5. 机制解释：类型何时决定、谁判定空输入、边界来自哪里")
    lines.append("")
    lines.append("**消息类型的决定时点。** `Connection.send` 先处理非迭代的 `str`/bytes-like 分支"
                 "（`src/websockets/asyncio/connection.py:479` 与 `:486`），调用 `send_text` / "
                 "`send_binary` 时 opcode 在调用当下就由 Python 类型确定，且默认 `fin=True`。"
                 "传入异步迭代器时走 `AsyncIterable` 分支（`src/websockets/asyncio/connection.py:559`）："
                 "类型不是在 `send` 入口决定，而是在 **第一次 `await anext(achunks)` 拿到第一个 item 之后**，"
                 "由 `isinstance(chunk, str)` / `isinstance(chunk, BytesLike)` 决定首帧 opcode"
                 "（`:570` 与 `:578`），首帧一律以 `fin=False` 发出。对端 `Assembler.get` 则用"
                 "**首帧 opcode** 决定重组后的 Python 类型：`decode = frame.opcode is TEXT`"
                 "（`src/websockets/asyncio/messages.py` 的 `Assembler.get`），TEXT → `str`（UTF-8 解码），"
                 "BINARY → `bytes`。")
    lines.append("")
    lines.append("**哪一层判定「空输入」。** 零产出迭代器的空判定发生在**库的发送入口**："
                 "`chunk = await anext(achunks)` 抛 `StopAsyncIteration` 被 "
                 "`except StopAsyncIteration: return` 捕获（`src/websockets/asyncio/connection.py:561-564`），"
                 "此时 `send_in_progress` 尚未创建、没有任何 `protocol.send_*` 调用，所以**线上零帧**，"
                 "对端 Assembler 不会为这次调用产出任何消息，下一条边界标记成为对端收到的下一条消息。"
                 "这不是 WebSocket 协议层的「空消息」——协议里不存在「调用过 send 但没有内容」的信号，"
                 "静默与「适配器根本没调用 send」在线上不可区分。")
    lines.append("")
    lines.append("对于只产出一次 `b\"\"` / `\"\"` 的迭代器，库**没有任何针对空载荷的特判**："
                 "空值只是长度为 0 的 fragment payload。因为迭代器路径把第一个 item 也当作「首片」并以 "
                 "`fin=False` 发出，所以这个空首帧**不结束消息**；迭代耗尽后，库无条件补一帧 "
                 "`self.protocol.send_continuation(b\"\", fin=True)`"
                 "（`src/websockets/asyncio/connection.py:600-602`）作为终止边界。")
    lines.append("")
    lines.append("**哪些边界来自 continuation 帧。** 迭代器路径下：")
    lines.append("- 消息**起点与类型**由第一个数据帧给出：`TEXT(1)` 或 `BINARY(2)`，且 `FIN=0`；")
    lines.append("- 迭代器产出的**每个后续 item** 都作为 `CONTINUATION(0)`、`FIN=0` 发送"
                 "（`src/websockets/asyncio/connection.py:590-598`）；")
    lines.append("- 消息**终点（FIN=1）是库合成的空 continuation 帧**（opcode 0，payload 0 字节，FIN=1）；")
    lines.append("- 对照之下，显式 `send(b\"\")` / `send(\"\")` 走非迭代分支，空消息就是**单个** "
                 "`BINARY/TEXT, FIN=1, len=0` 帧，没有 continuation。")
    lines.append("")
    lines.append("接收端 `Assembler.get` 的完成判据是 `while not frame.fin`：不断收集 CONT 帧，"
                 "最后 `b\"\".join(...)` 后按首帧 opcode 解码/返回（`src/websockets/asyncio/messages.py`）。"
                 "因此「空首片 + 空 FIN-continuation」与「单个 FIN=1 空数据帧」重组结果完全相同"
                 "（分别是 `b\"\"` 或 `\"\"`），差别只在线上帧形状。")
    lines.append("")
    lines.append("**异常路径与连接状态。** boom 流在第一个片段发出后、于 `async for` 拉取后续 item 时抛出 "
                 "`AppStreamError`；该异常被 `send` 的 `except Exception` 捕获"
                 "（`src/websockets/asyncio/connection.py:604-612`），库随即调用 "
                 "`self.protocol.fail(CloseCode.INTERNAL_ERROR, \"error in fragmented message\")`："
                 "sans-I/O 层发出 `CLOSE(8)`、code=1011（`src/websockets/protocol.py:453-465`），"
                 "并把解析器换成 discard（按 RFC 6455 7.1.7 不再处理后续数据）。"
                 "该 except 块里的 `send_context()` 退出时会等待 TCP 连接真正断开"
                 "（`src/websockets/asyncio/connection.py:906-962`），然后原始应用异常被 `raise` 重新抛出——"
                 "所以**适配器调用方先看到的是 `AppStreamError`**，而不是 `ConnectionClosed`；"
                 "等它捕获到时连接通常已 CLOSED。下一次 `send` 在 `send_context` 入口发现状态不是 OPEN，"
                 "直接抛 `ConnectionClosedError`（携带已发送的 1011 close）。"
                 "服务端收到 BINARY FIN=0 的首段后一直在等 continuation，随后收到 CLOSE 1011："
                 "`recv_frame` 先记录 `close_rcvd=1011`（`src/websockets/protocol.py:706`），"
                 "紧接着发现 `current_size is not None`（FIN=0 首片的碎片消息尚未完成），"
                 "抛 `ProtocolError(\"incomplete fragmented message\")`（`src/websockets/protocol.py:711-712`）；"
                 "`parse()` 的 `except ProtocolError` 转而 `fail(CloseCode.PROTOCOL_ERROR, ...)`"
                 "（`src/websockets/protocol.py:615-617`），所以线路上服务端回的是 "
                 "**`CLOSE code=1002` reason=`incomplete fragmented message`**，而不是 1011 回显；"
                 "随后按服务端角色发起 TCP 关闭（`src/websockets/protocol.py:736-737`）。"
                 "服务端 handler 的 `recv()` 最终抛 "
                 "`ConnectionClosedError: received 1011 ...; then sent 1002 ...`，"
                 "`Assembler` 因连接关闭中止，首段**永远不会被 `recv()` 当成一条完成的消息返回**。")
    lines.append("")
    if probe.get("close_code_after_probe") == 1006 or boom.get("close_code_after") == 1006:
        lines.append(
            "> 观测细节：失败客户端在 `fail()` 后已切换到 discard 解析器，服务端回来的 "
            "`CLOSE code=1002`（碎片未完成触发的协议错误，见上）同样被 discard 丢弃、"
            "不再写入 `close_rcvd`，因此客户端库公开属性 `ws.close_code` 在 CLOSED 后兜底报告 "
            "`1006 ABNORMAL_CLOSURE`（`src/websockets/protocol.py:195-200`）；"
            "而中继 tap 在真实线路上完整记录到客户端发出的 `CLOSE code=1011` 与服务端回的 "
            "`CLOSE code=1002`，服务端库侧 `ws.close_code` 则保留其收到的 `1011`。"
            "**close code 的权威证据以线上帧为准，库状态属性是第二层观测。**"
        )
        lines.append("")

    lines.append("## 6. 适配器如何在「无法提前知道迭代器是否产出」时保留现有接收接口行为")
    lines.append("")
    lines.append("问题的根因不在 websockets：`send(async_iter)` 只能在拉到首项时决定类型，"
                 "且对零产出静默；业务上「这次没有消息」与「明确交付一个空消息」的区分必须由适配器"
                 "在自己的边界上做一次显式决策。两种保留现有接收接口（每个流式响应对应一个业务信号、"
                 "消费方无需改）的做法：")
    lines.append("")
    lines.append("1. **在适配器侧 peek 首项并规范化为空消息帧（推荐用于需要对端也区分的场景）。** "
                 "先 `aiter` + `anext` 探测首项；捕获 `StopAsyncIteration` 时显式 `await ws.send(b\"\")`"
                 "（或 `send(\"\")`，按接收方期望的类型选择），把「无产出」变成一个**单帧 FIN=1 的真实空消息**；"
                 "有首项时把首项与剩余迭代器串成 chain 再交给 `send`，类型仍由首项决定：")
    lines.append("")
    lines.append("```python")
    lines.append("async def publish_stream(ws, stream, *, empty: bytes | str = b\"\"):")
    lines.append("    iterator = aiter(stream)")
    lines.append("    try:")
    lines.append("        first = await anext(iterator)")
    lines.append("    except StopAsyncIteration:")
    lines.append("        # 零产出：直接 send(empty_async_iter) 会一个帧都不发。")
    lines.append("        # 显式发一个空消息，对端 recv() 一定拿到 b'' 或 ''。")
    lines.append("        await ws.send(empty)  # b'' -> 单个 BINARY FIN=1；'' -> TEXT FIN=1")
    lines.append("        return")
    lines.append("")
    lines.append("    async def chain():")
    lines.append("        yield first")
    lines.append("        async for chunk in iterator:")
    lines.append("            yield chunk")
    lines.append("")
    lines.append("    await ws.send(chain())  # 首项类型决定 TEXT/BINARY 与分片边界")
    lines.append("```")
    lines.append("")
    lines.append("2. **把区分留在适配器自己的接收队列里（不改线上契约）。** 如果现有接收接口是适配器"
                 "面向本地消费方的队列/异步迭代，可在包装层计数：零产出时向本地队列投递既有的空哨兵"
                 "（或 `None`）并**不调用 `send`**；产出空 chunk 时按既有约定映射到同一哨兵。"
                 "这样本地消费方行为完全不变，但要清楚：此时对端（WebSocket 另一侧）只看到静默，"
                 "无法区分「无消息」与「空消息」——本次诊断的第 1 行与第 2/3 行在线上的差异正是这一点。")
    lines.append("")
    lines.append("补充建议：流式响应中途可能抛异常时，不要让异常在 `send` 的分片中途逃逸后还复用该连接——"
                 "库已按 1011 失败并关闭连接（本报告第 4 节实证）；适配器应捕获该异常、把它转成"
                 "自己的业务错误信号，并向调用方说明该回环连接已不可用，下一次发送必须走重连。"
                 "若希望「第一段之后失败」不污染 WebSocket 连接，应在适配器层先完整消费/缓冲流"
                 "（或用带外错误通道），再调用 `send`。")
    lines.append("")

    lines.append("## 7. 自检结果")
    lines.append("")
    check_rows = [
        ["PASS" if check["ok"] else "FAIL", check["name"], check["detail"]]
        for check in checks
    ]
    lines.append(md_table(["结果", "检查项", "证据"], check_rows))
    lines.append("")
    passed = sum(1 for check in checks if check["ok"])
    lines.append(f"**{passed}/{len(checks)} 项自检通过。**")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def git_commit() -> str | None:
    import subprocess

    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def build_console_transcript(report: dict, checks: list[dict]) -> str:
    out: list[str] = []
    meta = report["meta"]
    out.append("=" * 78)
    out.append(" websockets empty-stream protocol diagnostic")
    out.append(f" websockets {meta['websockets_version']} @ {meta['websockets_file']}")
    out.append(f" python {meta['python']} | {meta['platform']}")
    out.append("=" * 78)

    for conn in ("main", "failure"):
        out.append("")
        out.append(f"[wire] conn={conn} real frames captured by passive tap:")
        for frame in report["wire_frames"]:
            if frame["conn"] != conn:
                continue
            close = f" close_code={frame['close_code']}" if frame["close_code"] else ""
            out.append(
                f"  #{frame['seq']:>2} {frame['direction']:<4} "
                f"FIN={'1' if frame['fin'] else '0'} "
                f"{frame['opcode_name']:<12}({frame['opcode']}) "
                f"len={frame['payload_len']:<4} "
                f"{frame['payload_preview']}{close}"
            )

    out.append("")
    out.append("[server] completed messages:")
    for case in ("main", "failure"):
        obs = report["server_observations"].get(case, {})
        out.append(f"  case={case}:")
        for message in obs.get("messages", []):
            out.append(
                f"    #{message['seq']} {message['repr']} "
                f"PythonType={message['python_type']} len={message['length']}"
            )
        if obs.get("handler_error_type"):
            out.append(f"    handler ended with {obs['handler_error_type']}: {obs['handler_error']}")
        out.append(f"    ws.close_code={obs.get('close_code')} reason={obs.get('close_reason')!r}")

    out.append("")
    out.append("[sender] per-call observation:")
    for call in report["sender_calls"]:
        exc = f" exc={call.get('sender_exception_type')}: {call.get('sender_exception')}" if call["send_outcome"] == "raised" else ""
        out.append(
            f"  {call['conn']:<7} {call['case']:<38} send={call['send_outcome']:<7} "
            f"state={call['state_after']:<7} close_code={call['close_code_after']}{exc}"
        )

    probe = report["next_send_probe"]
    out.append("")
    out.append("[failure] next send after app exception:")
    out.append(f"  state_before={probe.get('state_before_probe')} "
               f"close_code={probe.get('close_code_before_probe')}")
    out.append(f"  next_send={probe.get('outcome')} "
               f"{probe.get('exception_type') or ''}: {probe.get('exception') or ''}")
    out.append(f"  state_after={probe.get('state_after_probe')} "
               f"close_code={probe.get('close_code_after_probe')}")

    out.append("")
    passed = 0
    for check in checks:
        mark = "PASS" if check["ok"] else "FAIL"
        passed += int(check["ok"])
        out.append(f"  [{mark}] {check['name']}")
    out.append("")
    out.append(f"checks: {passed}/{len(checks)} passed")
    out.append(f"reports: {HERE / 'diagnostic_report.md'}")
    out.append(f"         {HERE / 'diagnostic_report.json'}")
    out.append("=" * 78)
    return "\n".join(out)


async def amain() -> int:
    frames: list[FrameRecord] = []
    sender_calls: list[dict] = []
    probes: list[dict] = []

    async with websockets.serve(
        diagnostic_server_handler, "127.0.0.1", 0, max_size=None, compression=None
    ) as server:
        backend_port = server.sockets[0].getsockname()[1]
        proxy_main = WireProxy("main", backend_port, frames)
        proxy_failure = WireProxy("failure", backend_port, frames)
        await proxy_main.start()
        await proxy_failure.start()
        try:
            await run_main_connection(proxy_main.port, frames, sender_calls)
            await run_failure_connection(proxy_failure.port, frames, sender_calls, probes)

            for case in ("main", "failure"):
                done = handler_done.get(case)
                if done is not None:
                    try:
                        await asyncio.wait_for(done.wait(), timeout=5.0)
                    except asyncio.TimeoutError:
                        pass
            await asyncio.sleep(0.15)
        finally:
            await proxy_main.stop()
            await proxy_failure.stop()

    report = {
        "meta": {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "websockets_version": websockets.__version__,
            "websockets_file": websockets.__file__,
            "git_commit": git_commit(),
            "topology": (
                "client(websockets.connect/send) -> WireTap transparent relay + "
                "passive frame parser -> websockets.serve loopback server"
            ),
        },
        "wire_frames": [asdict(frame) for frame in frames],
        "sender_calls": sender_calls,
        "next_send_probe": probes[0] if probes else {},
        "server_observations": server_records,
    }
    checks = evaluate_checks(report)
    report["checks"] = checks

    json_path = HERE / "diagnostic_report.json"
    md_path = HERE / "diagnostic_report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report, checks), encoding="utf-8")

    print(build_console_transcript(report, checks))
    return 0 if all(check["ok"] for check in checks) else 1


def main() -> None:
    try:
        exit_code = asyncio.run(amain())
    except KeyboardInterrupt:
        exit_code = 130
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
