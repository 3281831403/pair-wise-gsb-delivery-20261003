from collections.abc import Callable
from typing import Any

import pytest

from pluggy import HookCallEvent
from pluggy import HookimplMarker
from pluggy import HookspecMarker
from pluggy import PluginManager
from pluggy._callers import _multicall
from pluggy._diagnostics import HookDiagnostics
from pluggy._impl import HookImpl


hookspec = HookspecMarker("example")
hookimpl = HookimplMarker("example")


class Scenario:
    """Three plain implementations and two wrappers, as described."""

    def __init__(self, pm: PluginManager) -> None:
        self.pm = pm
        self.log: list[Any] = []

        class Spec:
            @hookspec(firstresult=True)
            def run(self, mode: str) -> object:
                "The hook under diagnosis."

            @hookspec(firstresult=True)
            def other(self) -> object:
                "Called by the outer wrapper while it leaves."

        pm.add_hookspecs(Spec)

        log = self.log

        class Nine:
            @hookimpl
            def run(self, mode: str) -> object:
                log.append("nine")
                return 9

        class Five:
            @hookimpl
            def run(self, mode: str) -> object:
                log.append("five")
                return 5

        class NoneResult:
            @hookimpl
            def run(self, mode: str) -> object:
                log.append("none")
                return None

        class Inner:
            @hookimpl(wrapper=True)
            def run(self, mode: str) -> Any:
                log.append("inner<")
                value = yield
                log.append("inner>")
                return 10 if value == 5 else value

        class Outer:
            @hookimpl(wrapper=True)
            def run(self, mode: str) -> Any:
                log.append("outer<")
                value = yield
                if mode == "nest":
                    log.append(("outer calls other", pm.hook.other()))
                log.append("outer>")
                return value

        class Other:
            @hookimpl
            def other(self) -> object:
                log.append("other")
                return "OTHER"

        # Called in the reverse of this order, so the call meets None first,
        # then 5, and 9 is never reached.
        pm.register(Nine(), name="nine")
        pm.register(Five(), name="five")
        pm.register(NoneResult(), name="none")
        pm.register(Inner(), name="inner")
        pm.register(Outer(), name="outer")
        pm.register(Other(), name="other")

    def add_outermost_wrapper(self, wrapper: Callable[[str], Any]) -> None:
        """Register a wrapper that runs before all the others."""
        pm = self.pm

        class Wrapper:
            @hookimpl(wrapper=True)
            def run(self, mode: str) -> Any:
                # Not a generator of its own: the given function is one.
                return (yield from wrapper(mode))

        pm.register(Wrapper(), name="wrapper")

    def add_failing_implementation(self, error: BaseException) -> None:
        """Register a plain implementation that raises ``error``.

        Registered last, so it is called first: the exception reaches the
        wrappers before any implementation has produced a result.
        """
        log = self.log

        class Failing:
            @hookimpl
            def run(self, mode: str) -> object:
                log.append("failing")
                raise error

        self.pm.register(Failing(), name="failing")

    def run(self, mode: str = "plain") -> object:
        return self.pm.hook.run(mode=mode)

    def record(self) -> tuple[list[HookCallEvent], Callable[[], None]]:
        events: list[HookCallEvent] = []
        return events, self.pm.enable_diagnostics(events.append)


def _by_kind(events: list[HookCallEvent]) -> list[tuple[str, str | None]]:
    return [(event.kind, event.plugin_name) for event in events]


def _call_id_of(events: list[HookCallEvent], hook_name: str) -> int:
    return next(
        event.call_id
        for event in events
        if event.kind == "call_start" and event.hook_name == hook_name
    )


