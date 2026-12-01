import threading

import tenacity


# Deep recursion of the same decorated function.
@tenacity.retry(
    retry=tenacity.retry_if_exception_type(RuntimeError),
    wait=tenacity.wait_none(),
    stop=tenacity.stop_after_attempt(50),
)
def recursive(depth: int) -> int:
    if depth == 0:
        raise RuntimeError("seed")
    return recursive(depth - 1) + 1


try:
    recursive(3)
except tenacity.RetryError:
    pass


# Many threads sharing one decorated function must keep independent views.
@tenacity.retry(
    retry=tenacity.retry_if_exception_type(RuntimeError),
    stop=tenacity.stop_after_attempt(10),
)
def shared(rounds: int) -> int:
    observed = shared.retry.statistics["attempt_number"]
    if observed <= rounds:
        raise RuntimeError("retry")
    return observed


results: dict[int, int] = {}


def run(thread_id: int) -> None:
    results[thread_id] = shared(thread_id + 1)


threads = [threading.Thread(target=run, args=(i,)) for i in range(8)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()

assert results == {i: i + 2 for i in range(8)}, results
print("sync stress ok:", results)
print("final shared statistics:", shared.statistics)
