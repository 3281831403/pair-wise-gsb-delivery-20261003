# Parallel generator lifecycle diagnostic

`generator_lifecycle_probe.py` separates four things that are easy to confuse
when one `joblib.Parallel` object is reused across batches and the caller closes
the result generator early:

1. a worker finished a task (`task:end` in a worker thread),
2. the result was registered in the caller's process (`result:register`),
3. the caller closed the generator (`close:call` / `close:return`),
4. the backend finished reclaiming its pool (`cleanup:begin` / `cleanup:end`).

It runs the same event schedule for the ordered (`generator`) and unordered
(`generator_unordered`) generators, and for a close in the dispatching thread
vs. a close in a different thread, then probes a marked submission before and
after a real teardown-finished signal.

## Run

```
python diag/generator_lifecycle_probe.py --out diag/out
```

Options:

* `--modes generator,generator_unordered`
* `--sites dispatch,foreign`
* `--fault abandon_control_point|raise_in_scenario` — inject a failure at the
  `doc0` control point. The faulted run is followed by a healthy re-run of the
  same mode/site pair, proving that blocked tasks are released and the failure
  path is re-runnable.

Exit code is `0` when all invariants hold, `2` on invariant failure, so it works
as a regression check. Results go to `out/report.json` and `out/report.md`
(including a full per-scenario event ledger).

## Schedule (identical for every scenario)

```
doc0 blocks at a control point
doc1 runs to completion
first next() observed
release doc0             <- only after doc1's worker-end event was seen
doc2 blocks at its control point
submit while generator still open  (expected: rejected)
close from the requested site
PRE batch submitted before cleanup:end
let the gated teardown finish; release doc2
POST batch submitted after cleanup:end
remaining next() calls
```

All ordering decisions are driven by `threading.Event`s. A short bounded sleep
is used only to give teardown a chance to progress before `doc2` is released;
the resulting fact ("did teardown end while `doc2` was still blocked?") is read
from a real event.

## What the current joblib shows (threading backend, n_jobs=2)

| | ordered `generator` | unordered `generator_unordered` |
|---|---|---|
| first worker to finish | doc1 | doc1 |
| first `next()` | doc0, after doc0 released | doc1, while doc0 still blocked |
| why | `_retrieve` pops `_jobs[0]` and waits for its status | `_register_outcome` appends on completion |

Close vs teardown:

* **dispatch thread**: `_abort()` + `terminate()` run inline; `close()` returns
  after cleanup:end. `_running`/`_calling` stay set until the generator is
  finalized, so an in-window resubmit is rejected with `RuntimeError`.
* **other thread**: joblib warns and detaches abort+terminate to
  `GeneratorExitThread`; `close()` returns before cleanup:end. An in-window
  resubmit is accepted and runs on an old-pool worker; its `next()` only
  returns after cleanup:end.

Cleanup semantics worth noting: `cleanup:end` fires when the pool's
`terminate()` returns, which for the threading `ThreadPool` can be while a
blocked task's worker thread is still alive. `cleanup:end` is therefore weaker
than "all tasks done".

## Caller-side reuse condition

Only submit the next batch after teardown finished for the previous call:
`cleanup:end` observed, `Parallel._running`/`_calling` false,
`backend._pool is None`, and no old worker thread still alive. In ordinary code
prefer one `Parallel` instance per batch, or consume the generator fully before
reusing it.
