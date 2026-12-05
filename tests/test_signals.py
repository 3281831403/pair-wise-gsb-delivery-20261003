from __future__ import annotations

import asyncio
import collections.abc as c
import functools
import gc
import inspect
import sys
import typing as t

import pytest

import blinker


def collect_acyclic_refs() -> None:
    # cpython releases these immediately without a collection
    if sys.implementation.name == "pypy":
        gc.collect()


class Sentinel(list):  # type: ignore[type-arg]
    """A signal receipt accumulator."""

    def make_receiver(self, key: t.Any) -> c.Callable[..., t.Any]:
        """Return a generic signal receiver function logging as *key*

        When connected to a signal, appends (key, sender, kw) to the Sentinel.

        """

        def receiver(*sentby: t.Any, **kw: t.Any) -> None:
            self.append((key, sentby[0], kw))

        return receiver


def _test_signal_signals(sender: t.Any) -> None:
    sentinel = Sentinel()
    sig = blinker.Signal()

    connected = sentinel.make_receiver("receiver_connected")
    disconnected = sentinel.make_receiver("receiver_disconnected")
    receiver1 = sentinel.make_receiver("receiver1")
    receiver2 = sentinel.make_receiver("receiver2")

    assert not sig.receiver_connected.receivers
    assert not sig.receiver_disconnected.receivers
    sig.receiver_connected.connect(connected)
    sig.receiver_disconnected.connect(disconnected)

    assert sig.receiver_connected.receivers
    assert not sentinel

    for receiver, weak in [(receiver1, True), (receiver2, False)]:
        sig.connect(receiver, sender=sender, weak=weak)

        expected = (
            "receiver_connected",
            sig,
            {"receiver": receiver, "sender": sender, "weak": weak},
        )

        assert sentinel[-1] == expected

    # disconnect from explicit sender
    sig.disconnect(receiver1, sender=sender)

    expected = ("receiver_disconnected", sig, {"receiver": receiver1, "sender": sender})
    assert sentinel[-1] == expected

    # disconnect from ANY and all senders (implicit disconnect signature)
    sig.disconnect(receiver2)
    assert sentinel[-1] == (
        "receiver_disconnected",
        sig,
        {"receiver": receiver2, "sender": blinker.ANY},
    )


def test_signal_signals_any_sender() -> None:
    _test_signal_signals(blinker.ANY)


def test_signal_signals_strong_sender() -> None:
    _test_signal_signals("squiznart")


def test_signal_weak_receiver_vanishes() -> None:
    # non-edge-case path for weak receivers is exercised in the ANY sender
    # test above.
    sentinel = Sentinel()
    sig = blinker.Signal()

    connected = sentinel.make_receiver("receiver_connected")
    disconnected = sentinel.make_receiver("receiver_disconnected")
    receiver1 = sentinel.make_receiver("receiver1")
    receiver2 = sentinel.make_receiver("receiver2")

    sig.receiver_connected.connect(connected)
    sig.receiver_disconnected.connect(disconnected)

    # explicit disconnect on a weak does emit the signal
    sig.connect(receiver1, weak=True)
    sig.disconnect(receiver1)

    assert len(sentinel) == 2
    assert sentinel[-1][2]["receiver"] is receiver1

    del sentinel[:]
    sig.connect(receiver2, weak=True)
    assert len(sentinel) == 1

    del sentinel[:]  # holds a ref to receiver2
    del receiver2
    collect_acyclic_refs()

    # no disconnect signal is fired
    assert len(sentinel) == 0

    # and everything really is disconnected
    sig.send("abc")
    assert len(sentinel) == 0


def test_signal_signals_weak_sender() -> None:
    sentinel = Sentinel()
    sig = blinker.Signal()

    connected = sentinel.make_receiver("receiver_connected")
    disconnected = sentinel.make_receiver("receiver_disconnected")
    receiver1 = sentinel.make_receiver("receiver1")
    receiver2 = sentinel.make_receiver("receiver2")

    class Sender:
        """A weakref-able object."""

    sig.receiver_connected.connect(connected)
    sig.receiver_disconnected.connect(disconnected)

    sender1 = Sender()
    sig.connect(receiver1, sender=sender1, weak=False)
    # regular disconnect of weak-able sender works fine
    sig.disconnect(receiver1, sender=sender1)

    assert len(sentinel) == 2

    del sentinel[:]
    sender2 = Sender()
    sig.connect(receiver2, sender=sender2, weak=False)

    # force sender2 to go out of scope
    del sender2
    collect_acyclic_refs()

    # no disconnect signal is fired
    assert len(sentinel) == 1

    # and everything really is disconnected
    sig.send("abc")
    assert len(sentinel) == 1


