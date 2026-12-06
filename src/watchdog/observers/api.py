from __future__ import annotations

import contextlib
import logging
import os
import queue
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from watchdog.events import FileSystemMovedEvent
from watchdog.utils import BaseThread, WatchdogShutdownError
from watchdog.utils.bricks import _EMPTY, SkipRepeatsQueue

if TYPE_CHECKING:
    import types
    from collections.abc import Callable
    from typing import Any, Self

    from watchdog.events import FileSystemEvent, FileSystemEventHandler
    from watchdog.utils import Seconds

logger = logging.getLogger(__name__)

DEFAULT_EMITTER_TIMEOUT: Seconds = 1.0
DEFAULT_OBSERVER_TIMEOUT: Seconds = 1.0
DEFAULT_RETRY_ATTEMPTS: int = 3
DEFAULT_RETRY_DELAY: Seconds = 0.0


class DispatchStatus(StrEnum):
    """State of a handler delivery in failure-isolation mode.

    ``PENDING`` means the delivery is waiting for its retry deadline.
    ``QUARANTINED`` means the retry limit was reached and the delivery is kept
    for manual inspection without being retried again.  A cancelled delivery
    can no longer be retried because its subscription was removed or the
    observer was stopped; :attr:`DispatchRecord.cancellation_reason` says which.
    """

    SUCCEEDED = "succeeded"
    PENDING = "pending"
    RETRYING = "retrying"
    QUARANTINED = "quarantined"
    CANCELLED = "cancelled"

    # Compatibility-friendly names for the same states.
    SUCCESS = "succeeded"
    OK = "succeeded"
    WAITING = "pending"
    RETRY_WAIT = "pending"
    WAITING_RETRY = "pending"
    RETRY_PENDING = "pending"
    PENDING_RETRY = "pending"
    RETRY_SCHEDULED = "pending"
    NOT_DUE = "pending"
    WAITING_FOR_RETRY = "pending"
    DEFERRED = "pending"
    IN_PROGRESS = "retrying"
    EXHAUSTED = "quarantined"
    DEAD_LETTER = "quarantined"
    MANUAL_REVIEW = "quarantined"
    AWAITING_REVIEW = "quarantined"
    QUARANTINED_FOR_REVIEW = "quarantined"
    CANCELED = "cancelled"
    UNSUBSCRIBED = "cancelled"
    STOPPED = "cancelled"


class SubscriptionStatus(StrEnum):
    """Whether a handler subscription can still receive deliveries."""

    ACTIVE = "active"
    UNSUBSCRIBED = "unsubscribed"
    STOPPED = "stopped"
    CANCELLED = "unsubscribed"
    CANCELED = "unsubscribed"
    INACTIVE = "unsubscribed"


@dataclass(frozen=True, slots=True, init=False)
class FailureIsolationPolicy:
    """Retry policy applied to a handler subscription.

    :param max_attempts: Total number of attempts, including the initial one.
    :param retry_delay: Delay in seconds before a failed delivery becomes due
        for another attempt.
    """

    max_attempts: int = DEFAULT_RETRY_ATTEMPTS
    retry_delay: Seconds = DEFAULT_RETRY_DELAY

    def __init__(
        self,
        max_attempts: int | None = None,
        retry_delay: Seconds | None = None,
        *,
        max_retries: int | None = None,
        retries: int | None = None,
        retry_limit: int | None = None,
        retry_interval: Seconds | None = None,
        delay: Seconds | None = None,
    ) -> None:
        if max_attempts is None:
            retry_count = max_retries if max_retries is not None else retries
            if retry_count is None:
                retry_count = retry_limit
            if retry_count is None:
                max_attempts = DEFAULT_RETRY_ATTEMPTS
            else:
                if isinstance(retry_count, bool) or not isinstance(retry_count, int):
                    error = f"retry count must be an int (got {retry_count!r})"
                    raise TypeError(error)
                if retry_count < 0:
                    error = "retry count must be non-negative"
                    raise ValueError(error)
                max_attempts = retry_count + 1
        if retry_delay is None:
            retry_delay = retry_interval if retry_interval is not None else delay
        if retry_delay is None:
            retry_delay = DEFAULT_RETRY_DELAY
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
            error = f"max_attempts must be an int (got {max_attempts!r})"
            raise TypeError(error)
        if max_attempts < 1:
            error = "max_attempts must be at least 1"
            raise ValueError(error)
        if isinstance(retry_delay, bool) or not isinstance(retry_delay, (int, float)):
            error = f"retry_delay must be a float (got {retry_delay!r})"
            raise TypeError(error)
        if retry_delay < 0:
            error = "retry_delay must be non-negative"
            raise ValueError(error)
        object.__setattr__(self, "max_attempts", max_attempts)
        object.__setattr__(self, "retry_delay", float(retry_delay))

    @property
    def max_retries(self) -> int:
        return self.max_attempts - 1

    @property
    def retries(self) -> int:
        return self.max_retries

    @property
    def retry_limit(self) -> int:
        return self.max_retries

    @property
    def retry_interval(self) -> Seconds:
        return self.retry_delay

    @property
    def delay(self) -> Seconds:
        return self.retry_delay


FailureIsolationConfig = FailureIsolationPolicy
FailureIsolation = FailureIsolationPolicy


@dataclass(frozen=True, slots=True)
class DispatchAttempt:
    """One call of ``handler.dispatch(event)`` for a subscription."""

    number: int
    started_at: float
    finished_at: float
    succeeded: bool
    error: BaseException | None = None
    retry_at: float | None = None

    @property
    def attempt(self) -> int:
        return self.number

    @property
    def exception(self) -> BaseException | None:
        return self.error

    @property
    def retry_deadline(self) -> float | None:
        return self.retry_at


@dataclass(slots=True)
class HandlerSubscription:
    """A ``(watch, handler)`` pair tracked by an isolating observer."""

    handler: FileSystemEventHandler | Callable[[FileSystemEvent], None]
    watch: ObservedWatch
    generation: int
    policy: FailureIsolationPolicy
    status: SubscriptionStatus = SubscriptionStatus.ACTIVE

    @property
    def active(self) -> bool:
        return self.status is SubscriptionStatus.ACTIVE

    @property
    def is_active(self) -> bool:
        return self.active

    @property
    def subscribed(self) -> bool:
        return self.active

    @property
    def unsubscribed(self) -> bool:
        return self.status is not SubscriptionStatus.ACTIVE

    @property
    def waiting(self) -> bool:
        return self.active

    @property
    def state(self) -> SubscriptionStatus:
        return self.status

    @property
    def max_attempts(self) -> int:
        return self.policy.max_attempts

    @property
    def retry_delay(self) -> Seconds:
        return self.policy.retry_delay


@dataclass(slots=True)
class DispatchRecord:
    """The ledger entry for one event delivered to one subscription."""

    id: int
    subscription: HandlerSubscription
    event: FileSystemEvent
    status: DispatchStatus = DispatchStatus.RETRYING
    retry_at: float | None = None
    last_error: BaseException | None = None
    cancellation_reason: str | None = None
    attempts: list[DispatchAttempt] = field(default_factory=list)
    _in_flight: bool = field(default=False, repr=False)

    @property
    def handler(self) -> FileSystemEventHandler:
        return self.subscription.handler

    @property
    def watch(self) -> ObservedWatch:
        return self.subscription.watch

    @property
    def attempt_count(self) -> int:
        return len(self.attempts)

    @property
    def attempts_count(self) -> int:
        return len(self.attempts)

    @property
    def attempt_history(self) -> tuple[DispatchAttempt, ...]:
        return tuple(self.attempts)

    @property
    def attempt(self) -> int:
        return self.attempt_count

    @property
    def attempted(self) -> bool:
        return bool(self.attempts)

    @property
    def max_attempts(self) -> int:
        return self.subscription.policy.max_attempts

    @property
    def retry_limit(self) -> int:
        return self.max_attempts - 1

    @property
    def retry_delay(self) -> Seconds:
        return self.subscription.policy.retry_delay

    @property
    def retry_deadline(self) -> float | None:
        return self.retry_at

    @property
    def next_retry_at(self) -> float | None:
        return self.retry_at

    @property
    def error(self) -> BaseException | None:
        return self.last_error

    @property
    def exception(self) -> BaseException | None:
        return self.last_error

    @property
    def errors(self) -> tuple[BaseException, ...]:
        return tuple(attempt.error for attempt in self.attempts if attempt.error is not None)

    @property
    def succeeded(self) -> bool:
        return self.status is DispatchStatus.SUCCEEDED

    @property
    def ok(self) -> bool:
        return self.succeeded

    @property
    def final_success(self) -> bool:
        return self.succeeded

    @property
    def pending(self) -> bool:
        return self.status is DispatchStatus.PENDING

    @property
    def waiting(self) -> bool:
        return self.pending

    @property
    def is_waiting(self) -> bool:
        return self.pending

    @property
    def retrying(self) -> bool:
        return self.status is DispatchStatus.RETRYING

    @property
    def last_attempt_failed(self) -> bool:
        return bool(self.attempts) and not self.attempts[-1].succeeded

    @property
    def failure_count(self) -> int:
        return sum(not attempt.succeeded for attempt in self.attempts)

    @property
    def quarantined(self) -> bool:
        return self.status is DispatchStatus.QUARANTINED

    @property
    def exhausted(self) -> bool:
        return self.quarantined

    @property
    def manual_review_required(self) -> bool:
        return self.quarantined

    @property
    def dead_letter(self) -> bool:
        return self.quarantined

    @property
    def awaiting_manual_review(self) -> bool:
        return self.quarantined

    @property
    def cancelled(self) -> bool:
        return self.status is DispatchStatus.CANCELLED

    @property
    def canceled(self) -> bool:
        return self.cancelled

    @property
    def unsubscribed(self) -> bool:
        return self.cancelled and self.cancellation_reason == "unsubscribed"

    @property
    def stopped(self) -> bool:
        return self.cancelled and self.cancellation_reason == "observer_stopped"

    @property
    def reason(self) -> str | None:
        return self.cancellation_reason

    @property
    def terminal(self) -> bool:
        return self.status in (
            DispatchStatus.SUCCEEDED,
            DispatchStatus.QUARANTINED,
            DispatchStatus.CANCELLED,
        )

    @property
    def unresolved(self) -> bool:
        return self.status in (DispatchStatus.PENDING, DispatchStatus.RETRYING, DispatchStatus.QUARANTINED)

    @property
    def subscription_status(self) -> SubscriptionStatus:
        return self.subscription.status

    @property
    def disposition(self) -> DispatchStatus:
        return self.status

    @property
    def outcome(self) -> DispatchStatus:
        return self.status

    @property
    def detailed_status(self) -> str:
        if self.unsubscribed:
            return "unsubscribed"
        if self.stopped:
            return "stopped"
        return self.status.value

    @property
    def status_detail(self) -> str:
        return self.detailed_status

    def is_due(self, now: float) -> bool:
        return self.status is DispatchStatus.PENDING and self.retry_at is not None and self.retry_at <= now

    def seconds_until_retry(self, now: float) -> float | None:
        if self.retry_at is None:
            return None
        return max(0.0, self.retry_at - now)


