import asyncio

import tenacity


async def main() -> None:
    @tenacity.retry(
        retry=tenacity.retry_if_exception_type(RuntimeError),
        wait=tenacity.wait_fixed(0.001),
        stop=tenacity.stop_after_attempt(20),
    )
    async def worker(idx: int) -> int:
        current = tenacity_module_stats(worker)
        if current < 3:
            # Yield to interleave sibling tasks heavily, then fail the first
            # two attempts so each worker performs exactly three attempts.
            await asyncio.sleep(0)
            raise RuntimeError("transient")
        return idx

    def tenacity_module_stats(fn: object) -> int:
        return fn.retry.statistics["attempt_number"]  # type: ignore[attr-defined]

    results = await asyncio.gather(*(worker(i) for i in range(25)))
    assert results == list(range(25))
    # Every task observed exactly its own attempts 1, 2, 3.
    assert worker.statistics["attempt_number"] in (3,)
    print("stress ok, final attempt_number =", worker.statistics["attempt_number"])


asyncio.run(main())
