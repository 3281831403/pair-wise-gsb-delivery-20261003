"""Probe: early-return difference between joblib's two generator modes.

Same two tasks are run twice with the identical timeline:

  * task 0 ("slow") blocks on a manual gate (threading.Event) until the main
    thread explicitly releases it.
  * task 1 ("fast") only waits briefly, then signals its own completion event
    so its completion can be observed independently of result retrieval.

For each mode (ordered ``return_as="generator"`` and unordered
``return_as="generator_unordered"``) we record:

  1. the item handed back by the *first* ``next()`` call,
  2. the order in which the two results finally appear when the generator is
     fully drained,
  3. the order in which the worker tasks actually complete.

The threading backend is used on purpose: ``supports_retrieve_callback=True``
means task outcomes are registered from a pool callback thread, and a plain
``threading.Event`` can be shared with the worker as the manual gate.
"""

import threading
import time

from joblib import Parallel, delayed


NEXT_TIMEOUT = 5.0  # seconds; a timeout means next() is blocked on task 0


def make_tasks(log):
    """Build the same pair of tasks and their synchronization events."""
    task0_started = threading.Event()   # task 0 has begun executing
    release_task0 = threading.Event()   # manual gate: set => task 0 may finish
    task1_done = threading.Event()      # set by task 1 itself when finished

    def slow_task_0():
        log.append(("task0 start", time.monotonic()))
        task0_started.set()
        # Manually block until the probe driver opens the gate.
        release_task0.wait()
        log.append(("task0 finish", time.monotonic()))
        return "result-0"

    def fast_task_1():
        log.append(("task1 start", time.monotonic()))
        # Small sleep so task 0 is guaranteed to be parked on its gate first,
        # while task 1 itself stays quick and independently observable.
        time.sleep(0.2)
        task1_done.set()
        log.append(("task1 finish", time.monotonic()))
        return "result-1"

    tasks = [slow_task_0, fast_task_1]
    events = dict(
        task0_started=task0_started,
        release_task0=release_task0,
        task1_done=task1_done,
    )
    return tasks, events


def call_next_with_timeout(generator, mode):
    """Call next() in a worker thread so the main thread can time-box it.

    Returns (item, thread, box). ``item`` is None when next() is still
    blocked after the timeout. The caller must always join the thread: after
    the manual gate is opened, a blocked next() resumes and consumes the
    first generator item inside this helper thread.
    """
    box = {}

    def worker():
        try:
            box["item"] = next(generator)
        except StopIteration:
            box["item"] = "<StopIteration>"
        except Exception as exc:  # pragma: no cover - diagnostic only
            box["item"] = f"<{type(exc).__name__}: {exc}>"

    t = threading.Thread(target=worker, name=f"next-{mode}", daemon=True)
    t.start()
    t.join(timeout=NEXT_TIMEOUT)
    if t.is_alive():
        return None, t, box  # next() is still parked waiting for task 0
    return box["item"], t, box


def run_mode(return_as, report):
    mode = return_as
    log = []
    tasks, events = make_tasks(log)

    parallel = Parallel(n_jobs=2, backend="threading", return_as=return_as)
    gen = parallel(delayed(func)() for func in tasks)

    # Wait until both tasks have actually started; task 0 must be parked on
    # its gate before we make any observation.
    assert events["task0_started"].wait(timeout=5.0), "task 0 never started"

    # Observe task 1's completion independently of any next() retrieval.
    assert events["task1_done"].wait(timeout=5.0), "task 1 never completed"
    finished_before_gate = [name for name, _ in log if name.endswith("finish")]
    assert finished_before_gate == ["task1 finish"], (
        f"only task 1 may be finished while the gate is closed, got: "
        f"{finished_before_gate}"
    )
    report.append(
        f"[{mode}] while task 0 is still gated, completed tasks: "
        f"{finished_before_gate}"
    )

    # First next() while task 0 is still manually blocked.
    first, next_thread, next_box = call_next_with_timeout(gen, mode)
    if first is None:
        report.append(
            f"[{mode}] first next(): BLOCKED for {NEXT_TIMEOUT}s "
            "(task 1 is done but ordered retrieval waits on task 0)"
        )
        first_observation = "blocked"
    else:
        report.append(f"[{mode}] first next() returned item: {first!r}")
        first_observation = first

    # Only now is task 0 allowed to end.
    events["release_task0"].set()

    # A blocked next() resumes inside the helper thread once the gate opens;
    # join it so its item is accounted for before we drain the rest.
    if first is None:
        next_thread.join(timeout=5.0)
        assert not next_thread.is_alive(), "next() never resumed after gate open"
        first = next_box["item"]
        report.append(f"[{mode}] next() after gate release returned: {first!r}")

    # Fully drain the generator and record the final appearance order.
    drained = [first]
    for item in gen:
        drained.append(item)
    report.append(f"[{mode}] final result order after draining: {drained}")

    # Now that both tasks have ended, reconstruct the worker-side completion
    # order from their timestamped log entries.
    completion_order = [name for name, _ in log if name.endswith("finish")]
    report.append(
        f"[{mode}] task completion order (worker side): {completion_order}"
    )

    # Sanity checks tying the observation to the documented semantics.
    if mode == "generator_unordered":
        assert first_observation == "result-1", (
            "unordered mode should surface the already-finished task 1 first"
        )
        assert drained == ["result-1", "result-0"]
    else:
        assert first_observation == "blocked", (
            "ordered mode must not return task 1 before task 0 finishes"
        )
        assert drained == ["result-0", "result-1"]
    assert completion_order == ["task1 finish", "task0 finish"]

    return dict(
        mode=mode,
        first_next=first_observation,
        final_order=drained,
        completion_order=completion_order,
    )


def main():
    report = []
    report.append("joblib Parallel generator early-return probe")
    report.append("=" * 60)
    report.append(
        "shared scenario: task 0 blocked manually, task 1 finishes fast"
    )
    report.append("")

    summaries = []
    for return_as in ("generator", "generator_unordered"):
        summaries.append(run_mode(return_as, report))
        report.append("")

    report.append("-" * 60)
    report.append("SUMMARY (same task pair, same timeline, two modes)")
    report.append(
        f"{'mode':<22}{'first next()':<16}{'final order':<24}completion order"
    )
    for s in summaries:
        first = s["first_next"]
        first_label = first if first == "blocked" else repr(first)
        report.append(
            f"{s['mode']:<22}{first_label:<16}"
            f"{str(s['final_order']):<24}{s['completion_order']}"
        )
    report.append("")
    report.append(
        "Interpretation: both modes see task 1 finish first on the workers, "
        "but only"
    )
    report.append(
        "generator_unordered lets the first next() return result-1 early; "
        "the ordered"
    )
    report.append(
        "generator parks next() until the manually blocked task 0 is released."
    )

    text = "\n".join(report)
    print(text)
    return text


if __name__ == "__main__":
    main()
