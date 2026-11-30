import asyncio

import pytest

from h2.events import RequestReceived, ResponseReceived, TrailersReceived
from multidict import MultiDict

from grpclib import GRPCError, Status
from grpclib.events import listen, RecvRequest
from grpclib.events import RecvInitialMetadata, RecvTrailingMetadata
from grpclib.testing import ChannelFor

from dummy_pb2 import DummyRequest, DummyReply
from dummy_grpc import DummyServiceStub
from test_functional import DummyService


@pytest.mark.asyncio
async def test():
    async with ChannelFor([DummyService()]) as channel:
        stub = DummyServiceStub(channel)
        reply = await stub.UnaryUnary(DummyRequest(value='ping'))
        assert reply == DummyReply(value='pong')


@pytest.mark.asyncio
async def test_failure():
    class FailingService(DummyService):
        async def UnaryUnary(self, stream):
            raise GRPCError(Status.FAILED_PRECONDITION)

    async with ChannelFor([FailingService()]) as channel:
        stub = DummyServiceStub(channel)
        with pytest.raises(GRPCError) as err:
            await stub.UnaryUnary(DummyRequest(value='ping'))
        assert err.value.status is Status.FAILED_PRECONDITION


@pytest.mark.asyncio
async def test_timeout(caplog):
    async with ChannelFor([DummyService()]) as channel:
        stub = DummyServiceStub(channel)
        with pytest.raises(asyncio.TimeoutError):
            await stub.UnaryUnary(DummyRequest(value='ping'), timeout=-1)
    assert not caplog.records


class MergingService(DummyService):

    async def UnaryUnary(self, stream):
        await stream.recv_message()
        await stream.send_initial_metadata(metadata=MultiDict([
            ('initial-bin', b'a'),
            ('initial-bin', b'b'),
            ('initial-bin', b'c'),
            ('initial-note', 'x,y'),
        ]))
        await stream.send_message(DummyReply(value='pong'))
        await stream.send_trailing_metadata(
            metadata=MultiDict([
                ('trailing-bin', b'a'),
                ('trailing-bin', b'b'),
                ('trailing-bin', b'c'),
                ('trailing-note', 'x,y'),
            ]),
        )


def _merge_bin_headers(headers):
    """Simulates an intermediary which merges values of the same binary
    metadata field into a single header field, separated by commas
    """
    combined = {}
    result = []
    for key, value in headers:
        if key.endswith('-bin'):
            if key in combined:
                combined[key].append(value)
                continue
            combined[key] = [value]
        result.append((key, value))
    return [
        (key, ','.join(combined[key])) if key in combined else (key, value)
        for key, value in result
    ]


def _install_merger(protocol, seen):
    processor = protocol.processor
    original = processor.process

    def process(event):
        if isinstance(event, (RequestReceived, ResponseReceived,
                              TrailersReceived)):
            event.headers = _merge_bin_headers(event.headers)
            seen.extend(event.headers)
        original(event)

    processor.process = process


@pytest.mark.asyncio
async def test_multi_value_binary_metadata_end_to_end():
    events = {'request': [], 'initial': [], 'trailing': []}
    seen_headers = []

    channel_for = ChannelFor([MergingService()])
    async with channel_for as channel:
        server = channel_for._server
        # the intermediary sits between the two ends, effectively merging
        # header fields before they are processed
        _install_merger(channel_for._server_protocol, seen_headers)
        _install_merger(channel._protocol, seen_headers)

        for event_type, key in [
            (RecvRequest, 'request'),
            (RecvInitialMetadata, 'initial'),
            (RecvTrailingMetadata, 'trailing'),
        ]:
            async def callback(event, _key=key):
                events[_key].append(event)

            listen(server if event_type is RecvRequest else channel,
                   event_type, callback)

        stub = DummyServiceStub(channel)
        reply = await stub.UnaryUnary(
            DummyRequest(value='ping'),
            metadata=MultiDict([
                ('request-bin', b'a'),
                ('request-bin', b'b'),
                ('request-bin', b'c'),
                ('request-note', 'x,y'),
            ]),
        )
        assert reply == DummyReply(value='pong')

    # make sure the intermediary really produced joined binary fields
    merged = {key: value for key, value in seen_headers
              if key.endswith('request-bin')
              or key.endswith('initial-bin')
              or key.endswith('trailing-bin')}
    assert set(merged.values()) == {'YQ,Yg,Yw'}
    assert len(merged) == 3

    request_event, = events['request']
    assert request_event.metadata.getall('request-bin') == [b'a', b'b', b'c']
    assert request_event.metadata['request-note'] == 'x,y'

    initial_event, = events['initial']
    assert initial_event.metadata.getall('initial-bin') == [b'a', b'b', b'c']
    assert initial_event.metadata['initial-note'] == 'x,y'

    trailing_event, = events['trailing']
    assert trailing_event.metadata.getall('trailing-bin') == [b'a', b'b', b'c']
    assert trailing_event.metadata['trailing-note'] == 'x,y'


@pytest.mark.asyncio
async def test_invalid_metadata_does_not_break_next_request():
    request_events = []

    async def callback(event):
        request_events.append(event)

    channel_for = ChannelFor([DummyService()])
    async with channel_for as channel:
        processor = channel_for._server_protocol.processor
        original_process = processor.process

        def process(event):
            if isinstance(event, RequestReceived):
                # emulate an intermediary which joins values and passes
                # through a malformed fragment
                event.headers = [
                    (key, 'YQ,Yg') if key == 'route-bin' else (key, value)
                    for key, value in event.headers
                ] + [('route-bin', 'Yw,not*base64')]
            original_process(event)

        processor.process = process
        listen(channel_for._server, RecvRequest, callback)

        stub = DummyServiceStub(channel)
        with pytest.raises(GRPCError) as err:
            await stub.UnaryUnary(
                DummyRequest(value='ping'),
                metadata=MultiDict([('route-bin', b'z')]),
            )
        assert err.value.status is Status.INTERNAL
        # nothing partially decoded was published
        assert not request_events

        # restore a passthrough to check that the connection is still usable
        processor.process = original_process

        reply = await stub.UnaryUnary(
            DummyRequest(value='ping'),
            metadata=MultiDict([
                ('route-bin', b'a'),
                ('route-bin', b'b'),
                ('route-bin', b'c'),
            ]),
        )
        assert reply == DummyReply(value='pong')

    # the following request was handled normally
    event, = request_events
    assert event.metadata.getall('route-bin') == [b'a', b'b', b'c']
