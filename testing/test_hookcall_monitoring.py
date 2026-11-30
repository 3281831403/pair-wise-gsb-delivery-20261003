"""
Tests for :meth:`PluginManager.add_hookcall_monitoring`.

The monitoring layer must keep working when several extensions install
monitors and undo them in an order unrelated to installation, including
undoing a monitor from inside a monitored (and possibly reentrant) hook
call.  Every call owns the monitors that were alive when it started:
``before``/``after`` always come in pairs for the same result or exception,
and an undone monitor cannot reappear through a stale undo handle.
"""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Sequence
from typing import Any
from typing import cast

import pytest

from pluggy import HookimplMarker
from pluggy import HookspecMarker
from pluggy import PluginManager
from pluggy import Result
from pluggy._hooks import HookImpl


hookspec = HookspecMarker("example")
hookimpl = HookimplMarker("example")


class Record:
    """Everything one ``before``/``after`` callback observed for one call."""

    def __init__(
        self,
        tag: str,
        phase: str,
        hook_name: str,
        hook_impls: Sequence[HookImpl],
        kwargs: Mapping[str, object],
        outcome: Result[Any] | None = None,
    ) -> None:
        self.tag = tag
        self.phase = phase
        self.hook_name = hook_name
        self.hook_impls = list(hook_impls)
        self.kwargs = dict(kwargs)
        self.outcome = outcome

    def __repr__(self) -> str:  # pragma: no cover - debugging aid only
        return f"Record({self.tag!r}, {self.phase!r}, {self.hook_name!r})"


def make_monitor(tag: str, events: list[Record]) -> tuple[Any, Any]:
    """Build a ``(before, after)`` pair logging into ``events``."""

    def before(
        hook_name: str,
        hook_impls: Sequence[HookImpl],
        kwargs: Mapping[str, object],
    ) -> None:
        events.append(Record(tag, "before", hook_name, hook_impls, kwargs))

    def after(
        outcome: Result[Any],
        hook_name: str,
        hook_impls: Sequence[HookImpl],
        kwargs: Mapping[str, object],
    ) -> None:
        events.append(Record(tag, "after", hook_name, hook_impls, kwargs, outcome))

    return before, after


def phases(events: Sequence[Record], tag: str, hook_name: str) -> list[str]:
    """The ``(phase, hook)`` pairs a monitor observed, in order."""
    return [
        f"{event.phase}:{event.hook_name}"
        for event in events
        if event.tag == tag and event.hook_name == hook_name
    ]


def _after_records(events: Sequence[Record]) -> list[Record]:
    return [event for event in events if event.phase == "after"]


def test_single_monitor_contract(pm: PluginManager) -> None:
    """One monitor keeps the historical result, args and after/exception deal."""

    class Hooks:
        @hookspec
        def hello(self, arg: int) -> int:
            raise NotImplementedError()

    class Plugin:
        @hookimpl
        def hello(self, arg: int) -> int:
            return arg + 1

    pm.add_hookspecs(Hooks)
    pm.register(Plugin())

    events: list[Record] = []
    before, after = make_monitor("M", events)
    undo = pm.add_hookcall_monitoring(before, after)

    result = pm.hook.hello(arg=41)
    assert result == [42]

    assert len(events) == 2
    before_record, after_record = events
    assert before_record.tag == "M"
    assert before_record.phase == "before"
    assert before_record.hook_name == "hello"
    assert before_record.kwargs == {"arg": 41}
    assert len(before_record.hook_impls) == 1
    # after receives the same call coordinates as before ...
    assert after_record.hook_name == before_record.hook_name
    assert after_record.kwargs == before_record.kwargs
    assert after_record.hook_impls == before_record.hook_impls
    # ... plus the overall result, readable through the Result object.
    assert after_record.outcome is not None
    assert after_record.outcome.exception is None
    assert after_record.outcome.get_result() == [42]

    undo()
    events.clear()
    assert pm.hook.hello(arg=1) == [2]
    assert events == []


def test_single_monitor_sees_hook_exception(pm: PluginManager) -> None:
    class Hooks:
        @hookspec
        def boom(self) -> None:
            raise NotImplementedError()

    class Plugin:
        @hookimpl
        def boom(self) -> None:
            raise ValueError("kaboom")

    pm.add_hookspecs(Hooks)
    pm.register(Plugin())

    events: list[Record] = []
    undo = pm.add_hookcall_monitoring(*make_monitor("M", events))
    try:
        with pytest.raises(ValueError, match="kaboom"):
            pm.hook.boom()
    finally:
        undo()

    assert [event.phase for event in events] == ["before", "after"]
    after_record = events[1]
    assert after_record.outcome is not None
    assert isinstance(after_record.outcome.exception, ValueError)
    # The exception is still delivered to the caller afterwards.
    with pytest.raises(ValueError, match="kaboom"):
        after_record.outcome.get_result()


