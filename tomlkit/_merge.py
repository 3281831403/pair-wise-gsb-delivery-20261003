from __future__ import annotations

import copy

from dataclasses import dataclass
from typing import Any

from tomlkit.container import Container
from tomlkit.exceptions import TOMLMergeConflict
from tomlkit.items import Comment
from tomlkit.items import InlineTable
from tomlkit.items import Item
from tomlkit.items import Key
from tomlkit.items import Null
from tomlkit.items import Table
from tomlkit.items import Whitespace


class _Missing:
    def __repr__(self) -> str:
        return "<missing>"


_MISSING = _Missing()


@dataclass
class _Node:
    path: tuple[str, ...]
    parent: Container
    key: Key
    item: Item


@dataclass
class _CommentNode:
    path: tuple[str, ...]
    anchor: tuple[Any, ...]
    container: Container
    item: Comment


def _collect(
    container: Container, prefix: tuple[str, ...] = ()
) -> dict[tuple[str, ...], _Node]:
    nodes: dict[tuple[str, ...], _Node] = {}

    for key, item in container.body:
        if key is None or isinstance(item, (Comment, Null, Whitespace)):
            continue

        path = prefix + tuple(part.key for part in key)
        nodes[path] = _Node(path, container, key, item)

        if isinstance(item, Table):
            nodes.update(_collect(item.value, path))

    return nodes


def _collect_comments(
    container: Container, prefix: tuple[str, ...] = ()
) -> dict[tuple[Any, ...], _CommentNode]:
    nodes: dict[tuple[Any, ...], _CommentNode] = {}
    pending: list[Comment] = []

    for key, item in container.body:
        if key is None:
            if isinstance(item, Comment):
                pending.append(item)
            continue

        path = prefix + tuple(part.key for part in key)
        for index, comment in enumerate(pending):
            anchor = ("before", path, index)
            nodes[anchor] = _CommentNode(
                path + ("#comment",), anchor, container, comment
            )
        pending.clear()

        if isinstance(item, Table):
            nodes.update(_collect_comments(item.value, path))

    for index, comment in enumerate(pending):
        anchor = ("after", prefix, index)
        nodes[anchor] = _CommentNode(
            prefix + ("#comment",), anchor, container, comment
        )

    return nodes


def _value(item: Item) -> Any:
    return item.unwrap()


def _values_equal(left: Any, right: Any) -> bool:
    return type(left) is type(right) and left == right


def _comment(item: Item) -> tuple[str, str]:
    return item.trivia.comment_ws, item.trivia.comment


def _standalone_comment(item: Comment) -> tuple[str, str]:
    return item.trivia.comment_ws, item.trivia.comment


def _key_state(node: _Node) -> tuple[str, str]:
    return node.key.as_string(), node.key.sep


def _state(node: _Node, *, table: bool) -> tuple[Any, ...]:
    if table:
        return _comment(node.item), _key_state(node)

    return _value(node.item), _comment(node.item), _key_state(node)


def _node_changed(original: _Node, planned: _Node) -> bool:
    table = isinstance(original.item, Table) and isinstance(planned.item, Table)
    return _state(original, table=table) != _state(planned, table=table)


def _conflict(
    node: _Node,
    original: Any,
    current: Any,
    planned: Any,
) -> TOMLMergeConflict:
    return TOMLMergeConflict(node.path, original, current, planned)


def _comment_conflict(
    node: _CommentNode,
    original: Any,
    current: Any,
    planned: Any,
) -> TOMLMergeConflict:
    return TOMLMergeConflict(node.path, original, current, planned)


def _replace_value(
    node: _Node,
    planned: _Node,
    *,
    apply_comment: bool,
    apply_key: bool,
) -> None:
    replacement = copy.deepcopy(planned.item)

    trivia = node.item.trivia.copy()
    if apply_comment:
        planned_trivia = planned.item.trivia
        trivia.comment_ws = planned_trivia.comment_ws
        trivia.comment = planned_trivia.comment
    replacement._trivia = trivia

    node.parent._replace(node.key, node.key, replacement)
    replacement._trivia = trivia

    if apply_key:
        node.key._original = planned.key.as_string()
        node.key.sep = planned.key.sep


def _apply_comment(node: _Node, planned: _Node) -> None:
    trivia = node.item.trivia
    planned_trivia = planned.item.trivia
    trivia.comment_ws = planned_trivia.comment_ws
    trivia.comment = planned_trivia.comment


