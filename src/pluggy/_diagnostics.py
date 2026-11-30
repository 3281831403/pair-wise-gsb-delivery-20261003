"""
Opt-in recording of what a hook call does, step by step.

Journaling is enabled per :class:`~pluggy.PluginManager` through
:meth:`~pluggy.PluginManager.enable_diagnostics`.  It reports the individual
steps of a hook call -- implementations run, implementations a first-result
short circuit skipped, wrappers entered and left, and the result finally
handed to the caller -- correlated by call.

Recording neither reorders nor adds calls: implementations skipped by a short
circuit are reported without being invoked.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final
from typing import final
from typing import Literal
from typing import TYPE_CHECKING
from typing import TypeAlias

from ._tracing import _safe_repr


if TYPE_CHECKING:
    from ._caller import _HookExec
    from ._impl import HookImpl


#: The kinds of step :class:`HookCallEvent` reports:
#:
#: - ``"call_start"``: a hook call begins.
#: - ``"impl"``: a non-wrapper implementation was invoked and returned or
#:   raised.
#: - ``"skipped"``: a non-wrapper implementation a :ref:`first result
#:   <firstresult>` short circuit left out was not invoked.
#: - ``"wrapper_enter"``: a :ref:`wrapper <hookwrappers>` (old- or new-style)
#:   ran up to its ``yield``.
#: - ``"wrapper_exit"``: a wrapper resumed after its ``yield`` and returned or
#:   raised.
#: - ``"call_end"``: the call ends and hands a result or an exception to the
#:   caller, after all wrappers have left.
HookCallEventKind: TypeAlias = Literal[
    "call_start",
    "impl",
    "skipped",
    "wrapper_enter",
    "wrapper_exit",
    "call_end",
]

_Receiver: TypeAlias = Callable[["HookCallEvent"], object]


@final
class HookCallEvent:
    """One step in the execution of a hook call.

    Events are passed, in the order the steps happen, to the receiver given to
    :meth:`PluginManager.enable_diagnostics`.  A call made while another
    recorded call runs -- by a wrapper, say -- reports its own events with an
    own :attr:`call_id`, interleaved with those of the call it was made from,
    which :attr:`parent_call_id` names.

    :param kind:
        What happened, one of the :data:`HookCallEventKind` values.

        ``"call_start"``
            The call begins; no implementation has run yet.
        ``"impl"``
            A non-wrapper implementation returned, or raised.
        ``"skipped"``
            A non-wrapper implementation was left out by a first-result short
            circuit; it was not invoked.
        ``"wrapper_enter"``
            A wrapper ran up to its ``yield``.
        ``"wrapper_exit"``
            A wrapper resumed after its ``yield``.
        ``"call_end"``
            The call is over: :attr:`value` is what the caller receives, or
            :attr:`exception` is what it is raised with.
    """

    __slots__ = (
        "call_id",
        "exception",
        "hook_name",
        "kind",
        "parent_call_id",
        "plugin_name",
        "received",
        "received_exception",
        "selected",
        "sequence",
        "value",
    )

    def __init__(
        self,
        *,
        call_id: int,
        parent_call_id: int | None,
        sequence: int,
        kind: HookCallEventKind,
        hook_name: str,
        plugin_name: str | None = None,
        value: object = None,
        exception: BaseException | None = None,
        received: object = None,
        received_exception: BaseException | None = None,
        selected: bool = False,
    ) -> None:
        #: Position of the step in the session, across all calls, so that the
        #: events of a nested call can be placed among those of its caller.
        self.sequence: Final = sequence
        #: Identifies the call the step belongs to.  All steps of one call
        #: share it; a call started from a wrapper has a different one.
        self.call_id: Final = call_id
        #: The ``call_id`` of the call this one was made from, or ``None``
        #: when the program itself made the call.
        self.parent_call_id: Final = parent_call_id
        #: What happened, see :data:`HookCallEventKind`.
        self.kind: Final = kind
        #: Name of the hook that is being called.
        self.hook_name: Final = hook_name
        #: The plugin whose implementation the step is about, or ``None`` for
        #: ``"call_start"`` and ``"call_end"``.
        self.plugin_name: Final = plugin_name
        #: The value of the step: what an implementation or a wrapper returned
        #: (``None`` if it raised), or what the call hands to its caller.
        self.value: Final = value
        #: The exception the step raised, if it raised: for ``"impl"`` the one
        #: the implementation raised, whether or not a wrapper later recovered
        #: from it; for ``"wrapper_exit"`` the one that left the wrapper; for
        #: ``"call_end"`` the one the caller is raised with.
        self.exception: Final = exception
        #: For ``"wrapper_exit"``, the result the wrapper resumed with, i.e.
        #: what the inner implementations and wrappers produced.  ``None`` if
        #: the wrapper resumed with an exception instead.
        self.received: Final = received
        #: For ``"wrapper_exit"``, the exception the wrapper resumed with, if
        #: any.
        self.received_exception: Final = received_exception
        #: For ``"impl"``, whether this result was the one a :ref:`first result
        #: <firstresult>` short circuit stopped at, becoming the call's result
        #: before the wrappers had their say.
        self.selected: Final = selected

    def __repr__(self) -> str:
        details = [f"kind={self.kind!r}", f"call_id={self.call_id}"]
        if self.parent_call_id is not None:
            details.append(f"parent_call_id={self.parent_call_id}")
        details.append(f"hook_name={self.hook_name!r}")
        if self.plugin_name is not None:
            details.append(f"plugin_name={self.plugin_name!r}")
        if self.selected:
            details.append("selected=True")
        if self.kind == "wrapper_exit":
            # What the wrapper resumed with, then what it produced: the two
            # only differ if the wrapper changed the outcome.
            if self.received_exception is not None:
                details.append(
                    f"received_exception={_safe_repr(self.received_exception)}"
                )
            else:
                details.append(f"received={_safe_repr(self.received)}")
        if self.exception is not None:
            details.append(f"exception={_safe_repr(self.exception)}")
        elif self.kind not in ("call_start", "skipped", "wrapper_enter"):
            # Those three never carry a value of their own.
            details.append(f"value={_safe_repr(self.value)}")
        return f"<HookCallEvent {' '.join(details)}>"


@final
class _HookCall:
    """The events of a single hook call, emitted through its session."""

    __slots__ = ("_session", "call_id", "hook_name", "parent_call_id")

    def __init__(
        self,
        session: HookDiagnostics,
        call_id: int,
        parent_call_id: int | None,
        hook_name: str,
    ) -> None:
        self._session = session
        self.call_id = call_id
        self.parent_call_id = parent_call_id
        self.hook_name = hook_name

    def impl_returned(
        self, hook_impl: HookImpl, value: object, *, selected: bool
    ) -> None:
        self._session._emit(self, "impl", hook_impl, value=value, selected=selected)

    def impl_raised(self, hook_impl: HookImpl, exception: BaseException) -> None:
        self._session._emit(self, "impl", hook_impl, exception=exception)

    def impl_skipped(self, hook_impl: HookImpl) -> None:
        self._session._emit(self, "skipped", hook_impl)

    def wrapper_entered(self, hook_impl: HookImpl) -> None:
        self._session._emit(self, "wrapper_enter", hook_impl)

    def wrapper_exited(
        self,
        hook_impl: HookImpl,
        *,
        received: object,
        received_exception: BaseException | None,
        value: object,
        exception: BaseException | None,
    ) -> None:
        self._session._emit(
            self,
            "wrapper_exit",
            hook_impl,
            value=value,
            exception=exception,
            received=received,
            received_exception=received_exception,
        )

    def call_finished(self, value: object, exception: BaseException | None) -> None:
        self._session._emit(self, "call_end", None, value=value, exception=exception)


# The call currently executing in this context, if its call is recorded.
_current_call: ContextVar[_HookCall | None] = ContextVar(
    "pluggy_current_hook_call", default=None
)

# How many receivers are enabled, so that the disabled path pays for a global
# read rather than the context lookup.
_enabled = 0


def recording_elsewhere() -> bool:
    """Whether a recorded call is in progress in this context.

    A manager which is not recording uses this to notice that it was called
    from a recorded call -- by a plugin, say -- and to keep its own call out of
    that recording, which it does not belong to.
    """
    return _enabled > 0 and _current_call.get() is not None


@contextmanager
def not_recorded() -> Iterator[None]:
    """Keep the calls made in this block out of the recording in progress."""
    token = _current_call.set(None)
    try:
        yield
    finally:
        _current_call.reset(token)


@final
class HookDiagnostics:
    """Records the execution of hook calls, see
    :meth:`PluginManager.enable_diagnostics`."""

    __slots__ = ("_next_call_id", "_receivers", "_sequence")

    def __init__(self) -> None:
        self._receivers: list[_Receiver] = []
        self._next_call_id = 0
        self._sequence = 0

    def add_receiver(self, receiver: _Receiver) -> None:
        global _enabled
        self._receivers.append(receiver)
        _enabled += 1

    def remove_receiver(self, receiver: _Receiver) -> None:
        global _enabled
        self._receivers.remove(receiver)
        _enabled -= 1

    @property
    def has_receivers(self) -> bool:
        return bool(self._receivers)

    def record(
        self,
        hookexec: _HookExec,
        hook_name: str,
        hook_impls: Sequence[HookImpl],
        caller_kwargs: Mapping[str, object],
        firstresult: bool,
    ) -> object | list[object]:
        """Run ``hookexec`` for a call, reporting the call's boundaries."""
        with self.hook_call(hook_name) as call:
            try:
                result = hookexec(hook_name, hook_impls, caller_kwargs, firstresult)
            except BaseException as exc:
                call.call_finished(None, exc)
                raise
            else:
                call.call_finished(result, None)
                return result

    @contextmanager
    def hook_call(self, hook_name: str) -> Iterator[_HookCall]:
        """Make a new call the current one, for the duration of the block."""
        parent = _current_call.get()
        parent_call_id = (
            parent.call_id if parent is not None and parent._session is self else None
        )
        call = _HookCall(self, self._next_call_id, parent_call_id, hook_name)
        self._next_call_id += 1
        call._session._emit(call, "call_start", None)
        token = _current_call.set(call)
        try:
            yield call
        finally:
            _current_call.reset(token)

    def _emit(
        self,
        call: _HookCall,
        kind: HookCallEventKind,
        hook_impl: HookImpl | None,
        *,
        value: object = None,
        exception: BaseException | None = None,
        received: object = None,
        received_exception: BaseException | None = None,
        selected: bool = False,
    ) -> None:
        event = HookCallEvent(
            call_id=call.call_id,
            parent_call_id=call.parent_call_id,
            sequence=self._sequence,
            kind=kind,
            hook_name=call.hook_name,
            plugin_name=None if hook_impl is None else hook_impl.plugin_name,
            value=value,
            exception=exception,
            received=received,
            received_exception=received_exception,
            selected=selected,
        )
        self._sequence += 1
        for receiver in tuple(self._receivers):
            receiver(event)