@dataclass(frozen=True, slots=True)
class DrainReport:
    """A snapshot of delivery dispositions captured when draining stops."""

    records: tuple[DispatchRecord, ...]
    succeeded: tuple[DispatchRecord, ...]
    pending: tuple[DispatchRecord, ...]
    quarantined: tuple[DispatchRecord, ...]
    cancelled: tuple[DispatchRecord, ...]

    @property
    def complete(self) -> bool:
        return not self.pending

    @property
    def completed(self) -> bool:
        return self.complete

    @property
    def healthy(self) -> bool:
        return not self.pending

    @property
    def unresolved(self) -> tuple[DispatchRecord, ...]:
        return self.pending + self.quarantined

    @property
    def deferred(self) -> tuple[DispatchRecord, ...]:
        return self.pending

    @property
    def waiting(self) -> tuple[DispatchRecord, ...]:
        return self.pending

    @property
    def needs_manual_review(self) -> tuple[DispatchRecord, ...]:
        return self.quarantined

    @property
    def outstanding(self) -> tuple[DispatchRecord, ...]:
        return self.unresolved

    @property
    def status_counts(self) -> dict[DispatchStatus, int]:
        counts = {
            DispatchStatus.SUCCEEDED: len(self.succeeded),
            DispatchStatus.PENDING: len(self.pending),
            DispatchStatus.QUARANTINED: len(self.quarantined),
            DispatchStatus.CANCELLED: len(self.cancelled),
        }
        return {status: count for status, count in counts.items() if count}

    def __call__(self) -> DrainReport:
        """Allow both ``observer.drain_report`` and ``observer.drain_report()``."""
        return self


DeliveryStatus = DispatchStatus
DeliveryState = DispatchStatus
DispatchState = DispatchStatus
DeliveryRecord = DispatchRecord
DispatchResult = DispatchRecord
DeliveryResult = DispatchRecord
DispatchOutcome = DispatchRecord
DispatchReport = DrainReport
DeliveryReport = DrainReport
PendingDispatch = DispatchRecord
DeliveryAttempt = DispatchAttempt
Subscription = HandlerSubscription
RetryPolicy = FailureIsolationPolicy


class _DrainSentinel:
    """Internal FIFO barrier placed on the event queue to wait for prior events to dispatch.

    Uses default identity equality so ``SkipRepeatsQueue`` never deduplicates
    a sentinel against any other queued item.
    """

    __slots__ = ("completed", "done_event")

    def __init__(self) -> None:
        self.done_event = threading.Event()
        self.completed = False


class EventQueue(SkipRepeatsQueue):
    """Thread-safe event queue based on a special queue that skips adding
    the same event (:class:`watchdog.events.FileSystemEvent`) multiple times
    consecutively. Thus avoiding dispatching multiple event handling
    calls when multiple identical events are produced quicker than an observer
    can consume them.

    :param maxsize:
        Maximum number of items allowed in the queue. If <= 0, the queue size is infinite.
    :type maxsize:
        ``int``
    """

    def _discard_sentinel(self, sentinel: _DrainSentinel) -> bool:
        """Delete an unconsumed drain sentinel from the queue if it is still waiting.

        Called when the dispatcher thread exits before it could pop ``sentinel``,
        so the sentinel is not left sitting in the queue as an unfinished task.
        Returns ``True`` if the sentinel was found and removed, ``False`` if it
        had already been popped.
        """
        # self.mutex is queue.Queue's internal threading.Lock protecting self.queue
        # and self.unfinished_tasks from concurrent put()/get() calls.
        with self.mutex:
            for idx, item in enumerate(self.queue):
                if item is sentinel:
                    del self.queue[idx]
                    if self._last_item is sentinel:
                        self._last_item = self.queue[-1] if self.queue else _EMPTY
                    self.unfinished_tasks -= 1
                    if self.unfinished_tasks == 0:
                        self.all_tasks_done.notify_all()
                    self.not_full.notify()
                    return True
        return False


class ObservedWatch:
    """An scheduled watch.

    :param path:
        Path string.
    :type path:
        ``str`` or :class:`pathlib.Path`
    :param recursive:
        ``True`` if watch should include subdirectories; ``False`` otherwise.
    :type recursive:
        ``bool``
    :param event_filter:
        Optional collection of :class:`watchdog.events.FileSystemEvent` to watch.
    :type event_filter:
        Iterable[:class:`watchdog.events.FileSystemEvent`] | None
    :param follow_symlink:
        ``True`` if symlinks are followed; ``False`` otherwise.
    :type follow_symlink:
        ``bool``
    """

    def __init__(
        self,
        path: str | Path,
        *,
        recursive: bool,
        event_filter: list[type[FileSystemEvent]] | None = None,
        follow_symlink: bool = False,
    ):
        raw_path = str(path) if isinstance(path, Path) else path
        self.raw_path = raw_path
        self.follow_symlink = follow_symlink
        self.event_filter = frozenset(event_filter) if event_filter is not None else None

        self.is_file = os.path.isfile(raw_path)
        self.resolved_path = (
            os.path.realpath(os.path.abspath(raw_path)) if follow_symlink else os.path.abspath(raw_path)
        )

        if self.is_file:
            self.path = os.path.dirname(self.resolved_path)
            self.is_recursive = False
        else:
            self.path = raw_path
            self.is_recursive = recursive

    @property
    def key(self) -> tuple[str, bool, frozenset[type[FileSystemEvent]] | None, bool]:
        """A tuple key identifying the watch (raw_path, recursive, event_filter, follow_symlink)."""
        return self.raw_path, self.is_recursive, self.event_filter, self.follow_symlink

    def __eq__(self, watch: object) -> bool:
        if not isinstance(watch, ObservedWatch):
            return NotImplemented
        return self.key == watch.key

    def __ne__(self, watch: object) -> bool:
        if not isinstance(watch, ObservedWatch):
            return NotImplemented
        return self.key != watch.key

    def __hash__(self) -> int:
        return hash(self.key)

    def __repr__(self) -> str:
        if self.event_filter is not None:
            event_filter_str = "|".join(sorted(_cls.__name__ for _cls in self.event_filter))
            event_filter_str = f", event_filter={event_filter_str}"
        else:
            event_filter_str = ""
        return f"<{type(self).__name__}: path={self.path!r}, is_recursive={self.is_recursive}{event_filter_str}>"