def _merge_existing(
    original: _Node,
    planned: _Node,
    current: _Node | None,
) -> None:
    if current is None:
        if not _node_changed(original, planned):
            return

        raise _conflict(
            planned,
            _value(original.item),
            _MISSING,
            _value(planned.item),
        )

    table = (
        isinstance(original.item, Table)
        and isinstance(planned.item, Table)
        and isinstance(current.item, Table)
    )

    apply_value = False
    if not table:
        original_value = _value(original.item)
        planned_value = _value(planned.item)
        current_value = _value(current.item)

        if not _values_equal(original_value, planned_value):
            if not _values_equal(current_value, original_value):
                if not _values_equal(current_value, planned_value):
                    raise _conflict(
                        planned, original_value, current_value, planned_value
                    )
            else:
                apply_value = True

    original_comment = _comment(original.item)
    planned_comment = _comment(planned.item)
    current_comment = _comment(current.item)
    apply_comment = False
    if original_comment != planned_comment:
        if current_comment != original_comment:
            if current_comment != planned_comment:
                raise _conflict(
                    planned,
                    original_comment[1],
                    current_comment[1],
                    planned_comment[1],
                )
        else:
            apply_comment = True

    original_key = _key_state(original)
    planned_key = _key_state(planned)
    current_key = _key_state(current)
    apply_key = False
    if original_key != planned_key:
        if current_key != original_key:
            if current_key != planned_key:
                raise _conflict(
                    planned,
                    original_key[0],
                    current_key[0],
                    planned_key[0],
                )
        else:
            apply_key = True

    if apply_value:
        _replace_value(
            current,
            planned,
            apply_comment=apply_comment,
            apply_key=apply_key,
        )
        return

    if apply_comment:
        _apply_comment(current, planned)
    if apply_key:
        current.key._original = planned.key.as_string()
        current.key.sep = planned.key.sep


def _merge_added(
    root: Container,
    path: tuple[str, ...],
    planned: _Node,
    current: _Node | None,
    nodes: dict[tuple[str, ...], _Node],
) -> None:
    if current is not None:
        if _values_equal(_value(current.item), _value(planned.item)):
            return

        raise _conflict(
            planned,
            _MISSING,
            _value(current.item),
            _value(planned.item),
        )

    parent_path = path[:-1]
    key = copy.deepcopy(planned.key)
    item = copy.deepcopy(planned.item)
    if not parent_path:
        parent_container = root
    else:
        parent = nodes.get(parent_path)
        if parent is None or not isinstance(parent.item, (InlineTable, Table)):
            raise _conflict(planned, _MISSING, _MISSING, _value(planned.item))
        parent_container = parent.item.value

    parent_container.append(key, item)
    nodes[path] = _Node(path, parent_container, key, item)
    if isinstance(item, Table):
        nodes.update(_collect(item.value, path))


def _merge_removed(
    original: _Node,
    current: _Node | None,
) -> None:
    if current is None:
        return

    table = isinstance(original.item, Table) and isinstance(current.item, Table)
    if not _state(original, table=table) == _state(current, table=table):
        raise _conflict(
            original,
            _value(original.item),
            _value(current.item),
            _MISSING,
        )

    current.parent.remove(current.key)


def _merge_comments(
    original: Container,
    planned: Container,
    current: Container,
) -> None:
    original_comments = _collect_comments(original)
    planned_comments = _collect_comments(planned)
    current_comments = _collect_comments(current)

    for anchor in set(original_comments) & set(planned_comments):
        original_node = original_comments[anchor]
        planned_node = planned_comments[anchor]
        current_node = current_comments.get(anchor)

        original_state = _standalone_comment(original_node.item)
        planned_state = _standalone_comment(planned_node.item)
        if original_state == planned_state:
            continue

        if current_node is None:
            raise _comment_conflict(
                planned_node,
                original_state[1],
                _MISSING,
                planned_state[1],
            )

        current_state = _standalone_comment(current_node.item)
        if current_state != original_state:
            if current_state != planned_state:
                raise _comment_conflict(
                    planned_node,
                    original_state[1],
                    current_state[1],
                    planned_state[1],
                )
            continue

        current_node.item.trivia.comment_ws = planned_node.item.trivia.comment_ws
        current_node.item.trivia.comment = planned_node.item.trivia.comment

    for anchor in set(original_comments) - set(planned_comments):
        original_node = original_comments[anchor]
        current_node = current_comments.get(anchor)
        if current_node is None:
            continue

        original_state = _standalone_comment(original_node.item)
        current_state = _standalone_comment(current_node.item)
        if current_state != original_state:
            raise _comment_conflict(
                original_node,
                original_state[1],
                current_state[1],
                _MISSING,
            )

        for index, (_, item) in enumerate(current_node.container.body):
            if item is current_node.item:
                current_node.container.body[index] = (None, Null())
                break


def merge_documents(
    original: Container,
    planned: Container,
    current: Container,
) -> Container:
    """Merge changes made in ``planned`` into ``current``.

    ``original`` is the document read before planning.  Only differences from
    that snapshot are applied to ``current``; unrelated current content, including
    comments around the edited values, is left untouched.
    """
    original_nodes = _collect(original)
    planned_nodes = _collect(planned)
    current_nodes = _collect(current)

    for path in sorted(set(planned_nodes) - set(original_nodes), key=len):
        _merge_added(
            current,
            path,
            planned_nodes[path],
            current_nodes.get(path),
            current_nodes,
        )

    for path in sorted(set(original_nodes) - set(planned_nodes), key=len, reverse=True):
        _merge_removed(original_nodes[path], current_nodes.get(path))

    for path in set(original_nodes) & set(planned_nodes):
        _merge_existing(
            original_nodes[path],
            planned_nodes[path],
            current_nodes.get(path),
        )

    _merge_comments(original, planned, current)

    return current
