from __future__ import annotations

import functools
import sys
import threading
import time
from collections.abc import Callable, Generator, Iterable
from typing import TYPE_CHECKING, Any, Generic, TypeAlias, TypeVar, cast

from pykka._exceptions import Timeout

if TYPE_CHECKING:
    from pykka._types import OptExcInfo

__all__ = ["Future", "get_all"]


T = TypeVar("T")
J = TypeVar("J")  # For when T is Iterable[J]
M = TypeVar("M")  # Result of Future.map()
R = TypeVar("R")  # Result of Future.reduce()

GetHookFunc: TypeAlias = Callable[[float | None], T]


class _Unset:
    """Sentinel type for a get hook that has not produced a result yet."""


class _Failure:
    """Terminal failure cached by a get hook."""

    exc_info: OptExcInfo

    def __init__(self, exc_info: OptExcInfo) -> None:
        super().__init__()
        self.exc_info = exc_info


class _SourceNotReadyError(Exception):
    """Internal signal that a source future has not produced a value yet.

    It is used to distinguish a timeout caused by an underlying future not
    being ready yet, which can be retried, from an exception raised by a get
    hook itself, which is a terminal failure.

    This is deliberately *not* a [`Timeout`][pykka.Timeout], so that a get
    hook which raises a `Timeout` of its own is treated as a failure rather
    than as a retryable wait. [`Future.get()`][pykka.Future.get] converts this
    to a plain [`Timeout`][pykka.Timeout] before it is exposed to users.
    """

    timeout: float | None

    def __init__(self, timeout: float | None) -> None:
        super().__init__(f"{timeout} seconds")
        self.timeout = timeout


def _exception_from_exc_info(exc_info: OptExcInfo) -> BaseException:
    exc_type, exc_value, exc_traceback = exc_info
    assert exc_type is not None
    if exc_value is None:
        exc_value = exc_type()
    if exc_value.__traceback__ is not exc_traceback:
        return exc_value.with_traceback(exc_traceback)
    return exc_value


def _resolve_hook_result(result: T | _Failure | _Unset) -> T:
    if isinstance(result, _Failure):
        raise _exception_from_exc_info(result.exc_info)
    return cast("T", result)


def _get_source_value(
    source: Future[T],
    timeout: float | None,
) -> T:
    """Read a source future from within a get hook.

    Unlike [`Future.get()`][pykka.Future.get], this raises the private
    `_SourceNotReadyError` signal when the source future is not ready yet, so
    the get hook can tell that apart from its own function raising an
    exception.
    """
    try:
        return source._get_internal(timeout)  # noqa: SLF001
    except NotImplementedError:
        # A Future implementation that only overrides get() is still usable as
        # a source. Its timeouts cannot be told apart from stored exceptions,
        # so they are conservatively treated as retryable.
        pass
    try:
        return source.get(timeout=timeout)
    except Timeout:
        raise _SourceNotReadyError(timeout) from None


