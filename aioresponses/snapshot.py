# -*- coding: utf-8 -*-
import copy
from dataclasses import dataclass
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class UnrecordedValue:
    """Placeholder stored in request history for a value that could not be
    deep-copied when the request was issued.

    ``field`` is the path from the recorded structure root to the value, so
    nested unrecordable objects can be located without retaining, reading or
    evaluating the original object.
    """

    field: str
    type_name: str

    def __repr__(self) -> str:
        return f'<UnrecordedValue at {self.field}: {self.type_name}>'


_PRIMITIVE_TYPES = (str, bytes, int, float, bool, type(None))


def _child_path(parent: str, key: Any) -> str:
    if isinstance(key, str) and key.isidentifier():
        token = f'.{key}'
    else:
        token = f'[{key!r}]'
    return f'{parent}{token}' if parent else token.lstrip('.')


def _snapshot_key(key: Any) -> Any:
    try:
        return copy.deepcopy(key)
    except (TypeError, ValueError):
        return UnrecordedValue(field='<dict key>', type_name=type(key).__name__)


def snapshot_value(value: Any,
                   field: str = '',
                   memo: Optional[Dict[int, Any]] = None) -> Any:
    """Return an independent, immutable-safe snapshot of ``value``.

    Mutable containers are copied recursively one field at a time, so a
    single value that refuses to be deep-copied never prevents the rest of the
    structure from being preserved. Such values are replaced by
    :class:`UnrecordedValue` carrying their location; the original object is
    never iterated, rendered or otherwise evaluated.

    A per-snapshot ``memo`` keeps object identity: one object referenced from
    several fields is stored once and shared in the snapshot as well, while
    two objects that merely compare equal stay distinct.
    """
    if memo is None:
        memo = {}

    if isinstance(value, _PRIMITIVE_TYPES):
        return value

    if isinstance(value, dict):
        identity = id(value)
        if identity in memo:
            return memo[identity]
        snapshot: Dict[Any, Any] = {}
        memo[identity] = snapshot
        for key, item in value.items():
            snapshot[_snapshot_key(key)] = snapshot_value(
                item, _child_path(field, key), memo
            )
        return snapshot

    if isinstance(value, list):
        identity = id(value)
        if identity in memo:
            return memo[identity]
        list_snapshot = []
        memo[identity] = list_snapshot
        for index, item in enumerate(value):
            list_snapshot.append(
                snapshot_value(item, f'{field}[{index}]', memo)
            )
        return list_snapshot

    if isinstance(value, tuple):
        tuple_snapshot = tuple(
            snapshot_value(item, f'{field}[{index}]', memo)
            for index, item in enumerate(value)
        )
        return tuple_snapshot

    if isinstance(value, (set, frozenset)):
        members = [
            snapshot_value(item, f'{field}[set-element]', memo)
            for item in value
        ]
        set_snapshot = frozenset(members) if isinstance(value, frozenset) \
            else set(members)
        return set_snapshot

    try:
        copied = copy.deepcopy(value)
    except (TypeError, ValueError):
        return UnrecordedValue(
            field=field or '<root>',
            type_name=type(value).__name__,
        )
    return copied
