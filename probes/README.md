# Delayed Job callback-order probe

`callback_order_probe.rb` drives one job through a real `Delayed::Worker`
using the in-memory test backend:

* `attempts` starts at 0
* `perform` raises on every call
* the payload returns `max_attempts = 2`
* the payload defines a custom `reschedule_at(time, attempts)` that returns
  `time` unchanged, so a retry becomes immediately runnable

```
ruby probes/callback_order_probe.rb            # default: destroy_failed_jobs = true
KEEP_FAILED=1 ruby probes/callback_order_probe.rb   # keep the row, exercise fail!
```

It prints an ordered event log, an attempts comparison table, a dedicated
section for the terminal second run, and exits non-zero if any observed order
differs from the expectations below.

## Observed order

First run, attempts = 0 when reserved:

| # | event | attempts seen |
|---|-------|---------------|
| 1 | lifecycle `:perform` before | 0 |
| 2 | payload `before(job)` | 0 |
| 3 | payload `perform` raises `Boom #1` | 0 |
| 4 | payload `error(job, exception)` | **0** |
| 5 | payload `after(job)` | 0 |
| 6 | lifecycle `:error` before | 0 |
| 7 | `job.error = exception` inside `handle_failed_job` | 0 |
| 8 | `job.attempts += 1` -> 1; `1 < 2`, so `job.reschedule_at` is called | **1** |
| 9 | `run_at = time`, `unlock`, `save!` | 1 |
| 10 | lifecycle `:error` after | 1 |
| 11 | lifecycle `:perform` after | 1 |

Second run, the terminal failure, attempts = 1 when reserved:

| # | event | attempts seen |
|---|-------|---------------|
| 1 | lifecycle `:perform` before | 1 |
| 2 | payload `before(job)`, `job.error` still holds `Boom #1` | 1 |
| 3 | payload `perform` raises `Boom #2` | 1 |
| 4 | payload `error(job, exception)`: argument is `Boom #2`, `job.error` is `Boom #1` | **1** |
| 5 | payload `after(job)` | 1 |
| 6 | lifecycle `:error` before | 1 |
| 7 | `job.attempts += 1` -> 2; `2 < 2` is false, so **`reschedule_at` is never called** | 2 |
| 8 | lifecycle `:failure` before | 2 |
| 9 | payload `failure(job)`, `failed_at` still nil | **2** |
| 10 | `destroy` (or `fail!` when `destroy_failed_jobs` is false) | 2 |
| 11 | lifecycle `:failure` after | 2 |
| 12 | lifecycle `:error` after | 2 |
| 13 | lifecycle `:perform` after | 2 |

## Key points

* `payload#error` sees the pre-increment value (0, then 1). `reschedule_at`
  sees the post-increment value (1), because `Worker#reschedule` increments
  `attempts` before deciding whether to retry.
* `payload#failure` sees `attempts == max_attempts` (2) and runs only after
  the `attempts < max_attempts` check has already failed.
* `job.error` / `job.last_error` are assigned in `handle_failed_job`, i.e.
  after the payload `error` hook. During the first `error` hook both are nil;
  during the second they still describe `Boom #1`. The exception passed as
  the second argument is always the current one.
* On the terminal run `reschedule_at` is skipped entirely, so `run_at` keeps
  the value written by the previous retry: no new run time is scheduled and
  the job cannot be reserved again.
* With the default `destroy_failed_jobs = true` the row is destroyed, so
  `failed_at` stays nil. `KEEP_FAILED=1` exercises `fail!`, which sets
  `failed_at` only after the `failure` hook has returned.
* Nesting: the payload `error` hook runs inside `invoke_job`; the lifecycle
  `:error` callbacks wrap `handle_failed_job`; the lifecycle `:failure`
  callbacks wrap the `failure` hook plus the destroy/persist step.