# Observer classes
class EventEmitter(BaseThread):
    """Producer thread base class subclassed by event emitters
    that generate events and populate a queue with them.

    :param event_queue:
        The event queue to populate with generated events.
    :type event_queue:
        :class:`EventQueue`
    :param watch:
        The watch to observe and produce events for.
    :type watch:
        :class:`ObservedWatch`
    :param timeout:
        Timeout between successive attempts at reading events.
    :type timeout:
        ``Seconds``
    :param event_filter:
        Collection of event types to emit, or None for no filtering (default).
    :type event_filter:
        Iterable[:class:`watchdog.events.FileSystemEvent`] | None
    """

    def __init__(
        self,
        event_queue: EventQueue,
        watch: ObservedWatch,
        *,
        timeout: Seconds = DEFAULT_EMITTER_TIMEOUT,
        event_filter: list[type[FileSystemEvent]] | None = None,
    ) -> None:
        super().__init__()
        # bool subclasses int; timeout=True would silently become 1.0s
        if isinstance(timeout, bool):
            error = f"timeout must be a float, not bool (got {timeout!r})"
            raise TypeError(error)
        self._event_queue = event_queue
        self._watch = watch
        self._timeout = timeout
        self._event_filter = frozenset(event_filter) if event_filter is not None else None
        self._exception: Exception | None = None
        self._on_exit: Callable[[EventEmitter, Exception | None], None] | None = None

    @property
    def timeout(self) -> Seconds:
        """Blocking timeout for reading events."""
        return self._timeout

    @property
    def watch(self) -> ObservedWatch:
        """The watch associated with this emitter."""
        return self._watch

    @property
    def exception(self) -> Exception | None:
        """The unhandled exception that terminated this emitter, if any."""
        return self._exception

    def _notify_exit(self, exc: Exception | None) -> None:
        callback = self._on_exit
        if callback is not None:
            try:
                callback(self, exc)
            except Exception:
                logger.exception("Error in emitter exit callback for %r", self.watch)

    def queue_event(self, event: FileSystemEvent) -> None:
        """Queues a single event.

        :param event:
            Event to be queued.
        :type event:
            An instance of :class:`watchdog.events.FileSystemEvent`
            or a subclass.
        """
        if self._event_filter is None or any(isinstance(event, cls) for cls in self._event_filter):
            self._event_queue.put((event, self.watch))

    def queue_events(self, timeout: Seconds) -> None:
        """Override this method to populate the event queue with events
        per interval period.

        :param timeout:
            Timeout between successive attempts at
            reading events.
        :type timeout:
            ``Seconds``
        """

    def run(self) -> None:
        exit_error: Exception | None = None
        try:
            while self.should_keep_running():
                self.queue_events(self.timeout)
        except Exception as exc:
            # Record ordinary emitter failures for lifecycle hooks / future supervision
            # while letting process-control BaseExceptions propagate untouched.
            exit_error = exc
            self._exception = exc
            raise
        finally:
            self._notify_exit(exit_error)


class EventDispatcher(BaseThread):
    """Consumer thread base class subclassed by event observer threads
    that dispatch events from an event queue to appropriate event handlers.

    :param timeout:
        Timeout value passed to emitters
        constructions in the child class BaseObserver.
    :type timeout:
        ``Seconds``
    """

    stop_event = object()
    """Event inserted into the queue to signal a requested stop."""

    def __init__(self, *, timeout: Seconds = DEFAULT_OBSERVER_TIMEOUT) -> None:
        super().__init__()
        # bool subclasses int; timeout=True would silently become 1.0s
        if isinstance(timeout, bool):
            error = f"timeout must be a float, not bool (got {timeout!r})"
            raise TypeError(error)
        self._event_queue = EventQueue()
        self._timeout = timeout
        self._drain_lock = threading.Lock()
        self._active_drain: _DrainSentinel | None = None
        self._dispatcher_exited = False

    @property
    def timeout(self) -> Seconds:
        """Timeout value to construct emitters with."""
        return self._timeout

    def stop(self) -> None:
        BaseThread.stop(self)
        with contextlib.suppress(queue.Full):
            self.event_queue.put_nowait(EventDispatcher.stop_event)

    @property
    def event_queue(self) -> EventQueue:
        """The event queue which is populated with file system events
        by emitters and from which events are dispatched by a dispatcher
        thread.
        """
        return self._event_queue

    def dispatch_events(self, event_queue: EventQueue) -> None:
        """Override this method to consume events from an event queue, blocking
        on the queue for the specified timeout before raising :class:`queue.Empty`.

        :param event_queue:
            Event queue to populate with one set of events.
        :type event_queue:
            :class:`EventQueue`
        :raises:
            :class:`queue.Empty`
        """

    def run(self) -> None:
        try:
            while self.should_keep_running():
                try:
                    self.dispatch_events(self.event_queue)
                except queue.Empty:
                    continue
        finally:
            # Wake any pending stop(drain=True) waiters with completed=False so they
            # never hang until drain_timeout if the dispatcher exits unexpectedly.
            with self._drain_lock:
                self._dispatcher_exited = True
                active = self._active_drain
                self._active_drain = None
            if active is not None:
                self.event_queue._discard_sentinel(active)  # noqa: SLF001
                active.done_event.set()
            if self.should_keep_running():
                # Unexpected dispatcher exit: tear down emitters so they don't keep
                # running as orphaned producer threads leaking into event_queue.
                try:
                    self.on_thread_stop()
                except Exception:
                    logger.exception("Error during dispatcher teardown")


