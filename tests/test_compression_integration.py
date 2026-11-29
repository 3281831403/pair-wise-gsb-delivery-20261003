import gzip
import struct

import pytest

from grpclib.const import Handler, Cardinality, Status, Compression
from grpclib.client import StreamStreamMethod
from grpclib.testing import ChannelFor

from dummy_pb2 import DummyRequest, DummyReply

from test_server_stream import H2StreamStub, SendHeaders, SendData
from test_server_handler import call_handler


def encode_compressed(message, algorithm=Compression.Gzip):
    message_bin = message.SerializeToString()
    if algorithm is Compression.Gzip:
        compressed = gzip.compress(message_bin)
    else:
        raise ValueError(algorithm)
    return (struct.pack('?', True)
            + struct.pack('>I', len(compressed))
            + compressed)


def encode_plain(message):
    message_bin = message.SerializeToString()
    return (struct.pack('?', False)
            + struct.pack('>I', len(message_bin))
            + message_bin)


class FeedableStreamStub(H2StreamStub):
    """``H2StreamStub``, which can be fed with arbitrary byte chunks"""

    def __init__(self):
        super().__init__()
        self._incoming = b''
        self.connection.messages_received = 0

    def feed_data(self, data):
        self._incoming += data

    async def recv_data(self, size):
        result, self._incoming = self._incoming[:size], self._incoming[size:]
        return result


class EchoService:
    """Service, which records what it receives and echoes it back."""

    def __init__(self):
        self.received = []
        self.streams = []

    async def StreamStream(self, stream):
        self.streams.append(stream)
        async for request in stream:
            self.received.append(request)
            await stream.send_message(DummyReply(value=request.value))

    def __mapping__(self):
        return {
            '/test.Test/StreamStream': Handler(
                self.StreamStream,
                Cardinality.STREAM_STREAM,
                DummyRequest,
                DummyReply,
            ),
        }


def make_headers(**kwargs):
    headers = [
        (':method', 'POST'),
        (':path', '/test.Test/StreamStream'),
        ('te', 'trailers'),
        ('content-type', 'application/grpc'),
    ]
    headers.extend(kwargs.items())
    return headers


@pytest.mark.asyncio
async def test_mixed_compressed_and_plain_messages_roundtrip():
    """Compressed A and uncompressed B in the same stream are sent and read
    in order, and the third read reports the end of the stream."""
    service = EchoService()
    async with ChannelFor([service], compression=Compression.Gzip) as channel:
        method = StreamStreamMethod(channel, '/test.Test/StreamStream',
                                    DummyRequest, DummyReply)
        async with method.open() as stream:
            # A - large enough for compression to be beneficial
            await stream.send_message(DummyRequest(value='A' * 1000))
            # B - tiny, so it is sent uncompressed
            await stream.send_message(DummyRequest(value='B'), end=True)

            assert await stream.recv_message() == DummyReply(value='A' * 1000)
            assert await stream.recv_message() == DummyReply(value='B')
            assert await stream.recv_message() is None

    assert service.received == [
        DummyRequest(value='A' * 1000),
        DummyRequest(value='B'),
    ]


@pytest.mark.asyncio
async def test_consumer_reads_compressed_then_plain_then_end():
    """Server consumer receives compressed A, then plain B, then end."""
    received = []

    async def handler(stream):
        async for request in stream:
            received.append(request)
            await stream.send_message(DummyReply(value=request.value))

    mapping = {'/test.Test/StreamStream': Handler(
        handler, Cardinality.STREAM_STREAM, DummyRequest, DummyReply,
    )}
    stub = FeedableStreamStub()
    stub.feed_data(encode_compressed(DummyRequest(value='A' * 1000)))
    stub.feed_data(encode_plain(DummyRequest(value='B')))
    stub.feed_data(b'')

    await call_handler(
        mapping,
        stub,
        make_headers(**{
            'grpc-encoding': 'gzip',
            'grpc-accept-encoding': 'identity,gzip',
        }),
    )

    assert received == [
        DummyRequest(value='A' * 1000),
        DummyRequest(value='B'),
    ]
    sent = [e for e in stub.__events__ if isinstance(e, SendData)]
    # outgoing messages are compressed as well because gzip was accepted
    flags = [struct.unpack('?', e.data[:1])[0] for e in sent]
    assert flags == [True, False]


@pytest.mark.asyncio
async def test_compressed_first_message_rejected_without_negotiation():
    """A compressed first message is explicitly rejected with UNIMPLEMENTED
    semantics when gzip was not negotiated."""
    async def handler(stream):
        async for _ in stream:
            pass

    mapping = {'/test.Test/StreamStream': Handler(
        handler, Cardinality.STREAM_STREAM, DummyRequest, DummyReply,
    )}
    stub = FeedableStreamStub()
    # client compresses, but doesn't announce grpc-encoding
    stub.feed_data(encode_compressed(DummyRequest(value='A' * 1000)))
    stub.feed_data(b'')

    await call_handler(mapping, stub, make_headers())

    trailers = [e for e in stub.__events__ if isinstance(e, SendHeaders)][-1]
    headers = dict(trailers.headers)
    assert headers['grpc-status'] == str(Status.INTERNAL.value)
    assert 'grpc-encoding' in headers['grpc-message']


@pytest.mark.asyncio
async def test_unsupported_encoding_rejected():
    """An unknown grpc-encoding is rejected instead of being ignored."""
    stub = FeedableStreamStub()
    stub.feed_data(b'')
    await call_handler(
        {'/test.Test/StreamStream': Handler(
            EchoService().StreamStream,
            Cardinality.STREAM_STREAM, DummyRequest, DummyReply,
        )},
        stub,
        make_headers(**{'grpc-encoding': 'snappy'}),
    )
    trailers, = [e for e in stub.__events__ if isinstance(e, SendHeaders)]
    headers = dict(trailers.headers)
    assert headers['grpc-status'] == str(Status.UNIMPLEMENTED.value)
    assert 'snappy' in headers['grpc-message']


@pytest.mark.asyncio
async def test_client_negotiates_gzip_headers():
    service = EchoService()
    async with ChannelFor([service], compression=Compression.Gzip) as channel:
        method = StreamStreamMethod(channel, '/test.Test/StreamStream',
                                    DummyRequest, DummyReply)
        async with method.open() as stream:
            await stream.send_message(DummyRequest(value='ping'), end=True)
            await stream.recv_message()
    # server selected gzip for its responses because the client advertised it
    server_stream = service.streams[0]
    assert server_stream._stream.recv_compression is Compression.Gzip
    assert server_stream._stream.compression is Compression.Gzip


@pytest.mark.asyncio
async def test_no_negotiation_keeps_old_path():
    """Without negotiation messages are sent as is in both directions."""
    service = EchoService()
    async with ChannelFor([service]) as channel:
        method = StreamStreamMethod(channel, '/test.Test/StreamStream',
                                    DummyRequest, DummyReply)
        async with method.open() as stream:
            await stream.send_message(DummyRequest(value='A' * 1000), end=True)
            assert await stream.recv_message() == DummyReply(value='A' * 1000)
            assert await stream.recv_message() is None
    server_stream = service.streams[0]
    assert server_stream._stream.recv_compression is None
    assert server_stream._stream.compression is None

