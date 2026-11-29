import ssl
import asyncio
import tempfile
import contextlib
from unittest.mock import patch, ANY

import pytest
import certifi
from h2.connection import H2Connection

import grpclib.client
from grpclib.client import Channel, Handler
from grpclib.config import Configuration
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from grpclib.protocol import H2Protocol
from grpclib.server import Server
from grpclib.testing import ChannelFor, _InMemoryTransport, _Server

from dummy_pb2 import DummyRequest, DummyReply
from dummy_grpc import DummyServiceStub, DummyServiceBase
from test_functional import DummyService
from stubs import TransportStub


@contextlib.asynccontextmanager
async def in_memory_channel(services):
    """Like ChannelFor, but tolerant of the channel being closed/drained
    inside of the test (ChannelFor asserts the protocol is still alive)."""
    server = Server(services)
    server._server = _Server()
    server._server_closed_fut = server._loop.create_future()
    server_protocol = server._protocol_factory()

    channel = Channel()
    channel._protocol = channel._protocol_factory()

    channel._protocol.connection_made(_InMemoryTransport(server_protocol))
    server_protocol.connection_made(_InMemoryTransport(channel._protocol))
    try:
        yield channel
    finally:
        if channel._protocol is not None:
            channel._protocol.connection_lost(None)
            channel.close()
        server_protocol.connection_lost(None)
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_concurrent_connect(loop):
    count = 5
    reqs = [DummyRequest(value="ping") for _ in range(count)]
    reps = [DummyReply(value="pong") for _ in range(count)]

    channel = Channel()

    async def create_connection(*args, **kwargs):
        await asyncio.sleep(0.01)
        return None, _channel._protocol

    stub = DummyServiceStub(channel)
    async with ChannelFor([DummyService()]) as _channel:
        with patch.object(loop, "create_connection") as po:
            po.side_effect = create_connection
            tasks = [loop.create_task(stub.UnaryUnary(req)) for req in reqs]
            replies = await asyncio.gather(*tasks)
    assert replies == reps
    po.assert_awaited_once_with(
        ANY,
        "127.0.0.1",
        50051,
        ssl=None,
        server_hostname=None,
    )


@pytest.mark.asyncio
async def test_default_ssl_context():
    with patch.object(certifi, "where", return_value=certifi.where()) as po:
        certifi_channel = Channel(ssl=True)
        assert certifi_channel._ssl
        po.assert_called_once()

    with patch.object(certifi, "where", side_effect=AssertionError):
        with patch.dict("sys.modules", {"certifi": None}):
            system_channel = Channel(ssl=True)
            assert system_channel._ssl


@pytest.mark.asyncio
async def test_ssl_target_name_override(loop):
    config = Configuration(ssl_target_name_override="example.com")

    async def create_connection(*args, **kwargs):
        h2_conn = H2Connection()
        transport = TransportStub(h2_conn)
        protocol = H2Protocol(Handler(), config.__for_test__(), h2_conn.config)
        protocol.connection_made(transport)
        return None, protocol

    with patch.object(loop, "create_connection") as po:
        po.side_effect = create_connection
        async with Channel(ssl=True, config=config) as channel:
            await channel.__connect__()
            po.assert_awaited_once_with(
                ANY, ANY, ANY, ssl=channel._ssl, server_hostname="example.com"
            )


@pytest.mark.asyncio
async def test_default_verify_paths():
    with contextlib.ExitStack() as cm:
        tf = cm.enter_context(tempfile.NamedTemporaryFile()).name
        td = cm.enter_context(tempfile.TemporaryDirectory())
        po = cm.enter_context(
            patch.object(ssl.SSLContext, "load_verify_locations"),
        )
        cm.enter_context(
            patch.dict("os.environ", SSL_CERT_FILE=tf, SSL_CERT_DIR=td),
        )
        default_verify_paths = ssl.get_default_verify_paths()
        channel = Channel(ssl=default_verify_paths)
        assert channel._ssl
        po.assert_called_once_with(tf, td, None)
        assert default_verify_paths.openssl_cafile_env == "SSL_CERT_FILE"
        assert default_verify_paths.openssl_capath_env == "SSL_CERT_DIR"


@pytest.mark.asyncio
async def test_no_ssl_support():
    with patch.object(grpclib.client, "_ssl", None):
        Channel()
        with pytest.raises(RuntimeError) as err:
            Channel(ssl=True)
        err.match("SSL is not supported")


class BlockingService(DummyServiceBase):
    """Service which blocks on a synchronization point in UnaryUnary."""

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


