from __future__ import annotations

import collections.abc as c
import inspect
import typing as t
from weakref import ref
from weakref import WeakMethod

T = t.TypeVar("T")

#: Attribute set by :func:`async_coroutine` to explicitly declare that a
#: receiver follows the coroutine calling convention, even when its shape
#: cannot be determined automatically.
ASYNC_MARKER = "__blinker_async__"


#: Maps a receiver's stable id (see :func:`make_id`) to ``(weak reference to
#: the receiver, verdict)``. Entries remove themselves when the receiver is
#: garbage collected, so the cache never keeps a weakly connected receiver
#: alive and never retains a verdict for a receiver that no longer exists.
_coroutine_cache: dict[
    c.Hashable,
    tuple[ref[c.Callable[..., t.Any]], bool],
] = {}


def iscoroutinefunction(obj: c.Callable[..., t.Any]) -> bool:
    """Check whether ``obj`` follows the coroutine calling convention.

    Unlike :func:`inspect.iscoroutinefunction`, this recognizes receivers
    that are not plain ``async def`` functions but still must be awaited:

    - callable objects whose ``__call__`` is a coroutine function,
    - transparent wrappers such as :func:`functools.wraps` that return the
      coroutine of the wrapped function,
    - receivers explicitly marked with :func:`async_coroutine`.

    The check never invokes the receiver, so a synchronous receiver that
    merely returns an awaitable value is not mistaken for a coroutine. It also
    never holds a strong reference to the receiver, so weakly connected
    receivers can still be garbage collected.
    """
    key: c.Hashable | None

    try:
        key = make_id(obj)
    except TypeError:
        key = None

    if key is not None:
        cached = _coroutine_cache.get(key)

        if cached is not None:
            receiver_ref, result = cached

            if receiver_ref() is obj:
                # The same receiver is still alive; its convention cannot
                # change unless it is explicitly marked afterwards, which
                # clears the cache.
                return result

    result = _detect_coroutinefunction(obj)

    if key is not None:
        try:
            receiver_ref = make_ref(obj, lambda _ref: _coroutine_cache.pop(key, None))
        except TypeError:
            pass
        else:
            _coroutine_cache[key] = (receiver_ref, result)

    return result


def _detect_coroutinefunction(obj: c.Callable[..., t.Any]) -> bool:
    """The actual, uncached convention check."""
    try:
        marked = getattr(obj, ASYNC_MARKER, None)
    except Exception:
        marked = None

    if marked is not None:
        return bool(marked)

    if inspect.iscoroutinefunction(obj):
        return True

    unwrapped = inspect.unwrap(obj)

    if unwrapped is not obj and inspect.iscoroutinefunction(unwrapped):
        return True

    if inspect.isroutine(obj):
        return False

    call = inspect.unwrap(obj.__call__)
    return inspect.iscoroutinefunction(call)


def async_coroutine(
    func: c.Callable[..., c.Coroutine[t.Any, t.Any, t.Any]],
) -> c.Callable[..., c.Coroutine[t.Any, t.Any, t.Any]]:
    """Mark a receiver as following the coroutine calling convention.

    Use this when a receiver's shape is ambiguous, for example a wrapper
    that is not recognized through its ``__wrapped__`` chain or a callable
    object that returns a coroutine from a synchronous ``__call__``.
    Connect the marked object and :meth:`Signal.send_async` awaits it
    directly, while :meth:`Signal.send` routes it through
    ``_async_wrapper`` instead of treating it as synchronous.
    """
    try:
        setattr(func, ASYNC_MARKER, True)
    except (AttributeError, TypeError):
        raise TypeError(
            "Cannot mark this receiver; it does not allow setting attributes."
            " Wrap it in a function that delegates to it instead."
        ) from None

    _coroutine_cache.clear()
    return func


class Symbol:
    """A constant symbol, nicer than ``object()``. Repeated calls return the
    same instance.

    >>> Symbol('foo') is Symbol('foo')
    True
    >>> Symbol('foo')
    foo
    """

    symbols: t.ClassVar[dict[str, Symbol]] = {}

    def __new__(cls, name: str) -> Symbol:
        if name in cls.symbols:
            return cls.symbols[name]

        obj = super().__new__(cls)
        cls.symbols[name] = obj
        return obj

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return self.name

    def __getnewargs__(self) -> tuple[t.Any, ...]:
        return (self.name,)


def make_id(obj: object) -> c.Hashable:
    """Get a stable identifier for a receiver or sender, to be used as a dict
    key or in a set.
    """
    if inspect.ismethod(obj):
        # The id of a bound method is not stable, but the id of the unbound
        # function and instance are.
        return id(obj.__func__), id(obj.__self__)

    if isinstance(obj, (str, int)):
        # Instances with the same value always compare equal and have the same
        # hash, even if the id may change.
        return obj

    # Assume other types are not hashable but will always be the same instance.
    return id(obj)


def make_ref(obj: T, callback: c.Callable[[ref[T]], None] | None = None) -> ref[T]:
    if inspect.ismethod(obj):
        return WeakMethod(obj, callback)  # type: ignore[arg-type, return-value]

    return ref(obj, callback)