class BaseObserver(EventDispatcher):
    """Base observer.

    :param emitter_class:
        The class of the emitter to use (e.g., a subclass of :class:`EventEmitter`).
    :type emitter_class:
        ``type[EventEmitter]``
    :param timeout:
        The timeout for the observer to wait on events.
    :type timeout:
        ``Seconds``
    :param failure_isolation:
        If ``True``, a handler exception is recorded for that subscription and
        does not prevent other handlers from receiving the same event.  Failed
        subscriptions can be retried independently with ``retry_delay`` and
        ``max_attempts``.  The default ``None`` keeps the strict behavior unless
        retry options are supplied.
    :param dispatch_mode:
        ``"raise"`` for the default strict contract or ``"isolate"`` to enable
        failure-isolated, per-subscription delivery.
    :param kwargs:
        Extra keyword arguments forwarded to every emitter this observer
        constructs, for platform-specific emitter options.
    """

    def __init__(
        self,
        emitter_class: type[EventEmitter],
        *,
        timeout: Seconds = DEFAULT_OBSERVER_TIMEOUT,
        failure_isolation: bool | FailureIsolationPolicy | str | None = None,
        dispatch_mode: str | None = None,
        policy: FailureIsolationPolicy | None = None,
        max_attempts: int | None = None,
        max_retries: int | None = None,
        retry_limit: int | None = None,
        retry_delay: Seconds | None = None,
        retry_interval: Seconds | None = None,
        clock: Callable[[], float] | None = None,
        **kwargs: Any,
    ) -> None:
        if policy is None:
            policy = kwargs.pop("failure_policy", None) or kwargs.pop("retry_policy", None)
        if max_attempts is None:
            max_attempts = kwargs.pop("max_retry_attempts", None) or kwargs.pop("retry_max_attempts", None)
        if retry_delay is None:
            retry_delay = kwargs.pop("retry_delay_seconds", None)
        if dispatch_mode is None:
            dispatch_mode = kwargs.pop("failure_mode", None) or kwargs.pop("handler_error_mode", None)

        failure_isolation_was_explicit = failure_isolation is not None
        isolated_policy: FailureIsolationPolicy | None = None
        if isinstance(failure_isolation, FailureIsolationPolicy):
            isolated_policy = failure_isolation
            failure_isolation = True
        elif isinstance(failure_isolation, str):
            mode = failure_isolation.lower()
            if mode in {
                "isolate",
                "isolated",
                "isolate_failures",
                "failure_isolation",
                "failure-isolated",
                "failure_isolating",
                "isolation",
            }:
                failure_isolation = True
            elif mode in {"raise", "strict", "legacy", "normal"}:
                failure_isolation = False
            else:
                error = f"unknown failure_isolation {failure_isolation!r}"
                raise ValueError(error)

        isolate_failures = kwargs.pop("isolate_failures", None)
        isolate_handler_failures = kwargs.pop("isolate_handler_failures", None)
        failure_isolating = kwargs.pop("failure_isolating", None)
        if isolate_handler_failures is not None:
            failure_isolation_was_explicit = True
            failure_isolation = bool(isolate_handler_failures)
        if isolate_failures is not None:
            failure_isolation_was_explicit = True
            failure_isolation = bool(isolate_failures)
        if failure_isolating is not None:
            failure_isolation_was_explicit = True
            failure_isolation = bool(failure_isolating)

        if dispatch_mode is not None:
            failure_isolation_was_explicit = True
            mode = str(getattr(dispatch_mode, "value", dispatch_mode)).lower()
            if mode in {"raise", "strict", "legacy", "normal"}:
                failure_isolation = False
            elif mode in {"isolate", "isolated", "failure_isolation", "failure-isolated", "isolation"}:
                failure_isolation = True
            else:
                error = f"unknown dispatch_mode {dispatch_mode!r}"
                raise ValueError(error)

        # Retry knobs are only meaningful in isolation mode.  If the mode was
        # left unspecified, supplying one is a convenient way to opt in; an
        # explicit ``failure_isolation=False`` keeps the strict contract.
        opted_in_with_retry_config = any(
            value is not None
            for value in (policy, max_attempts, max_retries, retry_limit, retry_delay, retry_interval)
        )
        if failure_isolation is None:
            failure_isolation = opted_in_with_retry_config
        if isolated_policy is not None and policy is None:
            policy = isolated_policy
        failure_isolation = bool(failure_isolation)

        super().__init__(timeout=timeout)
        self._emitter_class = emitter_class
        self._emitter_kwargs = kwargs
        self._lock = threading.RLock()
        self._watches: set[ObservedWatch] = set()
        self._handlers: defaultdict[ObservedWatch, set[FileSystemEventHandler]] = defaultdict(set)
        self._emitters: set[EventEmitter] = set()
        self._emitter_for_watch: dict[ObservedWatch, EventEmitter] = {}
        self._draining = False
        self._drain_completed: bool | None = None
        self._stopping = False

        self._failure_isolation = failure_isolation
        self._failure_isolation_was_explicit = failure_isolation_was_explicit
        if clock is not None and not callable(clock):
            error = f"clock must be callable (got {clock!r})"
            raise TypeError(error)
        self._retry_clock: Callable[[], float] = clock or time.monotonic
        self._delivery_lock = threading.RLock()
        self._subscriptions: dict[tuple[ObservedWatch, FileSystemEventHandler], HandlerSubscription] = {}
        self._subscription_history: list[HandlerSubscription] = []
        self._subscription_generations = 0
        self._delivery_records: list[DispatchRecord] = []
        self._delivery_ids = 0
        self._last_drain_report: DrainReport | None = None
        self._default_policy = self._normalize_policy(
            policy=policy,
            max_attempts=max_attempts,
            max_retries=max_retries,
            retry_limit=retry_limit,
            retry_delay=retry_delay,
            retry_interval=retry_interval,
        )

    @staticmethod
    def _normalize_policy(
        *,
        policy: FailureIsolationPolicy | None = None,
        max_attempts: int | None = None,
        max_retries: int | None = None,
        retry_limit: int | None = None,
        retry_delay: Seconds | None = None,
        retry_interval: Seconds | None = None,
    ) -> FailureIsolationPolicy:
        if policy is None:
            policy = FailureIsolationPolicy()
        elif not isinstance(policy, FailureIsolationPolicy):
            error = f"policy must be a FailureIsolationPolicy (got {policy!r})"
            raise TypeError(error)
        if max_attempts is None:
            if max_retries is not None:
                if isinstance(max_retries, bool) or not isinstance(max_retries, int):
                    error = f"max_retries must be an int (got {max_retries!r})"
                    raise TypeError(error)
                if max_retries < 0:
                    error = "max_retries must be non-negative"
                    raise ValueError(error)
                max_attempts = max_retries + 1
            elif retry_limit is not None:
                if isinstance(retry_limit, bool) or not isinstance(retry_limit, int):
                    error = f"retry_limit must be an int (got {retry_limit!r})"
                    raise TypeError(error)
                if retry_limit < 0:
                    error = "retry_limit must be non-negative"
                    raise ValueError(error)
                max_attempts = retry_limit + 1
        if retry_delay is None:
            retry_delay = retry_interval if retry_interval is not None else policy.retry_delay
        if max_attempts is None:
            max_attempts = policy.max_attempts
        return FailureIsolationPolicy(max_attempts=max_attempts, retry_delay=retry_delay)

    @property
    def failure_isolation(self) -> bool:
        """Whether exceptions from one handler are isolated from other deliveries."""
        return self._failure_isolation

    @failure_isolation.setter
    def failure_isolation(self, value: bool | FailureIsolationPolicy | str) -> None:
        if isinstance(value, str):
            self.dispatch_mode = value
            return
        with self._lock:
            if isinstance(value, FailureIsolationPolicy):
                self._default_policy = value
                self._failure_isolation = True
                for subscription in self._subscriptions.values():
                    if subscription.active:
                        subscription.policy = value
            else:
                self._failure_isolation = bool(value)
            self._failure_isolation_was_explicit = True

    @property
    def isolate_failures(self) -> bool:
        return self._failure_isolation

    @isolate_failures.setter
    def isolate_failures(self, value: bool) -> None:
        self.failure_isolation = value

    @property
    def dispatch_mode(self) -> str:
        return "isolate" if self._failure_isolation else "raise"

    @dispatch_mode.setter
    def dispatch_mode(self, mode: str) -> None:
        normalized = str(getattr(mode, "value", mode)).lower()
        if normalized in {
            "isolate",
            "isolated",
            "isolate_failures",
            "failure_isolation",
            "failure-isolated",
            "failure_isolating",
            "isolation",
        }:
            self.enable_failure_isolation()
        elif normalized in {"raise", "strict", "legacy", "normal"}:
            self.disable_failure_isolation()
        else:
            error = f"unknown dispatch_mode {mode!r}"
            raise ValueError(error)

    @property
    def retry_policy(self) -> FailureIsolationPolicy:
        return self._default_policy

    @retry_policy.setter
    def retry_policy(self, policy: FailureIsolationPolicy) -> None:
        normalized = self._normalize_policy(policy=policy)
        with self._lock:
            self._default_policy = normalized
            for subscription in self._subscriptions.values():
                if subscription.active:
                    subscription.policy = normalized

    @property
    def policy(self) -> FailureIsolationPolicy:
        return self._default_policy

    @policy.setter
    def policy(self, value: FailureIsolationPolicy) -> None:
        self.retry_policy = value

    @property
    def max_attempts(self) -> int:
        return self._default_policy.max_attempts

    @max_attempts.setter
    def max_attempts(self, value: int) -> None:
        self.retry_policy = self._normalize_policy(max_attempts=value, retry_delay=self.retry_delay)

    @property
    def max_retries(self) -> int:
        return self.max_attempts - 1

    @max_retries.setter
    def max_retries(self, value: int) -> None:
        self.retry_policy = self._normalize_policy(max_retries=value, retry_delay=self.retry_delay)

    @property
    def retry_limit(self) -> int:
        return self.max_retries

    @retry_limit.setter
    def retry_limit(self, value: int) -> None:
        self.retry_policy = self._normalize_policy(retry_limit=value, retry_delay=self.retry_delay)

    @property
    def retry_delay(self) -> Seconds:
        return self._default_policy.retry_delay

    @retry_delay.setter
    def retry_delay(self, value: Seconds) -> None:
        self.retry_policy = self._normalize_policy(max_attempts=self.max_attempts, retry_delay=value)

    @property
    def retry_interval(self) -> Seconds:
        return self.retry_delay

    @retry_interval.setter
    def retry_interval(self, value: Seconds) -> None:
        self.retry_delay = value

    @property
    def pending_count(self) -> int:
        return len(self.pending_dispatches())

    @property
    def quarantined_count(self) -> int:
        return len(self.quarantined_dispatches())

    def enable_failure_isolation(
        self,
        *,
        policy: FailureIsolationPolicy | None = None,
        max_attempts: int | None = None,
        max_retries: int | None = None,
        retry_limit: int | None = None,
        retry_delay: Seconds | None = None,
        retry_interval: Seconds | None = None,
    ) -> None:
        """Enable isolated, per-subscription retries before deliveries are made."""
        policy = self._normalize_policy(
            policy=policy or self._default_policy,
            max_attempts=max_attempts,
            max_retries=max_retries,
            retry_limit=retry_limit,
            retry_delay=retry_delay,
            retry_interval=retry_interval,
        )
        with self._lock:
            self._failure_isolation = True
            self._failure_isolation_was_explicit = True
            self._default_policy = policy
            for subscription in self._subscriptions.values():
                if subscription.active:
                    subscription.policy = policy

    def disable_failure_isolation(self) -> None:
        """Restore the strict exception-propagation contract for future events."""
        with self._lock:
            self._failure_isolation = False
            self._failure_isolation_was_explicit = True
        self._cancel_pending("failure_isolation_disabled")

    @property
    def last_drain_report(self) -> DrainReport | None:
        return self._last_drain_report

    @property
    def drain_report(self) -> DrainReport | None:
        """Snapshot from the most recent ``stop(drain=True)`` (also callable)."""
        return self._last_drain_report

    def _on_emitter_exit(self, emitter: EventEmitter, exc: Exception | None) -> None:
        """Internal lifecycle hook called when an emitter thread exits.

        Kept intentionally lightweight so subclasses/supervisors can observe
        emitter termination without joining or restarting from the emitter thread.
        """
        if exc is not None:
            logger.debug("Emitter for %r exited with exception: %r", emitter.watch, exc)

    def _add_emitter(self, emitter: EventEmitter) -> None:
        emitter._on_exit = self._on_emitter_exit  # noqa: SLF001
        self._emitter_for_watch[emitter.watch] = emitter
        self._emitters.add(emitter)

    def _stop_and_join_emitters(self, emitters: list[EventEmitter]) -> None:
        """Stop all given emitters first, then join them outside ``self._lock``.

        Stopping all emitters before joining lets them unblock concurrently
        rather than waiting sequentially for each emitter's poll timeout.
        """
        for emitter in emitters:
            # Guard against calling stop() twice on an already-stopped emitter.
            if emitter.should_keep_running():
                emitter.stop()
        for emitter in emitters:
            with contextlib.suppress(RuntimeError):
                emitter.join()

    def _remove_emitter(self, emitter: EventEmitter) -> None:
        del self._emitter_for_watch[emitter.watch]
        self._emitters.remove(emitter)
        if emitter.should_keep_running():
            emitter.stop()
        with contextlib.suppress(RuntimeError):
            emitter.join()

    def _detach_emitters(self) -> list[EventEmitter]:
        """Detach and return all emitters; caller must hold ``self._lock``."""
        emitters = list(self._emitters)
        self._emitters.clear()
        self._emitter_for_watch.clear()
        return emitters

    def _clear_emitters(self) -> None:
        """Detach all emitters under ``self._lock``, then stop and join them unlocked."""
        with self._lock:
            emitters = self._detach_emitters()
        self._stop_and_join_emitters(emitters)

    @property
    def drain_completed(self) -> bool | None:
        """Whether the most recent ``stop(drain=True)`` confirmed all queued events
        were dispatched before shutdown.

        Returns ``None`` if ``stop(drain=True)`` has not been called, ``True`` if the
        drain sentinel was processed by the dispatcher, or ``False`` if draining timed
        out, the dispatcher was not running, or ``stop(drain=True)`` was called from
        the dispatcher thread itself.  In failure-isolation mode it additionally
        requires that no delivery was still waiting for a retry deadline; use
        :attr:`last_drain_report` for the individual dispositions.
        """
        return self._drain_completed

    def _register_subscription(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch,
        policy: FailureIsolationPolicy | None = None,
    ) -> HandlerSubscription:
        key = (watch, event_handler)
        subscription = self._subscriptions.get(key)
        if subscription is not None and subscription.active:
            if policy is not None:
                subscription.policy = policy
            return subscription
        self._subscription_generations += 1
        subscription = HandlerSubscription(
            handler=event_handler,
            watch=watch,
            generation=self._subscription_generations,
            policy=policy or self._default_policy,
        )
        self._subscriptions[key] = subscription
        self._subscription_history.append(subscription)
        return subscription

    def _subscription_for(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch,
    ) -> HandlerSubscription | None:
        return self._subscriptions.get((watch, event_handler))

    def _latest_subscription_for(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch,
    ) -> HandlerSubscription | None:
        subscription = self._subscription_for(event_handler, watch)
        if subscription is not None:
            return subscription
        for candidate in reversed(self._subscription_history):
            if candidate.handler is event_handler and (candidate.watch is watch or candidate.watch == watch):
                return candidate
        return None

    def _add_handler_for_watch(self, event_handler: FileSystemEventHandler, watch: ObservedWatch) -> None:
        self._handlers[watch].add(event_handler)
        self._register_subscription(event_handler, watch)

    def _remove_handlers_for_watch(self, watch: ObservedWatch) -> None:
        subscriptions = [
            subscription
            for subscription in self._subscriptions.values()
            if subscription.watch is watch or subscription.watch == watch
        ]
        for subscription in subscriptions:
            self._remove_subscription(subscription)
        del self._handlers[watch]

    def _remove_subscription(
        self,
        subscription: HandlerSubscription,
        *,
        reason: str | None = None,
    ) -> None:
        """Detach a subscription and make its unsettled deliveries explicit."""
        key = (subscription.watch, subscription.handler)
        current = self._subscriptions.get(key)
        if current is subscription:
            del self._subscriptions[key]
        if subscription.active:
            subscription.status = (
                SubscriptionStatus.STOPPED if self._stopping else SubscriptionStatus.UNSUBSCRIBED
            )
        cancellation_reason = reason or ("observer_stopped" if self._stopping else "unsubscribed")
        self._cancel_records_for_subscription(subscription, cancellation_reason)

    def _cancel_records_for_subscription(
        self,
        subscription: HandlerSubscription,
        reason: str,
    ) -> list[DispatchRecord]:
        cancelled: list[DispatchRecord] = []
        with self._delivery_lock:
            for record in self._delivery_records:
                if record.subscription is not subscription:
                    continue
                if record.status in (DispatchStatus.PENDING, DispatchStatus.RETRYING):
                    record.status = DispatchStatus.CANCELLED
                    record.cancellation_reason = reason
                    record.retry_at = None
                    cancelled.append(record)
        return cancelled

    @property
    def subscriptions(self) -> tuple[HandlerSubscription, ...]:
        """Active subscriptions."""
        with self._lock:
            return tuple(self._subscriptions.values())

    @property
    def all_subscriptions(self) -> tuple[HandlerSubscription, ...]:
        """Every subscription created by this observer, including detached ones."""
        with self._lock:
            return tuple(self._subscription_history)

    @property
    def subscription_history(self) -> tuple[HandlerSubscription, ...]:
        return self.all_subscriptions

    def subscription_for(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch,
        *,
        include_inactive: bool = True,
    ) -> HandlerSubscription | None:
        """Return the subscription for a handler/watch pair, if any."""
        with self._lock:
            subscription = self._subscription_for(event_handler, watch)
            if subscription is None and include_inactive:
                subscription = self._latest_subscription_for(event_handler, watch)
        return subscription if subscription is not None and (include_inactive or subscription.active) else None

    def get_subscription(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch,
        *,
        include_inactive: bool = True,
    ) -> HandlerSubscription | None:
        return self.subscription_for(event_handler, watch, include_inactive=include_inactive)

    def _record_matches(
        self,
        record: DispatchRecord,
        *,
        handler: FileSystemEventHandler | None = None,
        watch: ObservedWatch | None = None,
        event: FileSystemEvent | None = None,
        subscription: HandlerSubscription | None = None,
    ) -> bool:
        if subscription is not None and record.subscription is not subscription:
            return False
        if handler is not None and record.handler is not handler:
            return False
        if watch is not None and record.watch is not watch and record.watch != watch:
            return False
        return event is None or record.event is event or record.event == event

    def dispatch_records(
        self,
        *,
        handler: FileSystemEventHandler | None = None,
        watch: ObservedWatch | None = None,
        event: FileSystemEvent | None = None,
        subscription: HandlerSubscription | None = None,
        status: DispatchStatus | str | None = None,
        include_succeeded: bool = True,
    ) -> tuple[DispatchRecord, ...]:
        """Query delivery ledger entries, newest last."""
        with self._delivery_lock:
            records = [
                record
                for record in self._delivery_records
                if self._record_matches(
                    record,
                    handler=handler,
                    watch=watch,
                    event=event,
                    subscription=subscription,
                )
            ]
        if status is not None:
            wanted = DispatchStatus(status)
            records = [record for record in records if record.status is wanted]
        if not include_succeeded:
            records = [record for record in records if record.status is not DispatchStatus.SUCCEEDED]
        return tuple(records)

    def get_dispatch_status(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch | None = None,
        event: FileSystemEvent | None = None,
    ) -> DispatchRecord | None:
        """Return the latest delivery record for a handler (and optional filters)."""
        records = self.dispatch_records(handler=event_handler, watch=watch, event=event)
        return records[-1] if records else None

    def get_delivery(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch | None = None,
        event: FileSystemEvent | None = None,
    ) -> DispatchRecord | None:
        return self.get_dispatch_status(event_handler, watch, event)

    def dispatch_status(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch | None = None,
        event: FileSystemEvent | None = None,
    ) -> DispatchRecord | None:
        return self.get_dispatch_status(event_handler, watch, event)

    def pending_dispatches(
        self,
        *,
        handler: FileSystemEventHandler | None = None,
        watch: ObservedWatch | None = None,
        subscription: HandlerSubscription | None = None,
        event: FileSystemEvent | None = None,
        include_quarantined: bool = True,
        now: float | None = None,
    ) -> tuple[DispatchRecord, ...]:
        """Return deliveries that have not reached a terminal healthy disposition.

        By default this includes both deliveries waiting for their retry deadline
        and quarantined deliveries awaiting manual review.  Quarantined records
        are skipped by retry processing and never block other subscriptions.
        """
        records = self.dispatch_records(handler=handler, watch=watch, subscription=subscription, event=event)
        selected: list[DispatchRecord] = []
        for record in records:
            if record.status is DispatchStatus.PENDING:
                selected.append(record)
            elif include_quarantined and record.status is DispatchStatus.QUARANTINED:
                selected.append(record)
        return tuple(selected)

    def unresolved_dispatches(
        self,
        *,
        handler: FileSystemEventHandler | None = None,
        watch: ObservedWatch | None = None,
        subscription: HandlerSubscription | None = None,
        event: FileSystemEvent | None = None,
        include_quarantined: bool = True,
    ) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(
            handler=handler,
            watch=watch,
            subscription=subscription,
            event=event,
            include_quarantined=include_quarantined,
        )

    def outstanding_dispatches(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(**kwargs)

    def unresolved(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(**kwargs)

    def get_unresolved(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(**kwargs)

    def unhandled(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(**kwargs)

    def get_pending_dispatches(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(**kwargs)

    def pending_events(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(**kwargs)

    def get_pending_events(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(**kwargs)

    def pending_records(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(**kwargs)

    def pending(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(**kwargs)

    def retry_waiting_dispatches(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.pending_dispatches(include_quarantined=False, **kwargs)

    def due_dispatches(self, now: float | None = None) -> tuple[DispatchRecord, ...]:
        current = self._retry_clock() if now is None else now
        return tuple(
            record
            for record in self.dispatch_records()
            if record.status is DispatchStatus.PENDING and record.is_due(current)
        )

    def not_due_dispatches(self, now: float | None = None) -> tuple[DispatchRecord, ...]:
        current = self._retry_clock() if now is None else now
        return tuple(
            record
            for record in self.dispatch_records()
            if record.status is DispatchStatus.PENDING and not record.is_due(current)
        )

    def quarantined_dispatches(
        self,
        *,
        handler: FileSystemEventHandler | None = None,
        watch: ObservedWatch | None = None,
        subscription: HandlerSubscription | None = None,
        event: FileSystemEvent | None = None,
    ) -> tuple[DispatchRecord, ...]:
        return tuple(
            record
            for record in self.dispatch_records(
                handler=handler,
                watch=watch,
                subscription=subscription,
                event=event,
            )
            if record.status is DispatchStatus.QUARANTINED
        )

    def dead_letters(
        self,
        *,
        handler: FileSystemEventHandler | None = None,
        watch: ObservedWatch | None = None,
        subscription: HandlerSubscription | None = None,
        event: FileSystemEvent | None = None,
    ) -> tuple[DispatchRecord, ...]:
        return self.quarantined_dispatches(
            handler=handler,
            watch=watch,
            subscription=subscription,
            event=event,
        )

    def get_quarantined_dispatches(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.quarantined_dispatches(**kwargs)

    def quarantined_records(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.quarantined_dispatches(**kwargs)

    def quarantined(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.quarantined_dispatches(**kwargs)

    def manual_review_dispatches(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.quarantined_dispatches(**kwargs)

    def get_quarantined(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.quarantined_dispatches(**kwargs)

    def cancelled_dispatches(
        self,
        *,
        handler: FileSystemEventHandler | None = None,
        watch: ObservedWatch | None = None,
        subscription: HandlerSubscription | None = None,
        event: FileSystemEvent | None = None,
    ) -> tuple[DispatchRecord, ...]:
        return tuple(
            record
            for record in self.dispatch_records(
                handler=handler,
                watch=watch,
                subscription=subscription,
                event=event,
            )
            if record.status is DispatchStatus.CANCELLED
        )

    def canceled_dispatches(self, **kwargs: Any) -> tuple[DispatchRecord, ...]:
        return self.cancelled_dispatches(**kwargs)

    def get_attempts(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch | None = None,
        event: FileSystemEvent | None = None,
    ) -> tuple[DispatchAttempt, ...]:
        record = self.get_dispatch_status(event_handler, watch, event)
        return tuple(record.attempts) if record is not None else ()

    def attempts_for(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch | None = None,
        event: FileSystemEvent | None = None,
    ) -> tuple[DispatchAttempt, ...]:
        return self.get_attempts(event_handler, watch, event)

    def delivery_succeeded(
        self,
        event_handler: FileSystemEventHandler,
        watch: ObservedWatch | None = None,
        event: FileSystemEvent | None = None,
    ) -> bool:
        record = self.get_dispatch_status(event_handler, watch, event)
        return record is not None and record.succeeded

    @property
    def emitters(self) -> set[EventEmitter]:
        """Returns event emitter created by this observer."""
        return self._emitters

    def start(self) -> None:
        """Starts the observer thread and all scheduled emitters under synchronization lock.

        Overrides :meth:`watchdog.utils.BaseThread.start` to guarantee atomicity between
        observer startup and concurrent :meth:`schedule` invocations (prevents #1044).
        If the observer is already running, logs a warning and returns.
        """
        with self._lock:
            if not self.is_alive():
                super().start()
                return
        logger.warning("Observer is already running")

    def on_thread_start(self) -> None:
        """Start all scheduled emitters before the observer thread begins dispatching."""
        with self._lock:
            for emitter in self._emitters.copy():
                try:
                    emitter.start()
                except Exception:
                    self._remove_emitter(emitter)
                    raise

    def __enter__(self) -> Self:
        """Context manager entry. Starts the observer if not already running."""
        if not self.is_alive():
            self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        """Context manager exit. Stops the observer and waits for it to finish."""
        if self.is_alive():
            self.stop()
            self.join()

    def schedule(
        self,
        event_handler: FileSystemEventHandler,
        path: str | Path,
        *,
        recursive: bool = False,
        event_filter: list[type[FileSystemEvent]] | None = None,
        follow_symlink: bool = False,
        policy: FailureIsolationPolicy | None = None,
        max_attempts: int | None = None,
        max_retries: int | None = None,
        retry_limit: int | None = None,
        max_retry_attempts: int | None = None,
        retry_delay: Seconds | None = None,
        retry_interval: Seconds | None = None,
        retry_delay_seconds: Seconds | None = None,
        failure_policy: FailureIsolationPolicy | None = None,
    ) -> ObservedWatch:
        """Schedules watching a path and calls appropriate methods specified
        in the given event handler in response to file system events.

        :param event_handler:
            An event handler instance that has appropriate event handling
            methods which will be called by the observer in response to
            file system events.
        :type event_handler:
            :class:`watchdog.events.FileSystemEventHandler` or a subclass
        :param path:
            Directory or file path that will be monitored.
        :type path:
            ``str`` or :class:`pathlib.Path`
        :param recursive:
            ``True`` if events will be emitted for sub-directories
            traversed recursively; ``False`` otherwise.
        :type recursive:
            ``bool``
        :param event_filter:
            Collection of event types to emit, or None for no filtering (default).
        :type event_filter:
            Iterable[:class:`watchdog.events.FileSystemEvent`] | None
        :param follow_symlink:
            ``True`` if symlinks should be followed; ``False`` otherwise.
        :type follow_symlink:
            ``bool``
        :param policy:
            Optional failure-isolation retry policy for this subscription.
        :param max_attempts:
            Total attempts for this subscription when failure isolation is on.
        :param max_retries:
            Number of retries after the initial attempt for this subscription.
        :param retry_delay:
            Seconds to wait before a failed subscription becomes retryable.
        :return:
            An :class:`ObservedWatch` object instance representing
            a watch.
        """
        with self._lock:
            if self._draining:
                error = "Cannot schedule a watch while the observer is draining"
                raise RuntimeError(error)

            if policy is None:
                policy = failure_policy
            if max_attempts is None:
                max_attempts = max_retry_attempts
            if retry_delay is None:
                retry_delay = retry_delay_seconds

            subscription_policy: FailureIsolationPolicy | None = None
            if any(
                value is not None
                for value in (policy, max_attempts, max_retries, retry_limit, retry_delay, retry_interval)
            ):
                subscription_policy = self._normalize_policy(
                    policy=policy or self._default_policy,
                    max_attempts=max_attempts,
                    max_retries=max_retries,
                    retry_limit=retry_limit,
                    retry_delay=retry_delay,
                    retry_interval=retry_interval,
                )
                if not self._failure_isolation_was_explicit:
                    self._failure_isolation = True

            watch = ObservedWatch(path, recursive=recursive, event_filter=event_filter, follow_symlink=follow_symlink)

            # If we don't have an emitter for this watch already, create it.
            if watch not in self._emitter_for_watch:
                emitter = self._emitter_class(
                    self.event_queue,
                    watch,
                    timeout=self.timeout,
                    event_filter=event_filter,
                    **self._emitter_kwargs,
                )
                # Register the emitter and its exit hook before starting so an
                # immediate failure in run() always sees a registered emitter.
                self._add_emitter(emitter)
                try:
                    if self.is_alive() and self.should_keep_running():
                        emitter.start()
                except BaseException:
                    self._remove_emitter(emitter)
                    raise
            self._handlers[watch].add(event_handler)
            self._register_subscription(event_handler, watch, subscription_policy)
            self._watches.add(watch)
        return watch

    def add_handler_for_watch(self, event_handler: FileSystemEventHandler, watch: ObservedWatch) -> None:
        """Adds a handler for the given watch.

        :param event_handler:
            An event handler instance that has appropriate event handling
            methods which will be called by the observer in response to
            file system events.
        :type event_handler:
            :class:`watchdog.events.FileSystemEventHandler` or a subclass
        :param watch:
            The watch to add a handler for.
        :type watch:
            An instance of :class:`ObservedWatch` or a subclass of
            :class:`ObservedWatch`
        """
        with self._lock:
            self._add_handler_for_watch(event_handler, watch)

    def remove_handler_for_watch(self, event_handler: FileSystemEventHandler, watch: ObservedWatch) -> None:
        """Removes a handler for the given watch.

        :param event_handler:
            An event handler instance that has appropriate event handling
            methods which will be called by the observer in response to
            file system events.
        :type event_handler:
            :class:`watchdog.events.FileSystemEventHandler` or a subclass
        :param watch:
            The watch to remove a handler for.
        :type watch:
            An instance of :class:`ObservedWatch` or a subclass of
            :class:`ObservedWatch`
        """
        with self._lock:
            # Use .get() rather than indexing: _handlers is a defaultdict, so
            # indexing it here would resurrect a watch that unschedule() already
            # removed, leaving a permanent empty-set entry behind.
            self._handlers.get(watch, set()).remove(event_handler)
            subscription = self._subscription_for(event_handler, watch)
            if subscription is not None:
                self._remove_subscription(subscription)

    def unschedule(self, watch: ObservedWatch) -> None:
        """Unschedules a watch.

        :param watch:
            The watch to unschedule.
        :type watch:
            An instance of :class:`ObservedWatch` or a subclass of
            :class:`ObservedWatch`
        """
        with self._lock:
            emitter = self._emitter_for_watch[watch]
            subscriptions = [
                subscription
                for subscription in self._subscriptions.values()
                if subscription.watch is watch or subscription.watch == watch
            ]
            for subscription in subscriptions:
                self._remove_subscription(subscription)
            del self._handlers[watch]
            self._remove_emitter(emitter)
            self._watches.remove(watch)

    def unschedule_all(self) -> None:
        """Unschedules all watches and detaches all associated event handlers."""
        with self._lock:
            for subscription in list(self._subscriptions.values()):
                self._remove_subscription(subscription)
            self._handlers.clear()
            self._watches.clear()
            emitters = self._detach_emitters()
        self._stop_and_join_emitters(emitters)

    def _new_dispatch_record(
        self,
        subscription: HandlerSubscription,
        event: FileSystemEvent,
    ) -> DispatchRecord:
        with self._delivery_lock:
            self._delivery_ids += 1
            record = DispatchRecord(
                id=self._delivery_ids,
                subscription=subscription,
                event=event,
            )
            self._delivery_records.append(record)
            return record

    def _cancellation_reason(self) -> str:
        if self._stopping:
            return "observer_stopped"
        return "unsubscribed"

    def _attempt_delivery(
        self,
        record: DispatchRecord,
        *,
        now: float | None = None,
    ) -> bool:
        """Run one delivery attempt and update its ledger entry.

        The handler is always called as ``handler.dispatch(event)`` with the
        original event object.  No lock is held while user code runs.
        """
        with self._delivery_lock:
            if record._in_flight or record.status not in (DispatchStatus.PENDING, DispatchStatus.RETRYING):
                return False
            subscription = record.subscription
            if not subscription.active or self._stopping:
                record.status = DispatchStatus.CANCELLED
                record.retry_at = None
                record.cancellation_reason = self._cancellation_reason()
                return False
            record._in_flight = True
            record.status = DispatchStatus.RETRYING
            record.retry_at = None
            started_at = self._retry_clock() if now is None else now

        event = record.event
        watch = record.watch
        event.watch_path = watch.path
        number = record.attempt_count + 1

        try:
            self._call_handler(record.handler, event)
        except Exception as exc:
            shutdown_requested = isinstance(exc, WatchdogShutdownError)
            if shutdown_requested:
                with self._lock:
                    self._stopping = True
            finished_at = self._retry_clock() if now is None else now
            retry_at: float | None = None
            with self._delivery_lock:
                record.attempts.append(
                    DispatchAttempt(
                        number=number,
                        started_at=started_at,
                        finished_at=finished_at,
                        succeeded=False,
                        error=exc,
                    )
                )
                record.last_error = exc
                if not subscription.active or self._stopping:
                    record.status = DispatchStatus.CANCELLED
                    record.cancellation_reason = self._cancellation_reason()
                elif len(record.attempts) >= record.max_attempts:
                    record.status = DispatchStatus.QUARANTINED
                    record.retry_at = None
                else:
                    retry_at = finished_at + subscription.policy.retry_delay
                    record.retry_at = retry_at
                    record.status = DispatchStatus.PENDING
                record.attempts[-1] = DispatchAttempt(
                    number=number,
                    started_at=started_at,
                    finished_at=finished_at,
                    succeeded=False,
                    error=exc,
                    retry_at=retry_at,
                )
                record._in_flight = False
            if shutdown_requested:
                self._cancel_pending("observer_stopped")
                raise
            logger.exception(
                "Handler %r failed while handling %r for watch %r",
                record.handler,
                event,
                watch,
            )
            return False
        except BaseException as exc:
            finished_at = self._retry_clock() if now is None else now
            with self._delivery_lock:
                record.attempts.append(
                    DispatchAttempt(
                        number=number,
                        started_at=started_at,
                        finished_at=finished_at,
                        succeeded=False,
                        error=exc,
                    )
                )
                record.last_error = exc
                record.status = DispatchStatus.CANCELLED
                record.retry_at = None
                record.cancellation_reason = "observer_stopped"
                record._in_flight = False
            with self._lock:
                self._stopping = True
            self._cancel_pending("observer_stopped")
            raise
        else:
            finished_at = self._retry_clock() if now is None else now
            with self._delivery_lock:
                record.attempts.append(
                    DispatchAttempt(
                        number=number,
                        started_at=started_at,
                        finished_at=finished_at,
                        succeeded=True,
                    )
                )
                record.status = DispatchStatus.SUCCEEDED
                record.retry_at = None
                record.cancellation_reason = None
                record.last_error = None
                record._in_flight = False
            return True

    @staticmethod
    def _call_handler(
        handler: FileSystemEventHandler | Callable[[FileSystemEvent], None],
        event: FileSystemEvent,
    ) -> None:
        """Keep the legacy ``handler.dispatch(event)`` path, and accept plain callbacks."""
        dispatch = getattr(handler, "dispatch", None) if hasattr(type(handler), "dispatch") else None
        if dispatch is None:
            instance_dict = getattr(handler, "__dict__", None)
            if isinstance(instance_dict, dict):
                dispatch = instance_dict.get("dispatch")
        if callable(dispatch):
            dispatch(event)
        elif callable(handler):
            handler(event)
        else:
            error = f"event handler must be callable or provide dispatch(): {handler!r}"
            raise TypeError(error)

    def _dispatch_event_isolated(self, event: FileSystemEvent, watch: ObservedWatch) -> None:
        def subscription_order(handler: FileSystemEventHandler) -> float:
            subscription = self._subscription_for(handler, watch)
            return float(subscription.generation) if subscription is not None else float("inf")

        with self._lock:
            handlers = list(self._handlers.get(watch, ()))
            handlers.sort(key=subscription_order)

        for handler in handlers:
            with self._lock:
                subscription = self._latest_subscription_for(handler, watch)
                if subscription is None:
                    continue
                stopping = self._stopping
                is_registered = handler in self._handlers.get(watch, ())
                cancellation_reason: str | None = None
                if not subscription.active:
                    cancellation_reason = (
                        "observer_stopped" if subscription.status is SubscriptionStatus.STOPPED else "unsubscribed"
                    )
                elif not is_registered:
                    continue
                elif stopping:
                    cancellation_reason = "observer_stopped"
            if cancellation_reason is not None:
                record = self._new_dispatch_record(subscription, event)
                with self._delivery_lock:
                    record.status = DispatchStatus.CANCELLED
                    record.cancellation_reason = cancellation_reason
                continue
            record = self._new_dispatch_record(subscription, event)
            self._attempt_delivery(record)

    def retry_due_dispatches(
        self,
        now: float | None = None,
        *,
        force: bool = False,
    ) -> tuple[DispatchRecord, ...]:
        """Run one pass of due retries, independently for each subscription.

        Newly rescheduled retries are not run again in the same pass, making
        retry processing deterministic for callers that drive it manually.
        """
        current = self._retry_clock() if now is None else now
        with self._delivery_lock:
            due = [
                record
                for record in self._delivery_records
                if record.status is DispatchStatus.PENDING
                and (force or (record.retry_at is not None and record.retry_at <= current))
            ]

        processed: list[DispatchRecord] = []
        for record in due:
            self._attempt_delivery(record, now=current)
            processed.append(record)
        return tuple(processed)

    def process_due_retries(
        self,
        now: float | None = None,
        *,
        force: bool = False,
    ) -> tuple[DispatchRecord, ...]:
        return self.retry_due_dispatches(now, force=force)

    def dispatch_due_retries(
        self,
        now: float | None = None,
        *,
        force: bool = False,
    ) -> tuple[DispatchRecord, ...]:
        return self.retry_due_dispatches(now, force=force)

    def retry_pending(self, now: float | None = None, *, force: bool = False) -> tuple[DispatchRecord, ...]:
        """Alias for processing retries whose deadline has arrived."""
        return self.retry_due_dispatches(now, force=force)

    def retry_pending_dispatches(
        self,
        now: float | None = None,
        *,
        force: bool = False,
    ) -> tuple[DispatchRecord, ...]:
        return self.retry_due_dispatches(now, force=force)

    def tick(self, now: float | None = None, *, force: bool = False) -> tuple[DispatchRecord, ...]:
        """Advance one deterministic retry pass (useful for scripted tests)."""
        return self.retry_due_dispatches(now, force=force)

    def run_pending(self, now: float | None = None, *, force: bool = False) -> tuple[DispatchRecord, ...]:
        return self.retry_due_dispatches(now, force=force)

    def _next_retry_timeout(self) -> float | None:
        with self._delivery_lock:
            deadlines = [
                record.retry_at
                for record in self._delivery_records
                if record.status is DispatchStatus.PENDING and record.retry_at is not None
            ]
        if not deadlines:
            return None
        return max(0.0, min(deadlines) - self._retry_clock())

    @property
    def next_retry_at(self) -> float | None:
        with self._delivery_lock:
            deadlines = [
                record.retry_at
                for record in self._delivery_records
                if record.status is DispatchStatus.PENDING and record.retry_at is not None
            ]
        return min(deadlines) if deadlines else None

    def _cancel_pending(self, reason: str) -> tuple[DispatchRecord, ...]:
        cancelled: list[DispatchRecord] = []
        with self._delivery_lock:
            for record in self._delivery_records:
                if record.status in (DispatchStatus.PENDING, DispatchStatus.RETRYING):
                    record.status = DispatchStatus.CANCELLED
                    record.retry_at = None
                    record.cancellation_reason = reason
                    cancelled.append(record)
        return tuple(cancelled)

    def _build_drain_report(self) -> DrainReport:
        with self._delivery_lock:
            records = tuple(self._delivery_records)
            succeeded = tuple(record for record in records if record.status is DispatchStatus.SUCCEEDED)
            pending = tuple(
                record
                for record in records
                if record.status in (DispatchStatus.PENDING, DispatchStatus.RETRYING)
            )
            quarantined = tuple(record for record in records if record.status is DispatchStatus.QUARANTINED)
            cancelled = tuple(record for record in records if record.status is DispatchStatus.CANCELLED)
        return DrainReport(
            records=records,
            succeeded=succeeded,
            pending=pending,
            quarantined=quarantined,
            cancelled=cancelled,
        )

    def _drain_event_queue(self, drain_timeout: float | None) -> bool:
        """Stop all emitters and wait for already-queued events to finish dispatching.

        Returns ``True`` only when the dispatcher thread actually processes the
        FIFO drain sentinel, confirming all prior events were dispatched.
        """
        if drain_timeout is not None and (
            isinstance(drain_timeout, bool) or not isinstance(drain_timeout, (int, float))
        ):
            error = f"drain_timeout must be a float or None (got {drain_timeout!r})"
            raise TypeError(error)

        if threading.current_thread() is self:
            logger.warning("stop(drain=True) called from observer dispatch thread; skipping drain to avoid deadlock")
            return False

        # Mark draining under self._lock before snapshotting emitters so concurrent
        # schedule() calls cannot start new emitters outside the drain barrier.
        # Stop and join emitters outside self._lock while handlers remain registered,
        # so running handlers can still call schedule()/unschedule() without deadlocking.
        with self._lock:
            self._draining = True
            emitters = list(self._emitters)
        self._stop_and_join_emitters(emitters)

        if not self.is_alive():
            if self._failure_isolation:
                self._last_drain_report = self._build_drain_report()
            return False

        if self._failure_isolation:
            # Run every retry whose deadline has passed before taking the final
            # snapshot.  Future retries stay visible in the report as pending.
            while True:
                processed = self.retry_due_dispatches()
                if not processed:
                    break
            self._last_drain_report = self._build_drain_report()

        # Check exit state, coalesce concurrent drains onto one active sentinel, and
        # enqueue atomically under self._drain_lock.
        with self._drain_lock:
            if self._dispatcher_exited:
                if self._failure_isolation:
                    self._last_drain_report = self._build_drain_report()
                return False
            if self._active_drain is None:
                self._active_drain = _DrainSentinel()
                self.event_queue.put(self._active_drain)
            sentinel = self._active_drain

        sentinel.done_event.wait(timeout=drain_timeout)
        if self._failure_isolation:
            report = self._last_drain_report or self._build_drain_report()
            self._last_drain_report = report
            # Once draining has finished, pending deliveries can no longer be
            # retried.  Their state is explicit instead of looking eternally queued.
            with self._lock:
                self._stopping = True
            self._cancel_pending("observer_stopped")
            return sentinel.completed and not report.pending
        return sentinel.completed

    def stop(self, *, drain: bool = False, drain_timeout: float | None = None) -> None:
        """Signals the observer to stop.

        Draining must occur here rather than in :meth:`on_thread_stop` because
        :meth:`watchdog.utils.BaseThread.stop` sets ``_stopped_event`` first, which
        immediately ends the dispatcher loop.

        :param drain:
            If ``True``, stops and joins all active emitters first so no new OS
            events are produced, waits for already-queued events to be dispatched
            to registered handlers, and then clears handlers and stops the
            dispatcher thread. Defaults to ``False`` (immediate stop).
        :param drain_timeout:
            Maximum time in seconds to wait for queued events to drain after
            emitters have stopped when ``drain=True`` (does not bound emitter
            shutdown/join time). ``None`` (the default) waits indefinitely with
            no deadline. Ignored when ``drain=False``.
        """
        if drain:
            self._drain_completed = self._drain_event_queue(drain_timeout)
            if self._failure_isolation:
                if self._last_drain_report is None:
                    self._last_drain_report = self._build_drain_report()
                with self._lock:
                    self._stopping = True
                self._cancel_pending("observer_stopped")
        else:
            self._drain_completed = None
            if self._failure_isolation:
                with self._lock:
                    self._stopping = True
                self._cancel_pending("observer_stopped")
        super().stop()

    def on_thread_stop(self) -> None:
        self.unschedule_all()

    def dispatch_event(self, event: FileSystemEvent, watch: ObservedWatch) -> None:
        """Deliver one event to the handlers of a watch.

        In the default mode, a handler exception propagates immediately.  In
        failure-isolation mode, each subscription is attempted independently.
        """
        if self._failure_isolation:
            self._dispatch_event_isolated(event, watch)
            self.retry_due_dispatches()
            return
        with self._lock:
            handlers = list(self._handlers.get(watch, ()))
        for handler in handlers:
            with self._lock:
                is_active = handler in self._handlers.get(watch, ())
            if is_active:
                event.watch_path = watch.path
                self._call_handler(handler, event)

    def dispatch_events(self, event_queue: EventQueue) -> None:
        if self._failure_isolation:
            self.retry_due_dispatches()
            timeout = self._next_retry_timeout()
            entry = event_queue.get(block=True, timeout=timeout)
        else:
            entry = event_queue.get(block=True)
        try:
            # Fast-path ordinary (event, watch) tuples past control-item checks.
            if type(entry) is not tuple:
                if entry is EventDispatcher.stop_event:
                    return
                if isinstance(entry, _DrainSentinel):
                    entry.completed = True
                    entry.done_event.set()
                    return

            event, watch = entry

            if watch.is_file:
                target = watch.resolved_path
                src_path = (
                    os.path.realpath(os.path.abspath(event.src_path))
                    if watch.follow_symlink
                    else os.path.abspath(event.src_path)
                )
                dest_path = None
                if isinstance(event, FileSystemMovedEvent) and event.dest_path:
                    dest_path = (
                        os.path.realpath(os.path.abspath(event.dest_path))
                        if watch.follow_symlink
                        else os.path.abspath(event.dest_path)
                    )
                if src_path != target and dest_path != target:
                    return

            # To allow unschedule/stop and safe removal of event handlers
            # within event handlers itself, check if the handler is still
            # registered before dispatching.
            # Use .get() rather than indexing: _handlers is a defaultdict, so
            # indexing it here would resurrect a watch that unschedule() removed
            # but whose events were already queued.
            # Handlers are dispatched without holding self._lock to avoid blocking
            # concurrent calls to schedule(), unschedule(), or stop().
            self.dispatch_event(event, watch)
        finally:
            event_queue.task_done()


class FailureIsolatingObserver(BaseObserver):
    """Convenience observer with failure isolation enabled by default."""

    def __init__(
        self,
        emitter_class: type[EventEmitter] = EventEmitter,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("failure_isolation", True)
        super().__init__(emitter_class, **kwargs)


FailureIsolationObserver = FailureIsolatingObserver
FailureIsolatedObserver = FailureIsolatingObserver