def test_firstresult_trace(pm: PluginManager) -> None:
    """A short circuit and the wrappers around it are told apart."""
    scenario = Scenario(pm)
    events, undo = scenario.record()
    try:
        result = scenario.run(mode="nest")
    finally:
        undo()

    assert result == 10
    # 9 was skipped without being called, so its plugin never logged.
    assert scenario.log == [
        "outer<",
        "inner<",
        "none",
        "five",
        "inner>",
        "other",
        ("outer calls other", "OTHER"),
        "outer>",
    ]

    run_id = _call_id_of(events, "run")
    run = [event for event in events if event.call_id == run_id]
    assert _by_kind(run) == [
        ("call_start", None),
        ("wrapper_enter", "outer"),
        ("wrapper_enter", "inner"),
        ("impl", "none"),
        ("impl", "five"),
        ("skipped", "nine"),
        ("wrapper_exit", "inner"),
        ("wrapper_exit", "outer"),
        ("call_end", None),
    ]

    started, outer_in, inner_in, none, five, nine, inner_out, outer_out, ended = run
    assert started.hook_name == "run" and started.value is None
    assert (outer_in.kind, inner_in.kind) == ("wrapper_enter", "wrapper_enter")
    assert (none.value, five.value) == (None, 5)
    # 5 is the value the short circuit selected, replacing nothing before it.
    assert five.selected is True
    assert none.selected is False
    # A skipped implementation is reported, without being asked for a result.
    assert nine.value is None and nine.exception is None and not nine.selected
    # The inner wrapper resumed with 5 and returned 10; the outer resumed with
    # 10 and left it alone.
    assert (inner_out.received, inner_out.received_exception) == (5, None)
    assert (inner_out.value, inner_out.exception) == (10, None)
    assert (outer_out.received, outer_out.value) == (10, 10)
    assert (ended.value, ended.exception) == (10, None)
    # The steps are numbered across calls, in the order they happened.
    assert [event.sequence for event in events] == list(range(len(events)))


def test_nested_call_has_its_own_identity(pm: PluginManager) -> None:
    """A call made from a wrapper is a call of its own, not part of the outer."""
    scenario = Scenario(pm)
    events, undo = scenario.record()
    try:
        scenario.run(mode="nest")
    finally:
        undo()

    run_id = _call_id_of(events, "run")
    other_id = _call_id_of(events, "other")
    assert other_id != run_id

    other = [event for event in events if event.call_id == other_id]
    assert _by_kind(other) == [
        ("call_start", None),
        ("impl", "other"),
        ("call_end", None),
    ]
    # The nested call says which call it was made from, so that a receiver can
    # place it inside the outer one; the outer call has no parent.
    assert all(event.parent_call_id == run_id for event in other)
    assert all(
        event.parent_call_id is None for event in events if event.call_id == run_id
    )
    impl = other[1]
    assert (impl.plugin_name, impl.value, impl.selected) == ("other", "OTHER", True)
    assert (other[2].value, other[2].exception) == ("OTHER", None)

    # The nested call happened while the outer wrapper was leaving: its events
    # fall between the inner exit and the outer one.
    order = [(event.call_id, event.kind) for event in events]
    assert order.index((other_id, "call_start")) > order.index((run_id, "wrapper_exit"))
    assert order.index((other_id, "call_end")) < len(order) - 2


def test_firstresult_trace_without_diagnostics(pm: PluginManager) -> None:
    """Unrecorded, the same scenario gives the same result and order."""
    scenario = Scenario(pm)
    assert scenario.run(mode="nest") == 10
    assert scenario.log == [
        "outer<",
        "inner<",
        "none",
        "five",
        "inner>",
        "other",
        ("outer calls other", "OTHER"),
        "outer>",
    ]


def test_diagnostics_disabled_by_default(pm: PluginManager) -> None:
    class Spec:
        @hookspec
        def run(self) -> object:
            "Call the hook."

    class Plugin:
        @hookimpl
        def run(self) -> int:
            return 1

    pm.add_hookspecs(Spec)
    pm.register(Plugin())
    assert pm.hook.run() == [1]

    events: list[HookCallEvent] = []
    undo = pm.enable_diagnostics(events.append)
    try:
        assert pm.hook.run() == [1]
    finally:
        undo()
    assert _by_kind(events) == [
        ("call_start", None),
        ("impl", events[1].plugin_name),
        ("call_end", None),
    ]
    assert events[1].value == 1 and events[-1].value == [1]

    events.clear()
    assert pm.hook.run() == [1]
    assert events == []


