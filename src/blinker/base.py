from __future__ import annotations

import asyncio
import collections.abc as c
import sys
import typing as t
import weakref
from collections import defaultdict
from contextlib import contextmanager
from functools import cached_property
from inspect import iscoroutinefunction

from ._utilities import make_id
from ._utilities import make_ref
from ._utilities import Symbol

F = t.TypeVar("F", bound=c.Callable[..., t.Any])

ANY = Symbol("ANY")
"""Symbol for "any sender"."""

ANY_ID = 0

OUTCOME_PENDING = "pending"
"""Internal status for a receiver that has not settled yet."""

OUTCOME_SUCCESS = "success"
"""The receiver returned a value."""

OUTCOME_ERROR = "error"
"""The receiver raised an exception."""

OUTCOME_TIMEOUT = "timeout"
"""The receiver did not settle within its per-receiver deadline."""

OUTCOME_CANCELLED = "cancelled"
"""A receiver that had started was torn down by dispatch cancellation."""

OUTCOME_NOT_STARTED = "not_started"
"""A receiver was selected for the emission but never received a slot."""

_MISSING = object()

_EXTRA_TIMEOUT_ALIASES = (
    "per_call_timeout",
    "per_receiver_wait",
    "receiver_timeout",
    "wait_timeout",
)
_EXTRA_QUOTA_ALIASES = (
    "concurrency_limit",
    "max_parallel",
    "max_parallelism",
)
_EXTRA_TIMEOUT_FOR_ALIASES = ("deadline_for", "receiver_timeout_for")
_EXTRA_CANCEL_ALIASES = ("cancelled_event",)
_MODE_ALIASES = ("concurrent", "parallel", "concurrently")

_EXTRA_CONCURRENT_OPTION_NAMES = frozenset(
    _EXTRA_TIMEOUT_ALIASES
    + _EXTRA_QUOTA_ALIASES
    + _EXTRA_TIMEOUT_FOR_ALIASES
    + _EXTRA_CANCEL_ALIASES
)


def _coalesce_aliases(values: c.Iterable[tuple[str, t.Any]], label: str) -> t.Any:
    """Return the single non-``None`` value among configuration aliases."""
    chosen: t.Any = None
    chosen_name = ""

    for name, value in values:
        if value is None:
            continue

        if chosen is None:
            chosen = value
            chosen_name = name
        elif value != chosen:
            raise ValueError(
                f"{label} aliases disagree: {chosen_name}={chosen!r}, {name}={value!r}"
            )

    return chosen


def _pop_aliases(
    kwargs: dict[str, t.Any], names: c.Iterable[str]
) -> list[tuple[str, t.Any]]:
    """Remove and return optional alias values from receiver keyword args."""
    popped: list[tuple[str, t.Any]] = []

    for name in names:
        if name in kwargs:
            popped.append((name, kwargs.pop(name)))

    return popped


def _check_deadline(value: t.Any, label: str) -> float | None:
    if value is None:
        return None

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a non-negative number or None")

    seconds = float(value)

    if seconds < 0:
        raise ValueError(f"{label} must be a non-negative number or None")

    return seconds


def _validate_deadline_spec(value: t.Any, label: str) -> None:
    if value is None:
        return

    if callable(value):
        return

    if isinstance(value, c.Mapping):
        for item in value.values():
            _check_deadline(item, label)
    elif isinstance(value, c.Sequence) and not isinstance(value, (str, bytes)):
        for item in value:
            _check_deadline(item, label)
    else:
        _check_deadline(value, label)


def _mapping_deadline(
    mapping: c.Mapping[t.Any, t.Any], receiver: t.Any, index: int
) -> t.Any:
    try:
        if receiver in mapping:
            return mapping[receiver]
    except TypeError:
        pass

    try:
        receiver_id = make_id(receiver)

        if receiver_id in mapping:
            return mapping[receiver_id]
    except TypeError:
        pass

    if index in mapping:
        return mapping[index]

    return _MISSING


def _deadline_lookup(spec: t.Any, receiver: t.Any, index: int, label: str) -> t.Any:
    if spec is None:
        return None

    if isinstance(spec, c.Mapping):
        value = _mapping_deadline(spec, receiver, index)

        if value is _MISSING:
            return _MISSING

        return _check_deadline(value, label)

    if isinstance(spec, c.Sequence) and not isinstance(spec, (str, bytes)):
        if index >= len(spec):
            return _MISSING

        return _check_deadline(spec[index], label)

    return _check_deadline(spec, label)


def _item_deadline(
    timeout: t.Any,
    timeout_for: t.Any,
    receiver: t.Any,
    index: int,
) -> float | None:
    override: t.Any = _MISSING

    if timeout_for is not None:
        if callable(timeout_for):
            override = timeout_for(receiver)
        else:
            override = _deadline_lookup(timeout_for, receiver, index, "timeout_for")

    if override is _MISSING or override is None:
        base = _deadline_lookup(timeout, receiver, index, "timeout")

        if base is _MISSING:
            return None

        return base

    return _check_deadline(override, "timeout_for")


def _check_quota(value: t.Any, label: str) -> int | None:
    if value is None:
        return None

    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer or None")

    return value


