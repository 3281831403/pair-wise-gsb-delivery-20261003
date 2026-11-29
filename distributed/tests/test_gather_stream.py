from __future__ import annotations

import asyncio
import threading

import pytest

from distributed import ResultStream
from distributed.sizeof import sizeof
from distributed.utils_test import gen_cluster, inc

block_event = threading.Event()


def blocked_inc(x):
    block_event.wait()
    return x + 1


def raise_boom(x):
    raise ValueError("boom")


def make_payload(x):
    return b"x" * 1000


async def wait_for_state(stream, attr, value):
    """Poll a stream attribute until it reaches the expected value"""
    while getattr(stream, attr) != value:
        await asyncio.sleep(0.01)


@gen_cluster(client=True)
async def test_input_order_waits_only_for_blocking_position(c, s, a, b):
    """Input order: later results are prefetched while an earlier position
    is still blocked; the consumer only waits at the blocked position."""
    block_event.clear()
    try:
        fa = c.submit(blocked_inc, 0, workers=[a.address])
        fb1 = c.submit(inc, 1, workers=[b.address])
        fb2 = c.submit(inc, 2, workers=[b.address])

        stream = c.gather_stream([fa, fb1, fb2], order="input", batch_size=10)

        # The results on worker b finish and are pulled into the local
        # buffer even though the first position is still blocked
        await asyncio.gather(fb1._state.wait(), fb2._state.wait())
        expected = sizeof(2) + sizeof(3)
        await wait_for_state(stream, "in_flight_bytes", expected)

        # The consumer is stuck only on the blocked position
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(stream.__anext__(), 0.2)

        # Unblock worker a; the whole batch is delivered in input order
        block_event.set()
        batch = await stream.__anext__()
        assert batch == [(fa.key, 1), (fb1.key, 2), (fb2.key, 3)]

        with pytest.raises(StopAsyncIteration):
            await stream.__anext__()

        assert stream.delivered_bytes == sizeof(1) + expected
        assert stream.in_flight_bytes == 0
    finally:
        block_event.set()


@gen_cluster(client=True)
async def test_completion_order_yields_finished_first(c, s, a, b):
    """Completion order: results from the unblocked worker can be read
    before the blocked one finishes; every item keeps its key."""
    block_event.clear()
    try:
        fa = c.submit(blocked_inc, 0, workers=[a.address])
        fb1 = c.submit(inc, 1, workers=[b.address])
        fb2 = c.submit(inc, 2, workers=[b.address])

        stream = c.gather_stream([fa, fb1, fb2], order="completion")

        b_keys = {fb1.key, fb2.key}
        batch1 = await asyncio.wait_for(stream.__anext__(), 5)
        assert len(batch1) == 1
        assert batch1[0][0] in b_keys
        batch2 = await asyncio.wait_for(stream.__anext__(), 5)
        assert len(batch2) == 1
        assert {batch1[0][0], batch2[0][0]} == b_keys
        # Each result is paired with the key of its future
        assert dict(batch1 + batch2) == {fb1.key: 2, fb2.key: 3}

        # The blocked result is still outstanding
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(stream.__anext__(), 0.2)

        block_event.set()
        batch3 = await stream.__anext__()
        assert batch3 == [(fa.key, 1)]

        with pytest.raises(StopAsyncIteration):
            await stream.__anext__()
    finally:
        block_event.set()


@gen_cluster(client=True)
async def test_max_in_flight_bytes_is_bounded(c, s, a, b):
    """The byte budget bounds how many result bytes are held locally;
    in-flight and delivered byte counters add up."""
    futures = [c.submit(make_payload, i) for i in range(6)]
    size = sizeof(b"x" * 1000)

    stream = c.gather_stream(
        futures, order="completion", batch_size=1, max_in_flight_bytes=size
    )
    seen = {}
    async for batch in stream:
        assert len(batch) == 1
        key, result = next(iter(batch))
        seen[key] = result
        assert stream.in_flight_bytes <= size
        # Slow consumer so the budget actually engages
        await asyncio.sleep(0.05)

    assert seen == {f.key: b"x" * 1000 for f in futures}
    # At most one result over the budget is ever held
    assert stream.peak_in_flight_bytes <= size + size
    assert stream.delivered_bytes == 6 * size
    assert stream.in_flight_bytes == 0


