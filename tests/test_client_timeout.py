"""Tests for the deferred computation of the on-the-wire request budget

The ``grpc-timeout`` header has to represent the budget remaining at the
moment the request headers are actually put on the wire, not at the moment
the client started preparing the request.
"""
import asyncio
from unittest.mock import patch

import pytest
from h2.events import RequestReceived
from h2.settings import SettingCodes

from grpclib import metadata as metadata_module
from grpclib.client import Channel
from grpclib.const import Cardinality, Handler, Status
from grpclib.events import listen, RecvRequest, SendRequest
from grpclib.metadata import Deadline, decode_timeout
from grpclib.testing import ChannelFor

from conn import ClientConn, ClientStream, grpc_encode
from dummy_pb2 import DummyRequest, DummyReply
from stubs import ChannelStub


class FakeClock:
    """Controllable replacement for the monotonic clock used by Deadline"""

    def __init__(self, current: float = 1000.0) -> None:
        self.current = current

    def monotonic(self) -> float:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += seconds


def _respond(stream_id, client_conn):
    client_conn.server_h2c.send_headers(
        stream_id,
        [(':status', '200'),
         ('content-type', 'application/grpc+proto')],
    )
    client_conn.server_h2c.send_data(
        stream_id,
        grpc_encode(DummyReply(value='pong'), DummyReply),
    )
    client_conn.server_h2c.send_headers(
        stream_id,
        [('grpc-status', str(Status.OK.value))],
        end_stream=True,
    )
    client_conn.server_flush()


@pytest.mark.asyncio
async def test_timeout_header_refreshed_at_send_time(loop):
    # a single HTTP/2 stream slot, so the second request has to wait for the
    # first one to complete
    client_conn = ClientConn()
    client_conn.server_h2c.update_settings({
        SettingCodes.MAX_CONCURRENT_STREAMS: 1,
    })
    client_conn.server_flush()

    clock = FakeClock()
    budget = 100.0
    listener_delay = 7.0
    slot_wait_delay = 11.0

    # the listener has side effects and consumes part of the budget; it must
    # see the very same local Deadline object only once
    listener_calls = 0
    seen_deadlines = []

    async def send_request_listener(event):
        nonlocal listener_calls
        listener_calls += 1
        seen_deadlines.append(event.deadline)
        clock.advance(listener_delay)

    def build_stream(*, with_listener=False, **kwargs):
        # ClientStream swaps the channel for a ChannelStub, so the listener is
        # registered on the real channel before that swap
        channel = Channel(port=-1)
        if with_listener:
            listen(channel, SendRequest, send_request_listener)
        stream = channel.request(
            '/foo/bar', Cardinality.UNARY_UNARY,
            DummyRequest, DummyReply, **kwargs,
        )
        stream._channel = ChannelStub(client_conn.client_proto)
        return stream

    # occupy the only stream slot with a regular, deadline-free request
    occupant = build_stream()

    deadline = Deadline(_timestamp=clock.current + budget)
    main = build_stream(deadline=deadline, with_listener=True)

    async def run_occupant():
        async with occupant as stream:
            await stream.send_message(DummyRequest(value='hold'), end=True)
            assert await stream.recv_message() == DummyReply(value='pong')

    async def run_main():
        async with main as stream:
            await stream.send_message(DummyRequest(value='ping'), end=True)
            assert await stream.recv_message() == DummyReply(value='pong')

    with patch.object(metadata_module, 'time') as fake_time:
        fake_time.monotonic.side_effect = clock.monotonic

        occupant_task = loop.create_task(run_occupant())
        main_task = loop.create_task(run_main())

        # let the occupant take the only slot and the main call run through
        # connection, header preparation and the send-request listener
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        occupant_events = client_conn.to_server_transport.events()
        occupant_requests = [
            event for event in occupant_events
            if isinstance(event, RequestReceived)
        ]
        occupant_request, = occupant_requests
        occupant_stream_id = occupant_request.stream_id

        # the main call is blocked waiting for a free stream slot, nothing
        # was sent for it yet
        assert not main_task.done()
        assert client_conn.to_server_transport.events() == []

        # waiting for a stream slot consumes more budget
        clock.advance(slot_wait_delay)

        # release the slot, the main request can finally be sent
        _respond(occupant_stream_id, client_conn)
        await asyncio.wait_for(occupant_task, timeout=1)

        main_events = client_conn.to_server_transport.events()
        main_requests = [
            event for event in main_events
            if isinstance(event, RequestReceived)
        ]
        main_request, = main_requests
        main_stream_id = main_request.stream_id
        headers = dict(main_request.headers)

        _respond(main_stream_id, client_conn)
        await asyncio.wait_for(main_task, timeout=1)

    # the listener was executed exactly once and kept observing the original
    # local Deadline object
    assert listener_calls == 1
    assert seen_deadlines == [deadline]

    # the server observes the budget reduced by both waiting periods, and the
    # encoded value never exceeds the remaining budget
    wire_timeout = headers['grpc-timeout']
    observed = decode_timeout(wire_timeout)
    remaining = budget - listener_delay - slot_wait_delay
    assert observed <= remaining
    # 82 seconds still fits into the microsecond unit, so the finest legal
    # unit is used and the rounding error stays below one microsecond
    assert wire_timeout == '{}u'.format(int(remaining * 10 ** 6))
    assert remaining - observed < 10 ** -6


