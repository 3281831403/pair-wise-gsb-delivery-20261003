"""
Value snapshots for historic hook calls.

A historic call is memorized and replayed to every plugin registered later.
By default the values it was made with are passed on as they are, so a plugin
receiving a mutable argument shares it with the caller and with every other
plugin, and changing it changes what they see.

A snapshot call instead memorizes a copy of the values, and hands every
delivery its own copy, so that what one implementation does with its arguments
can not reach another implementation, a later replay, or the caller's own
objects.
"""

from __future__ import annotations

from collections.abc import Mapping
import copy

from ._result import HookCallError


class _SnapshotKwargs(dict[str, object]):
    """The arguments of a historic call made in snapshot mode.

    The execution engine copies this mapping once per implementation before
    calling it, so each implementation gets its own copy of the event. Being a
    :class:`dict`, it renders and traces like the plain arguments of any other
    hook call.
    """

    __slots__ = ()


def snapshot_kwargs(kwargs: Mapping[str, object]) -> dict[str, object]:
    """Return a copy of ``kwargs`` with a copy of every value in it.

    The values are copied against one shared memo, not one at a time with a
    fresh one, so two arguments which refer to the same mutable value still
    refer to the same copy: one event keeps the relation between its
    arguments, while a copy handed to one implementation can not change what
    another one sees.

    :raises HookCallError:
        If the mapping can not be read, or a value can not be copied. The error
        names the argument, and callers must make the copy before memorizing
        the call, so a call which fails leaves no record behind.
    """
    try:
        # Read the mapping first: one which can not be read is as
        # unsnapshotable as one holding an uncopyable value, and must fail the
        # same way rather than leak its own error.
        items = list(kwargs.items())
    except Exception as exc:
        raise HookCallError(
            f"cannot snapshot the arguments of a historic hook call: {exc}"
        ) from exc
    # The copy of the mapping itself, so a value referring back to it is copied
    # rather than copied recursively forever.
    copied: dict[str, object] = {}
    memo: dict[int, object] = {id(kwargs): copied}
    for argname, value in items:
        try:
            copied[argname] = copy.deepcopy(value, memo)
        except Exception as exc:
            raise HookCallError(
                f"cannot snapshot argument {argname!r} of a historic hook call: {exc}"
            ) from exc
    return copied
