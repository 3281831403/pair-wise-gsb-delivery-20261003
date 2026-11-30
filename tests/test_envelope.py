from __future__ import annotations

import threading

import pytest

from pykka import Future, RequestCancelled, ThreadingFuture
from pykka._envelope import Envelope


def test_envelope_repr() -> None:
    envelope = Envelope("message", reply_to=Future())

    assert repr(envelope) == "Envelope(message='message', reply_to=<pykka.Future>)"


def test_claim_succeeds_for_pending_envelope() -> None:
    envelope = Envelope("message", reply_to=ThreadingFuture())

    assert envelope.claim() is True


def test_claim_fails_for_cancelled_envelope() -> None:
    envelope = Envelope("message", reply_to=ThreadingFuture())
    assert envelope.cancel() is True

    assert envelope.claim() is False


def test_cancel_after_claim_is_too_late() -> None:
    future: ThreadingFuture[str] = ThreadingFuture()
    envelope = Envelope("message", reply_to=future)
    assert envelope.claim() is True

    assert envelope.cancel() is False

    future.set("handled")
    assert future.get(timeout=0) == "handled"


def test_cancel_before_claim_sets_request_cancelled_on_reply_future() -> None:
    future: ThreadingFuture[str] = ThreadingFuture()
    envelope = Envelope("message", reply_to=future)

    assert envelope.cancel() is True

    with pytest.raises(RequestCancelled):
        future.get(timeout=0)


def test_cancel_is_idempotent() -> None:
    future: ThreadingFuture[str] = ThreadingFuture()
    envelope = Envelope("message", reply_to=future)

    assert envelope.cancel() is True
    assert envelope.cancel() is True

    with pytest.raises(RequestCancelled):
        future.get(timeout=0)


def _race_claim_and_cancel(envelope: Envelope[str]) -> tuple[bool, bool]:
    barrier = threading.Barrier(2)
    results: dict[str, bool] = {}

    def claim() -> None:
        barrier.wait(timeout=5)
        results["claim"] = envelope.claim()

    def cancel() -> None:
        barrier.wait(timeout=5)
        results["cancel"] = envelope.cancel()

    threads = [
        threading.Thread(target=claim),
        threading.Thread(target=cancel),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    return results["claim"], results["cancel"]


def test_claim_and_cancel_have_exactly_one_winner_under_race() -> None:
    for _ in range(200):
        future: ThreadingFuture[str] = ThreadingFuture()
        envelope: Envelope[str] = Envelope("message", reply_to=future)

        claimed, cancelled = _race_claim_and_cancel(envelope)

        # Exactly one of the two transitions won. There is no state where the
        # actor both handles a cancelled message, nor one where the cancel is
        # rejected and the message is left unhandled without a failure.
        assert claimed != cancelled

        if cancelled:
            with pytest.raises(RequestCancelled):
                future.get(timeout=0)
        else:
            future.set("handled")
            assert future.get(timeout=0) == "handled"
