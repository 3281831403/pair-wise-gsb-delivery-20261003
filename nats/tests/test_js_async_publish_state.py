"""Local transport doubles for JetStream async publish stage settlement."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from nats.aio.client import Client
from nats.aio.msg import Msg
from nats.js.client import JetStreamContext, PublishStage
from nats.js.errors import TooManyStalledMsgsError

pytestmark = pytest.mark.asyncio


class ScriptedTransport:
    def __init__(self, mode: str = "ok") -> None:
        self.mode = mode
        self.sent = 0
        self.drain_started = asyncio.Event()
        self.release_drain = asyncio.Event()

    def writelines(self, chunks: list[bytes]) -> None:
        if self.mode == "before_write":
            raise OSError("rejected before write")
        self.sent += 1

    def write(self, data: bytes) -> None:
        self.sent += 1

    async def drain(self) -> None:
        self.drain_started.set()
        if self.mode == "after_write":
            raise OSError("interrupted after write")
        if self.mode == "gate":
            await self.release_drain.wait()

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass

    def at_eof(self) -> bool:
        return False

    def __bool__(self) -> bool:
        return True


def make_context(mode: str = "ok", max_pending: int = 1) -> tuple[Client, JetStreamContext, ScriptedTransport]:
    nc = Client()
    nc._status = Client.CONNECTED
    transport = ScriptedTransport(mode)
    nc._transport = transport
    nc._flush_queue = asyncio.Queue()
    nc._flusher_task = None

    js = JetStreamContext(nc, publish_async_max_pending=max_pending)
    prefix = bytearray(nc._inbox_prefix[:])
    prefix.extend(b".")
    prefix.extend(nc._nuid.next())
    prefix.extend(b".")
    js._async_reply_prefix = prefix
    return nc, js, transport


def snapshot(js: JetStreamContext, transport: ScriptedTransport) -> dict[str, Any]:
    semaphore = js._publish_async_pending_semaphore
    return {
        "free": semaphore._value == 1,
        "slots": semaphore._value,
        "pending": js.publish_async_pending(),
        "sent": transport.sent,
    }


def late_ack(nc: Client, token: str, sequence: int) -> Msg:
    subject = nc._inbox_prefix.decode() + "." + ("A" * 22) + "." + token
    data = json.dumps({"stream": "ORDERS", "seq": sequence}).encode()
    return Msg(_client=nc, subject=subject, data=data)


async def test_pre_write_failure_releases_slot_and_allows_retry() -> None:
    nc, js, transport = make_context("before_write")

    future = await js.publish_async("orders.before", b"one")
    assert js.publish_async_stage(future) == PublishStage.REJECTED_BEFORE_WRITE.value
    assert future.done()

    with pytest.raises(OSError, match="rejected before write"):
        await future

    assert snapshot(js, transport) == {"free": True, "slots": 1, "pending": 0, "sent": 0}
    assert js.publish_async_attempts() == []

    transport.mode = "ok"
    retry_future = await js.publish_async("orders.retry", b"two")
    assert snapshot(js, transport) == {"free": False, "slots": 0, "pending": 1, "sent": 1}

    token = next(iter(js._publish_async_futures))
    await js._handle_async_reply(late_ack(nc, token, 2))
    ack = await retry_future

    assert ack.stream == "ORDERS"
    assert ack.seq == 2
    assert snapshot(js, transport) == {"free": True, "slots": 1, "pending": 0, "sent": 1}


async def test_post_write_failure_keeps_attempt_for_late_ack_once() -> None:
    nc, js, transport = make_context("after_write")

    future = await js.publish_async("orders.after", b"three")
    state = snapshot(js, transport)
    attempt = js.publish_async_attempts()[0]

    assert state == {"free": False, "slots": 0, "pending": 1, "sent": 1}
    assert not future.done()
    assert js.publish_async_stage(future) == PublishStage.INTERRUPTED_AFTER_WRITE.value
    assert attempt["stage"] == "interrupted_after_write"
    assert attempt["write_completed"] is True
    assert attempt["retryable"] is False
    assert attempt["delivery_uncertain"] is True

    token = next(iter(js._publish_async_futures))
    await js._handle_async_reply(late_ack(nc, token, 7))
    ack = await future

    assert ack.seq == 7
    assert snapshot(js, transport) == {"free": True, "slots": 1, "pending": 0, "sent": 1}

    # A duplicated/late delivery after settlement must not release the slot again.
    await js._handle_async_reply(late_ack(nc, token, 8))
    assert js.publish_async_pending() == 0
    assert js._publish_async_pending_semaphore._value == 1


async def test_cancelled_quota_waiter_keeps_holder_evidence() -> None:
    nc, js, transport = make_context("gate")

    holder_task = asyncio.create_task(js.publish_async("orders.hold", b"hold"))
    await transport.drain_started.wait()
    assert snapshot(js, transport) == {"free": False, "slots": 0, "pending": 1, "sent": 1}

    waiter = asyncio.create_task(js.publish_async("orders.wait", b"wait"))
    await asyncio.sleep(0.02)
    waiter.cancel()

    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert snapshot(js, transport) == {"free": False, "slots": 0, "pending": 1, "sent": 1}

    transport.release_drain.set()
    holder_future = await holder_task
    token = next(iter(js._publish_async_futures))
    await js._handle_async_reply(late_ack(nc, token, 9))
    ack = await holder_future

    assert ack.seq == 9
    assert snapshot(js, transport)["slots"] == 1
    assert snapshot(js, transport)["pending"] == 0


async def test_quota_wait_timeout_preserves_existing_too_many_error() -> None:
    nc, js, transport = make_context("gate")

    holder_task = asyncio.create_task(js.publish_async("orders.hold", b"hold"))
    await transport.drain_started.wait()

    with pytest.raises(TooManyStalledMsgsError):
        await js.publish_async("orders.wait", b"wait", wait_stall=0.001)

    assert snapshot(js, transport) == {"free": False, "slots": 0, "pending": 1, "sent": 1}

    transport.release_drain.set()
    holder_future = await holder_task
    token = next(iter(js._publish_async_futures))
    await js._handle_async_reply(late_ack(nc, token, 10))
    holder_ack = await holder_future
    assert holder_ack.seq == 10

    assert snapshot(js, transport)["slots"] == 1
