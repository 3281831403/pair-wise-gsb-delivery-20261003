from __future__ import annotations

import asyncio
import typing as t

import pytest

import blinker
from blinker import MuteReason
from blinker import Signal


def make_signal() -> tuple[Signal, list[t.Any]]:
    received: list[t.Any] = []
    sig = Signal()
    sig.connect(lambda sender, **kw: received.append(sender), weak=False)
    return sig, received


def test_global_muted_blocks_every_context() -> None:
    sig, received = make_signal()

    assert sig.mute_reason() is None

    with sig.muted():
        assert sig.is_muted
        assert sig.mute_reason() is MuteReason.GLOBAL
        sig.send("ignored")

    assert sig.mute_reason() is None
    sig.send("delivered")
    assert received == ["delivered"]


def test_global_muted_is_reentrant() -> None:
    sig, received = make_signal()

    with sig.muted():
        with sig.muted():
            sig.send("inner")

        # Exiting the inner layer must not clear the outer global pause.
        assert sig.is_muted
        assert sig.mute_reason() is MuteReason.GLOBAL
        sig.send("outer-still-muted")

    assert sig.mute_reason() is None
    sig.send("after")
    assert received == ["after"]


def test_local_muted_context_blocks_only_current_context() -> None:
    sig, received = make_signal()

    assert not sig.is_context_muted

    with sig.muted_context():
        assert sig.is_context_muted
        assert sig.mute_reason() is MuteReason.LOCAL
        sig.send("local-ignored")

    assert not sig.is_context_muted
    assert sig.mute_reason() is None
    sig.send("delivered")
    assert received == ["delivered"]


def test_nested_local_contexts_restore_outer_layer() -> None:
    sig, received = make_signal()

    with sig.muted_context():
        sig.send("outer-ignored")

        with sig.muted_context():
            assert sig._local_mute_depth.get() == 2
            sig.send("inner-ignored")

        # The inner exit restores the outer layer rather than fully unmuting.
        assert sig.is_context_muted
        assert sig.mute_reason() is MuteReason.LOCAL
        sig.send("outer-still-ignored")

    assert sig.mute_reason() is None
    sig.send("delivered")
    assert received == ["delivered"]


def test_local_exit_does_not_touch_other_context_state() -> None:
    sig, received = make_signal()

    with sig.muted_context():
        token = sig._local_mute_depth.set(sig._local_mute_depth.get() + 1)

        try:
            with sig.muted_context():
                sig.send("ignored")
        finally:
            sig._local_mute_depth.reset(token)

        # The pre-existing local state established separately is preserved.
        assert sig.is_context_muted
        assert sig.mute_reason() is MuteReason.LOCAL


def test_local_context_inherit_false_starts_unmuted_layer() -> None:
    sig, received = make_signal()

    with sig.muted_context():
        assert sig._local_mute_depth.get() == 1

        with sig.muted_context(inherit=False):
            assert sig._local_mute_depth.get() == 1
            assert sig.mute_reason() is MuteReason.LOCAL
            sig.send("ignored")

        # The original outer layer is restored, not accumulated.
        assert sig._local_mute_depth.get() == 1


def test_local_context_restored_after_exception() -> None:
    sig, received = make_signal()

    class Failure(Exception):
        pass

    with pytest.raises(Failure):
        with sig.muted_context():
            raise Failure

    assert not sig.is_context_muted
    assert sig.mute_reason() is None
    sig.send("delivered")
    assert received == ["delivered"]


def test_global_takes_precedence_over_local() -> None:
    sig, received = make_signal()

    with sig.muted_context():
        assert sig.mute_reason() is MuteReason.LOCAL

        with sig.muted():
            assert sig.mute_reason() is MuteReason.GLOBAL
            sig.send("ignored")

        # Leaving the global block returns to the local pause; no delivery.
        assert sig.mute_reason() is MuteReason.LOCAL
        sig.send("still-ignored")

    assert sig.mute_reason() is None
    sig.send("delivered")
    assert received == ["delivered"]