@pytest.mark.asyncio
async def test_drain_rejects_new_rpcs_and_lets_inflight_finish():
    service = BlockingService()
    async with in_memory_channel([service]) as channel:
        stub = DummyServiceStub(channel)

        # RPC A: started before the drain, blocks on the server-side sync point
        task_a = asyncio.ensure_future(
            stub.UnaryUnary(DummyRequest(value="A")),
        )
        await service.request_received.wait()
        assert channel._active_streams

        # Caller enters the closing phase while RPC A is still in flight
        drain_task = asyncio.ensure_future(channel.drain(timeout=5))
        # let the drain coroutine mark the channel as draining
        await asyncio.sleep(0)
        assert channel._draining

        # RPC B: must fail immediately with a "shutting down" error, without
        # ever reaching the server
        with pytest.raises(GRPCError) as err:
            await stub.UnaryUnary(DummyRequest(value="B"))
        assert err.value.status is Status.UNAVAILABLE
        assert service.handled == [DummyRequest(value="A")]

        # Now release RPC A: it must still read its response and OK trailers
        service.release.set()
        reply_a = await task_a
        assert reply_a == DummyReply(value="pong")

        # drain completes once RPC A finishes and releases the connection
        await asyncio.wait_for(drain_task, timeout=5)

        assert service.handled == [DummyRequest(value="A")]
        assert not channel._active_streams
        assert channel._protocol is None


@pytest.mark.asyncio
async def test_drain_inflight_stream_reads_ok_trailers():
    service = BlockingService()
    async with in_memory_channel([service]) as channel:
        stub = DummyServiceStub(channel)

        # advanced API: keep a hold of the in-flight stream to inspect its
        # trailing metadata after the drain has started
        stream = stub.UnaryUnary.open()
        async with stream:
            await stream.send_message(DummyRequest(value="A"), end=True)
            await service.request_received.wait()

            drain_task = asyncio.ensure_future(channel.drain(timeout=5))
            await asyncio.sleep(0)

            # new RPCs are rejected while the existing stream stays usable
            with pytest.raises(GRPCError) as err:
                await stub.UnaryUnary(DummyRequest(value="B"))
            assert err.value.status is Status.UNAVAILABLE

            # release the server and fully drain the existing stream
            service.release.set()
            reply = await stream.recv_message()
            assert reply == DummyReply(value="pong")
            # no GRPCError here means the OK status was processed successfully
            await stream.recv_trailing_metadata()

        # OK trailers were delivered to the in-flight RPC
        raw_trailers = dict(stream._stream.trailers)
        assert raw_trailers["grpc-status"] == str(Status.OK.value)
        await drain_task
        assert channel._protocol is None


@pytest.mark.asyncio
async def test_drain_timeout_forcibly_closes_connection():
    service = BlockingService()
    async with in_memory_channel([service]) as channel:
        stub = DummyServiceStub(channel)

        task_a = asyncio.ensure_future(
            stub.UnaryUnary(DummyRequest(value="A")),
        )
        await service.request_received.wait()

        # the in-flight RPC never finishes within the waiting time
        await channel.drain(timeout=0.01)

        # underlying connection was released regardless
        assert channel._protocol is None
        assert channel._draining is True

        # RPC A gets terminated because its connection was closed
        with pytest.raises(Exception):
            await task_a

        service.release.set()


@pytest.mark.asyncio
async def test_drain_without_inflight_rpcs_closes_immediately():
    async with in_memory_channel([DummyService()]) as channel:
        assert channel._no_active_streams.is_set()
        await channel.drain(timeout=1)
        assert channel._protocol is None
        assert channel._state.name == "IDLE"


@pytest.mark.asyncio
async def test_drain_on_never_connected_channel():
    channel = Channel()
    await channel.drain(timeout=1)
    assert channel._protocol is None
    assert channel._draining is True


@pytest.mark.asyncio
async def test_new_rpc_rejected_after_drain_started():
    async with in_memory_channel([DummyService()]) as channel:
        stub = DummyServiceStub(channel)
        drain_task = asyncio.ensure_future(channel.drain())
        await asyncio.sleep(0)
        try:
            with pytest.raises(GRPCError) as err:
                await stub.UnaryUnary(DummyRequest(value="ping"))
            assert err.value.status is Status.UNAVAILABLE
        finally:
            await drain_task


@pytest.mark.asyncio
async def test_closed_stream_is_unregistered_even_without_request():
    async with in_memory_channel([DummyService()]) as channel:
        stub = DummyServiceStub(channel)
        # stream is opened but no request is ever sent
        async with stub.UnaryUnary.open() as stream:
            assert stream in channel._active_streams
        assert stream not in channel._active_streams
        assert channel._no_active_streams.is_set()

        # drain must not hang because the bookkeeping was cleaned up
        await channel.drain(timeout=1)


@pytest.mark.asyncio
async def test_close_keeps_immediate_shutdown_semantics():
    async with in_memory_channel([DummyService()]) as channel:
        assert channel._protocol is not None
        assert channel._draining is False
        channel.close()
        assert channel._protocol is None
        assert channel._state.name == "IDLE"