def test_recovered_exception_trace(pm: PluginManager) -> None:
    """A wrapper recovering from an implementation's exception is attributed."""
    scenario = Scenario(pm)
    error = ValueError("implementation failed")
    seen: list[BaseException] = []

    def recover(mode: str) -> Any:
        scenario.log.append("recover<")
        try:
            value = yield
        except ValueError as exc:
            seen.append(exc)
            scenario.log.append("recover!")
            return "RECOVERED"
        scenario.log.append("recover>")
        return value

    scenario.add_failing_implementation(error)
    scenario.add_outermost_wrapper(recover)
    events, undo = scenario.record()
    try:
        result = scenario.run(mode="raise")
    finally:
        undo()

    assert result == "RECOVERED"
    assert seen == [error]
    # The failing implementation ran first and raised, so no other plain
    # implementation ran. The yield raised inside the two wrappers that let
    # the exception through, skipping their own post-yield lines.
    assert scenario.log == [
        "recover<",
        "outer<",
        "inner<",
        "failing",
        "recover!",
    ]

    assert _by_kind(events) == [
        ("call_start", None),
        ("wrapper_enter", "wrapper"),
        ("wrapper_enter", "outer"),
        ("wrapper_enter", "inner"),
        ("impl", "failing"),
        ("wrapper_exit", "inner"),
        ("wrapper_exit", "outer"),
        ("wrapper_exit", "wrapper"),
        ("call_end", None),
    ]
    raised = events[4]
    # The exception reported is the very object the implementation raised.
    assert raised.exception is error and raised.value is None
    assert not raised.selected

    inner_out, outer_out, recover_out, ended = events[-4:]
    # Unchanged in flight through the wrappers that let it pass...
    assert inner_out.received_exception is error and inner_out.exception is error
    assert outer_out.received_exception is error and outer_out.exception is error
    # ...then recovered by the outermost one.
    assert recover_out.received_exception is error
    assert recover_out.value == "RECOVERED" and recover_out.exception is None
    assert (ended.value, ended.exception) == ("RECOVERED", None)
    # One call, so one identity, for the whole trace.
    assert len({event.call_id for event in events}) == 1
    assert all(event.parent_call_id is None for event in events)


def test_recovered_exception_trace_without_diagnostics(pm: PluginManager) -> None:
    """Unrecorded, the same exception is recovered the same way."""
    scenario = Scenario(pm)
    error = ValueError("implementation failed")
    seen: list[BaseException] = []

    def recover(mode: str) -> Any:
        scenario.log.append("recover<")
        try:
            value = yield
        except ValueError as exc:
            seen.append(exc)
            scenario.log.append("recover!")
            return "RECOVERED"
        return value

    scenario.add_failing_implementation(error)
    scenario.add_outermost_wrapper(recover)
    assert scenario.run(mode="raise") == "RECOVERED"
    assert seen == [error]
    assert scenario.log == [
        "recover<",
        "outer<",
        "inner<",
        "failing",
        "recover!",
    ]


def test_exception_left_alone_reaches_the_caller(pm: PluginManager) -> None:
    """Without recovery the caller is raised with the original exception."""
    scenario = Scenario(pm)
    error = ValueError("implementation failed")
    scenario.add_failing_implementation(error)

    events, undo = scenario.record()
    try:
        with pytest.raises(ValueError) as excinfo:
            scenario.run(mode="raise")
    finally:
        undo()

    assert excinfo.value is error
    ended = events[-1]
    assert ended.kind == "call_end"
    assert ended.exception is error and ended.value is None
    # The wrappers report it on their way out, without a result of their own.
    exits = [event for event in events if event.kind == "wrapper_exit"]
    assert [event.plugin_name for event in exits] == ["inner", "outer"]
    assert all(event.received_exception is error for event in exits)
    assert all(event.exception is error and event.value is None for event in exits)


def test_recording_matches_unrecorded_sequence(pm: PluginManager) -> None:
    """Recording neither reorders nor adds calls, so both runs agree."""
    unrecorded = Scenario(PluginManager("example"))
    assert unrecorded.run(mode="nest") == 10

    recorded = Scenario(pm)
    events, undo = recorded.record()
    try:
        assert recorded.run(mode="nest") == 10
    finally:
        undo()

    assert events
    assert recorded.log == unrecorded.log