class Future(Generic[T]):
    """A handle to a value which is available now or in the future.

    Typically returned by calls to actor methods or accesses to actor fields.

    To get hold of the encapsulated value, call
    [`Future.get()`][pykka.Future.get] or `await` the future.
    """

    _get_hook: GetHookFunc[T] | None
    _get_hook_result: T | _Unset | _Failure
    _get_hook_running: bool
    _get_hook_condition: threading.Condition | None

    def __init__(self) -> None:
        super().__init__()
        self._get_hook = None
        self._get_hook_result = _Unset()
        self._get_hook_running = False
        # Only futures with a get hook need to coordinate their readers.
        self._get_hook_condition = None

    def __repr__(self) -> str:
        return "<pykka.Future>"

    def get(
        self,
        *,
        timeout: float | None = None,
    ) -> T:
        """Get the value encapsulated by the future.

        If the encapsulated value is an exception, it is raised instead of
        returned.

        If `timeout` is `None`, as default, the method will block until it gets
        a reply, potentially forever. If `timeout` is an integer or float, the
        method will wait for a reply for `timeout` seconds, and then raise
        [`Timeout`][pykka.Timeout].

        The encapsulated value can be retrieved multiple times. The future will
        only block the first time the value is accessed.

        If the future is derived from another future, as by
        [`map()`][pykka.Future.map], [`filter()`][pykka.Future.filter],
        [`join()`][pykka.Future.join], or [`reduce()`][pykka.Future.reduce],
        the derivation is only executed when the derived future's value is
        first needed. It is executed at most once, even if several threads read
        the derived future concurrently. All readers see the same successful
        value, or the same exception if the derivation failed. A timeout caused
        by an underlying future not being ready yet is not cached, and the
        derivation can be retried later.

        Mapping the same future multiple times returns independent derived
        futures, each with its own state and its own execution of the
        derivation.

        Args:
            timeout: seconds to wait before timeout

        Raises:
            pykka.Timeout: if timeout is reached
            Exception: encapsulated value if it is an exception

        Returns:
            encapsulated value if it is not an exception

        """
        try:
            return self._get_internal(timeout)
        except _SourceNotReadyError as exc:
            # A timeout caused by an underlying future not being ready is not
            # a terminal state of this future. Expose it as a plain Timeout.
            msg = f"{exc.timeout} seconds"
            raise Timeout(msg) from None

    def _get_internal(self, timeout: float | None) -> T:
        """Get the value, letting source-not-ready signals through to hooks."""
        hook = self._get_hook
        if hook is None:
            raise NotImplementedError
        return self._get_from_hook(hook, timeout)

    def _get_from_hook(self, hook: GetHookFunc[T], timeout: float | None) -> T:
        result = self._get_hook_result
        if not isinstance(result, _Unset):
            # Fast path: the hook has already produced its terminal result.
            # The result is never replaced once set, so reading it without the
            # lock is safe.
            return _resolve_hook_result(result)

        condition = self._get_hook_condition
        assert condition is not None
        deadline = None if timeout is None else time.monotonic() + timeout

        with condition:
            while True:
                result = self._get_hook_result
                if not isinstance(result, _Unset):
                    return _resolve_hook_result(result)
                if not self._get_hook_running:
                    self._get_hook_running = True
                    break
                remaining = (
                    deadline - time.monotonic() if deadline is not None else None
                )
                if remaining is not None and remaining <= 0.0:
                    raise _SourceNotReadyError(timeout)
                condition.wait(timeout=remaining)

        try:
            value = hook(timeout)
        except _SourceNotReadyError:
            # The hook's source future is not ready yet. Nothing is cached, so
            # the hook can be retried by a later call.
            self._finish_hook(_Unset())
            raise
        except Exception:
            # The hook itself failed. Cache the failure so that all later
            # readers see the same terminal state.
            self._finish_hook(_Failure(sys.exc_info()))
            raise
        except BaseException:
            # E.g. KeyboardInterrupt. Do not cache anything, but let other
            # readers try again instead of waiting forever.
            self._finish_hook(_Unset())
            raise
        self._finish_hook(value)
        return value

    def _finish_hook(self, result: T | _Failure | _Unset) -> None:
        """Store the get hook's outcome and wake up any waiting readers."""
        condition = self._get_hook_condition
        assert condition is not None
        with condition:
            if not isinstance(result, _Unset):
                self._get_hook_result = result
            self._get_hook_running = False
            condition.notify_all()

    def set(
        self,
        value: T | None = None,
    ) -> None:
        """Set the encapsulated value.

        Args:
            value: the encapsulated value or nothing

        Raises:
            Exception: an exception if `set()` is called multiple times

        /// note | Version changed: Pykka 4.3
        Calling `set()` on a future that already has a get hook set now
        raises an exception.
        ///

        """
        raise NotImplementedError

    def set_exception(
        self,
        exc_info: OptExcInfo | None = None,
    ) -> None:
        """Set an exception as the encapsulated value.

        You can pass an `exc_info` three-tuple, as returned by
        [`sys.exc_info()`][sys.exc_info]. If you don't pass `exc_info`,
        [`sys.exc_info()`][sys.exc_info] will be called and the value returned
        by it used.

        In other words, if you're calling `set_exception()`, without any
        arguments, from an except block, the exception you're currently handling
        will automatically be set on the future.

        Args:
            exc_info: the encapsulated exception

        /// note | Version changed: Pykka 4.3
        Calling `set_exception()` on a future that already has a get hook
        set now raises an exception.
        ///

        """
        raise NotImplementedError

    def set_get_hook(
        self,
        func: GetHookFunc[T],
    ) -> None:
        """Set a function to be executed when [`get()`][pykka.Future.get] is called.

        The function will be called when [`get()`][pykka.Future.get] is called, with the
        `timeout` value as the only argument. The function's return value will
        be returned from [`get()`][pykka.Future.get].

        Args:
            func: callable accepting a timeout value, to produce return value of
                `get()`

        /// note | Version added: Pykka 1.2
        ///

        /// note | Version changed: Pykka 4.3
        Calling `set_get_hook()` on a future that already has a result set
        now raises an exception.
        ///

        /// note | Version changed: Pykka 4.6
        The function is called at most once. If several threads call
        [`get()`][pykka.Future.get] concurrently before the function has
        returned, only one of them runs the function, while the others wait
        for its outcome. If the function raises an exception, the exception is
        stored, and later calls to `get()` raise the same exception without
        calling the function again.
        ///

        """
        self._get_hook = func
        if self._get_hook_condition is None:
            self._get_hook_condition = threading.Condition()

    def filter(
        self: Future[Iterable[J]],
        func: Callable[[J], bool],
    ) -> Future[Iterable[J]]:
        """Return a new future with only the items passing the predicate function.

        If the future's value is an iterable, `filter()` will return a new
        future whose value is another iterable with only the items from the
        first iterable for which `func(item)` is true. If the future's value
        isn't an iterable, a [`TypeError`][TypeError] will be raised when
        [`get()`][pykka.Future.get] is called.

        Example:
            ```pycon
            >>> import pykka
            >>> f = pykka.ThreadingFuture()
            >>> g = f.filter(lambda x: x > 10)
            >>> g
            <pykka.Future>
            >>> f.set(range(5, 15))
            >>> f.get()
            range(5, 15)
            >>> g.get()
            [11, 12, 13, 14]
            ```

        /// note | Version added: Pykka 1.2
        ///

        """
        future = self.__class__()
        future.set_get_hook(
            lambda timeout: list(filter(func, _get_source_value(self, timeout)))
        )
        return future

    def join(
        self: Future[Any],
        *futures: Future[Any],
    ) -> Future[Iterable[Any]]:
        """Return a new future with a list of the result of multiple futures.

        One or more futures can be passed as arguments to `join()`. The new
        future returns a list with the results from all the joined futures.

        Example:
            ```pycon
            >>> import pykka
            >>> f1 = pykka.ThreadingFuture()
            >>> f2 = pykka.ThreadingFuture()
            >>> f3 = pykka.ThreadingFuture()
            >>> f = f1.join(f2, f3)
            >>> f1.set('abc')
            >>> f2.set(123)
            >>> f3.set(False)
            >>> f.get()
            ['abc', 123, False]
            ```

        /// note | Version added: Pykka 1.2
        ///

        """
        future = cast("Future[Iterable[Any]]", self.__class__())
        future.set_get_hook(
            lambda timeout: [_get_source_value(f, timeout) for f in [self, *futures]]
        )
        return future

    def map(
        self,
        func: Callable[[T], M],
    ) -> Future[M]:
        """Pass the result of the future through a function.

        Example:
            ```pycon
            >>> import pykka

            >>> f = pykka.ThreadingFuture()
            >>> g = f.map(lambda x: x + 10)
            >>> f.set(30)
            >>> g.get()
            40

            >>> f = pykka.ThreadingFuture()
            >>> g = f.map(lambda x: x['foo'])
            >>> f.set({'foo': 'bar'})
            >>> g.get()
            'bar'
            ```

        /// note | Version added: Pykka 1.2
        ///

        /// note | Version changed: Pykka 2.0
        Previously, if the future's result was an iterable (except a
        string), the function was applied to each item in the iterable.
        This behavior was unpredictable and made regular use cases like
        extracting a single field from a dict difficult, thus the
        behavior has been simplified. Since Pykka 2.0, the entire result
        value is passed to the function.
        ///

        /// note | Version changed: Pykka 4.6
        The returned future is a single shared object. The function is only
        called when the returned future's value is first needed, and at most
        once, even if several threads read it concurrently. All readers see
        the same successful value, or the same exception if the function
        fails. A timeout because the source future is not ready yet is not
        cached, so the function can be retried later.

        Mapping the same future multiple times returns independent futures,
        each with its own state and its own call to the function.
        ///

        """
        future = cast("Future[M]", self.__class__())
        future.set_get_hook(lambda timeout: func(_get_source_value(self, timeout)))
        return future

    def reduce(
        self: Future[Iterable[J]],
        func: Callable[[R, J], R],
        *args: R,
    ) -> Future[R]:
        """Reduce a future's iterable result to a single value.

        The function of two arguments is applied cumulatively to the items of
        the iterable, from left to right. The result of the first function call
        is used as the first argument to the second function call, and so on,
        until the end of the iterable. If the future's value isn't an iterable,
        a [`TypeError`][TypeError] is raised.

        `reduce()` accepts an optional second argument, which will be used as an
        initial value in the first function call. If the iterable is empty, the
        initial value is returned.

        Example:
            ```pycon
            >>> import pykka

            >>> f = pykka.ThreadingFuture()
            >>> g = f.reduce(lambda x, y: x + y)
            >>> f.set(['a', 'b', 'c'])
            >>> g.get()
            'abc'

            >>> f = pykka.ThreadingFuture()
            >>> g = f.reduce(lambda x, y: x + y)
            >>> f.set([1, 2, 3])
            >>> (1 + 2) + 3
            6
            >>> g.get()
            6

            >>> f = pykka.ThreadingFuture()
            >>> g = f.reduce(lambda x, y: x + y, 5)
            >>> f.set([1, 2, 3])
            >>> ((5 + 1) + 2) + 3
            11
            >>> g.get()
            11

            >>> f = pykka.ThreadingFuture()
            >>> g = f.reduce(lambda x, y: x + y, 5)
            >>> f.set([])
            >>> g.get()
            5
            ```

        /// note | Version added: Pykka 1.2
        ///

        """
        future = cast("Future[R]", self.__class__())
        future.set_get_hook(
            lambda timeout: functools.reduce(
                func, _get_source_value(self, timeout), *args
            )
        )
        return future

    def __await__(self) -> Generator[None, None, T]:
        yield
        value = self.get()
        return value

    __iter__ = __await__


def get_all(
    futures: Iterable[Future[T]],
    *,
    timeout: float | None = None,
) -> Iterable[T]:
    """Collect all values encapsulated in the list of futures.

    If `timeout` is not `None`, the method will wait for a reply for
    `timeout` seconds, and then raise [`pykka.Timeout`][pykka.Timeout].

    Args:
        futures: futures for the results to collect
        timeout: seconds to wait before timeout

    Raises:
        pykka.Timeout: if timeout is reached

    Returns:
        list of results

    """
    return [future.get(timeout=timeout) for future in futures]