class ReceiverOutcome(t.Generic[F]):
    """The settled outcome of one receiver in a concurrent emission.

    Each outcome is tied to the receiver object that was selected when the
    emission began. Results can finish in any order, but each one remains
    addressable by that exact receiver identity.

    :param receiver: The receiver callable matched for this emission.
    :param index: The receiver's position in the emission snapshot.
    """

    __slots__ = (
        "receiver",
        "index",
        "status",
        "value",
        "error",
        "started",
        "completion_index",
    )

    def __init__(
        self,
        receiver: F,
        index: int,
        status: str = OUTCOME_PENDING,
        *,
        value: t.Any = None,
        error: BaseException | None = None,
        started: bool = False,
    ) -> None:
        self.receiver = receiver
        self.index = index
        self.status = status
        self.value = value
        self.error = error
        self.started = started
        self.completion_index: int | None = None if status == OUTCOME_PENDING else 0

    @property
    def is_success(self) -> bool:
        """Whether the receiver returned successfully."""
        return self.status == OUTCOME_SUCCESS

    @property
    def is_error(self) -> bool:
        """Whether the receiver raised an exception."""
        return self.status == OUTCOME_ERROR

    @property
    def is_timeout(self) -> bool:
        """Whether the receiver's own deadline expired."""
        return self.status == OUTCOME_TIMEOUT

    @property
    def is_cancelled(self) -> bool:
        """Whether a started call was cancelled with the emission."""
        return self.status == OUTCOME_CANCELLED

    @property
    def is_not_started(self) -> bool:
        """Whether the receiver never reached an execution slot."""
        return self.status == OUTCOME_NOT_STARTED

    @property
    def is_settled(self) -> bool:
        """Whether this outcome has reached a terminal state."""
        return self.status != OUTCOME_PENDING

    @property
    def result(self) -> t.Any:
        """Alias for the return value."""
        return self.value

    @property
    def exception(self) -> BaseException | None:
        """Alias for the exception that ended the call."""
        return self.error

    @property
    def state(self) -> str:
        """Alias for :attr:`status`."""
        return self.status

    @property
    def ok(self) -> bool:
        """Alias for :attr:`is_success`."""
        return self.is_success

    def __repr__(self) -> str:
        return (
            f"<ReceiverOutcome receiver={self.receiver!r} index={self.index} "
            f"status={self.status!r}>"
        )