def test_skipped_implementation_is_not_called(pm: PluginManager) -> None:
    """The short circuit's leftovers are reported without being run."""
    calls: list[str] = []

    class Spec:
        @hookspec(firstresult=True)
        def run(self) -> object:
            "Call the hook."

    class First:
        @hookimpl
        def run(self) -> object:
            calls.append("first")
            return "value"

    class Second:
        @hookimpl
        def run(self) -> object:
            calls.append("second")
            return "other"

    pm.add_hookspecs(Spec)
    pm.register(Second(), name="second")
    pm.register(First(), name="first")

    events: list[HookCallEvent] = []
    undo = pm.enable_diagnostics(events.append)
    try:
        assert pm.hook.run() == "value"
    finally:
        undo()

    assert calls == ["first"]
    assert _by_kind(events) == [
        ("call_start", None),
        ("impl", "first"),
        ("skipped", "second"),
        ("call_end", None),
    ]
    assert events[1].selected is True
    assert events[2].value is None


def test_all_implementations_run_without_short_circuit(pm: PluginManager) -> None:
    """Without firstresult every implementation runs, and none is skipped."""

    class Spec:
        @hookspec
        def run(self) -> object:
            "Call the hook."

    class First:
        @hookimpl
        def run(self) -> object:
            return 1

    class Second:
        @hookimpl
        def run(self) -> object:
            return 2

    pm.add_hookspecs(Spec)
    pm.register(First(), name="first")
    pm.register(Second(), name="second")

    events: list[HookCallEvent] = []
    undo = pm.enable_diagnostics(events.append)
    try:
        assert pm.hook.run() == [2, 1]
    finally:
        undo()

    assert [kind for kind, _ in _by_kind(events)] == [
        "call_start",
        "impl",
        "impl",
        "call_end",
    ]
    assert [event.value for event in events[1:3]] == [2, 1]
    assert not any(event.selected for event in events)
    assert events[-1].value == [2, 1]


def test_firstresult_none_result_is_not_a_short_circuit(pm: PluginManager) -> None:
    """A None result does not stop the loop, so nothing after it is skipped."""

    class Spec:
        @hookspec(firstresult=True)
        def run(self) -> object:
            "Call the hook."

    class Nothing:
        @hookimpl
        def run(self) -> object:
            return None

    pm.add_hookspecs(Spec)
    pm.register(Nothing(), name="nothing")

    events: list[HookCallEvent] = []
    undo = pm.enable_diagnostics(events.append)
    try:
        assert pm.hook.run() is None
    finally:
        undo()

    assert [kind for kind, _ in _by_kind(events)] == [
        "call_start",
        "impl",
        "call_end",
    ]
    assert not events[1].selected
    assert events[-1].value is None


def test_old_style_hookwrapper_is_traced(pm: PluginManager) -> None:
    """Old-style wrappers report what they resumed with, and what they forced."""
    seen: list[object] = []

    class Spec:
        @hookspec(firstresult=True)
        def run(self) -> object:
            "Call the hook."

    class Plain:
        @hookimpl
        def run(self) -> object:
            return 5

    class Old:
        @hookimpl(hookwrapper=True)
        def run(self) -> Any:
            outcome = yield
            seen.append(outcome.get_result())
            outcome.force_result(7)

    pm.add_hookspecs(Spec)
    pm.register(Plain(), name="plain")
    pm.register(Old(), name="old")

    events: list[HookCallEvent] = []
    undo = pm.enable_diagnostics(events.append)
    try:
        assert pm.hook.run() == 7
    finally:
        undo()

    assert seen == [5]
    assert [kind for kind, _ in _by_kind(events)] == [
        "call_start",
        "wrapper_enter",
        "impl",
        "wrapper_exit",
        "call_end",
    ]
    exit_event = events[3]
    assert (exit_event.received, exit_event.value) == (5, 7)
    assert events[-1].value == 7


def test_undo_only_removes_its_own_receiver(pm: PluginManager) -> None:
    class Spec:
        @hookspec
        def run(self) -> object:
            "Call the hook."

    class Plugin:
        @hookimpl
        def run(self) -> object:
            return 1

    pm.add_hookspecs(Spec)
    pm.register(Plugin())

    first: list[HookCallEvent] = []
    second: list[HookCallEvent] = []
    undo_first = pm.enable_diagnostics(first.append)
    undo_second = pm.enable_diagnostics(second.append)
    try:
        pm.hook.run()
        assert len(first) == len(second) == 3

        first.clear()
        second.clear()
        undo_first()
        pm.hook.run()
        assert first == []
        assert len(second) == 3

        second.clear()
        undo_second()
        pm.hook.run()
        assert second == []
    finally:
        undo_first()
        undo_second()


