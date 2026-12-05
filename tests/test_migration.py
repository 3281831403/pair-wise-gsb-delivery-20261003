from __future__ import annotations

import typing as t

import blinker


def make_namespace() -> (
    tuple[blinker.Namespace, blinker.NamedSignal, blinker.NamedSignal]
):
    ns = blinker.Namespace()
    cache = ns.signal("cache_ready")
    index = ns.signal("index_ready")
    return ns, cache, index


def test_confirm_conflict_is_atomic() -> None:
    ns, cache, index = make_namespace()
    plan = ns.plan_migration(
        {"cache_ready": "cache-ready", "index_ready": "index-ready"}
    )
    assert not plan.conflicts

    # Another plugin registers its own signal through the plain dict
    # interface before the plan is confirmed.
    other = blinker.NamedSignal("cache-ready")
    ns["cache-ready"] = other
    assert set(plan.conflicts) == {"cache-ready"}

    receipt = plan.confirm()
    assert not receipt.applied
    assert set(receipt.conflicts) == {"cache-ready"}
    assert receipt.conflicts["cache-ready"] is other

    # The whole group failed: the available name was not bound either.
    assert "index-ready" not in ns
    assert ns["cache-ready"] is other
    assert ns["cache_ready"] is cache
    assert ns["index_ready"] is index


def test_confirmed_aliases_share_receivers() -> None:
    ns, cache, index = make_namespace()
    seen: list[tuple[str, t.Any]] = []

    def on_cache(sender: t.Any, **kw: t.Any) -> None:
        seen.append(("cache", sender))

    def on_index(sender: t.Any, **kw: t.Any) -> None:
        seen.append(("index", sender))

    cache.connect(on_cache, weak=False)
    index.connect(on_index, weak=False)

    plan = ns.plan_migration(
        {"cache_ready": "cache_updated", "index_ready": "index_updated"}
    )
    receipt = plan.confirm()
    assert receipt.applied
    assert receipt.bindings == {
        "cache_updated": "cache_ready",
        "index_updated": "index_ready",
    }

    # Aliases are the same signal objects, found by both the plain signal
    # lookup and dict access.
    assert ns["cache_updated"] is cache
    assert ns.signal("index_updated") is index

    # Sending from an old handle or a new name reaches the same receivers.
    cache.send("old")
    ns["cache_updated"].send("new")
    ns.signal("index_updated").send("idx")
    assert seen == [("cache", "old"), ("cache", "new"), ("index", "idx")]


def test_undo_skips_reused_names() -> None:
    ns, cache, index = make_namespace()
    plan = ns.plan_migration(
        {"cache_ready": "cache_updated", "index_ready": "index_updated"}
    )
    receipt = plan.confirm()
    assert receipt.applied

    # One compatible name is replaced by an independently registered signal.
    independent = blinker.NamedSignal("cache_updated")
    ns["cache_updated"] = independent

    undo = receipt.undo()
    assert undo.undone
    assert undo.removed == {"index_updated": "index_ready"}
    assert undo.skipped == {"cache_updated": "cache_ready"}

    # The untouched alias retired; the independent signal and old handles
    # remain usable.
    assert "index_updated" not in ns
    assert ns["cache_updated"] is independent
    assert ns["cache_ready"] is cache
    assert ns["index_ready"] is index


def test_repeated_confirm_and_undo_report_original() -> None:
    ns, cache, index = make_namespace()
    plan = ns.plan_migration(
        {"cache_ready": "cache_updated", "index_ready": "index_updated"}
    )
    first = plan.confirm()
    assert first.applied

    # Names get reused by other registrations after the fact.
    replacement = blinker.NamedSignal("cache_updated")
    ns["cache_updated"] = replacement

    # Repeating the confirm explains the original result and does not
    # re-bind anything.
    second = plan.confirm()
    assert not second.applied
    assert second.original is first
    assert "repeated" in repr(second)
    assert ns["cache_updated"] is replacement
    assert ns["index_updated"] is index

    undo = first.undo()
    assert undo.undone
    assert undo.removed == {"index_updated": "index_ready"}
    assert undo.skipped == {"cache_updated": "cache_ready"}

    # A name reused after the undo is not touched by the old operation.
    reused = blinker.NamedSignal("index_updated")
    ns["index_updated"] = reused

    again = first.undo()
    assert again.original is undo
    assert not again.removed
    assert not again.skipped
    assert "repeated" in repr(again)
    assert ns["index_updated"] is reused
    assert ns["cache_updated"] is replacement


def test_undo_without_applied_confirm() -> None:
    ns, cache, index = make_namespace()
    plan = ns.plan_migration({"cache_ready": "cache-ready"})
    ns["cache-ready"] = blinker.NamedSignal("cache-ready")

    receipt = plan.confirm()
    assert not receipt.applied

    undo = receipt.undo()
    assert not undo.undone
    assert not undo.removed
    assert "nothing" in repr(undo)


def test_receipts_are_stable_readable_snapshots() -> None:
    ns, cache, index = make_namespace()
    plan = ns.plan_migration(
        {"cache_ready": "cache_updated", "index_ready": "index_updated"}
    )
    receipt = plan.confirm()
    assert "cache_updated" in repr(receipt)

    undo = receipt.undo()
    assert undo.removed == {
        "cache_updated": "cache_ready",
        "index_updated": "index_ready",
    }
    assert "index_updated" in repr(undo)

    # Later registrations do not mutate the recorded history.
    ns["cache_updated"] = blinker.NamedSignal("cache_updated")
    ns["index_updated"] = blinker.NamedSignal("index_updated")
    assert receipt.bindings == {
        "cache_updated": "cache_ready",
        "index_updated": "index_ready",
    }
    assert undo.removed["cache_updated"] == "cache_ready"