class DispatchReport:
    """Aggregate outcomes for one concurrent emission.

    A report is the boundary for a single :meth:`Signal.send_concurrent` call,
    or a ``send_async(..., concurrent=True)`` call. :attr:`outcomes` preserves
    emission order while each outcome records its own actual result. Use
    :meth:`by_receiver` or ``report[receiver]`` to correlate an outcome with
    the exact callable that was matched for this emission.

    Iterating yields :class:`ReceiverOutcome` objects. Integer indexing returns
    an outcome by emission position, and receiver indexing looks up by identity.
    """

    __slots__ = (
        "sender",
        "outcomes",
        "muted",
        "_completion_counter",
        "_cancel_triggered",
    )

    def __init__(
        self,
        sender: t.Any | None,
        outcomes: list[ReceiverOutcome[c.Callable[..., t.Any]]],
        *,
        muted: bool = False,
    ) -> None:
        self.sender = sender
        self.outcomes = outcomes
        self.muted = muted
        self._completion_counter = 0
        self._cancel_triggered = False

    def _complete(
        self,
        outcome: ReceiverOutcome[c.Callable[..., t.Any]],
        status: str,
        *,
        value: t.Any = None,
        error: BaseException | None = None,
    ) -> None:
        outcome.status = status
        outcome.value = value
        outcome.error = error
        outcome.completion_index = self._completion_counter
        self._completion_counter += 1

    def __len__(self) -> int:
        return len(self.outcomes)

    def __iter__(self) -> c.Iterator[ReceiverOutcome[c.Callable[..., t.Any]]]:
        return iter(self.outcomes)

    @t.overload
    def __getitem__(self, key: int) -> ReceiverOutcome[c.Callable[..., t.Any]]: ...

    @t.overload
    def __getitem__(
        self, key: c.Callable[..., t.Any]
    ) -> ReceiverOutcome[c.Callable[..., t.Any]]: ...

    def __getitem__(
        self, key: int | c.Callable[..., t.Any]
    ) -> ReceiverOutcome[c.Callable[..., t.Any]]:
        if isinstance(key, int):
            return self.outcomes[key]

        return self.by_receiver(key)

    def __contains__(self, receiver: object) -> bool:
        try:
            self.by_receiver(t.cast(c.Callable[..., t.Any], receiver))
        except (KeyError, TypeError):
            return False

        return True

    def by_receiver(
        self, receiver: c.Callable[..., t.Any]
    ) -> ReceiverOutcome[c.Callable[..., t.Any]]:
        """Return the outcome for ``receiver`` as matched at emission time.

        :raises KeyError: if the receiver was not part of this emission.
        """
        for outcome in self.outcomes:
            if outcome.receiver is receiver:
                return outcome

        receiver_id = make_id(receiver)

        for outcome in self.outcomes:
            if make_id(outcome.receiver) == receiver_id:
                return outcome

        raise KeyError(receiver)

    def get(
        self,
        receiver: c.Callable[..., t.Any],
        default: ReceiverOutcome[c.Callable[..., t.Any]] | None = None,
    ) -> ReceiverOutcome[c.Callable[..., t.Any]] | None:
        """Return the outcome for ``receiver``, or ``default``."""
        try:
            return self.by_receiver(receiver)
        except KeyError:
            return default

    @property
    def completion_order(
        self,
    ) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Outcomes in the order they actually settled."""
        return sorted(
            (
                outcome
                for outcome in self.outcomes
                if outcome.completion_index is not None
            ),
            key=lambda outcome: t.cast(int, outcome.completion_index),
        )

    @property
    def settled(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Outcomes for calls that actually ran and reached a terminal state."""
        return [
            outcome for outcome in self.completion_order if not outcome.is_not_started
        ]

    @property
    def completed(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """All terminal outcomes, including receivers that never started."""
        return self.completion_order

    @property
    def finalized(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Alias for :attr:`completed`."""
        return self.completion_order

    @property
    def pending(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Outcomes that have not reached a terminal state."""
        return [
            outcome for outcome in self.outcomes if outcome.status == OUTCOME_PENDING
        ]

    @property
    def all_settled(self) -> bool:
        """Whether every selected receiver reached a terminal outcome."""
        return not self.pending

    @property
    def successes(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Successful outcomes in emission order."""
        return [outcome for outcome in self.outcomes if outcome.is_success]

    @property
    def errors(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Error outcomes in emission order."""
        return [outcome for outcome in self.outcomes if outcome.is_error]

    @property
    def failures(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Alias for :attr:`errors`."""
        return self.errors

    @property
    def timeouts(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Timed-out outcomes in emission order."""
        return [outcome for outcome in self.outcomes if outcome.is_timeout]

    @property
    def timed_out(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Alias for :attr:`timeouts`."""
        return self.timeouts

    @property
    def cancelled(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Started calls cancelled with the emission."""
        return [outcome for outcome in self.outcomes if outcome.is_cancelled]

    @property
    def not_started(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Receivers selected for the emission that never got a slot."""
        return [outcome for outcome in self.outcomes if outcome.is_not_started]

    @property
    def unstarted(self) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Alias for :attr:`not_started`."""
        return self.not_started

    @property
    def not_started_receivers(self) -> list[c.Callable[..., t.Any]]:
        """Receivers that were selected but never started."""
        return [outcome.receiver for outcome in self.not_started]

    @property
    def cancelled_receivers(self) -> list[c.Callable[..., t.Any]]:
        """Receivers whose started calls were cancelled."""
        return [outcome.receiver for outcome in self.cancelled]

    @property
    def is_cancelled(self) -> bool:
        """Whether this emission was finalized due to cancellation."""
        return self._cancel_triggered or any(
            outcome.is_cancelled or outcome.is_not_started for outcome in self.outcomes
        )

    @property
    def was_cancelled(self) -> bool:
        """Whether cancellation was explicitly requested for this emission."""
        return self._cancel_triggered

    @property
    def results(self) -> list[tuple[c.Callable[..., t.Any], t.Any]]:
        """``(receiver, value)`` pairs for successes in emission order."""
        return [
            (outcome.receiver, outcome.value)
            for outcome in self.outcomes
            if outcome.is_success
        ]

    @property
    def values(self) -> list[t.Any]:
        """Values of successful receivers in emission order."""
        return [outcome.value for outcome in self.successes]

    @property
    def completed_results(self) -> list[tuple[c.Callable[..., t.Any], t.Any]]:
        """``(receiver, value)`` pairs for successes in completion order."""
        return [
            (outcome.receiver, outcome.value)
            for outcome in self.completion_order
            if outcome.is_success
        ]

    @property
    def completed_errors(
        self,
    ) -> list[ReceiverOutcome[c.Callable[..., t.Any]]]:
        """Error outcomes in completion order."""
        return [outcome for outcome in self.completion_order if outcome.is_error]

    def as_results(self) -> list[tuple[c.Callable[..., t.Any], t.Any]]:
        """Return ``(receiver, value_or_error)`` pairs in emission order."""
        results: list[tuple[c.Callable[..., t.Any], t.Any]] = []

        for outcome in self.outcomes:
            if outcome.is_success:
                results.append((outcome.receiver, outcome.value))
            elif outcome.error is not None:
                results.append((outcome.receiver, outcome.error))
            else:
                results.append((outcome.receiver, None))

        return results

    def __repr__(self) -> str:
        return f"<DispatchReport sender={self.sender!r} outcomes={len(self.outcomes)}>"


class Signal:
    """A notification emitter.

    :param doc: The docstring for the signal.
    """

    ANY = ANY
    """An alias for the :data:`~blinker.ANY` sender symbol."""

    set_class: type[set[t.Any]] = set
    """The set class to use for tracking connected receivers and senders.
    Python's ``set`` is unordered. If receivers must be dispatched in the order
    they were connected, an ordered set implementation can be used.

    .. versionadded:: 1.7
    """

    @cached_property
    def receiver_connected(self) -> Signal:
        """Emitted at the end of each :meth:`connect` call.

        The signal sender is the signal instance, and the :meth:`connect`
        arguments are passed through: ``receiver``, ``sender``, and ``weak``.

        .. versionadded:: 1.2
        """
        return Signal(doc="Emitted after a receiver connects.")

    @cached_property
    def receiver_disconnected(self) -> Signal:
        """Emitted at the end of each :meth:`disconnect` call.

        The sender is the signal instance, and the :meth:`disconnect` arguments
        are passed through: ``receiver`` and ``sender``.

        This signal is emitted **only** when :meth:`disconnect` is called
        explicitly. This signal cannot be emitted by an automatic disconnect
        when a weakly referenced receiver or sender goes out of scope, as the
        instance is no longer be available to be used as the sender for this
        signal.

        An alternative approach is available by subscribing to
        :attr:`receiver_connected` and setting up a custom weakref cleanup
        callback on weak receivers and senders.

        .. versionadded:: 1.2
        """
        return Signal(doc="Emitted after a receiver disconnects.")

    def __init__(self, doc: str | None = None) -> None:
        if doc:
            self.__doc__ = doc

        self.receivers: dict[
            t.Any, weakref.ref[c.Callable[..., t.Any]] | c.Callable[..., t.Any]
        ] = {}
        """The map of connected receivers. Useful to quickly check if any
        receivers are connected to the signal: ``if s.receivers:``. The
        structure and data is not part of the public API, but checking its
        boolean value is.
        """

        self.is_muted: bool = False
        self._by_receiver: dict[t.Any, set[t.Any]] = defaultdict(self.set_class)
        self._by_sender: dict[t.Any, set[t.Any]] = defaultdict(self.set_class)
        self._weak_senders: dict[t.Any, weakref.ref[t.Any]] = {}

    def connect(self, receiver: F, sender: t.Any = ANY, weak: bool = True) -> F:
        """Connect ``receiver`` to be called when the signal is sent by
        ``sender``.

        :param receiver: The callable to call when :meth:`send` is called with
            the given ``sender``, passing ``sender`` as a positional argument
            along with any extra keyword arguments.
        :param sender: Any object or :data:`ANY`. ``receiver`` will only be
            called when :meth:`send` is called with this sender. If ``ANY``, the
            receiver will be called for any sender. A receiver may be connected
            to multiple senders by calling :meth:`connect` multiple times.
        :param weak: Track the receiver with a :mod:`weakref`. The receiver will
            be automatically disconnected when it is garbage collected. When
            connecting a receiver defined within a function, set to ``False``,
            otherwise it will be disconnected when the function scope ends.
        """
        receiver_id = make_id(receiver)
        sender_id = ANY_ID if sender is ANY else make_id(sender)

        if weak:
            self.receivers[receiver_id] = make_ref(
                receiver, self._make_cleanup_receiver(receiver_id)
            )
        else:
            self.receivers[receiver_id] = receiver

        self._by_sender[sender_id].add(receiver_id)
        self._by_receiver[receiver_id].add(sender_id)

        if sender is not ANY and sender_id not in self._weak_senders:
            # store a cleanup for weakref-able senders
            try:
                self._weak_senders[sender_id] = make_ref(
                    sender, self._make_cleanup_sender(sender_id)
                )
            except TypeError:
                pass

        if "receiver_connected" in self.__dict__ and self.receiver_connected.receivers:
            try:
                self.receiver_connected.send(
                    self, receiver=receiver, sender=sender, weak=weak
                )
            except TypeError:
                # TODO no explanation or test for this
                self.disconnect(receiver, sender)
                raise

        return receiver

    def connect_via(self, sender: t.Any, weak: bool = False) -> c.Callable[[F], F]:
        """Connect the decorated function to be called when the signal is sent
        by ``sender``.

        The decorated function will be called when :meth:`send` is called with
        the given ``sender``, passing ``sender`` as a positional argument along
        with any extra keyword arguments.

        :param sender: Any object or :data:`ANY`. ``receiver`` will only be
            called when :meth:`send` is called with this sender. If ``ANY``, the
            receiver will be called for any sender. A receiver may be connected
            to multiple senders by calling :meth:`connect` multiple times.
        :param weak: Track the receiver with a :mod:`weakref`. The receiver will
            be automatically disconnected when it is garbage collected. When
            connecting a receiver defined within a function, set to ``False``,
            otherwise it will be disconnected when the function scope ends.=

        .. versionadded:: 1.1
        """

        def decorator(fn: F) -> F:
            self.connect(fn, sender, weak)
            return fn

        return decorator

    @contextmanager
    def connected_to(
        self, receiver: c.Callable[..., t.Any], sender: t.Any = ANY
    ) -> c.Generator[None, None, None]:
        """A context manager that temporarily connects ``receiver`` to the
        signal while a ``with`` block executes. When the block exits, the
        receiver is disconnected. Useful for tests.

        :param receiver: The callable to call when :meth:`send` is called with
            the given ``sender``, passing ``sender`` as a positional argument
            along with any extra keyword arguments.
        :param sender: Any object or :data:`ANY`. ``receiver`` will only be
            called when :meth:`send` is called with this sender. If ``ANY``, the
            receiver will be called for any sender.

        .. versionadded:: 1.1
        """
        self.connect(receiver, sender=sender, weak=False)

        try:
            yield None
        finally:
            self.disconnect(receiver)

    @contextmanager
    def muted(self) -> c.Generator[None, None, None]:
        """A context manager that temporarily disables the signal. No receivers
        will be called if the signal is sent, until the ``with`` block exits.
        Useful for tests.
        """
        self.is_muted = True

        try:
            yield None
        finally:
            self.is_muted = False

    def send(
        self,
        sender: t.Any | None = None,
        /,
        *,
        _async_wrapper: c.Callable[
            [c.Callable[..., c.Coroutine[t.Any, t.Any, t.Any]]], c.Callable[..., t.Any]
        ]
        | None = None,
        **kwargs: t.Any,
    ) -> list[tuple[c.Callable[..., t.Any], t.Any]]:
        """Call all receivers that are connected to the given ``sender``
        or :data:`ANY`. Each receiver is called with ``sender`` as a positional
        argument along with any extra keyword arguments. Return a list of
        ``(receiver, return value)`` tuples.

        The order receivers are called is undefined, but can be influenced by
        setting :attr:`set_class`.

        If a receiver raises an exception, that exception will propagate up.
        This makes debugging straightforward, with an assumption that correctly
        implemented receivers will not raise.

        :param sender: Call receivers connected to this sender, in addition to
            those connected to :data:`ANY`.
        :param _async_wrapper: Will be called on any receivers that are async
            coroutines to turn them into sync callables. For example, could run
            the receiver with an event loop.
        :param kwargs: Extra keyword arguments to pass to each receiver.

        .. versionchanged:: 1.7
            Added the ``_async_wrapper`` argument.
        """
        if self.is_muted:
            return []

        results = []

        for receiver in self.receivers_for(sender):
            if iscoroutinefunction(receiver):
                if _async_wrapper is None:
                    raise RuntimeError("Cannot send to a coroutine function.")

                result = _async_wrapper(receiver)(sender, **kwargs)
            else:
                result = receiver(sender, **kwargs)

            results.append((receiver, result))

        return results

    async def send_async(
        self,
        sender: t.Any | None = None,
        /,
        *,
        _sync_wrapper: c.Callable[
            [c.Callable[..., t.Any]], c.Callable[..., c.Coroutine[t.Any, t.Any, t.Any]]
        ]
        | None = None,
        concurrent: bool = False,
        parallel: bool = False,
        timeout: t.Any = None,
        max_concurrency: int | None = None,
        concurrency: int | None = None,
        limit: int | None = None,
        max_workers: int | None = None,
        per_receiver_timeout: t.Any = None,
        item_timeout: t.Any = None,
        per_item_timeout: t.Any = None,
        timeout_for: t.Any = None,
        cancel_event: asyncio.Event | None = None,
        cancel_on: asyncio.Event | None = None,
        **kwargs: t.Any,
    ) -> list[tuple[c.Callable[..., t.Any], t.Any]] | DispatchReport:
        """Await all receivers that are connected to the given ``sender``
        or :data:`ANY`. Each receiver is called with ``sender`` as a positional
        argument along with any extra keyword arguments. Return a list of
        ``(receiver, return value)`` tuples.

        The order receivers are called is undefined, but can be influenced by
        setting :attr:`set_class`.

        If a receiver raises an exception, that exception will propagate up.
        This makes debugging straightforward, with an assumption that correctly
        implemented receivers will not raise.

        :param sender: Call receivers connected to this sender, in addition to
            those connected to :data:`ANY`.
        :param _sync_wrapper: Will be called on any receivers that are sync
            callables to turn them into async coroutines. For example,
            could call the receiver in a thread.
        :param concurrent: Use the optional concurrent dispatch mode and
            return a :class:`DispatchReport` instead of a list. Receivers run
            together up to ``max_concurrency`` with independent deadlines.
        :param parallel: Alias for ``concurrent``.
        :param timeout: Per-receiver deadline in seconds for concurrent mode.
        :param timeout_for: A callable or mapping giving each receiver its
            own deadline. A ``None`` result falls back to ``timeout``.
        :param max_concurrency: Maximum number of receivers running at once.
        :param concurrency: Alias for ``max_concurrency``.
        :param cancel_event: Event that stops new starts and finalizes a
            concurrent emission when set.
        :param kwargs: Extra keyword arguments to pass to each receiver.

        .. versionadded:: 1.7

        .. versionchanged:: 1.10
            Added the optional concurrent dispatch mode.
        """
        use_concurrent = (
            bool(concurrent or parallel)
            or any(
                value is not None
                for value in (
                    timeout,
                    max_concurrency,
                    concurrency,
                    limit,
                    max_workers,
                    per_receiver_timeout,
                    item_timeout,
                    per_item_timeout,
                    timeout_for,
                    cancel_event,
                    cancel_on,
                )
            )
            or any(name in kwargs for name in _EXTRA_CONCURRENT_OPTION_NAMES)
        )

        if use_concurrent:
            return await self.send_concurrent(
                sender,
                timeout=timeout,
                max_concurrency=max_concurrency,
                concurrency=concurrency,
                limit=limit,
                max_workers=max_workers,
                per_receiver_timeout=per_receiver_timeout,
                item_timeout=item_timeout,
                per_item_timeout=per_item_timeout,
                timeout_for=timeout_for,
                cancel_event=cancel_event,
                cancel_on=cancel_on,
                _sync_wrapper=_sync_wrapper,
                **kwargs,
            )

        if self.is_muted:
            return []

        results = []

        for receiver in self.receivers_for(sender):
            if not iscoroutinefunction(receiver):
                if _sync_wrapper is None:
                    raise RuntimeError("Cannot send to a non-coroutine function.")

                result = await _sync_wrapper(receiver)(sender, **kwargs)
            else:
                result = await receiver(sender, **kwargs)

            results.append((receiver, result))

        return results

    async def send_concurrent(
        self,
        sender: t.Any | None = None,
        /,
        *,
        timeout: t.Any = None,
        max_concurrency: int | None = None,
        concurrency: int | None = None,
        limit: int | None = None,
        max_workers: int | None = None,
        per_receiver_timeout: t.Any = None,
        item_timeout: t.Any = None,
        per_item_timeout: t.Any = None,
        timeout_for: t.Any = None,
        cancel_event: asyncio.Event | None = None,
        cancel_on: asyncio.Event | None = None,
        _sync_wrapper: c.Callable[
            [c.Callable[..., t.Any]], c.Callable[..., c.Coroutine[t.Any, t.Any, t.Any]]
        ]
        | None = None,
        **kwargs: t.Any,
    ) -> DispatchReport:
        """Dispatch matching receivers concurrently for one emission.

        This is the optional concurrent counterpart of :meth:`send_async`.
        The receiver set is snapshotted once when the emission begins, so a
        receiver connected to both :data:`ANY` and the explicit sender is
        called exactly once, and every outcome stays correlated with the
        exact receiver object selected for this emission.

        Each receiver runs in its own task behind a semaphore bounded by
        ``max_concurrency``. ``timeout`` is an independent deadline for
        every receiver. When one receiver's deadline expires, only that
        receiver's call is cancelled, its outcome is recorded as
        ``timeout``, and its slot is released so a queued receiver can start.
        Exceptions raised by one receiver are recorded as ``error`` outcomes
        and do not interrupt the other receivers.

        Sync receivers are adapted through the existing ``_sync_wrapper``
        hook, just as in :meth:`send_async`.

        When ``cancel_event`` is set, or when the task awaiting this method
        is cancelled, no more receivers are admitted. Started calls are
        cancelled and awaited so their cleanup runs, and receivers that never
        got a slot are recorded as ``not_started``. The finalized report is
        returned rather than raising ``CancelledError``.

        If the signal is muted, an empty report is returned.

        :param sender: Call receivers connected to this sender, in addition
            to those connected to :data:`ANY`.
        :param timeout: Per-receiver deadline in seconds.
        :param timeout_for: Optional callable, mapping, or sequence providing
            a per-receiver deadline. ``None`` falls back to ``timeout``.
        :param max_concurrency: Maximum number of concurrently running
            receivers; ``None`` means no limit.
        :param concurrency: Alias for ``max_concurrency``.
        :param limit: Alias for ``max_concurrency``.
        :param max_workers: Alias for ``max_concurrency``.
        :param per_receiver_timeout: Alias for ``timeout``.
        :param item_timeout: Alias for ``timeout``.
        :param per_item_timeout: Alias for ``timeout``.
        :param cancel_event: Event whose being set triggers cancellation.
        :param cancel_on: Alias for ``cancel_event``.
        :param _sync_wrapper: Adapter turning sync receivers into async
            callables.
        :param kwargs: Extra keyword arguments passed to each receiver.

        .. versionadded:: 1.10
        """
        if self.is_muted:
            return DispatchReport(sender, [], muted=True)

        _pop_aliases(kwargs, _MODE_ALIASES)

        extra_timeout = _pop_aliases(kwargs, _EXTRA_TIMEOUT_ALIASES)
        extra_quota = _pop_aliases(kwargs, _EXTRA_QUOTA_ALIASES)
        extra_timeout_for = _pop_aliases(kwargs, _EXTRA_TIMEOUT_FOR_ALIASES)
        extra_cancel = _pop_aliases(kwargs, _EXTRA_CANCEL_ALIASES)

        timeout = _coalesce_aliases(
            [
                ("timeout", timeout),
                ("per_receiver_timeout", per_receiver_timeout),
                ("item_timeout", item_timeout),
                ("per_item_timeout", per_item_timeout),
                *extra_timeout,
            ],
            "timeout",
        )
        quota = _coalesce_aliases(
            [
                ("max_concurrency", max_concurrency),
                ("concurrency", concurrency),
                ("limit", limit),
                ("max_workers", max_workers),
                *extra_quota,
            ],
            "max_concurrency",
        )
        timeout_for = _coalesce_aliases(
            [("timeout_for", timeout_for), *extra_timeout_for],
            "timeout_for",
        )
        cancel_event = _coalesce_aliases(
            [
                ("cancel_event", cancel_event),
                ("cancel_on", cancel_on),
                *extra_cancel,
            ],
            "cancel_event",
        )

        if callable(timeout) and timeout_for is None:
            timeout_for = timeout
            timeout = None

        quota = _check_quota(quota, "max_concurrency")
        _validate_deadline_spec(timeout, "timeout")
        _validate_deadline_spec(timeout_for, "timeout_for")

        if cancel_event is not None and not isinstance(cancel_event, asyncio.Event):
            raise TypeError("cancel_event must be an asyncio.Event or None")

        receivers = list(self.receivers_for(sender))

        invokers: list[c.Callable[..., t.Any]] = []

        for receiver in receivers:
            if iscoroutinefunction(receiver):
                invokers.append(receiver)
            else:
                if _sync_wrapper is None:
                    raise RuntimeError("Cannot send to a non-coroutine function.")

                invokers.append(_sync_wrapper(receiver))

        outcomes: list[ReceiverOutcome[c.Callable[..., t.Any]]] = [
            ReceiverOutcome[c.Callable[..., t.Any]](receiver, index)
            for index, receiver in enumerate(receivers)
        ]
        report = DispatchReport(sender, outcomes)

        if not receivers:
            return report

        if cancel_event is not None and cancel_event.is_set():
            self._finalize_cancelled(report)
            return report

        slots = asyncio.Semaphore(quota if quota is not None else len(receivers))

        async def run_item(index: int) -> None:
            outcome = outcomes[index]
            receiver = receivers[index]
            invoke = invokers[index]
            call_task: asyncio.Future[t.Any] | None = None

            await slots.acquire()

            try:
                outcome.started = True
                deadline = _item_deadline(timeout, timeout_for, receiver, index)
                call_task = asyncio.ensure_future(invoke(sender, **kwargs))

                if deadline is None:
                    value = await call_task
                else:
                    done, _ = await asyncio.wait({call_task}, timeout=deadline)

                    if not done:
                        call_task.cancel()
                        await asyncio.gather(call_task, return_exceptions=True)
                        report._complete(
                            outcome,
                            OUTCOME_TIMEOUT,
                            error=asyncio.TimeoutError(),
                        )
                        return

                    value = call_task.result()

                report._complete(outcome, OUTCOME_SUCCESS, value=value)
            except asyncio.CancelledError as exc:
                if call_task is not None and not call_task.done():
                    call_task.cancel()
                    await asyncio.gather(call_task, return_exceptions=True)

                report._complete(outcome, OUTCOME_CANCELLED, error=exc)
                raise
            except Exception as exc:  # noqa: BLE001 - isolate receiver errors
                if call_task is not None and not call_task.done():
                    call_task.cancel()
                    await asyncio.gather(call_task, return_exceptions=True)

                report._complete(outcome, OUTCOME_ERROR, error=exc)
            finally:
                slots.release()

        tasks = [
            asyncio.create_task(run_item(index), name=f"blinker-concurrent-{index}")
            for index in range(len(receivers))
        ]
        watcher: asyncio.Task[t.Any] | None = None

        try:
            if cancel_event is None:
                await asyncio.gather(*tasks, return_exceptions=True)
            else:
                watcher = asyncio.create_task(cancel_event.wait())
                remaining: list[asyncio.Task[None]] = list(tasks)

                while remaining:
                    done, pending = await asyncio.wait(
                        {*remaining, watcher},
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if watcher in done:
                        await self._cancel_concurrent_tasks(report, tasks)
                        return report

                    remaining = [
                        t.cast(asyncio.Task[None], task)
                        for task in pending
                        if task is not watcher
                    ]
        except asyncio.CancelledError:
            await self._cancel_concurrent_tasks(report, tasks)
            return report
        finally:
            if watcher is not None and not watcher.done():
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)

        await asyncio.gather(*tasks, return_exceptions=True)
        return report

    async def _cancel_concurrent_tasks(
        self,
        report: DispatchReport,
        tasks: c.Sequence[asyncio.Task[None]],
    ) -> None:
        """Cancel started calls, await their cleanup, and finalize the report."""
        report._cancel_triggered = True

        for task in tasks:
            if not task.done():
                task.cancel()

        await asyncio.gather(*tasks, return_exceptions=True)

        for outcome in report.outcomes:
            if outcome.status != OUTCOME_PENDING:
                continue

            if outcome.started:
                report._complete(
                    outcome,
                    OUTCOME_CANCELLED,
                    error=asyncio.CancelledError(),
                )
            else:
                report._complete(outcome, OUTCOME_NOT_STARTED)

    def _finalize_cancelled(self, report: DispatchReport) -> None:
        report._cancel_triggered = True

        for outcome in report.outcomes:
            if outcome.status == OUTCOME_PENDING:
                report._complete(outcome, OUTCOME_NOT_STARTED)

    async def send_async_concurrent(
        self, sender: t.Any | None = None, /, **kwargs: t.Any
    ) -> DispatchReport:
        """Alias for :meth:`send_concurrent`."""
        return await self.send_concurrent(sender, **kwargs)

    async def send_concurrently(
        self, sender: t.Any | None = None, /, **kwargs: t.Any
    ) -> DispatchReport:
        """Alias for :meth:`send_concurrent`."""
        return await self.send_concurrent(sender, **kwargs)

    async def send_parallel(
        self, sender: t.Any | None = None, /, **kwargs: t.Any
    ) -> DispatchReport:
        """Alias for :meth:`send_concurrent`."""
        return await self.send_concurrent(sender, **kwargs)

    def has_receivers_for(self, sender: t.Any) -> bool:
        """Check if there is at least one receiver that will be called with the
        given ``sender``. A receiver connected to :data:`ANY` will always be
        called, regardless of sender. Does not check if weakly referenced
        receivers are still live. See :meth:`receivers_for` for a stronger
        search.

        :param sender: Check for receivers connected to this sender, in addition
            to those connected to :data:`ANY`.
        """
        if not self.receivers:
            return False

        if self._by_sender[ANY_ID]:
            return True

        if sender is ANY:
            return False

        return make_id(sender) in self._by_sender

    def receivers_for(
        self, sender: t.Any
    ) -> c.Generator[c.Callable[..., t.Any], None, None]:
        """Yield each receiver to be called for ``sender``, in addition to those
        to be called for :data:`ANY`. Weakly referenced receivers that are not
        live will be disconnected and skipped.

        :param sender: Yield receivers connected to this sender, in addition
            to those connected to :data:`ANY`.
        """
        # TODO: test receivers_for(ANY)
        if not self.receivers:
            return

        sender_id = make_id(sender)

        if sender_id in self._by_sender:
            ids = self._by_sender[ANY_ID] | self._by_sender[sender_id]
        else:
            ids = self._by_sender[ANY_ID].copy()

        for receiver_id in ids:
            receiver = self.receivers.get(receiver_id)

            if receiver is None:
                continue

            if isinstance(receiver, weakref.ref):
                strong = receiver()

                if strong is None:
                    self._disconnect(receiver_id, ANY_ID)
                    continue

                yield strong
            else:
                yield receiver

    def disconnect(self, receiver: c.Callable[..., t.Any], sender: t.Any = ANY) -> None:
        """Disconnect ``receiver`` from being called when the signal is sent by
        ``sender``.

        :param receiver: A connected receiver callable.
        :param sender: Disconnect from only this sender. By default, disconnect
            from all senders.
        """
        sender_id: c.Hashable

        if sender is ANY:
            sender_id = ANY_ID
        else:
            sender_id = make_id(sender)

        receiver_id = make_id(receiver)
        self._disconnect(receiver_id, sender_id)

        if (
            "receiver_disconnected" in self.__dict__
            and self.receiver_disconnected.receivers
        ):
            self.receiver_disconnected.send(self, receiver=receiver, sender=sender)

    def _disconnect(self, receiver_id: c.Hashable, sender_id: c.Hashable) -> None:
        if sender_id == ANY_ID:
            if self._by_receiver.pop(receiver_id, None) is not None:
                for bucket in self._by_sender.values():
                    bucket.discard(receiver_id)

            self.receivers.pop(receiver_id, None)
        else:
            self._by_sender[sender_id].discard(receiver_id)
            self._by_receiver[receiver_id].discard(sender_id)

    def _make_cleanup_receiver(
        self, receiver_id: c.Hashable
    ) -> c.Callable[[weakref.ref[c.Callable[..., t.Any]]], None]:
        """Create a callback function to disconnect a weakly referenced
        receiver when it is garbage collected.
        """

        def cleanup(ref: weakref.ref[c.Callable[..., t.Any]]) -> None:
            # If the interpreter is shutting down, disconnecting can result in a
            # weird ignored exception. Don't call it in that case.
            if not sys.is_finalizing():
                self._disconnect(receiver_id, ANY_ID)

        return cleanup

    def _make_cleanup_sender(
        self, sender_id: c.Hashable
    ) -> c.Callable[[weakref.ref[t.Any]], None]:
        """Create a callback function to disconnect all receivers for a weakly
        referenced sender when it is garbage collected.
        """
        assert sender_id != ANY_ID

        def cleanup(ref: weakref.ref[t.Any]) -> None:
            self._weak_senders.pop(sender_id, None)

            for receiver_id in self._by_sender.pop(sender_id, ()):
                self._by_receiver[receiver_id].discard(sender_id)

        return cleanup

    def _cleanup_bookkeeping(self) -> None:
        """Prune unused sender/receiver bookkeeping. Not threadsafe.

        Connecting & disconnecting leaves behind a small amount of bookkeeping
        data. Typical workloads using Blinker, for example in most web apps,
        Flask, CLI scripts, etc., are not adversely affected by this
        bookkeeping.

        With a long-running process performing dynamic signal routing with high
        volume, e.g. connecting to function closures, senders are all unique
        object instances. Doing all of this over and over may cause memory usage
        to grow due to extraneous bookkeeping. (An empty ``set`` for each stale
        sender/receiver pair.)

        This method will prune that bookkeeping away, with the caveat that such
        pruning is not threadsafe. The risk is that cleanup of a fully
        disconnected receiver/sender pair occurs while another thread is
        connecting that same pair. If you are in the highly dynamic, unique
        receiver/sender situation that has lead you to this method, that failure
        mode is perhaps not a big deal for you.
        """
        for mapping in (self._by_sender, self._by_receiver):
            for ident, bucket in list(mapping.items()):
                if not bucket:
                    mapping.pop(ident, None)

    def _clear_state(self) -> None:
        """Disconnect all receivers and senders. Useful for tests."""
        self._weak_senders.clear()
        self.receivers.clear()
        self._by_sender.clear()
        self._by_receiver.clear()


class NamedSignal(Signal):
    """A named generic notification emitter. The name is not used by the signal
    itself, but matches the key in the :class:`Namespace` that it belongs to.

    :param name: The name of the signal within the namespace.
    :param doc: The docstring for the signal.
    """

    def __init__(self, name: str, doc: str | None = None) -> None:
        super().__init__(doc)

        #: The name of this signal.
        self.name: str = name

    def __repr__(self) -> str:
        base = super().__repr__()
        return f"{base[:-1]}; {self.name!r}>"  # noqa: E702


class Namespace(dict[str, NamedSignal]):
    """A dict mapping names to signals."""

    def signal(self, name: str, doc: str | None = None) -> NamedSignal:
        """Return the :class:`NamedSignal` for the given ``name``, creating it
        if required. Repeated calls with the same name return the same signal.

        :param name: The name of the signal.
        :param doc: The docstring of the signal.
        """
        if name not in self:
            self[name] = NamedSignal(name, doc)

        return self[name]


class _PNamespaceSignal(t.Protocol):
    def __call__(self, name: str, doc: str | None = None) -> NamedSignal: ...


default_namespace: Namespace = Namespace()
"""A default :class:`Namespace` for creating named signals. :func:`signal`
creates a :class:`NamedSignal` in this namespace.
"""

signal: _PNamespaceSignal = default_namespace.signal
"""Return a :class:`NamedSignal` in :data:`default_namespace` with the given
``name``, creating it if required. Repeated calls with the same name return the
same signal.
"""