def test_undo_is_idempotent_and_cannot_resurrect(pm: PluginManager) -> None:
    class Hooks:
        @hookspec
        def hello(self, arg: int) -> int:
            raise NotImplementedError()

    class Plugin:
        @hookimpl
        def hello(self, arg: int) -> int:
            return arg

    pm.add_hookspecs(Hooks)
    pm.register(Plugin())

    events: list[Record] = []
    undo = pm.add_hookcall_monitoring(*make_monitor("M", events))

    pm.hook.hello(arg=1)
    assert len(events) == 2

    undo()
    undo()  # repeating the undo changes nothing
    undo()

    events.clear()
    pm.hook.hello(arg=2)
    assert events == []


def test_unordered_undo_keeps_surviving_monitors(pm: PluginManager) -> None:
    """Undoing the first-installed monitor first must not drop the other one."""

    class Hooks:
        @hookspec
        def hello(self, arg: int) -> int:
            raise NotImplementedError()

    class Plugin:
        @hookimpl
        def hello(self, arg: int) -> int:
            return arg

    pm.add_hookspecs(Hooks)
    pm.register(Plugin())

    events: list[Record] = []
    undo_a = pm.add_hookcall_monitoring(*make_monitor("A", events))
    undo_b = pm.add_hookcall_monitoring(*make_monitor("B", events))

    # Out-of-order removal: A was installed first but is removed first.
    undo_a()

    events.clear()
    pm.hook.hello(arg=1)
    assert phases(events, "A", "hello") == []
    assert phases(events, "B", "hello") == ["before:hello", "after:hello"]

    # A's stale handle cannot bring A back or disturb B.
    undo_a()
    events.clear()
    pm.hook.hello(arg=2)
    assert phases(events, "A", "hello") == []
    assert phases(events, "B", "hello") == ["before:hello", "after:hello"]

    undo_b()
    events.clear()
    pm.hook.hello(arg=3)
    assert events == []


def test_two_monitors_nesting_order_matches_wrappers(pm: PluginManager) -> None:
    """With A then B installed, B wraps A: B-before, A-before, A-after, B-after."""

    class Hooks:
        @hookspec
        def hello(self, arg: int) -> int:
            raise NotImplementedError()

    class Plugin:
        @hookimpl
        def hello(self, arg: int) -> int:
            return arg

    pm.add_hookspecs(Hooks)
    pm.register(Plugin())

    events: list[Record] = []
    pm.add_hookcall_monitoring(*make_monitor("A", events))
    pm.add_hookcall_monitoring(*make_monitor("B", events))

    pm.hook.hello(arg=1)

    order = [(event.tag, event.phase) for event in events]
    assert order == [
        ("B", "before"),
        ("A", "before"),
        ("A", "after"),
        ("B", "after"),
    ]
    # Both afters share one outcome object describing the same overall result.
    afters = _after_records(events)
    assert afters[0].outcome is afters[1].outcome
    assert afters[0].outcome is not None
    assert afters[0].outcome.get_result() == [1]