def test_diagnostics_do_not_disturb_monitoring(pm: PluginManager) -> None:
    """The existing monitoring API keeps seeing the same calls, unchanged."""

    class Spec:
        @hookspec(firstresult=True)
        def run(self) -> object:
            "Call the hook."

    class Plugin:
        @hookimpl
        def run(self) -> object:
            return 1

    pm.add_hookspecs(Spec)
    pm.register(Plugin())

    monitored: list[tuple[str, object]] = []

    def before(hook_name, hook_impls, kwargs):
        monitored.append(("before", hook_name))

    def after(outcome, hook_name, hook_impls, kwargs):
        monitored.append(("after", outcome.get_result()))

    pm.add_hookcall_monitoring(before, after)
    events: list[HookCallEvent] = []
    undo = pm.enable_diagnostics(events.append)
    try:
        assert pm.hook.run() == 1
    finally:
        undo()

    assert monitored == [("before", "run"), ("after", 1)]
    assert _by_kind(events)[0] == ("call_start", None)
    assert _by_kind(events)[-1] == ("call_end", None)


def test_diagnostics_with_tracing(pm: PluginManager) -> None:
    """Both tracing and diagnostics may be on at once."""

    class Spec:
        @hookspec
        def run(self) -> object:
            "Call the hook."

    class Plugin:
        @hookimpl
        def run(self) -> object:
            return 1

    pm.add_hookspecs(Spec)
    pm.register(Plugin())

    traced: list[str] = []
    pm.trace.root.setwriter(traced.append)
    undo_tracing = pm.enable_tracing()
    events: list[HookCallEvent] = []
    undo = pm.enable_diagnostics(events.append)
    try:
        assert pm.hook.run() == [1]
    finally:
        undo()
        undo_tracing()

    assert len(traced) == 2
    assert events[-1].value == [1]


def _run_recorded(
    methods: list[Callable[..., object]],
    kwargs: dict[str, object],
    *,
    firstresult: bool = False,
) -> tuple[object, list[HookCallEvent]]:
    """Call ``_multicall`` directly while recording, as the manager does."""
    session = HookDiagnostics()
    events: list[HookCallEvent] = []
    session.add_receiver(events.append)
    hookimpls = [
        HookImpl(None, f"<{method.__name__}>", method, method.example_impl)  # type: ignore[attr-defined]
        for method in methods
    ]
    result = session.record(_multicall, "foo", hookimpls, kwargs, firstresult)
    return result, events


def _outcome(func: Callable[[], object]) -> object:
    try:
        return ("return", func())
    except BaseException as exc:
        return ("raise", type(exc), str(exc))


