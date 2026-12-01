import asyncio

import tenacity


async def main() -> None:
    cancelled_started = asyncio.Event()
    survivor_started = asyncio.Event()
    release_cancelled = asyncio.Event()
    snapshots: dict[str, list[dict]] = {"cancelled": [], "survivor": []}

    @tenacity.retry(
        sleep=lambda seconds: asyncio.sleep(0),
        retry=tenacity.retry_if_exception_type(RuntimeError),
        wait=tenacity.wait_fixed(0.5),
        stop=tenacity.stop_after_attempt(10),
    )
    async def flaky(role: str) -> str:
        snapshots[role].append(dict(flaky.retry.statistics))
        if role == "cancelled":
            cancelled_started.set()
            await release_cancelled.wait()
            raise asyncio.CancelledError
        await cancelled_started.wait()
        survivor_started.set()
        if flaky.retry.statistics["attempt_number"] == 1:
            raise RuntimeError("survivor retries once")
        return "survivor-ok"

    cancelled_task = asyncio.create_task(flaky("cancelled"))
    survivor_task = asyncio.create_task(flaky("survivor"))
    await asyncio.gather(cancelled_started.wait(), survivor_started.wait())
    release_cancelled.set()
    try:
        await cancelled_task
    except asyncio.CancelledError:
        print("cancelled task raised CancelledError")
    result = await survivor_task
    print("result", result)
    print("survivor snapshots", snapshots["survivor"])
    print("cancelled snapshots", snapshots["cancelled"])
    print("final view", dict(flaky.statistics))


asyncio.run(main())