def test_leaving_local_while_global_active_never_delivers() -> None:
    sig, received = make_signal()

    with sig.muted():
        with sig.muted_context():
            assert sig.mute_reason() is MuteReason.GLOBAL
            sig.send("ignored-1")

        # Global pause still active: exiting the local layer stays silent.
        assert sig.mute_reason() is MuteReason.GLOBAL
        sig.send("ignored-2")

    assert sig.mute_reason() is None
    sig.send("delivered")
    assert received == ["delivered"]


async def test_other_task_keeps_receiving_while_one_task_mutes_locally() -> None:
    sig = Signal()
    received: list[tuple[str, t.Any]] = []
    sig.connect(
        lambda sender, **kw: received.append((kw["who"], sender)), weak=False
    )

    a_inside_inner = asyncio.Event()
    b_finished = asyncio.Event()

    async def task_a() -> None:
        # Two nested local layers: A mutes itself but must not affect B.
        with sig.muted_context():
            with sig.muted_context():
                a_inside_inner.set()
                sig.send("a-inner", who="a")
                await b_finished.wait()

            # Inner layer ended, the outer layer is still active for A.
            assert sig.mute_reason() is MuteReason.LOCAL
            sig.send("a-outer", who="a")

        # Only now does A become audible again.
        assert sig.mute_reason() is None
        sig.send("a-resumed", who="a")

    async def task_b() -> None:
        await a_inside_inner.wait()
        assert sig.mute_reason() is None
        sig.send("b-only", who="b")
        b_finished.set()

    await asyncio.gather(task_a(), task_b())

    assert received == [("b", "b-only"), ("a", "a-resumed")]


async def test_subtask_inherits_local_pause_from_parent_context() -> None:
    sig = Signal()
    received: list[t.Any] = []
    sig.connect(lambda sender, **kw: received.append(sender), weak=False)

    child_ran = asyncio.Event()

    async def child() -> None:
        assert sig.mute_reason() is MuteReason.LOCAL
        sig.send("child-muted")
        child_ran.set()

    with sig.muted_context():
        child_task = asyncio.create_task(child())
        await child_task
        sig.send("parent-muted")

    await child_ran.wait()
    assert received == []


async def test_local_context_recovers_from_cancellation_in_inner_layer() -> None:
    sig = Signal()
    received: list[t.Any] = []
    sig.connect(lambda sender, **kw: received.append(sender), weak=False)

    entered_inner = asyncio.Event()

    async def cancelled_branch() -> None:
        with sig.muted_context():
            with sig.muted_context():
                entered_inner.set()
                await asyncio.Event().wait()  # Never resolves; gets cancelled.

    task = asyncio.create_task(cancelled_branch())
    await entered_inner.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    # Both local layers were rolled back by the cancellation.
    assert not sig.is_context_muted
    assert sig.mute_reason() is None
    sig.send("delivered")
    assert received == ["delivered"]


async def test_async_send_uses_same_mute_decision() -> None:
    sig = Signal()
    received: list[t.Any] = []

    async def async_receiver(sender: t.Any) -> None:
        received.append(sender)

    sig.connect(async_receiver)

    with sig.muted_context():
        assert await sig.send_async("local-ignored") == []

    assert await sig.send_async("delivered") == [(async_receiver, None)]
    assert received == ["delivered"]


def test_sync_send_through_async_wrapper_uses_same_mute_decision() -> None:
    sig = Signal()
    received: list[t.Any] = []

    async def async_receiver(sender: t.Any) -> None:
        received.append(sender)

    sig.connect(async_receiver)

    def wrapper(
        func: t.Callable[..., t.Any],
    ) -> t.Callable[..., t.Any]:
        def inner(*args: t.Any, **kwargs: t.Any) -> None:
            asyncio.run(func(*args, **kwargs))

        return inner

    with sig.muted_context():
        assert sig.send("local-ignored", _async_wrapper=wrapper) == []

    assert received == []
    sig.send("delivered", _async_wrapper=wrapper)
    assert received == ["delivered"]


def test_mute_reason_values() -> None:
    assert MuteReason.GLOBAL.value == "global"
    assert MuteReason.LOCAL.value == "local"
    assert blinker.MuteReason is MuteReason