def test_empty_bucket_growth() -> None:
    def senders() -> tuple[int, int]:
        return (
            len(sig._by_sender),
            sum(len(i) for i in sig._by_sender.values()),
        )

    def receivers() -> tuple[int, int]:
        return (
            len(sig._by_receiver),
            sum(len(i) for i in sig._by_receiver.values()),
        )

    sentinel = Sentinel()
    sig = blinker.Signal()
    receiver1 = sentinel.make_receiver("receiver1")
    receiver2 = sentinel.make_receiver("receiver2")

    class Sender:
        """A weakref-able object."""

    sender = Sender()
    sig.connect(receiver1, sender=sender)
    sig.connect(receiver2, sender=sender)

    assert senders() == (1, 2)
    assert receivers() == (2, 2)

    sig.disconnect(receiver1, sender=sender)

    assert senders() == (1, 1)
    assert receivers() == (2, 1)

    sig.disconnect(receiver2, sender=sender)

    assert senders() == (1, 0)
    assert receivers() == (2, 0)

    sig._cleanup_bookkeeping()
    assert senders() == (0, 0)
    assert receivers() == (0, 0)


def test_namespace() -> None:
    ns = blinker.Namespace()
    assert not ns
    s1 = ns.signal("abc")
    assert s1 is ns.signal("abc")
    assert s1 is not ns.signal("def")
    assert "abc" in ns

    del s1
    collect_acyclic_refs()

    assert "def" in ns
    assert "abc" in ns


def test_weak_receiver() -> None:
    sentinel = []

    def received(sender: t.Any, **kw: t.Any) -> None:
        sentinel.append(kw)

    sig = blinker.Signal()

    sig.connect(received, weak=True)

    del received
    collect_acyclic_refs()

    assert not sentinel
    sig.send()
    assert not sentinel
    assert not sig.receivers
    values_are_empty_sets_(sig._by_receiver)
    values_are_empty_sets_(sig._by_sender)


def test_strong_receiver() -> None:
    sentinel = []

    def received(sender: t.Any) -> None:
        sentinel.append(sender)

    fn_id = id(received)

    sig = blinker.Signal()
    sig.connect(received, weak=False)

    del received
    collect_acyclic_refs()

    assert not sentinel
    sig.send()
    assert sentinel
    assert [id(fn) for fn in sig.receivers.values()] == [fn_id]


async def test_async_receiver() -> None:
    sentinel = []

    async def received_async(sender: t.Any) -> None:
        sentinel.append(sender)

    def received(sender: t.Any) -> None:
        sentinel.append(sender)

    def wrapper(func: c.Callable[..., t.Any]) -> c.Callable[..., None]:
        async def inner(*args: t.Any, **kwargs: t.Any) -> None:
            func(*args, **kwargs)

        return inner  # type: ignore[return-value]

    sig = blinker.Signal()
    sig.connect(received)
    sig.connect(received_async)

    await sig.send_async(_sync_wrapper=wrapper)  # type: ignore[arg-type]
    assert len(sentinel) == 2

    with pytest.raises(RuntimeError):
        sig.send()


class _AsyncCallable:
    """A receiver that is an object with an async ``__call__``."""

    def __init__(self, bucket: list[t.Any]) -> None:
        self.bucket = bucket
        self.calls = 0

    async def __call__(self, sender: t.Any) -> None:
        self.calls += 1
        self.bucket.append(("callable", sender))


def _transparent_wrapper(
    func: c.Callable[..., t.Any],
) -> c.Callable[..., t.Any]:
    """A wrapper preserving the original function's metadata while still
    returning its coroutine when called."""

    @functools.wraps(func)
    def inner(*args: t.Any, **kwargs: t.Any) -> t.Any:
        return func(*args, **kwargs)

    return inner


