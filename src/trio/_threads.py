from __future__ import annotations

import contextvars
import inspect
import queue as stdlib_queue
import threading
import weakref
from itertools import count
from typing import TYPE_CHECKING, Generic, TypeVar, cast

import attrs
import outcome
from attrs import define
from sniffio import current_async_library_cvar

import trio

from ._core import (
    RunVar,
    TrioToken,
    checkpoint,
    disable_ki_protection,
    enable_ki_protection,
    start_thread_soon,
)
from ._sync import CapacityLimiter, Event
from ._util import coroutine_or_error, final

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from typing_extensions import TypeVarTuple, Unpack

    from trio._core._traps import RaiseCancelT

    Ts = TypeVarTuple("Ts")

RetT = TypeVar("RetT")


class _ParentTaskData(threading.local):
    """Global due to Threading API, thread local storage for data related to the
    parent task of native Trio threads."""

    token: TrioToken
    abandon_on_cancel: bool
    cancel_register: list[RaiseCancelT | None]
    task_register: list[trio.lowlevel.Task | None]


PARENT_TASK_DATA = _ParentTaskData()

_limiter_local: RunVar[CapacityLimiter] = RunVar("limiter")
# I pulled this number out of the air; it isn't based on anything. Probably we
# should make some kind of measurements to pick a good value.
DEFAULT_LIMIT = 40
_thread_counter = count()


@define
class _ActiveThreadCount:
    count: int
    event: Event


_active_threads_local: RunVar[_ActiveThreadCount] = RunVar("active_threads")


def _begin_active_thread() -> None:
    try:
        active_threads_local = _active_threads_local.get()
    except LookupError:
        active_threads_local = _ActiveThreadCount(0, Event())
        _active_threads_local.set(active_threads_local)

    active_threads_local.count += 1


def _end_active_thread() -> None:
    active_threads_local = _active_threads_local.get()
    active_threads_local.count -= 1
    if active_threads_local.count == 0:
        active_threads_local.event.set()
        active_threads_local.event = Event()


async def wait_all_threads_completed() -> None:
    """Wait until no threads are still running tasks.

    This is intended to be used when testing code with trio.to_thread to
    make sure no tasks are still making progress in a thread. See the
    following code for a usage example::

        async def wait_all_settled():
            while True:
                await trio.testing.wait_all_threads_complete()
                await trio.testing.wait_all_tasks_blocked()
                if trio.testing.active_thread_count() == 0:
                    break
    """

    await checkpoint()

    try:
        active_threads_local = _active_threads_local.get()
    except LookupError:
        # If there would have been active threads, the
        # _active_threads_local would have been set
        return

    while active_threads_local.count != 0:
        await active_threads_local.event.wait()


def active_thread_count() -> int:
    """Returns the number of threads that are currently running a task

    See `trio.testing.wait_all_threads_completed`
    """
    try:
        return _active_threads_local.get().count
    except LookupError:
        return 0


def current_default_thread_limiter() -> CapacityLimiter:
    """Get the default `~trio.CapacityLimiter` used by
    `trio.to_thread.run_sync`.

    The most common reason to call this would be if you want to modify its
    :attr:`~trio.CapacityLimiter.total_tokens` attribute.

    """
    try:
        limiter = _limiter_local.get()
    except LookupError:
        limiter = CapacityLimiter(DEFAULT_LIMIT)
        _limiter_local.set(limiter)
    return limiter


# Eventually we might build this into a full-fledged deadlock-detection
# system; see https://github.com/python-trio/trio/issues/182
# But for now we just need an object to stand in for the thread, so we can
# keep track of who's holding the CapacityLimiter's token.
@attrs.frozen(eq=False, slots=False)
class ThreadPlaceholder:
    name: str


def _copy_outcome(result: outcome.Outcome[RetT]) -> outcome.Outcome[RetT]:
    if isinstance(result, outcome.Value):
        return outcome.Value(cast("RetT", result.value))
    if isinstance(result, outcome.Error):
        return outcome.Error(result.error)
    raise TypeError(f"unknown Outcome type {type(result)!r}")


_orphaned_results: weakref.WeakKeyDictionary[
    TrioToken,
    list[outcome.Outcome[object]],
] = weakref.WeakKeyDictionary()
_orphaned_results_lock = threading.Lock()


