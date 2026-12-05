from __future__ import annotations

import asyncio
import typing as t

import pytest

import blinker
from blinker import DispatchReport
from blinker import OUTCOME_CANCELLED
from blinker import OUTCOME_ERROR
from blinker import OUTCOME_NOT_STARTED
from blinker import OUTCOME_SUCCESS
from blinker import OUTCOME_TIMEOUT
from blinker import ReceiverOutcome
from blinker import Signal


class OrderedIds(set):  # type: ignore[type-arg]
    """Insertion ordered set used to make admission order deterministic."""

    def __init__(self, iterable: t.Iterable[t.Any] = ()) -> None:
        super().__init__()
        self._order: list[t.Any] = []

        for item in iterable:
            self.add(item)

    def add(self, item: t.Any) -> None:
        if item not in self:
            self._order.append(item)

        super().add(item)

    def discard(self, item: t.Any) -> None:
        if item in self:
            self._order.remove(item)

        super().discard(item)

    def copy(self) -> OrderedIds:
        return OrderedIds(self._order)

    def __iter__(self) -> t.Iterator[t.Any]:
        return iter(self._order)


class OrderedSignal(Signal):
    set_class = OrderedIds


T = t.TypeVar("T")


def run(coro: t.Coroutine[t.Any, t.Any, T]) -> T:
    return asyncio.run(asyncio.wait_for(coro, timeout=10))


async def wait_event(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), timeout=5)


async def settle_tasks() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


def test_quota_two_deadline_frees_slot_for_third() -> None:
    """The second receiver's own deadline releases its slot for the third."""

    async def scenario() -> tuple[
        DispatchReport,
        list[str],
        list[str],
        tuple[t.Any, t.Any, t.Any],
    ]:
        sig = OrderedSignal()
        order: list[str] = []
        called: list[str] = []
        a_release = asyncio.Event()
        b_hold = asyncio.Event()
        a_started = asyncio.Event()
        b_started = asyncio.Event()
        c_started = asyncio.Event()

        async def a(sender: object) -> str:
            called.append("a")
            order.append("a-start")
            a_started.set()
            await a_release.wait()
            order.append("a-end")
            return "A"

        async def b(sender: object) -> None:
            called.append("b")
            order.append("b-start")
            b_started.set()

            try:
                await b_hold.wait()
            except asyncio.CancelledError:
                order.append("b-cancelled")
                raise

        async def c(sender: object) -> str:
            called.append("c")
            order.append("c-start")
            c_started.set()
            order.append("c-end")
            return "C"

        for receiver in (a, b, c):
            sig.connect(receiver, weak=False)

        def timeout_for(receiver: t.Callable[..., t.Any]) -> float | None:
            return 0 if receiver is b else None

        dispatch = asyncio.create_task(
            sig.send_concurrent("unit", max_concurrency=2, timeout_for=timeout_for)
        )

        await wait_event(a_started)
        await wait_event(b_started)
        await wait_event(c_started)

        # b's deadline must cancel b and release its slot before c starts.
        assert order.index("b-cancelled") < order.index("c-start")

        a_release.set()
        report = await dispatch
        return report, order, called, (a, b, c)

    report, order, called, receivers = run(scenario())
    a, b, c = receivers

    assert called == ["a", "b", "c"]
    assert len(report) == 3
    assert report.all_settled
    assert report.by_receiver(a).status == OUTCOME_SUCCESS
    assert report.by_receiver(a).value == "A"
    assert report.by_receiver(b).status == OUTCOME_TIMEOUT
    assert isinstance(report.by_receiver(b).error, asyncio.TimeoutError)
    assert report.by_receiver(c).status == OUTCOME_SUCCESS
    assert report.by_receiver(c).value == "C"
    assert "c-end" in order