async def test_async_dispatch_convention() -> None:
    # A callable object and a transparent wrapper receive the same sender.
    bucket: list[t.Any] = []
    callable_receiver = _AsyncCallable(bucket)

    async def wrapped_async(sender: t.Any) -> None:
        bucket.append(("wrapped", sender))

    wrapped_receiver = _transparent_wrapper(wrapped_async)
    original = wrapped_receiver.__wrapped__

    # Neither shape is a plain coroutine function, so the old check missed
    # them, but the convention check recognizes both.
    assert not inspect.iscoroutinefunction(callable_receiver)
    assert not inspect.iscoroutinefunction(wrapped_receiver)
    assert blinker._utilities.iscoroutinefunction(callable_receiver)
    assert blinker._utilities.iscoroutinefunction(wrapped_receiver)

    sig = blinker.Signal()
    sig.connect(callable_receiver, weak=False)
    sig.connect(wrapped_receiver, weak=False)

    # An adapter that only accepts genuinely synchronous callbacks.
    def sync_only_adapter(func: c.Callable[..., t.Any]) -> c.Callable[..., None]:
        raise AssertionError(f"sync adapter must not receive {func!r}")

    sender = object()
    results = await sig.send_async(sender, _sync_wrapper=sync_only_adapter)

    # Each async receiver was called exactly once and the adapter never ran.
    assert callable_receiver.calls == 1
    assert bucket == [("callable", sender), ("wrapped", sender)]

    # The result pairs keep the originally registered receivers.
    assert [receiver for receiver, _value in results] == [
        callable_receiver,
        wrapped_receiver,
    ]
    assert wrapped_receiver.__wrapped__ is original


async def test_sync_receiver_returning_future_passes_value_through() -> None:
    future = asyncio.Future()
    future.set_result("done")

    def returns_future(sender: t.Any) -> asyncio.Future[str]:
        return future

    async def async_receiver(sender: t.Any) -> str:
        return "awaited"

    sig = blinker.Signal()
    sig.connect(returns_future)
    sig.connect(async_receiver)

    def sync_wrapper(
        func: c.Callable[..., t.Any],
    ) -> c.Callable[..., c.Coroutine[t.Any, t.Any, t.Any]]:
        async def inner(*args: t.Any, **kwargs: t.Any) -> t.Any:
            return func(*args, **kwargs)

        return inner

    results = await sig.send_async(_sync_wrapper=sync_wrapper)

    # The Future is handed back as a value, never awaited by blinker.
    assert results == [
        (returns_future, future),
        (async_receiver, "awaited"),
    ]


def test_sync_send_does_not_try_calling_to_classify() -> None:
    attempts: list[t.Any] = []

    def sync_receiver(sender: t.Any) -> str:
        attempts.append(sender)
        return "sync"

    async def async_receiver(sender: t.Any) -> None:
        raise AssertionError("async receiver must be routed through wrapper")

    sig = blinker.Signal()
    sig.connect(sync_receiver)
    sig.connect(async_receiver)

    def async_wrapper(
        func: c.Callable[..., c.Coroutine[t.Any, t.Any, t.Any]],
    ) -> c.Callable[..., str]:
        def inner(*args: t.Any, **kwargs: t.Any) -> str:
            return "wrapped"

        return inner

    results = sig.send("sender", _async_wrapper=async_wrapper)

    # The sync receiver was invoked once; nothing was called speculatively.
    assert attempts == ["sender"]
    assert dict(results) == {sync_receiver: "sync", async_receiver: "wrapped"}

    # Builtins and plain functions follow the sync convention.
    assert not blinker._utilities.iscoroutinefunction(len)
    assert not blinker._utilities.iscoroutinefunction(sync_receiver)


def test_async_coroutine_marker_handles_ambiguous_wrapper() -> None:
    async def coroutine(sender: t.Any) -> None:
        pass

    class OpaqueWrapper:
        """A wrapper with no ``__wrapped__`` and a sync ``__call__``."""

        def __init__(self, func: c.Callable[..., t.Any]) -> None:
            self.func = func

        def __call__(self, *args: t.Any, **kwargs: t.Any) -> t.Any:
            return self.func(*args, **kwargs)

    ambiguous = blinker.async_coroutine(OpaqueWrapper(coroutine))
    assert blinker._utilities.iscoroutinefunction(ambiguous)

    sig = blinker.Signal()
    sig.connect(ambiguous, weak=False)

    def sync_only_adapter(func: c.Callable[..., t.Any]) -> c.Callable[..., None]:
        raise AssertionError("marked receiver must not use the sync adapter")

    async def run() -> list[tuple[c.Callable[..., t.Any], t.Any]]:
        return await sig.send_async(object(), _sync_wrapper=sync_only_adapter)

    results = asyncio.run(run())
    assert [receiver for receiver, _value in results] == [ambiguous]


def test_instancemethod_receiver() -> None:
    sentinel: list[t.Any] = []

    class Receiver:
        def __init__(self, bucket: list[t.Any]) -> None:
            self.bucket = bucket

        def received(self, sender: t.Any) -> None:
            self.bucket.append(sender)

    receiver = Receiver(sentinel)

    sig = blinker.Signal()
    sig.connect(receiver.received)

    assert not sentinel
    sig.send()
    assert sentinel
    del receiver
    collect_acyclic_refs()

    sig.send()
    assert len(sentinel) == 1