def _record_orphaned_result(
    token: TrioToken,
    result: outcome.Outcome[object],
) -> None:
    with _orphaned_results_lock:
        _orphaned_results.setdefault(token, []).append(result)


def _pop_orphaned_result_nowait() -> outcome.Outcome[object] | None:
    token = trio.lowlevel.current_trio_token()
    with _orphaned_results_lock:
        results = _orphaned_results.get(token)
        if not results:
            return None
        result = results.pop(0)
        if not results:
            del _orphaned_results[token]
        return result


@final
class ThreadResult(Generic[RetT]):
    """A credential for the eventual result of a worker thread.

    Create a `ThreadResult` before calling :func:`trio.to_thread.run_sync`
    with ``result_token=...``, or use :func:`trio.to_thread.start_sync` to
    start a thread and receive one immediately. The credential remains valid
    after the task that originally waited for the thread has been cancelled,
    so another task can wait for or inspect the final result.

    A credential can only be associated with one thread. It records the raw
    worker outcome separately from capacity-limiter release, so a failure
    raised by the worker remains available even if releasing the limiter
    fails or the original Trio run finishes before the release callback runs.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._bound = False
        self._thread_exited = False
        self._outcome: outcome.Outcome[RetT] | None = None
        self._final_outcome: outcome.Outcome[RetT] | None = None
        self._wait_cancelled = False
        self._limiter_released = False
        self._release_error: BaseException | None = None
        self._settled = False
        self._run_finished = False
        self._lot = trio.lowlevel.ParkingLot()

    def _bind(self) -> None:
        with self._lock:
            if self._bound:
                raise RuntimeError(
                    "this ThreadResult is already associated with a worker thread",
                )
            self._bound = True

    def _store_result_from_thread(
        self,
        result: outcome.Outcome[RetT],
    ) -> None:
        with self._lock:
            assert self._outcome is None
            self._thread_exited = True
            self._outcome = result

    def _finish_from_trio(
        self,
        final_outcome: outcome.Outcome[RetT],
        *,
        limiter_released: bool,
        release_error: BaseException | None,
    ) -> None:
        with self._lock:
            assert not self._settled
            self._final_outcome = final_outcome
            self._limiter_released = limiter_released
            self._release_error = release_error
            self._settled = True
        self._lot.unpark()

    def _finish_after_run_finished(self, exc: trio.RunFinishedError) -> None:
        with self._lock:
            if self._settled:
                return
            self._run_finished = True
            self._release_error = exc
            self._settled = True

    def _finish_before_start(
        self,
        final_outcome: outcome.Outcome[RetT],
        *,
        limiter_released: bool,
        release_error: BaseException | None,
    ) -> None:
        with self._lock:
            assert not self._settled
            if self._outcome is None:
                self._outcome = final_outcome
            self._final_outcome = final_outcome
            self._limiter_released = limiter_released
            self._release_error = release_error
            self._settled = True
        self._lot.unpark()

    def _note_wait_cancelled(self) -> None:
        with self._lock:
            self._wait_cancelled = True

    @property
    def thread_exited(self) -> bool:
        """Whether the worker function has returned or raised."""
        with self._lock:
            return self._thread_exited

    @property
    def result_ready(self) -> bool:
        """Whether the worker result is available to be read."""
        with self._lock:
            return self._outcome is not None or self._final_outcome is not None

    @property
    def wait_cancelled(self) -> bool:
        """Whether a waiter stopped waiting before the worker completed.

        This says nothing about whether the worker itself was cancelled;
        synchronous worker functions are not cancelled by Trio.
        """
        with self._lock:
            return self._wait_cancelled

    @property
    def limiter_released(self) -> bool:
        """Whether the capacity-limiter token has actually been released."""
        with self._lock:
            return self._limiter_released

    @property
    def settled(self) -> bool:
        """Whether no further result-delivery transitions can occur.

        This can be true while ``limiter_released`` is false if the Trio run
        finished before the limiter-release callback could run.
        """
        with self._lock:
            return self._settled

    @property
    def run_finished(self) -> bool:
        """Whether the original Trio run finished before result delivery."""
        with self._lock:
            return self._run_finished

    @property
    def outcome(self) -> outcome.Outcome[RetT] | None:
        """The raw worker outcome, if the worker has exited."""
        with self._lock:
            result = self._outcome or self._final_outcome
            return None if result is None else _copy_outcome(result)

    @property
    def release_error(self) -> BaseException | None:
        """The exception raised while releasing the limiter, if any."""
        with self._lock:
            return self._release_error

    def wait_nowait(self) -> RetT:
        """Read the worker result without blocking.

        Raises `trio.WouldBlock` if the worker has not exited yet. This can
        return a value before the limiter token has been released.
        """
        with self._lock:
            result = self._final_outcome or self._outcome
            if result is None:
                raise trio.WouldBlock
            result = _copy_outcome(result)
        return result.unwrap()

    async def wait(self) -> RetT:
        """Wait for the worker result and for limiter release to settle.

        Cancelling this wait does not cancel the worker or discard its
        result. A later call to :meth:`wait` or :meth:`wait_nowait` can still
        read it.
        """
        if not self._bound:
            raise RuntimeError(
                "this ThreadResult is not associated with a worker thread",
            )

        try:
            await trio.lowlevel.checkpoint_if_cancelled()
            while True:
                with self._lock:
                    if self._settled:
                        result = self._final_outcome or self._outcome
                        if result is None:
                            raise trio.RunFinishedError(
                                "the worker result was lost before Trio shut down",
                            )
                        result = _copy_outcome(result)
                        return result.unwrap()
                await self._lot.park()
        except trio.Cancelled:
            self._note_wait_cancelled()
            raise


# Types for the to_thread_run_sync message loop
@attrs.frozen(eq=False, slots=False)
class Run(Generic[RetT]):  # type: ignore[explicit-any]
    afn: Callable[..., Awaitable[RetT]]  # type: ignore[explicit-any]
    args: tuple[object, ...]
    context: contextvars.Context = attrs.field(
        init=False,
        factory=contextvars.copy_context,
    )
    queue: stdlib_queue.SimpleQueue[outcome.Outcome[RetT]] = attrs.field(
        init=False,
        factory=stdlib_queue.SimpleQueue,
    )

    @disable_ki_protection
    async def unprotected_afn(self) -> RetT:
        coro = coroutine_or_error(self.afn, *self.args)
        return await coro

    async def run(self) -> None:
        # we use extra checkpoints to pick up and reset any context changes
        task = trio.lowlevel.current_task()
        old_context = task.context
        task.context = self.context.copy()
        await trio.lowlevel.cancel_shielded_checkpoint()
        result = await outcome.acapture(self.unprotected_afn)
        task.context = old_context
        await trio.lowlevel.cancel_shielded_checkpoint()
        self.queue.put_nowait(result)

    async def run_system(self) -> None:
        result = await outcome.acapture(self.unprotected_afn)
        self.queue.put_nowait(result)

    def run_in_host_task(self, token: TrioToken) -> None:
        task_register = PARENT_TASK_DATA.task_register

        def in_trio_thread() -> None:
            task = task_register[0]
            assert task is not None, "guaranteed by abandon_on_cancel semantics"
            trio.lowlevel.reschedule(task, outcome.Value(self))

        token.run_sync_soon(in_trio_thread)

    def run_in_system_nursery(self, token: TrioToken) -> None:
        def in_trio_thread() -> None:
            try:
                trio.lowlevel.spawn_system_task(
                    self.run_system,
                    name=self.afn,
                    context=self.context,
                )
            except RuntimeError:  # system nursery is closed
                self.queue.put_nowait(
                    outcome.Error(trio.RunFinishedError("system nursery is closed")),
                )

        token.run_sync_soon(in_trio_thread)


@attrs.frozen(eq=False, slots=False)
class RunSync(Generic[RetT]):  # type: ignore[explicit-any]
    fn: Callable[..., RetT]  # type: ignore[explicit-any]
    args: tuple[object, ...]
    context: contextvars.Context = attrs.field(
        init=False,
        factory=contextvars.copy_context,
    )
    queue: stdlib_queue.SimpleQueue[outcome.Outcome[RetT]] = attrs.field(
        init=False,
        factory=stdlib_queue.SimpleQueue,
    )

    @disable_ki_protection
    def unprotected_fn(self) -> RetT:
        ret = self.context.run(self.fn, *self.args)

        if inspect.iscoroutine(ret):
            # Manually close coroutine to avoid RuntimeWarnings
            ret.close()
            raise TypeError(
                "Trio expected a synchronous function, but {!r} appears to be "
                "asynchronous".format(getattr(self.fn, "__qualname__", self.fn)),
            )

        return ret

    def run_sync(self) -> None:
        result = outcome.capture(self.unprotected_fn)
        self.queue.put_nowait(result)

    def run_in_host_task(self, token: TrioToken) -> None:
        task_register = PARENT_TASK_DATA.task_register

        def in_trio_thread() -> None:
            task = task_register[0]
            assert task is not None, "guaranteed by abandon_on_cancel semantics"
            trio.lowlevel.reschedule(task, outcome.Value(self))

        token.run_sync_soon(in_trio_thread)

    def run_in_system_nursery(self, token: TrioToken) -> None:
        token.run_sync_soon(self.run_sync)


def _start_thread(
    sync_fn: Callable[..., RetT],
    args: tuple[object, ...],
    *,
    thread_name: str,
    abandon_bool: bool,
    limiter: CapacityLimiter,
    placeholder: ThreadPlaceholder,
    current_trio_token: TrioToken,
    task_register: list[trio.lowlevel.Task | None],
    cancel_register: list[RaiseCancelT | None],
    result_token: ThreadResult[RetT],
    record_orphan: bool,
) -> None:
    orphan_recorded = False

    def report_back_in_trio_thread_fn(result: outcome.Outcome[RetT]) -> None:
        nonlocal orphan_recorded
        release_success = False

        def do_release_then_return_result() -> RetT:
            # release_on_behalf_of is an arbitrary user-defined method, so it
            # might raise an error. If it does, we want that error to
            # replace the regular return value, and if the regular return was
            # already an exception then we want them to chain.
            nonlocal release_success
            try:
                return result.unwrap()
            finally:
                limiter.release_on_behalf_of(placeholder)
                release_success = True

        final_result = outcome.capture(do_release_then_return_result)
        release_error = (
            None
            if release_success
            else final_result.error
            if isinstance(final_result, outcome.Error)
            else None
        )
        try:
            result_token._finish_from_trio(
                final_result,
                limiter_released=release_success,
                release_error=release_error,
            )
        finally:
            _end_active_thread()
        if record_orphan and task_register[0] is None and not orphan_recorded:
            _record_orphaned_result(current_trio_token, _copy_outcome(result))
            orphan_recorded = True
        if task_register[0] is not None:
            trio.lowlevel.reschedule(task_register[0], outcome.Value(final_result))

    def worker_fn() -> RetT:
        PARENT_TASK_DATA.token = current_trio_token
        PARENT_TASK_DATA.abandon_on_cancel = abandon_bool
        PARENT_TASK_DATA.cancel_register = cancel_register
        PARENT_TASK_DATA.task_register = task_register
        try:
            ret = context.run(sync_fn, *args)

            if inspect.iscoroutine(ret):
                # Manually close coroutine to avoid RuntimeWarnings
                ret.close()
                raise TypeError(
                    "Trio expected a sync function, but {!r} appears to be "
                    "asynchronous".format(getattr(sync_fn, "__qualname__", sync_fn)),
                )

            return ret
        finally:
            del PARENT_TASK_DATA.token
            del PARENT_TASK_DATA.abandon_on_cancel
            del PARENT_TASK_DATA.cancel_register
            del PARENT_TASK_DATA.task_register

    context = contextvars.copy_context()
    # Trio doesn't use current_async_library_cvar, but if someone
    # else set it, it would now shine through since
    # sniffio.thread_local isn't set in the new thread. Make sure
    # the new thread sees that it's not running in async context.
    context.run(current_async_library_cvar.set, None)

    def deliver_worker_fn_result(result: outcome.Outcome[RetT]) -> None:
        nonlocal orphan_recorded
        result_token._store_result_from_thread(result)
        if record_orphan and task_register[0] is None:
            _record_orphaned_result(current_trio_token, _copy_outcome(result))
            orphan_recorded = True
        try:
            current_trio_token.run_sync_soon(report_back_in_trio_thread_fn, result)
        except trio.RunFinishedError as exc:
            result_token._finish_after_run_finished(exc)

    _begin_active_thread()
    try:
        start_thread_soon(worker_fn, deliver_worker_fn_result, thread_name)
    except BaseException as exc:
        try:
            try:
                limiter.release_on_behalf_of(placeholder)
            except BaseException as release_exc:
                result_token._finish_before_start(
                    outcome.Error(release_exc),
                    limiter_released=False,
                    release_error=release_exc,
                )
                raise
            else:
                result_token._finish_before_start(
                    outcome.Error(exc),
                    limiter_released=True,
                    release_error=None,
                )
                raise
        finally:
            _end_active_thread()


@enable_ki_protection
async def to_thread_run_sync(
    sync_fn: Callable[[Unpack[Ts]], RetT],
    *args: Unpack[Ts],
    thread_name: str | None = None,
    abandon_on_cancel: bool = False,
    limiter: CapacityLimiter | None = None,
    result_token: ThreadResult[RetT] | None = None,
) -> RetT:
    """Convert a blocking operation into an async operation using a thread.

    These two lines are equivalent::

        sync_fn(*args)
        await trio.to_thread.run_sync(sync_fn, *args)

    except that if ``sync_fn`` takes a long time, then the first line will
    block the Trio loop while it runs, while the second line allows other Trio
    tasks to continue working while ``sync_fn`` runs. This is accomplished by
    pushing the call to ``sync_fn(*args)`` off into a worker thread.

    From inside the worker thread, you can get back into Trio using the
    functions in `trio.from_thread`.

    Args:
      sync_fn: An arbitrary synchronous callable.
      *args: Positional arguments to pass to sync_fn. If you need keyword
          arguments, use :func:`functools.partial`.
      abandon_on_cancel (bool): Whether to abandon this thread upon
          cancellation of this operation. See discussion below.
      thread_name (str): Optional string to set the name of the thread.
          Will always set `threading.Thread.name`, but only set the os name
          if pthread.h is available (i.e. most POSIX installations).
          pthread names are limited to 15 characters, and can be read from
          ``/proc/<PID>/task/<SPID>/comm`` or with ``ps -eT``, among others.
          Defaults to ``{sync_fn.__name__|None} from {trio.lowlevel.current_task().name}``.
      limiter (None, or CapacityLimiter-like object):
          An object used to limit the number of simultaneous threads. Most
          commonly this will be a `~trio.CapacityLimiter`, but it could be
          anything providing compatible
          :meth:`~trio.CapacityLimiter.acquire_on_behalf_of` and
          :meth:`~trio.CapacityLimiter.release_on_behalf_of` methods. This
          function will call ``acquire_on_behalf_of`` before starting the
          thread, and ``release_on_behalf_of`` after the thread has finished.

          If None (the default), uses the default `~trio.CapacityLimiter`, as
          returned by :func:`current_default_thread_limiter`.
      result_token (ThreadResult or None): An optional result credential
          created before this call. If the caller is cancelled with
          ``abandon_on_cancel=True``, the worker's eventual value or exception
          is stored in this token and can be read by another task. If None, a
          normal call keeps the existing fire-and-forget cancellation behavior.

    **Cancellation handling**: Cancellation is a tricky issue here, because
    neither Python nor the operating systems it runs on provide any general
    mechanism for cancelling an arbitrary synchronous function running in a
    thread. This function will always check for cancellation on entry, before
    starting the thread. But once the thread is running, there are two ways it
    can handle being cancelled:

    * If ``abandon_on_cancel=False``, the function ignores the cancellation and
      keeps going, just like if we had called ``sync_fn`` synchronously. This
      is the default behavior.

    * If ``abandon_on_cancel=True``, then this function immediately raises
      `~trio.Cancelled`. In this case **the thread keeps running in
      background** – we just abandon it to do whatever it's going to do. If a
      ``result_token`` was supplied then its return value or exception remains
      available through that token; otherwise the result is discarded. Only
      use this if you know that the operation is safe and side-effect free.
      (For example: :func:`trio.socket.getaddrinfo` uses a thread with
      ``abandon_on_cancel=True``, because it doesn't really affect anything if
      a stray hostname lookup keeps running in the background.)

      The ``limiter`` is only released after the thread has *actually*
      finished – which in the case of cancellation may be some time after this
      function has returned. If :func:`trio.run` finishes before the thread
      does, then the limiter release method will never be called at all.

      To keep the abandoned thread's result, create a result credential first
      and pass it to this function::

          result = trio.to_thread.ThreadResult()
          try:
              await trio.to_thread.run_sync(
                  sync_fn,
                  abandon_on_cancel=True,
                  result_token=result,
              )
          except trio.Cancelled:
              pass

          # Later, from another task in the same run:
          value = await result.wait()

      Alternatively, :func:`trio.to_thread.start_sync` returns a
      `ThreadResult` without waiting for the worker at all.

    .. warning::

       You should not use this function to call long-running CPU-bound
       functions! In addition to the usual GIL-related reasons why using
       threads for CPU-bound work is not very effective in Python, there is an
       additional problem: on CPython, `CPU-bound threads tend to "starve out"
       IO-bound threads <https://bugs.python.org/issue7946>`__, so using
       threads for CPU-bound work is likely to adversely affect the main
       thread running Trio. If you need to do this, you're better off using a
       worker process, or perhaps PyPy (which still has a GIL, but may do a
       better job of fairly allocating CPU time between threads).

    Returns:
      Whatever ``sync_fn(*args)`` returns.

    Raises:
      Exception: Whatever ``sync_fn(*args)`` raises.

    """
    await trio.lowlevel.checkpoint_if_cancelled()
    # raise early if abandon_on_cancel.__bool__ raises
    # and give a new name to ensure mypy knows it's never None
    abandon_bool = bool(abandon_on_cancel)
    if limiter is None:
        limiter = current_default_thread_limiter()
    owns_result_token = result_token is None
    if result_token is None:
        result_token = ThreadResult()

    # Holds a reference to the task that's blocked in this function waiting
    # for the result – or None if this function was cancelled and we should
    # discard the result.
    task_register: list[trio.lowlevel.Task | None] = [trio.lowlevel.current_task()]
    # Holds a reference to the raise_cancel function provided if a cancellation
    # is attempted against this task - or None if no such delivery has happened.
    cancel_register: list[RaiseCancelT | None] = [None]
    name = f"trio.to_thread.run_sync-{next(_thread_counter)}"
    placeholder = ThreadPlaceholder(name)

    current_trio_token = trio.lowlevel.current_trio_token()

    if thread_name is None:
        thread_name = f"{getattr(sync_fn, '__name__', None)} from {trio.lowlevel.current_task().name}"

    await limiter.acquire_on_behalf_of(placeholder)
    try:
        result_token._bind()
    except BaseException:
        limiter.release_on_behalf_of(placeholder)
        raise
    _start_thread(
        sync_fn,
        args,
        thread_name=thread_name,
        abandon_bool=abandon_bool,
        limiter=limiter,
        placeholder=placeholder,
        current_trio_token=current_trio_token,
        task_register=task_register,
        cancel_register=cancel_register,
        result_token=result_token,
        record_orphan=owns_result_token and abandon_bool,
    )

    def abort(raise_cancel: RaiseCancelT) -> trio.lowlevel.Abort:
        # fill so from_thread_check_cancelled can raise
        # 'raise_cancel' will immediately delete its reason object, so we make
        # a copy in each thread
        cancel_register[0] = raise_cancel
        if abandon_bool:
            # empty so report_back_in_trio_thread_fn cannot reschedule
            task_register[0] = None
            result_token._note_wait_cancelled()
            return trio.lowlevel.Abort.SUCCEEDED
        else:
            return trio.lowlevel.Abort.FAILED

    while True:
        # wait_task_rescheduled return value cannot be typed
        msg_from_thread: outcome.Outcome[RetT] | Run[object] | RunSync[object] = (
            await trio.lowlevel.wait_task_rescheduled(abort)
        )
        if isinstance(msg_from_thread, outcome.Outcome):
            return msg_from_thread.unwrap()
        elif isinstance(msg_from_thread, Run):
            await msg_from_thread.run()
        elif isinstance(msg_from_thread, RunSync):
            msg_from_thread.run_sync()
        else:  # pragma: no cover, internal debugging guard TODO: use assert_never
            raise TypeError(
                f"trio.to_thread.run_sync received unrecognized thread message {msg_from_thread!r}.",
            )
        del msg_from_thread


@enable_ki_protection
async def start_thread_run_sync(
    sync_fn: Callable[[Unpack[Ts]], RetT],
    *args: Unpack[Ts],
    thread_name: str | None = None,
    limiter: CapacityLimiter | None = None,
) -> ThreadResult[RetT]:
    """Start a blocking operation in a worker thread without waiting for it.

    This is the non-blocking counterpart of :func:`trio.to_thread.run_sync`.
    It acquires a limiter token, starts the worker, and immediately returns a
    `ThreadResult` credential. The token remains borrowed until the worker has
    actually exited, even if the returned credential is dropped or its waiter
    is cancelled.

    The worker is detached from the calling task. Calls to `trio.from_thread`
    made by the worker use a system task rather than trying to re-enter the
    calling task, so they remain valid after the caller moves on.

    Args:
      sync_fn: An arbitrary synchronous callable.
      *args: Positional arguments to pass to ``sync_fn``.
      thread_name (str): Optional string to set the name of the thread.
      limiter (None, or CapacityLimiter-like object): The limiter used to
          reserve capacity for the worker. If None, the default thread limiter
          is used.

    Returns:
      A `ThreadResult` that can be awaited with ``await result.wait()`` or
      inspected with its state properties.
    """
    await trio.lowlevel.checkpoint_if_cancelled()
    if limiter is None:
        limiter = current_default_thread_limiter()

    task_register: list[trio.lowlevel.Task | None] = [None]
    cancel_register: list[RaiseCancelT | None] = [None]
    name = f"trio.to_thread.start_sync-{next(_thread_counter)}"
    placeholder = ThreadPlaceholder(name)
    current_trio_token = trio.lowlevel.current_trio_token()

    if thread_name is None:
        thread_name = f"{getattr(sync_fn, '__name__', None)} from {trio.lowlevel.current_task().name}"

    await limiter.acquire_on_behalf_of(placeholder)
    result_token: ThreadResult[RetT] = ThreadResult()
    result_token._bind()
    _start_thread(
        sync_fn,
        args,
        thread_name=thread_name,
        abandon_bool=True,
        limiter=limiter,
        placeholder=placeholder,
        current_trio_token=current_trio_token,
        task_register=task_register,
        cancel_register=cancel_register,
        result_token=result_token,
        record_orphan=False,
    )
    return result_token


def from_thread_check_cancelled() -> None:
    """Raise `trio.Cancelled` if the associated Trio task entered a cancelled status.

     Only applicable to threads spawned by `trio.to_thread.run_sync`. Poll to allow
     ``abandon_on_cancel=False`` threads to raise :exc:`~trio.Cancelled` at a suitable
     place, or to end abandoned ``abandon_on_cancel=True`` threads sooner than they may
     otherwise.

    Raises:
        Cancelled: If the corresponding call to `trio.to_thread.run_sync` has had a
            delivery of cancellation attempted against it, regardless of the value of
            ``abandon_on_cancel`` supplied as an argument to it.
        RuntimeError: If this thread is not spawned from `trio.to_thread.run_sync`.

    .. note::

       To be precise, :func:`~trio.from_thread.check_cancelled` checks whether the task
       running :func:`trio.to_thread.run_sync` has ever been cancelled since the last
       time it was running a :func:`trio.from_thread.run` or :func:`trio.from_thread.run_sync`
       function. It may raise `trio.Cancelled` even if a cancellation occurred that was
       later hidden by a modification to `trio.CancelScope.shield` between the cancelled
       `~trio.CancelScope` and :func:`trio.to_thread.run_sync`. This differs from the
       behavior of normal Trio checkpoints, which raise `~trio.Cancelled` only if the
       cancellation is still active when the checkpoint executes. The distinction here is
       *exceedingly* unlikely to be relevant to your application, but we mention it
       for completeness.
    """
    try:
        raise_cancel = PARENT_TASK_DATA.cancel_register[0]
    except AttributeError:
        raise RuntimeError(
            "this thread wasn't created by Trio, can't check for cancellation",
        ) from None
    if raise_cancel is not None:
        raise_cancel()


def _send_message_to_trio(
    trio_token: TrioToken | None,
    message_to_trio: Run[RetT] | RunSync[RetT],
) -> RetT:
    """Shared logic of from_thread functions"""
    token_provided = trio_token is not None

    if not token_provided:
        try:
            trio_token = PARENT_TASK_DATA.token
        except AttributeError:
            raise RuntimeError(
                "this thread wasn't created by Trio, pass kwarg trio_token=...",
            ) from None
    elif not isinstance(trio_token, TrioToken):
        raise RuntimeError("Passed kwarg trio_token is not of type TrioToken")

    # Avoid deadlock by making sure we're not called from Trio thread
    try:
        trio.lowlevel.current_task()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("this is a blocking function; call it from a thread")

    if token_provided or PARENT_TASK_DATA.abandon_on_cancel:
        message_to_trio.run_in_system_nursery(trio_token)
    else:
        message_to_trio.run_in_host_task(trio_token)

    return message_to_trio.queue.get().unwrap()


def from_thread_run(
    afn: Callable[[Unpack[Ts]], Awaitable[RetT]],
    *args: Unpack[Ts],
    trio_token: TrioToken | None = None,
) -> RetT:
    """Run the given async function in the parent Trio thread, blocking until it
    is complete.

    Returns:
      Whatever ``afn(*args)`` returns.

    Returns or raises whatever the given function returns or raises. It
    can also raise exceptions of its own:

    Raises:
        RunFinishedError: if the corresponding call to :func:`trio.run` has
            already completed, or if the run has started its final cleanup phase
            and can no longer spawn new system tasks.
        Cancelled: If the original call to :func:`trio.to_thread.run_sync` is cancelled
            (if *trio_token* is None) or the call to :func:`trio.run` completes
            (if *trio_token* is not None) while ``afn(*args)`` is running,
            then *afn* is likely to raise :exc:`trio.Cancelled`.
        RuntimeError: if you try calling this from inside the Trio thread,
            which would otherwise cause a deadlock, or if no ``trio_token`` was
            provided, and we can't infer one from context.
        TypeError: if ``afn`` is not an asynchronous function.

    **Locating a TrioToken**: There are two ways to specify which
    `trio.run` loop to reenter:

        - Spawn this thread from `trio.to_thread.run_sync`. Trio will
          automatically capture the relevant Trio token and use it
          to re-enter the same Trio task.
        - Pass a keyword argument, ``trio_token`` specifying a specific
          `trio.run` loop to re-enter. This is useful in case you have a
          "foreign" thread, spawned using some other framework, and still want
          to enter Trio, or if you want to use a new system task to call ``afn``,
          maybe to avoid the cancellation context of a corresponding
          `trio.to_thread.run_sync` task. You can get this token from
          :func:`trio.lowlevel.current_trio_token`.
    """
    return _send_message_to_trio(trio_token, Run(afn, args))


def from_thread_run_sync(
    fn: Callable[[Unpack[Ts]], RetT],
    *args: Unpack[Ts],
    trio_token: TrioToken | None = None,
) -> RetT:
    """Run the given sync function in the parent Trio thread, blocking until it
    is complete.

    Returns:
      Whatever ``fn(*args)`` returns.

    Returns or raises whatever the given function returns or raises. It
    can also raise exceptions of its own:

    Raises:
        RunFinishedError: if the corresponding call to `trio.run` has
            already completed.
        RuntimeError: if you try calling this from inside the Trio thread,
            which would otherwise cause a deadlock or if no ``trio_token`` was
            provided, and we can't infer one from context.
        TypeError: if ``fn`` is an async function.

    **Locating a TrioToken**: There are two ways to specify which
    `trio.run` loop to reenter:

        - Spawn this thread from `trio.to_thread.run_sync`. Trio will
          automatically capture the relevant Trio token and use it when you
          want to re-enter Trio.
        - Pass a keyword argument, ``trio_token`` specifying a specific
          `trio.run` loop to re-enter. This is useful in case you have a
          "foreign" thread, spawned using some other framework, and still want
          to enter Trio, or if you want to use a new system task to call ``fn``,
          maybe to avoid the cancellation context of a corresponding
          `trio.to_thread.run_sync` task.
    """
    return _send_message_to_trio(trio_token, RunSync(fn, args))