@gen_cluster(client=True)
async def test_close_cancels_pending_pulls(c, s, a, b):
    """Closing the stream terminates pulls whose results are not needed"""
    block_event.clear()
    try:
        fa = c.submit(blocked_inc, 0, workers=[a.address])
        fb = c.submit(inc, 1, workers=[b.address])

        stream = c.gather_stream([fa, fb], order="input")
        await asyncio.gather(fb._state.wait())
        await wait_for_state(stream, "in_flight_bytes", sizeof(2))

        stream.close()
        assert stream.closed
        # The pull blocked on worker a's result is terminated
        while not all(t.done() for t in stream._tasks):
            await asyncio.sleep(0.01)
        assert stream.in_flight_bytes == 0

        with pytest.raises(StopAsyncIteration):
            await stream.__anext__()
    finally:
        block_event.set()


@gen_cluster(client=True)
async def test_error_ends_remaining_pulls(c, s, a, b):
    """A failed pull surfaces to the consumer and ends all other pulls"""
    block_event.clear()
    try:
        fa = c.submit(blocked_inc, 0, workers=[a.address])
        fb = c.submit(raise_boom, 1, workers=[b.address])

        stream = c.gather_stream([fa, fb], order="completion")
        with pytest.raises(ValueError, match="boom"):
            await stream.__anext__()

        assert stream.closed
        # The pull blocked on worker a's result is terminated
        while not all(t.done() for t in stream._tasks):
            await asyncio.sleep(0.01)
    finally:
        block_event.set()


@gen_cluster(client=True)
async def test_errors_skip(c, s, a, b):
    """errors='skip' drops failed results without disturbing the order of
    the remaining ones"""
    f1 = c.submit(inc, 1)
    f2 = c.submit(raise_boom, 2)
    f3 = c.submit(inc, 3)

    stream = c.gather_stream(
        [f1, f2, f3], order="input", batch_size=10, errors="skip"
    )
    batches = [batch async for batch in stream]
    flattened = [item for batch in batches for item in batch]
    assert flattened == [(f1.key, 2), (f3.key, 4)]


@gen_cluster(client=True)
async def test_batch_size(c, s, a, b):
    futures = [c.submit(inc, i) for i in range(5)]
    stream = c.gather_stream(futures, order="input", batch_size=2)
    batches = [batch async for batch in stream]
    # Batches are emitted as soon as anything is available and never held
    # back to fill up, but they never exceed batch_size
    assert all(1 <= len(batch) <= 2 for batch in batches)
    flattened = [item for batch in batches for item in batch]
    assert flattened == [(f.key, i + 1) for i, f in enumerate(futures)]


def test_sync_client(client):
    futures = client.map(inc, range(10))
    with client.gather_stream(futures, batch_size=3) as stream:
        assert isinstance(stream, ResultStream)
        batches = list(stream)
    flattened = [item for batch in batches for item in batch]
    assert flattened == [(f.key, i + 1) for i, f in enumerate(futures)]
    assert stream.closed


def test_sync_client_completion_order(client):
    futures = client.map(inc, range(10))
    with client.gather_stream(futures, order="completion") as stream:
        seen = dict(item for batch in stream for item in batch)
    assert seen == {f.key: i + 1 for i, f in enumerate(futures)}


def test_empty(client):
    stream = client.gather_stream([])
    assert list(stream) == []


def test_validation(client):
    with pytest.raises(ValueError, match="order"):
        client.gather_stream([], order="unknown")
    with pytest.raises(ValueError, match="errors"):
        client.gather_stream([], errors="unknown")
    with pytest.raises(ValueError, match="batch_size"):
        client.gather_stream([], batch_size=0)
    with pytest.raises(TypeError, match="future"):
        client.gather_stream([1, 2, 3])
