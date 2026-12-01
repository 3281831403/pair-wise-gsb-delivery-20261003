import asyncio

import tenacity


async def main():
    gate = asyncio.Event()
    cancelled_entered = asyncio.Event()
    snapshots = []

    @tenacity.retry(
        retry=tenacity.retry_if_exception_type(RuntimeError),
        wait=tenacity.wait_fixed(0.001),
        stop=tenacity.stop_after_attempt(10),
    )
    async def flaky(task_id):
        snapshots.append(
            (
                task_id,
                flaky.retry.statistics.get("attempt_number"),
                flaky.retry.statistics.get("idle_for"),
            )
        )
        if task_id == "cancelled":
            cancelled_entered.set()
            await gate.wait()
            raise asyncio.CancelledError
        await cancelled_entered.wait()
        gate.set()
        if flaky.retry.statistics.get("attempt_number", 1) == 1:
            raise RuntimeError("retry once")
        return "survivor-ok"

    cancelled_task = asyncio.create_task(flaky("cancelled"))
    survivor = asyncio.create_task(flaky("survivor"))

    await survivor
    cancelled_task.cancel()
    try:
        await cancelled_task
    except asyncio.CancelledError:
        pass

    print("snapshots during execution:")
    for s in snapshots:
        print(" ", s)
    print("final statistics:", flaky.statistics)


asyncio.run(main())