def test_cancel_event_finalizes_running_and_lists_not_started() -> None:
    async def scenario() -> tuple[
        DispatchReport,
        list[str],
        list[str],
        tuple[t.Any, t.Any, t.Any],
    ]:
        sig = OrderedSignal()
        called: list[str] = []
        cleaned: list[str] = []
        started = [asyncio.Event(), asyncio.Event()]
        gates = [asyncio.Event(), asyncio.Event()]
        cancel = asyncio.Event()

        async def r1(sender: object) -> None:
            called.append("r1")
            started[0].set()

            try:
                await gates[0].wait()
            finally:
                cleaned.append("r1")

        async def r2(sender: object) -> None:
            called.append("r2")
            started[1].set()

            try:
                await gates[1].wait()
            finally:
                cleaned.append("r2")

        async def r3(sender: object) -> None:
            called.append("r3")

        for receiver in (r1, r2, r3):
            sig.connect(receiver, weak=False)

        dispatch = asyncio.create_task(
            sig.send_concurrent("unit", max_concurrency=2, cancel_event=cancel)
        )

        await wait_event(started[0])
        await wait_event(started[1])
        await settle_tasks()

        cancel.set()
        report = await dispatch
        return report, called, cleaned, (r1, r2, r3)

    report, called, cleaned, receivers = run(scenario())
    r1, r2, r3 = receivers

    assert called == ["r1", "r2"]
    assert cleaned == ["r1", "r2"]
    assert report.was_cancelled
    assert {outcome.receiver for outcome in report.cancelled} == {r1, r2}
    assert [outcome.receiver for outcome in report.not_started] == [r3]
    assert report.not_started_receivers == [r3]
    assert report.all_settled


def test_task_cancellation_returns_finalized_report() -> None:
    async def scenario() -> tuple[DispatchReport, list[str], t.Any | None]:
        sig = OrderedSignal()
        started = asyncio.Event()
        gate = asyncio.Event()
        cleaned = asyncio.Event()
        late_started = False

        async def r1(sender: object) -> None:
            started.set()

            try:
                await gate.wait()
            finally:
                cleaned.set()

        async def r2(sender: object) -> None:
            await gate.wait()

        async def r3(sender: object) -> None:
            nonlocal late_started
            late_started = True

        for receiver in (r1, r2, r3):
            sig.connect(receiver, weak=False)

        dispatch = asyncio.create_task(sig.send_concurrent("unit", max_concurrency=2))
        await wait_event(started)
        await settle_tasks()
        dispatch.cancel()
        report = await dispatch
        await wait_event(cleaned)
        return report, list(report.not_started_receivers), late_started

    report, not_started, late_started = run(scenario())
    statuses = {outcome.receiver.__name__: outcome.status for outcome in report}

    assert statuses["r1"] == OUTCOME_CANCELLED
    assert statuses["r2"] == OUTCOME_CANCELLED
    assert statuses["r3"] == OUTCOME_NOT_STARTED
    assert not_started == [report.outcomes[2].receiver]
    assert late_started is False
    assert report.all_settled


def test_wildcard_and_explicit_sender_invoke_receiver_once() -> None:
    async def scenario() -> tuple[
        DispatchReport,
        list[tuple[str, object]],
        tuple[t.Any, t.Any],
    ]:
        sig = Signal()
        calls: list[tuple[str, object]] = []

        async def shared(sender: object) -> str:
            calls.append(("shared", sender))
            return "shared-value"

        async def explicit_only(sender: object) -> str:
            calls.append(("explicit", sender))
            return "explicit-value"

        sig.connect(shared, weak=False)
        sig.connect(shared, sender="unit", weak=False)
        sig.connect(explicit_only, sender="unit", weak=False)

        report = await sig.send_concurrent("unit")
        return report, calls, (shared, explicit_only)

    report, calls, receivers = run(scenario())
    shared, explicit_only = receivers

    assert calls == [("shared", "unit"), ("explicit", "unit")]
    assert len(report) == 2
    assert report.by_receiver(shared).status == OUTCOME_SUCCESS
    assert report.by_receiver(shared).value == "shared-value"
    assert report.by_receiver(explicit_only).status == OUTCOME_SUCCESS
    assert report.by_receiver(explicit_only).value == "explicit-value"


