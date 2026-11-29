import socket
import asyncio

import pytest

from grpclib.client import Channel
from grpclib.server import Server
from grpclib.const import Status
from grpclib.exceptions import GRPCError

from dummy_pb2 import DummyRequest, DummyReply
from dummy_grpc import DummyServiceBase, DummyServiceStub


class BlockingService(DummyServiceBase):
    """Service which blocks UnaryUnary on a synchronization point."""

    def __init__(self):
        self.request_received = asyncio.Event()
        self.release = asyncio.Event()
        self.handled = []

    async def UnaryUnary(self, stream):
        request = await stream.recv_message()
        self.handled.append(request)
        self.request_received.set()
        await self.release.wait()
        await stream.send_message(DummyReply(value="pong"))

    async def UnaryStream(self, stream):
        raise NotImplementedError

    async def StreamUnary(self, stream):
        raise NotImplementedError

    async def StreamStream(self, stream):
        raise NotImplementedError


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.asyncio
async def test_drain_over_real_connection():
    host, port = "127.0.0.1", _free_port()
    service = BlockingService()

    server = Server([service])
    await server.start(host, port)
    channel = Channel(host=host, port=port)
    stub = DummyServiceStub(channel)
    try:
        # RPC A: in flight, blocked at the server-side synchronization point
        task_a = asyncio.ensure_future(
            stub.UnaryUnary(DummyRequest(value="A")),
        )
        await service.request_received.wait()

        # the underlying TCP transport is alive before draining
        transport = channel._protocol.connection._transport
        assert not transport.is_closing()

        # caller enters the closing phase while A is still running
        drain_task = asyncio.ensure_future(channel.drain(timeout=10))
        await asyncio.sleep(0)
        assert channel._draining

        # RPC B fails immediately with a "shutting down" error and the
        # server never receives it
        with pytest.raises(GRPCError) as err:
            await stub.UnaryUnary(DummyRequest(value="B"))
        assert err.value.status is Status.UNAVAILABLE
        assert service.handled == [DummyRequest(value="A")]

        # release A: it still reads its response and OK trailers
        service.release.set()
        reply = await task_a
        assert reply == DummyReply(value="pong")

        # drain finishes and releases the underlying connection
        await asyncio.wait_for(drain_task, timeout=10)
        assert channel._protocol is None
        assert transport.is_closing()
        assert service.handled == [DummyRequest(value="A")]
    finally:
        if channel._protocol is not None:
            channel.close()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_drain_timeout_closes_real_connection():
    host, port = "127.0.0.1", _free_port()
    service = BlockingService()

    server = Server([service])
    await server.start(host, port)
    channel = Channel(host=host, port=port)
    stub = DummyServiceStub(channel)
    try:
        task_a = asyncio.ensure_future(
            stub.UnaryUnary(DummyRequest(value="A")),
        )
        await service.request_received.wait()
        transport = channel._protocol.connection._transport

        # in-flight RPC does not finish within the waiting time
        await channel.drain(timeout=0.01)

        assert channel._protocol is None
        assert transport.is_closing()

        with pytest.raises(Exception):
            await task_a

        service.release.set()
    finally:
        if channel._protocol is not None:
            channel.close()
        server.close()
        await server.wait_closed()