def test_undo_during_call_pairs_before_after_and_scopes_nested_call(
    pm: PluginManager,
) -> None:
    """B's before undoes A; a nested call then runs with B only.

    The outer call entered both monitors, so both get an ``after`` for the
    same outer result.  The nested call only starts after A was undone and
    therefore observes B alone, and B's own event sequence shows which call
    each observation belongs to.
    """

    class Hooks:
        @hookspec
        def outer(self, arg: int) -> int:
            raise NotImplementedError()

        @hookspec
        def inner(self, arg: int) -> int:
            raise NotImplementedError()

    class Impl:
        @hookimpl
        def outer(self, arg: int) -> int:
            # Re-enter the hook machinery from an ordinary implementation.
            inner_result = pm.hook.inner(arg=arg + 1)
            return arg * 10 + cast(int, inner_result[0])

        @hookimpl
        def inner(self, arg: int) -> int:
            return arg + 100

    pm.add_hookspecs(Hooks)
    pm.register(Impl())

    events: list[Record] = []
    undo_a = pm.add_hookcall_monitoring(*make_monitor("A", events))

    def b_before(
        hook_name: str,
        hook_impls: Sequence[HookImpl],
        kwargs: Mapping[str, object],
    ) -> None:
        events.append(Record("B", "before", hook_name, hook_impls, kwargs))
        # Undo A from inside a monitored call. A already received its outer
        # ``before`` and must still receive its matching outer ``after``.
        if hook_name == "outer":
            undo_a()

    def b_after(
        outcome: Result[Any],
        hook_name: str,
        hook_impls: Sequence[HookImpl],
        kwargs: Mapping[str, object],
    ) -> None:
        events.append(Record("B", "after", hook_name, hook_impls, kwargs, outcome))

    undo_b = pm.add_hookcall_monitoring(b_before, b_after)

    result = pm.hook.outer(arg=1)
    # inner(2) -> 102; outer -> 1 * 10 + 102
    assert result == [112]

    # --- The outer call: both monitors entered, both leave in pairs. ---
    assert phases(events, "A", "outer") == ["before:outer", "after:outer"]
    assert phases(events, "B", "outer") == ["before:outer", "after:outer"]

    outer_afters = [
        event for event in _after_records(events) if event.hook_name == "outer"
    ]
    assert {event.tag for event in outer_afters} == {"A", "B"}
    # Same outcome object, hence the same result, handed to every monitor.
    assert outer_afters[0].outcome is outer_afters[1].outcome
    assert outer_afters[0].outcome is not None
    assert outer_afters[0].outcome.get_result() == [112]

    # --- A was gone before the nested call began: B observes it alone. ---
    assert phases(events, "A", "inner") == []
    assert phases(events, "B", "inner") == ["before:inner", "after:inner"]

    # B's interleaved sequence proves which observations belong to which call.
    assert [(event.phase, event.hook_name) for event in events if event.tag == "B"] == [
        ("before", "outer"),
        ("before", "inner"),
        ("after", "inner"),
        ("after", "outer"),
    ]

    # The nested call's kwargs are its own, not the outer call's.
    inner_before = next(
        event
        for event in events
        if event.tag == "B" and event.phase == "before" and event.hook_name == "inner"
    )
    assert inner_before.kwargs == {"arg": 2}

    undo_b()
    events.clear()
    pm.hook.outer(arg=3)
    assert events == []


def test_stale_undo_handle_does_not_override_current_chain(
    pm: PluginManager,
) -> None:
    """After B is undone externally and C installed, A/B handles stay inert."""

    class Hooks:
        @hookspec
        def hello(self, arg: int) -> int:
            raise NotImplementedError()

    class Plugin:
        @hookimpl
        def hello(self, arg: int) -> int:
            return arg

    pm.add_hookspecs(Hooks)
    pm.register(Plugin())

    events: list[Record] = []
    undo_a = pm.add_hookcall_monitoring(*make_monitor("A", events))
    undo_b = pm.add_hookcall_monitoring(*make_monitor("B", events))

    undo_a()
    undo_b()  # both old monitors gone, externally

    undo_c = pm.add_hookcall_monitoring(*make_monitor("C", events))

    # Replaying the old handles must not alter the current (C-only) chain.
    undo_a()
    undo_b()
    undo_a()

    events.clear()
    pm.hook.hello(arg=7)
    assert phases(events, "A", "hello") == []
    assert phases(events, "B", "hello") == []
    assert phases(events, "C", "hello") == ["before:hello", "after:hello"]

    # Repeating C's own undo after removal is harmless too.
    undo_c()
    undo_c()
    events.clear()
    pm.hook.hello(arg=8)
    assert events == []