def test_sync_receivers_enter_via_existing_wrapper() -> None:
    async def scenario() -> tuple[
        DispatchReport,
        list[t.Any],
        tuple[t.Any, t.Any, t.Any],
    ]:
        sig = Signal()
        seen: list[t.Any] = []

        def sync_ok(sender: object, **kwargs: t.Any) -> int:
            seen.append(("sync", sender, kwargs.get("x")))
            return 42

        def sync_bad(sender: object, **kwargs: t.Any) -> None:
            raise ValueError("sync boom")

        async def async_ok(sender: object, **kwargs: t.Any) -> str:
            return "async-value"

        def sync_wrapper(
            receiver: t.Callable[..., t.Any],
        ) -> t.Callable[..., t.Coroutine[t.Any, t.Any, t.Any]]:
            async def inner(sender: object, **kwargs: t.Any) -> t.Any:
                return receiver(sender, **kwargs)

            return inner

        sig.connect(sync_ok, weak=False)
        sig.connect(sync_bad, weak=False)
        sig.connect(async_ok, weak=False)

        report = await sig.send_concurrent("s", _sync_wrapper=sync_wrapper, x=7)
        return report, seen, (sync_ok, sync_bad, async_ok)

    report, seen, receivers = run(scenario())
    sync_ok, sync_bad, async_ok = receivers

    assert seen == [("sync", "s", 7)]
    assert report.by_receiver(sync_ok).status == OUTCOME_SUCCESS
    assert report.by_receiver(sync_ok).value == 42
    assert report.by_receiver(sync_bad).status == OUTCOME_ERROR
    assert isinstance(report.by_receiver(sync_bad).error, ValueError)
    assert report.by_receiver(async_ok).status == OUTCOME_SUCCESS
    assert report.by_receiver(async_ok).value == "async-value"
    assert len(report.errors) == 1


def test_sync_receiver_without_wrapper_is_a_configuration_error() -> None:
    async def scenario() -> DispatchReport:
        sig = Signal()

        def sync_receiver(sender: object) -> None:
            return None

        sig.connect(sync_receiver, weak=False)
        return await sig.send_concurrent("s")

    with pytest.raises(RuntimeError, match="non-coroutine"):
        run(scenario())


def test_outcomes_classified_in_actual_completion_order() -> None:
    async def scenario() -> tuple[
        DispatchReport,
        tuple[t.Any, t.Any, t.Any],
    ]:
        sig = OrderedSignal()
        release = asyncio.Event()

        async def waiting(sender: object) -> str:
            await release.wait()
            return "waiting"

        async def failing(sender: object) -> None:
            raise ValueError("failing")

        async def immediate(sender: object) -> str:
            return "immediate"

        for receiver in (waiting, failing, immediate):
            sig.connect(receiver, weak=False)

        dispatch = asyncio.create_task(sig.send_concurrent("s", max_concurrency=3))
        await settle_tasks()
        release.set()
        report = await dispatch
        return report, (waiting, failing, immediate)

    report, receivers = run(scenario())
    waiting, failing, immediate = receivers

    assert report.by_receiver(waiting).status == OUTCOME_SUCCESS
    assert report.by_receiver(failing).status == OUTCOME_ERROR
    assert report.by_receiver(immediate).status == OUTCOME_SUCCESS
    assert [outcome.receiver for outcome in report.completion_order] == [
        failing,
        immediate,
        waiting,
    ]
    assert report.completed_errors == [report.by_receiver(failing)]
    assert report.completed_results == [
        (immediate, "immediate"),
        (waiting, "waiting"),
    ]


def test_default_send_async_stays_sequential() -> None:
    async def scenario() -> tuple[
        list[tuple[t.Any, t.Any]],
        asyncio.Event,
        asyncio.Event,
    ]:
        sig = OrderedSignal()
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        second_started = asyncio.Event()

        async def first(sender: object) -> str:
            first_started.set()
            await release_first.wait()
            return "first"

        async def second(sender: object) -> str:
            second_started.set()
            return "second"

        sig.connect(first, weak=False)
        sig.connect(second, weak=False)

        dispatch = asyncio.create_task(sig.send_async("s"))
        await wait_event(first_started)
        await settle_tasks()
        assert not second_started.is_set()
        release_first.set()
        results = await dispatch
        return results, first_started, second_started

    results, _, second_started = run(scenario())

    assert isinstance(results, list)
    assert [value for _, value in results] == ["first", "second"]
    assert second_started.is_set()


def test_default_send_async_still_propagates_receiver_errors() -> None:
    async def scenario() -> None:
        sig = Signal()

        async def bad(sender: object) -> None:
            raise RuntimeError("sequential failure")

        sig.connect(bad, weak=False)
        await sig.send_async("s")

    with pytest.raises(RuntimeError, match="sequential failure"):
        run(scenario())