@pytest.mark.asyncio
async def test_no_stale_header_when_deadline_expires_waiting_for_slot(loop):
    client_conn = ClientConn()
    client_conn.server_h2c.update_settings({
        SettingCodes.MAX_CONCURRENT_STREAMS: 1,
    })
    client_conn.server_flush()

    # a short, real local deadline: local precision still controls cancellation
    short_timeout = 0.05
    occupant = ClientStream(
        client_conn=client_conn,
        send_type=DummyRequest, recv_type=DummyReply,
    )
    blocked = ClientStream(
        client_conn=client_conn,
        send_type=DummyRequest, recv_type=DummyReply,
        timeout=short_timeout,
    )

    # first occupy the only stream slot and make sure it is fully established
    async def run_occupant():
        async with occupant.client_stream as stream:
            await stream.send_message(DummyRequest(value='hold'), end=True)
            # keep the only slot occupied longer than the blocked deadline
            await asyncio.sleep(0.2)
            assert await stream.recv_message() == DummyReply(value='pong')

    occupant_task = loop.create_task(run_occupant())
    # give the occupant enough iterations to reach its sleep
    await asyncio.sleep(0.05)

    occupant_events = client_conn.to_server_transport.events()
    occupant_request, = (
        event for event in occupant_events
        if isinstance(event, RequestReceived)
    )
    occupant_stream_id = occupant_request.stream_id
    # nothing else is pending on the transport now
    assert client_conn.to_server_transport.events() == []

    async def run_blocked():
        async with blocked.client_stream as stream:
            await stream.send_message(DummyRequest(value='ping'), end=True)

    blocked_task = loop.create_task(run_blocked())

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(blocked_task, timeout=1)

    # nothing was sent for the blocked call, so no stale budget header could
    # reach the server, while the local deadline still produced the original
    # timeout result
    new_events = client_conn.to_server_transport.events()
    # the blocked call would have used the next odd stream id, which must
    # never appear on the wire
    blocked_stream_id = occupant_stream_id + 2
    assert all(event.stream_id != blocked_stream_id for event in new_events)

    # let the occupant finish and clean up
    _respond(occupant_stream_id, client_conn)
    await asyncio.wait_for(occupant_task, timeout=1)


@pytest.mark.asyncio
async def test_no_timeout_header_without_deadline():
    client_conn = ClientConn()
    cs = ClientStream(
        client_conn=client_conn,
        send_type=DummyRequest, recv_type=DummyReply,
    )
    async with cs.client_stream as stream:
        await stream.send_request()
        events = client_conn.to_server_transport.events()
        request_received = events[-1]
        assert isinstance(request_received, RequestReceived)
        assert 'grpc-timeout' not in dict(request_received.headers)
        await stream.cancel()


@pytest.mark.asyncio
async def test_server_decodes_refreshed_timeout_end_to_end():
    # exercises the real client request entry and the server-side decoder,
    # proving the produced wire value is understood on the receiving side
    captured = {}

    async def case(stream):
        await stream.recv_message()
        await stream.send_message(DummyReply(value='pong'))

    class Service:
        def __mapping__(self):
            return {
                '/test.Test/Case': Handler(
                    case, Cardinality.UNARY_UNARY,
                    DummyRequest, DummyReply,
                ),
            }

    async def recv_request_listener(event):
        # the server reconstructed a Deadline using its existing decoder from
        # the grpc-timeout header produced by the client
        captured['deadline'] = event.deadline

    budget = 5.0
    service = Service()
    channel_for = ChannelFor([service])
    channel = await channel_for.__aenter__()
    try:
        listen(channel_for._server, RecvRequest, recv_request_listener)
        stream = channel.request(
            '/test.Test/Case', Cardinality.UNARY_UNARY,
            DummyRequest, DummyReply, timeout=budget,
        )
        async with stream:
            await stream.send_message(DummyRequest(value='ping'), end=True)
            reply = await stream.recv_message()
    finally:
        await channel_for.__aexit__(None, None, None)

    assert reply == DummyReply(value='pong')
    server_deadline = captured['deadline']
    assert server_deadline is not None
    # the decoded deadline still leaves a positive, bounded budget (the small
    # reduction covers in-memory transport scheduling and quantization)
    assert 0 < server_deadline.time_remaining() <= budget