def test_filtered_receiver() -> None:
    sentinel = []

    def received(sender: t.Any) -> None:
        sentinel.append(sender)

    sig = blinker.Signal()

    sig.connect(received, 123)

    assert not sentinel
    sig.send()
    assert not sentinel
    sig.send(123)
    assert sentinel == [123]
    sig.send()
    assert sentinel == [123]

    sig.disconnect(received, 123)
    sig.send(123)
    assert sentinel == [123]

    sig.connect(received, 123)
    sig.send(123)
    assert sentinel == [123, 123]

    sig.disconnect(received)
    sig.send(123)
    assert sentinel == [123, 123]


def test_filtered_receiver_weakref() -> None:
    sentinel = []

    def received(sender: t.Any) -> None:
        sentinel.append(sender)

    class Object:
        pass

    obj = Object()

    sig = blinker.Signal()
    sig.connect(received, obj)

    assert not sentinel
    sig.send(obj)
    assert sentinel == [obj]
    del sentinel[:]
    del obj
    collect_acyclic_refs()

    # general index isn't cleaned up
    assert sig.receivers
    # but receiver/sender pairs are
    values_are_empty_sets_(sig._by_receiver)
    values_are_empty_sets_(sig._by_sender)


def test_decorated_receiver() -> None:
    sentinel = []

    class Object:
        pass

    obj = Object()

    sig = blinker.Signal()

    @sig.connect_via(obj)
    def receiver(sender: t.Any, **kw: t.Any) -> None:
        sentinel.append(kw)

    assert not sentinel
    sig.send()
    assert not sentinel
    sig.send(1)
    assert not sentinel
    sig.send(obj)
    assert sig.receivers

    del receiver
    collect_acyclic_refs()
    assert sig.receivers


def test_no_double_send() -> None:
    sentinel = []

    def received(sender: t.Any) -> None:
        sentinel.append(sender)

    sig = blinker.Signal()

    sig.connect(received, 123)
    sig.connect(received)

    assert not sentinel
    sig.send()
    assert sentinel == [None]
    sig.send(123)
    assert sentinel == [None, 123]
    sig.send()
    assert sentinel == [None, 123, None]


def test_has_receivers() -> None:
    def received(_: t.Any) -> None:
        return None

    sig = blinker.Signal()
    assert not sig.has_receivers_for(None)
    assert not sig.has_receivers_for(blinker.ANY)

    sig.connect(received, "xyz")
    assert not sig.has_receivers_for(None)
    assert not sig.has_receivers_for(blinker.ANY)
    assert sig.has_receivers_for("xyz")

    class Object:
        pass

    o = Object()

    sig.connect(received, o)
    assert sig.has_receivers_for(o)

    del received
    collect_acyclic_refs()

    assert not sig.has_receivers_for("xyz")
    assert list(sig.receivers_for("xyz")) == []
    assert list(sig.receivers_for(o)) == []

    sig.connect(lambda sender: None, weak=False)
    assert sig.has_receivers_for("xyz")
    assert sig.has_receivers_for(o)
    assert sig.has_receivers_for(None)
    assert sig.has_receivers_for(blinker.ANY)
    assert sig.has_receivers_for("xyz")


def test_instance_doc() -> None:
    sig = blinker.Signal(doc="x")
    assert sig.__doc__ == "x"

    sig = blinker.Signal("x")
    assert sig.__doc__ == "x"


def test_named_blinker() -> None:
    sig = blinker.NamedSignal("squiznart")
    assert "squiznart" in repr(sig)


def test_mute_signal() -> None:
    sentinel = []

    def received(sender: t.Any) -> None:
        sentinel.append(sender)

    sig = blinker.Signal()
    sig.connect(received)

    sig.send(123)
    assert 123 in sentinel

    with sig.muted():
        sig.send(456)
    assert 456 not in sentinel


def values_are_empty_sets_(dictionary: dict[t.Any, t.Any]) -> None:
    for val in dictionary.values():
        assert val == set()


def test_int_sender() -> None:
    count = 0

    def received(sender: t.Any) -> None:
        nonlocal count
        count += 1

    sig = blinker.Signal()
    sig.connect(received, sender=123456789)
    sig.send(123456789)  # Python compiler uses same instance for same literal value.
    assert count == 1
    sig.send(int("123456789"))  # Force different instance with same value.
    assert count == 2