def test_send_async_concurrent_flag_and_aliases() -> None:
    async def scenario() -> tuple[
        DispatchReport, DispatchReport, list[tuple[t.Any, t.Any]]
    ]:
        sig = Signal()

        async def ok(sender: object) -> str:
            return "ok"

        sig.connect(ok, weak=False)

        report = await sig.send_async(
            "s", concurrent=True, concurrency=1, per_receiver_timeout=1
        )
        alias_report = await sig.send_async(
            "s", parallel=True, limit=1, per_call_timeout=1
        )
        sequential = await sig.send_async("s")
        return report, alias_report, sequential

    report, alias_report, sequential = run(scenario())

    assert isinstance(report, DispatchReport)
    assert report.values == ["ok"]
    assert isinstance(alias_report, DispatchReport)
    assert alias_report.values == ["ok"]
    assert sequential == [(report.outcomes[0].receiver, "ok")]


def test_parameter_validation() -> None:
    async def scenario() -> None:
        sig = Signal()

        async def receiver(sender: object) -> None:
            return None

        sig.connect(receiver, weak=False)

        for kwargs in (
            {"max_concurrency": 0},
            {"max_concurrency": -1},
            {"max_concurrency": "two"},  # type: ignore[dict-item]
            {"timeout": -0.1},
            {"timeout": "soon"},  # type: ignore[dict-item]
            {"max_concurrency": 1, "concurrency": 2},
            {"timeout": 1.0, "per_receiver_timeout": 2.0},
            {"cancel_event": object()},
        ):
            with pytest.raises((ValueError, TypeError)):
                await sig.send_concurrent("s", **kwargs)

    run(scenario())


def test_muted_signal_returns_empty_report() -> None:
    async def scenario() -> tuple[DispatchReport, DispatchReport, int]:
        sig = Signal()
        calls = 0

        async def receiver(sender: object) -> None:
            nonlocal calls
            calls += 1

        sig.connect(receiver, weak=False)

        with sig.muted():
            report = await sig.send_concurrent("s")
            async_report = await sig.send_async("s", concurrent=True)

        return report, async_report, calls

    report, async_report, calls = run(scenario())

    assert report.muted is True
    assert len(report) == 0
    assert async_report.muted is True
    assert len(async_report) == 0
    assert calls == 0


def test_already_set_cancel_event_starts_nothing() -> None:
    async def scenario() -> tuple[DispatchReport, list[str], tuple[t.Any, t.Any]]:
        sig = OrderedSignal()
        called: list[str] = []
        cancel = asyncio.Event()
        cancel.set()

        async def r1(sender: object) -> None:
            called.append("r1")

        async def r2(sender: object) -> None:
            called.append("r2")

        for receiver in (r1, r2):
            sig.connect(receiver, weak=False)

        report = await sig.send_concurrent("s", cancel_event=cancel)
        return report, called, (r1, r2)

    report, called, receivers = run(scenario())
    r1, r2 = receivers

    assert called == []
    assert [outcome.receiver for outcome in report.not_started] == [r1, r2]
    assert report.was_cancelled
    assert report.all_settled


def test_empty_and_receiverless_reports() -> None:
    async def scenario() -> DispatchReport:
        sig = Signal()
        return await sig.send_concurrent("s")

    report = run(scenario())

    assert isinstance(report, DispatchReport)
    assert len(report) == 0
    assert report.outcomes == []
    assert report.all_settled


def test_public_exports() -> None:
    assert blinker.DispatchReport is DispatchReport
    assert blinker.ReceiverOutcome is ReceiverOutcome
    assert blinker.OUTCOME_SUCCESS == "success"
    assert blinker.OUTCOME_ERROR == "error"
    assert blinker.OUTCOME_TIMEOUT == "timeout"
    assert blinker.OUTCOME_CANCELLED == "cancelled"
    assert blinker.OUTCOME_NOT_STARTED == "not_started"


if __name__ == "__main__":
    import traceback

    failures = 0

    for name, function in sorted(globals().items()):
        if name.startswith("test_") and callable(function):
            try:
                function()
            except Exception:  # noqa: BLE001 - standalone runner
                failures += 1
                print(f"FAIL {name}")
                traceback.print_exc()
            else:
                print(f"PASS {name}")

    raise SystemExit(1 if failures else 0)
