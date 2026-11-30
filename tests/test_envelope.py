from __future__ import annotations

from typing import Any

import pytest

from pykka import Future
from pykka._envelope import Envelope


def test_envelope_repr() -> None:
    envelope = Envelope("message", reply_to=Future())

    assert repr(envelope) == "Envelope(message='message', reply_to=<pykka.Future>)"


def test_envelope_keeps_a_reference_to_the_message_by_default() -> None:
    message: dict[str, Any] = {"items": ["A"]}
    envelope = Envelope(message)

    message["items"].append("B")

    assert envelope.message is message
    assert envelope.message == {"items": ["A", "B"]}


def test_envelope_snapshots_the_message_on_creation() -> None:
    message: dict[str, Any] = {"items": ["A"]}
    envelope = Envelope(message, snapshot=True)

    message["items"].append("B")

    assert envelope.message == {"items": ["A"]}
    assert envelope.message is not message


def test_envelope_snapshot_copies_nested_mutable_values() -> None:
    shared: list[str] = ["A"]
    message: dict[str, Any] = {"first": shared, "second": shared}
    envelope = Envelope(message, snapshot=True)

    shared.append("B")

    # The two references must still point to the same object in the snapshot,
    # while no longer sharing anything with the sender's list.
    assert envelope.message["first"] == ["A"]
    assert envelope.message["first"] is envelope.message["second"]
    assert envelope.message["first"] is not shared


def test_envelope_snapshot_does_not_copy_the_reply_future() -> None:
    reply_to: Future[Any] = Future()
    envelope = Envelope({"items": ["A"]}, reply_to=reply_to, snapshot=True)

    assert envelope.reply_to is reply_to


def test_envelope_snapshot_raises_if_the_message_cannot_be_copied() -> None:
    class NotCopyable:
        def __deepcopy__(self, memo: dict[int, Any]) -> NotCopyable:
            msg = "cannot be copied"
            raise TypeError(msg)

    with pytest.raises(TypeError, match="cannot be copied"):
        Envelope({"items": ["A"], "obj": NotCopyable()}, snapshot=True)
