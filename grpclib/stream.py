import abc
import gzip
import struct
import zlib

from typing import Type, TypeVar, Optional, AsyncIterator, TYPE_CHECKING, cast

from .const import Compression, Status
from .exceptions import GRPCError

if TYPE_CHECKING:
    from .protocol import Stream
    from .encoding.base import CodecBase


_SendType = TypeVar('_SendType')
_RecvType = TypeVar('_RecvType')


def _compress(data: bytes, algorithm: Compression) -> bytes:
    if algorithm is Compression.Gzip:
        return gzip.compress(data)
    elif algorithm is Compression.Deflate:
        return zlib.compress(data)
    else:
        raise ValueError('Unsupported compression algorithm: {!r}'
                         .format(algorithm))


def _decompress(data: bytes, algorithm: Compression) -> bytes:
    if algorithm is Compression.Gzip:
        return gzip.decompress(data)
    elif algorithm is Compression.Deflate:
        return zlib.decompress(data)
    else:
        raise ValueError('Unsupported compression algorithm: {!r}'
                         .format(algorithm))


#: Marker for the case when a stream object doesn't define
#: a ``recv_compression`` attribute at all
_NOT_SET = object()


def _recv_compression(stream: 'Stream') -> Optional[Compression]:
    """Returns an algorithm, which the other party uses to compress messages

    ``recv_compression`` is needed because the two directions of the same
    stream may negotiate different algorithms. ``compression`` is used as a
    fallback only for simple stream-like objects, which don't define
    a separate attribute for incoming messages.
    """
    compression = getattr(stream, 'recv_compression', _NOT_SET)
    if compression is _NOT_SET:
        compression = getattr(stream, 'compression', None)
    return cast(Optional[Compression], compression)


async def recv_message(
    stream: 'Stream',
    codec: 'CodecBase',
    message_type: Type[_RecvType],
) -> Optional[_RecvType]:
    meta = await stream.recv_data(5)
    if not meta:
        return None

    # the compressed flag belongs to the message itself, so compressed and
    # uncompressed messages can be mixed in the same stream, while the
    # algorithm is taken from the negotiated headers
    compressed_flag = struct.unpack('?', meta[:1])[0]
    message_len = struct.unpack('>I', meta[1:])[0]
    message_bin = await stream.recv_data(message_len)
    assert len(message_bin) == message_len, \
        '{} != {}'.format(len(message_bin), message_len)

    if compressed_flag:
        compression = _recv_compression(stream)
        if compression is None or compression is Compression.NoCompression:
            raise GRPCError(Status.INTERNAL,
                            'Compressed flag set but no grpc-encoding '
                            'specified')
        try:
            message_bin = _decompress(message_bin, compression)
        except Exception as exc:
            raise GRPCError(Status.INTERNAL,
                            'Failed to decompress message using {!r}: {}'
                            .format(compression.value, exc)) from exc

    message = codec.decode(message_bin, message_type)
    return cast(_RecvType, message)


async def send_message(
    stream: 'Stream',
    codec: 'CodecBase',
    message: _SendType,
    message_type: Type[_SendType],
    *,
    end: bool = False,
) -> None:
    reply_bin = codec.encode(message, message_type)

    # compression is applied to an already encoded message, so callers never
    # have to compress their protobuf messages manually
    compression: Optional[Compression] = getattr(stream, 'compression', None)
    if (
        compression is not None
        and compression is not Compression.NoCompression
    ):
        compressed = _compress(reply_bin, compression)
        # whether this particular message is compressed is decided by its own
        # flag, compression is skipped when it doesn't make the message
        # smaller, so an uncompressed message can follow a compressed one
        if len(compressed) < len(reply_bin):
            reply_data = (struct.pack('?', True)
                          + struct.pack('>I', len(compressed))
                          + compressed)
            await stream.send_data(reply_data, end_stream=end)
            return

    reply_data = (struct.pack('?', False)
                  + struct.pack('>I', len(reply_bin))
                  + reply_bin)
    await stream.send_data(reply_data, end_stream=end)


class StreamIterator(AsyncIterator[_RecvType], metaclass=abc.ABCMeta):

    @abc.abstractmethod
    async def recv_message(self) -> Optional[_RecvType]:
        pass

    def __aiter__(self) -> AsyncIterator[_RecvType]:
        return self

    async def __anext__(self) -> _RecvType:
        message = await self.recv_message()
        if message is None:
            raise StopAsyncIteration()
        else:
            return message