def test_reentrant_exception_is_scoped_to_each_call_monitors(
    pm: PluginManager,
) -> None:
    """Undo + reentrancy + failure: each call is judged by its own monitors.

    The nested call raises; only B is alive for it, so B gets the nested
    ``after`` carrying that exception while A never sees the inner call.  The
    outer implementation reads the nested failure and turns it into a normal
    outer result, which both outer monitors (A and B) observe as success.
    """

    class Hooks:
        @hookspec
        def outer(self) -> str:
            raise NotImplementedError()

        @hookspec
        def inner(self) -> str:
            raise NotImplementedError()

    class Impl:
        @hookimpl
        def outer(self) -> str:
            try:
                pm.hook.inner()
            except RuntimeError as exc:
                # The upper layer can read the lower call's failure normally.
                return f"handled: {exc}"
            raise AssertionError("inner call was expected to fail")

        @hookimpl
        def inner(self) -> str:
            raise RuntimeError("inner failure")

    pm.add_hookspecs(Hooks)
    pm.register(Impl())

    events: list[Record] = []
    undo_a = pm.add_hookcall_monitoring(*make_monitor("A", events))

    def b_before(
        hook_name: str,
        hook_impls: Sequence[HookImpl],
        kwargs: Mapping[str, object],
    ) -> None:
        events.append(Record("B", "before", hook_name, hook_impls, kwargs))
        if hook_name == "outer":
            undo_a()

    def b_after(
        outcome: Result[Any],
        hook_name: str,
        hook_impls: Sequence[HookImpl],
        kwargs: Mapping[str, object],
    ) -> None:
        events.append(Record("B", "after", hook_name, hook_impls, kwargs, outcome))

    undo_b = pm.add_hookcall_monitoring(b_before, b_after)

    # The outer call returns normally even though the nested one raised.
    assert pm.hook.outer() == ["handled: inner failure"]

    # A entered only the outer call, and sees it as a successful call.
    assert phases(events, "A", "outer") == ["before:outer", "after:outer"]
    assert phases(events, "A", "inner") == []
    a_outer_after = next(
        event for event in events if event.tag == "A" and event.phase == "after"
    )
    assert a_outer_after.outcome is not None
    assert a_outer_after.outcome.exception is None
    assert a_outer_after.outcome.get_result() == ["handled: inner failure"]

    # B spans both calls; the inner outcome carries the exception, paired with
    # its own inner before.
    b_events = [event for event in events if event.tag == "B"]
    assert [(event.phase, event.hook_name) for event in b_events] == [
        ("before", "outer"),
        ("before", "inner"),
        ("after", "inner"),
        ("after", "outer"),
    ]
    inner_after = b_events[2]
    assert inner_after.hook_name == "inner"
    assert inner_after.outcome is not None
    assert isinstance(inner_after.outcome.exception, RuntimeError)
    with pytest.raises(RuntimeError, match="inner failure"):
        inner_after.outcome.get_result()

    outer_after = b_events[3]
    assert outer_after.outcome is a_outer_after.outcome
    assert outer_after.outcome.exception is None

    undo_b()


def test_propagating_exception_still_pairs_every_entered_monitor(
    pm: PluginManager,
) -> None:
    """When the hook itself raises, every entered monitor gets that exception."""

    class Hooks:
        @hookspec
        def boom(self) -> None:
            raise NotImplementedError()

    class Plugin:
        @hookimpl
        def boom(self) -> None:
            raise LookupError("missing")

    pm.add_hookspecs(Hooks)
    pm.register(Plugin())

    events: list[Record] = []
    pm.add_hookcall_monitoring(*make_monitor("A", events))
    pm.add_hookcall_monitoring(*make_monitor("B", events))

    with pytest.raises(LookupError, match="missing"):
        pm.hook.boom()

    assert [(event.tag, event.phase) for event in events] == [
        ("B", "before"),
        ("A", "before"),
        ("A", "after"),
        ("B", "after"),
    ]
    afters = _after_records(events)
    assert afters[0].outcome is afters[1].outcome
    assert afters[0].outcome is not None
    assert isinstance(afters[0].outcome.exception, LookupError)


def test_monitor_removed_inside_call_finishes_that_call(pm: PluginManager) -> None:
    """The monitor doing the undo still completes the call it is inside."""

    class Hooks:
        @hookspec
        def hello(self, arg: int) -> int:
            raise NotImplementedError()

    class Plugin:
        @hookimpl
        def hello(self, arg: int) -> int:
            return arg + 1

    pm.add_hookspecs(Hooks)
    pm.register(Plugin())

    events: list[Record] = []
    # B undoes *itself* during its before; it must still run its after once.
    undo_b_holder: list[Any] = []

    def b_before(
        hook_name: str,
        hook_impls: Sequence[HookImpl],
        kwargs: Mapping[str, object],
    ) -> None:
        events.append(Record("B", "before", hook_name, hook_impls, kwargs))
        undo_b_holder[0]()

    def b_after(
        outcome: Result[Any],
        hook_name: str,
        hook_impls: Sequence[HookImpl],
        kwargs: Mapping[str, object],
    ) -> None:
        events.append(Record("B", "after", hook_name, hook_impls, kwargs, outcome))

    pm.add_hookcall_monitoring(*make_monitor("A", events))
    undo_b = pm.add_hookcall_monitoring(b_before, b_after)
    undo_b_holder.append(undo_b)

    assert pm.hook.hello(arg=1) == [2]

    # Both monitors entered this call; B self-removed but still pairs once.
    assert phases(events, "A", "hello") == ["before:hello", "after:hello"]
    assert phases(events, "B", "hello") == ["before:hello", "after:hello"]

    # On the next call B is genuinely gone while A remains.
    events.clear()
    pm.hook.hello(arg=2)
    assert phases(events, "B", "hello") == []
    assert phases(events, "A", "hello") == ["before:hello", "after:hello"]
