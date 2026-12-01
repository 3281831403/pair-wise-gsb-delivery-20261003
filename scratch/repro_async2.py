import asyncio

import tenacity


async def main():
    task_a_entered = asyncio.Event()
    task_b_entered = asyncio.Event()

    @tenacity.retry(
        retry=tenacity.retry_if_exception_type(RuntimeError),
        wait=tenacity.wait_fixed(0.001),
        stop=tenacity.stop_after_attempt(10),
    )
    async def flaky(task_id, own_event, other_event):
        own_event.set()
        await other_event.wait()
        seen = flaky.retry.statistics.get("attempt_number")
        print(f"task {task_id} attempt; shared stats says {seen}")
        if task_id == "a":
            raise RuntimeError("a always fails")
        return "b-ok"

    a = asyncio.create_task(flaky("a", task_a_entered, task_b_entered))
    b = asyncio.create_task(flaky("b", task_b_entered, task_a_entered))

    results = await asyncio.gather(a, b, return_exceptions=True)
    print("results:", results)
    print("final shared statistics:", flaky.statistics)


asyncio.run(main())
