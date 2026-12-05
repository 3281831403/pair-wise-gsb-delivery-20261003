from __future__ import annotations

import collections.abc as c
import gc
import sys
import typing as t
from collections import defaultdict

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


def test_bounded_bookkeeping_report_and_reactivation() -> None:
    log: list[t.Any] = []

    def received(sender: t.Any) -> str:
        log.append(sender)
        return "delivered"

    sig = blinker.Signal()

    for name in ("A", "B", "C", "D"):
        sig.connect(received, sender=name, weak=False)
        sig.disconnect(received, sender=name)

    preview = sig.cleanup_bookkeeping(limit=0)
    assert preview.round == 1
    assert preview.removed_count == 0
    assert preview.pending_senders == ("A", "B", "C", "D")
    assert preview.pending_receivers == (id(received),)

    # A was empty when the cleanup scope was observed, then became live again
    # before the bounded round reached its old candidate.
    sig.connect(received, sender="A", weak=False)
    first = sig.cleanup_bookkeeping(limit=2)

    assert first.removed_senders == ("B", "C")
    assert first.pending_senders == ("D",)
    assert first.pending_receivers == ()

    assert list(sig.receivers_for("A")) == [received]
    assert sig.has_receivers_for("A")
    assert sig._by_receiver[id(received)] == {"A"}
    assert sig.send("A") == [(received, "delivered")]
    assert log == ["A"]

    for name in ("E", "F"):
        sig.connect(received, sender=name, weak=False)
        sig.disconnect(received, sender=name)

    second = sig.cleanup_bookkeeping(limit=3)
    assert second.removed_senders == ("D", "E", "F")
    assert second.pending_count == 0
    assert sig.send("A") == [(received, "delivered")]
    assert log == ["A", "A"]
    assert not [bucket for bucket in sig._by_sender.values() if not bucket]


def test_bookkeeping_reentrant_registration_before_and_after_pop() -> None:
    log: list[t.Any] = []

    def received(sender: t.Any) -> str:
        log.append(sender)
        return "delivered"

    for before_pop in (True, False):
        sig = blinker.Signal()

        for name in ("sample", "other", "late"):
            sig.connect(received, sender=name, weak=False)
            sig.disconnect(received, sender=name)

        class ReentrantSenderIndex(defaultdict):  # type: ignore[type-arg]
            armed = True
            before_pop = True

            def pop(self, key: t.Any, *args: t.Any) -> t.Any:
                if self.armed and key == "sample":
                    self.armed = False

                    if self.before_pop:
                        sig.connect(received, sender="sample", weak=False)

                value = super().pop(key, *args)

                if self.before_pop is False and key == "sample":
                    sig.connect(received, sender="sample", weak=False)

                return value

        current = sig._by_sender
        reentrant_index = ReentrantSenderIndex(current.default_factory, current)
        reentrant_index.before_pop = before_pop
        sig._by_sender = reentrant_index
        report = sig._cleanup_bookkeeping()

        assert report.reactivated_senders == ("sample",)
        assert set(report.removed_senders) == {"other", "late"}
        assert sig._by_sender["sample"] == {id(received)}
        assert sig._by_receiver[id(received)] == {"sample"}
        assert not [bucket for bucket in sig._by_sender.values() if not bucket]
        assert sig.send("sample") == [(received, "delivered")]

    assert log == ["sample", "sample"]


def test_weakref_cleanup_interleaves_with_bookkeeping_candidates() -> None:
    log: list[t.Any] = []

    def received(sender: t.Any) -> str:
        log.append(sender)
        return "delivered"

    class Sender:
        pass

    sig = blinker.Signal()
    weak_sender = Sender()
    surviving_sender = Sender()

    sig.connect(received, sender=weak_sender, weak=False)
    sig.connect(received, sender=surviving_sender, weak=False)
    sig.disconnect(received, sender=weak_sender)
    sig.disconnect(received, sender=surviving_sender)

    del weak_sender
    collect_acyclic_refs()

    preview = sig.cleanup_bookkeeping(limit=0)
    assert preview.pending_senders == (id(surviving_sender),)

    round_ = sig.cleanup_bookkeeping(limit=1)
    assert round_.removed_senders == (id(surviving_sender),)

    def ephemeral(sender: t.Any) -> None:
        log.append(("weak", sender))

    sig.connect(ephemeral, sender="weak-receiver", weak=True)
    del ephemeral
    collect_acyclic_refs()

    assert sig.cleanup_bookkeeping(limit=0).pending_senders == ("weak-receiver",)
    sig.cleanup_bookkeeping(limit=1)
    assert not [bucket for bucket in sig._by_sender.values() if not bucket]

    sig.connect(received, sender="after", weak=False)
    assert sig.send("after") == [(received, "delivered")]


def test_cleaned_key_lookups_do_not_create_empty_buckets() -> None:
    log: list[t.Any] = []

    def received(sender: t.Any) -> str:
        log.append(sender)
        return "delivered"

    sig = blinker.Signal()
    sig.connect(received, sender="gone", weak=False)
    sig.connect(received, sender="kept", weak=False)
    sig.disconnect(received, sender="gone")

    report = sig.cleanup_bookkeeping(limit=10)
    assert report.removed_senders == ("gone",)

    senders_before = dict(sig._by_sender)
    receivers_before = dict(sig._by_receiver)

    assert list(sig.receivers_for("gone")) == []
    assert sig.has_receivers_for("gone") is False
    assert sig.send("gone") == []
    assert list(sig.receivers_for("never-seen")) == []
    assert sig.has_receivers_for("never-seen") is False

    assert dict(sig._by_sender) == senders_before
    assert dict(sig._by_receiver) == receivers_before
    assert "gone" not in sig._by_sender
    assert blinker.base.ANY_ID not in sig._by_sender

    follow_up = sig.cleanup_bookkeeping(limit=0)
    assert follow_up.removed_count == 0
    assert follow_up.pending_count == 0
    assert sig.send("kept") == [(received, "delivered")]


def test_empty_candidates_and_unknown_disconnect_create_no_records() -> None:
    sig = blinker.Signal()

    report = sig.cleanup_bookkeeping(limit=10, candidates=[])
    assert report.removed_count == 0
    assert report.pending_count == 0
    assert sig._by_sender == {}
    assert sig._by_receiver == {}

    preview = sig.cleanup_bookkeeping(limit=0)
    assert preview.removed_count == 0
    assert preview.pending_count == 0
    assert sig._by_sender == {}
    assert sig._by_receiver == {}

    def orphan_receiver(sender: t.Any) -> None:
        return None

    sig.disconnect(orphan_receiver, sender="unknown")
    assert sig._by_sender == {}
    assert sig._by_receiver == {}
    assert sig.receivers == {}


def test_legacy_full_bookkeeping_reclaims_and_reports() -> None:
    def received(sender: t.Any) -> None:
        return None

    sig = blinker.Signal()

    class Sender:
        pass

    sender = Sender()
    sender_id = id(sender)
    sig.connect(received, sender=sender, weak=False)
    sig.disconnect(received, sender=sender)

    report = sig._cleanup_bookkeeping()
    assert report.removed_senders == (sender_id,)
    assert report.pending_count == 0
    assert sig._by_sender == {}
    assert not sig._by_receiver
