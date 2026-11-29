from contextlib import nullcontext

import pytest

from multidict import MultiDict
from google.rpc.error_details_pb2 import ResourceInfo

from grpclib.const import Status
from grpclib.events import listen, SendRequest, SendMessage, RecvMessage
from grpclib.events import RecvInitialMetadata, RecvTrailingMetadata
from grpclib.events import RecvTrailersOnlyMetadata
from grpclib.testing import ChannelFor
from grpclib.exceptions import GRPCError

from dummy_pb2 import DummyRequest, DummyReply
from dummy_grpc import DummyServiceStub, DummyServiceBase


class DummyService(DummyServiceBase):

    def __init__(self, fail=False, trailers_only=False):
        self.fail = fail
        self.trailers_only = trailers_only

    async def UnaryUnary(self, stream):
        await stream.recv_message()
        if self.trailers_only:
            # local method does not send a body, it answers with NOT_FOUND
            # trailers only, tagged with ``tag=gone``
            await stream.send_trailing_metadata(
                status=Status.NOT_FOUND,
                status_message="Everything is not OK",
                metadata={'trailing': 'true', 'tag': 'gone'},
            )
            return
        await stream.send_initial_metadata(metadata={'initial': 'true'})
        await stream.send_message(DummyReply(value='pong'))
        if self.fail:
            await stream.send_trailing_metadata(
                status=Status.NOT_FOUND,
                status_message="Everything is not OK",
                status_details=[ResourceInfo()],
                metadata={'trailing': 'true'},
            )
        else:
            await stream.send_trailing_metadata(metadata={'trailing': 'true'})

    async def UnaryStream(self, stream):
        raise GRPCError(Status.UNIMPLEMENTED)

    async def StreamUnary(self, stream):
        raise GRPCError(Status.UNIMPLEMENTED)

    async def StreamStream(self, stream):
        raise GRPCError(Status.UNIMPLEMENTED)


async def _test(event_type, *, fail=False):
    service = DummyService(fail)
    events = []

    async def callback(event_):
        events.append(event_)

    async with ChannelFor([service]) as channel:
        listen(channel, event_type, callback)
        stub = DummyServiceStub(channel)

        ctx = pytest.raises(GRPCError) if fail else nullcontext()
        with ctx:
            reply = await stub.UnaryUnary(DummyRequest(value='ping'),
                                          timeout=1,
                                          metadata={'request': 'true'})
            assert reply == DummyReply(value='pong')

    event, = events
    return event


@pytest.mark.asyncio
async def test_send_request():
    event = await _test(SendRequest)
    assert event.metadata == MultiDict({'request': 'true'})
    assert event.method_name == '/dummy.DummyService/UnaryUnary'
    assert event.deadline.time_remaining() > 0
    assert event.content_type == 'application/grpc'


@pytest.mark.asyncio
async def test_send_message():
    event = await _test(SendMessage)
    assert event.message == DummyRequest(value='ping')


@pytest.mark.asyncio
async def test_recv_message():
    event = await _test(RecvMessage)
    assert event.message == DummyReply(value='pong')


@pytest.mark.asyncio
async def test_recv_initial_metadata():
    event = await _test(RecvInitialMetadata)
    assert event.metadata == MultiDict({'initial': 'true'})


@pytest.mark.asyncio
async def test_recv_trailing_metadata():
    event = await _test(RecvTrailingMetadata, fail=True)
    assert event.metadata == MultiDict({'trailing': 'true'})
    assert event.status is Status.NOT_FOUND
    assert event.status_message == "Everything is not OK"
    assert isinstance(event.status_details[0], ResourceInfo)


async def _collect_events(service):
    events = []

    async def callback(event_):
        events.append(event_)

    async with ChannelFor([service]) as channel:
        listen(channel, RecvInitialMetadata, callback)
        listen(channel, RecvTrailersOnlyMetadata, callback)
        listen(channel, RecvTrailingMetadata, callback)
        stub = DummyServiceStub(channel)
        try:
            await stub.UnaryUnary(DummyRequest(value='ping'), timeout=1)
        except GRPCError as err:
            return events, err
        return events, None


@pytest.mark.asyncio
async def test_recv_trailers_only_metadata():
    # local method answers with NOT_FOUND trailers only, no body is sent
    events, err = await _collect_events(DummyService(trailers_only=True))

    # the error is still propagated to the caller as NOT_FOUND
    assert err is not None
    assert err.status is Status.NOT_FOUND

    by_type = {type(event): event for event in events}

    # old event registrations keep working as before
    assert set(by_type) == {
        RecvInitialMetadata,
        RecvTrailersOnlyMetadata,
        RecvTrailingMetadata,
    }

    # legacy initial metadata event is dispatched with empty metadata
    assert by_type[RecvInitialMetadata].metadata == MultiDict()

    # new observation entry delivers the trailer event with the failure
    # status and the trailing metadata, including the tag
    trailers_only_event = by_type[RecvTrailersOnlyMetadata]
    assert trailers_only_event.status is Status.NOT_FOUND
    assert trailers_only_event.status_message == "Everything is not OK"
    assert trailers_only_event.metadata == MultiDict(
        [('trailing', 'true'), ('tag', 'gone')]
    )
    assert trailers_only_event.metadata['tag'] == 'gone'

    # failure status and trailing metadata are available exactly as in the
    # regular trailing metadata event
    trailing_event = by_type[RecvTrailingMetadata]
    assert trailing_event.status is Status.NOT_FOUND
    assert trailing_event.status_message == "Everything is not OK"
    assert trailing_event.metadata == trailers_only_event.metadata

    # event ordering: initial, trailers-only marker, trailing
    assert [type(event) for event in events] == [
        RecvInitialMetadata,
        RecvTrailersOnlyMetadata,
        RecvTrailingMetadata,
    ]


@pytest.mark.asyncio
async def test_regular_response_has_no_trailers_only_event():
    # regular OK call with real initial metadata
    events, err = await _collect_events(DummyService())

    assert err is None

    by_type = {type(event): event for event in events}

    # new entry must not be delivered for a response with initial headers
    assert RecvTrailersOnlyMetadata not in by_type
    assert set(by_type) == {RecvInitialMetadata, RecvTrailingMetadata}

    # normal call gets initial metadata first, then trailing metadata
    assert by_type[RecvInitialMetadata].metadata == MultiDict(
        {'initial': 'true'}
    )
    assert by_type[RecvTrailingMetadata].status is Status.OK
    assert by_type[RecvTrailingMetadata].metadata == MultiDict(
        {'trailing': 'true'}
    )

    assert [type(event) for event in events] == [
        RecvInitialMetadata,
        RecvTrailingMetadata,
    ]
