"""Consolidated verification of the requested statistics lifecycle."""

import asyncio

import tenacity


# 1. Sync: outer fails once (one recognizable wait), inner succeeds once.
sync_events = []


def cb(tag):
    def _cb(rs):
        sync_events.append(
            (tag, rs.fn.__name__, rs.attempt_number,
             rs.retry_object.statistics["attempt_number"],
             rs.retry_object.statistics["idle_for"])
        )

    return _cb


common = dict(
    retry=tenacity.retry_if_exception_type(RuntimeError),
    stop=tenacity.stop_after_attempt(3),
)


@tenacity.retry(
    sleep=lambda s: None,
    wait=tenacity.wait_fixed(0.3),
    before=cb("before"),
    after=cb("after"),
    before_sleep=cb("before_sleep"),
    **common,
)
def outer():
    if not getattr(outer, "failed", False):
        outer.failed = True
        raise RuntimeError
    return inner()


@tenacity.retry(before=cb("before"), **common)
def inner():
    return "ok"


assert outer() == "ok"
assert ("before_sleep", "outer", 1, 2, 0.3) in sync_events
assert ("before", "inner", 1, 1, 0) in sync_events
assert outer.statistics["attempt_number"] == 2
assert outer.statistics["idle_for"] == 0.3
assert inner.statistics["attempt_number"] == 1
print("1. sync nested lifecycle OK")


# 2. Async: latch-interleaved tasks; one cancelled mid-attempt, other succeeds.
async def amain():
    a_started = asyncio.Event()
    b_started = asyncio.Event()
    release = asyncio.Event()
    seen = {"cancel": [], "win": []}

    @tenacity.retry(
        sleep=lambda s: asyncio.sleep(0),
        retry=tenacity.retry_if_exception_type(RuntimeError),
        wait=tenacity.wait_fixed(0.4),
        stop=tenacity.stop_after_attempt(10),
    )
    async def flaky(role):
        seen[role].append(dict(flaky.retry.statistics))
        if role == "cancel":
            a_started.set()
            await release.wait()
            raise asyncio.CancelledError
        await a_started.wait()
        b_started.set()
        if flaky.retry.statistics["attempt_number"] == 1:
            raise RuntimeError
        return "winner"

    cancel_task = asyncio.create_task(flaky("cancel"))
    win_task = asyncio.create_task(flaky("win"))
    await asyncio.gather(a_started.wait(), b_started.wait())

    release.set()
    try:
        await cancel_task
    except asyncio.CancelledError:
        pass
    assert await win_task == "winner"

    assert [s["attempt_number"] for s in seen["cancel"]] == [1]
    assert [s["attempt_number"] for s in seen["win"]] == [1, 2]
    assert seen["win"][-1]["idle_for"] == 0.4
    assert seen["cancel"][-1]["idle_for"] == 0
    assert flaky.statistics["attempt_number"] == 2
    assert flaky.statistics["idle_for"] == 0.4
    print("2. async interleaving/cancellation OK")


asyncio.run(amain())


# 3. Control: single-attempt ordinary decorated function.
@tenacity.retry(stop=tenacity.stop_after_attempt(3))
def once():
    return 1


assert once() == 1
assert once.statistics["attempt_number"] == 1
assert once.retry.statistics["attempt_number"] == 1
print("3. single-attempt control OK")