@pytest.mark.parametrize(
    "scenario",
    [
        "plain_results",
        "firstresult_short_circuit",
        "wrapper_changes_result",
        "hookwrapper_force_result",
        "wrapper_suppresses_exception",
        "wrapper_reraises",
        "exception_chaining",
        "stopiteration_passthrough",
        "second_yield",
        "did_not_yield",
    ],
)
def test_recording_preserves_behaviour(scenario: str) -> None:
    """Every shape of call behaves the same with and without recording.

    ``_multicall`` itself decides what a call does; recording must only
    observe it.
    """
    log: list[str] = []

    def plain_one(value: object) -> Callable[..., object]:
        def impl():
            log.append(f"plain{value}")
            return value

        return impl

    def raising(error: BaseException) -> Callable[..., object]:
        def impl():
            log.append("raising")
            raise error

        return impl

    def changing(multiplier: int) -> Callable[..., object]:
        def wrap():
            log.append("wrap<")
            value = yield
            log.append("wrap>")
            return value * multiplier

        return wrap

    def forcing(result: object) -> Callable[..., object]:
        def wrap():
            log.append("force<")
            outcome = yield
            log.append("force>")
            outcome.force_result(result)

        return wrap

    def suppressing(replacement: object) -> Callable[..., object]:
        def wrap():
            log.append("suppress<")
            try:
                yield
            except ValueError:
                log.append("suppress!")
                return replacement
            return None

        return wrap

    def reraising(error: BaseException) -> Callable[..., object]:
        def wrap():
            log.append("reraise<")
            try:
                yield
            except ValueError:
                log.append("reraise!")
                raise error

        return wrap

    def chaining() -> Callable[..., object]:
        def wrap():
            try:
                yield
            except ValueError as exc:
                raise KeyError("chained") from exc

        return wrap

    def passing_stopiteration() -> Callable[..., object]:
        def wrap():
            log.append("pass<")
            try:
                yield
            except StopIteration:
                log.append("pass!")
                raise

        return wrap

    def second_yield() -> Callable[..., object]:
        def wrap():
            yield
            yield

        return wrap

    def never_yields() -> Callable[..., object]:
        def wrap():
            if False:
                yield  # type: ignore[unreachable]

        return wrap

    error = ValueError("boom")
    methods: list[Callable[..., object]]
    firstresult = False
    if scenario == "plain_results":
        methods = [plain_one(1), plain_one(None), plain_one(2)]
    elif scenario == "firstresult_short_circuit":
        methods = [plain_one(None), plain_one(5), plain_one(9), changing(2)]
        firstresult = True
    elif scenario == "wrapper_changes_result":
        methods = [plain_one(5), changing(2), changing(3)]
    elif scenario == "hookwrapper_force_result":
        methods = [plain_one(5), forcing(7)]
        firstresult = True
    elif scenario == "wrapper_suppresses_exception":
        methods = [raising(error), suppressing(22), plain_one(1)]
    elif scenario == "wrapper_reraises":
        methods = [raising(error), reraising(KeyError("replacement"))]
    elif scenario == "exception_chaining":
        methods = [raising(error), chaining()]
    elif scenario == "stopiteration_passthrough":
        methods = [raising(StopIteration()), passing_stopiteration()]
    elif scenario == "second_yield":
        methods = [plain_one(1), second_yield()]
    else:
        assert scenario == "did_not_yield"
        methods = [never_yields()]

    def _hookimpls() -> list[HookImpl]:
        return [
            HookImpl(None, f"<{method.__name__}>", method, method.example_impl)  # type: ignore[attr-defined]
            for method in methods
        ]

    def call() -> object:
        log.clear()
        return _multicall("foo", _hookimpls(), {}, firstresult)

    def call_recorded() -> object:
        log.clear()
        result, events = _run_recorded(methods, {}, firstresult=firstresult)
        assert [event.kind for event in events][:1] == ["call_start"]
        assert [event.kind for event in events][-1:] == ["call_end"]
        assert len({event.call_id for event in events}) == 1
        return result

    unrecorded_outcome = _outcome(call)
    unrecorded_log = list(log)
    recorded_outcome = _outcome(call_recorded)
    assert recorded_outcome == unrecorded_outcome
    assert log == unrecorded_log


def test_call_through_another_manager_is_not_attributed(pm: PluginManager) -> None:
    """A manager without diagnostics does not leak calls into another one."""
    other_pm = PluginManager("example")
    log: list[object] = []

    class Spec:
        @hookspec
        def run(self) -> object:
            "Call the hook."

    class OtherPlugin:
        @hookimpl
        def run(self) -> object:
            return "other"

    other_pm.add_hookspecs(Spec)
    other_pm.register(OtherPlugin())

    class Plugin:
        @hookimpl
        def run(self) -> object:
            # Re-enters pluggy through a manager which records nothing.
            log.append(other_pm.hook.run())
            return "mine"

    pm.add_hookspecs(Spec)
    pm.register(Plugin(), name="plugin")

    events: list[HookCallEvent] = []
    undo = pm.enable_diagnostics(events.append)
    try:
        assert pm.hook.run() == ["mine"]
    finally:
        undo()

    assert log == [["other"]]
    assert _by_kind(events) == [
        ("call_start", None),
        ("impl", "plugin"),
        ("call_end", None),
    ]
    (call_id,) = {event.call_id for event in events}
    assert call_id == 0
    assert all(event.parent_call_id is None for event in events)
    assert events[-1].value == ["mine"]


def test_parent_ids_are_unique_per_call(pm: PluginManager) -> None:
    """Two calls in a row get fresh identities, not reused ones."""
    scenario = Scenario(pm)
    events, undo = scenario.record()
    try:
        scenario.run()
        first = max(event.call_id for event in events)
        scenario.run()
    finally:
        undo()

    assert max(event.call_id for event in events) == first + 1
    starts = [event for event in events if event.kind == "call_start"]
    assert [event.call_id for event in starts] == [0, 1]
    assert all(event.parent_call_id is None for event in starts)
