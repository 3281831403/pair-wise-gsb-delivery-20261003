# joblib Parallel generator lifecycle diagnostic

- python: `3.12.14 (main, Aug 25 2026, 14:01:42) [MSC v.1944 64 bit (AMD64)]`
- joblib: `1.7.dev0`
- pid: `17508`
- backend: `threading`, n_jobs=2, batch_size=1, pre_dispatch='all'
- schedule: `doc0` blocks; `doc1` completes; first `next()`; release `doc0`; `doc2` blocks at its control point; submit while open; close; `PRE` submit inside the teardown window; let teardown finish; `POST` submit; remaining `next()`.

## Ordered vs unordered, and close vs teardown

| scenario | first_worker_end | first_registered | first_next_marker | first_next_before_doc0_release | close_thread | close_returned | close_before_cleanup_end | cancel_thread | teardown_thread | detached |
|---|---|---|---|---|---|---|---|---|---|---|
| generator/dispatch | doc1 | Done | doc0 | False | owner-dispatch | True | False | owner-dispatch | owner-dispatch | False |
| generator/foreign | doc1 | Done | doc0 | False | closer-foreign | True | True | GeneratorExitThread | GeneratorExitThread | True |
| generator_unordered/dispatch | doc1 | Done | doc1 | True | owner-dispatch | True | False | owner-dispatch | owner-dispatch | False |
| generator_unordered/foreign | doc1 | Done | doc1 | True | closer-foreign | True | True | GeneratorExitThread | GeneratorExitThread | True |

## Self-checks

All invariants held: ordered waits for the head job; unordered yields on completion; dispatch-thread close runs teardown inline and rejects an in-window resubmit; foreign-thread close detaches teardown, returns early and accepts an in-window resubmit on an old worker; teardown can finish while a worker is still blocked; the post-signal batch always runs on a fresh pool.

## Reuse across the cleanup-finished signal

| scenario | cleanup_end_while_doc2_blocked | workers_alive_at_cleanup_end | submit_while_open | pre_accepted | pre_exception | pre_started | pre_on_old_pool | pre_next_ok | post_ok | post_worker | remaining_next | errors |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| generator/dispatch | True | [Thread-2 (worker)] | rejected:RuntimeError | False | RuntimeError | False | False | False | True | Thread-6 (worker) | StopIteration | [] |
| generator/foreign | True | [Thread-12 (worker)] | rejected:RuntimeError | True | - | True | True | True | True | Thread-16 (worker) | StopIteration | [] |
| generator_unordered/dispatch | True | [Thread-22 (worker)] | rejected:RuntimeError | False | RuntimeError | False | False | False | True | Thread-26 (worker) | StopIteration | [] |
| generator_unordered/foreign | True | [Thread-32 (worker)] | rejected:RuntimeError | True | - | True | True | True | True | Thread-36 (worker) | StopIteration | [] |

## Interpretation

### First result (`first_*` columns)
Same schedule for ordered and unordered: `doc1` is the first task the worker finishes (`first_worker_end=doc1`), it is registered while `doc0` is still blocked, and the result branch differs. Unordered: `_register_outcome` appends the finished job to `_jobs` in completion order, so `next()` yields `doc1` immediately (`first_next_marker=doc1`, `first_next_before_doc0_release=True`). Ordered: `_retrieve` only pops `_jobs[0]` and waits for its status to leave `TASK_PENDING` (`_jobs[0].get_status(...)`); the head is `doc0`, so `next()` blocks until `doc0` is released, then yields `doc0` -- even though `doc1` was already done and registered. The `result_branch_after_doc1_registration` field shows the exact queue state (`[Pending, Done, Pending]` for ordered vs. the completion-ordered `_jobs` for unordered) used to explain this.

### Close vs teardown (`close_*`, `*_thread` columns)
`close_thread` records which thread called `close()`. On the dispatch-thread path `close_before_cleanup_end=False`: abort + terminate run inline in that thread and `close()` returns after teardown. On the foreign-thread path joblib warns and detaches abort + terminate to `GeneratorExitThread`, so `close_before_cleanup_end=True` and `close()` returns while teardown is still in flight. `cancel_thread` / `teardown_thread` name the thread that actually cancelled and reclaimed the pool.

### Reuse (`pre_*`, `post_*`)
`PRE` is submitted before `cleanup:end`, `POST` after. On the dispatch-thread path `close()` has already completed teardown, yet `_running`/`_calling` remain set until the generator is finalized, so the PRE submit is rejected with `RuntimeError` (`pre_accepted=False`). On the foreign-thread path `close()` returns early, `cleanup:end` has not fired (`cleanup_end_seen_at_accept=False`), and the PRE submit is *accepted* and runs on an old-pool worker (`pre_on_old_pool=True`); its `next()` only returns after `cleanup:end` (`cleanup_end_seen_at_next=True`). `workers_alive_at_cleanup_end` records which worker threads were still alive the instant `terminate()` returned, and `cleanup_end_while_doc2_blocked` shows `terminate()` can return while a task is still blocked -- the threading `ThreadPool` does not join its workers, so `cleanup:end` alone is weaker than 'all tasks done'.

### Caller-side reuse conditions

- ``close()`` returning only means the caller stopped consuming. It is NOT a signal that the backend may be reused.
- Closed in the dispatching thread: joblib runs ``_abort()`` (cancel + ``terminate``) inline, so ``close()`` returns after teardown. But ``Parallel._running`` / ``_calling`` stay set until the generator is finalized, so an immediate resubmit is rejected with ``RuntimeError``.
- Closed in any other thread: joblib detects the thread mismatch, warns, and detaches ``_abort()`` + ``_warn_exit_early()`` + ``_terminate_and_reset()`` to ``GeneratorExitThread``. ``close()`` returns while teardown is in flight, and a resubmit in that window is *accepted*.
- ``cleanup:end`` is emitted when the pool's ``terminate()`` returns. With the threading backend ``ThreadPool`` does not join its workers, so ``cleanup:end`` can fire while a blocked task's worker thread is still alive -- ``cleanup:end`` alone is weaker than 'all tasks done'.
- Submitting while the previous call's generator is still open is rejected: ``RuntimeError('This Parallel instance is already running ! …')``.
- Caller-side reuse condition: only submit the next batch after teardown has finished for the previous call -- ``cleanup:end`` observed, ``Parallel._running`` False / ``_calling`` False, ``backend._pool is None``, and no old worker thread still alive. In ordinary code use one ``Parallel`` instance per batch, or consume the generator fully before reusing it.

## Per-scenario event ledger

### generator / close from dispatch thread

- warning `UserWarning`: 1 tasks have been successfully executed  but not used. Additionally, 1 tasks which were still being processed by the workers have been cancelled. You could bene

```
 0.000766 owner-dispatch         owner:create               {}
 0.004665 owner-dispatch         pool:created               {'pool_info': {'id': 2037937336016, 'workers': ['Thread-1 (worker)', 'Thread-2 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-3 (_handle_workers)', '_task_handler': 'Thread-4 (_handle_tasks)', '_result_handler': 'Thread-5 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037937336016, 'call_id': '959face0', 'dispatched': 1, 'completed': 0, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
 0.004757 owner-dispatch         owner:generator_ready      {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037937336016, 'call_id': '959face0', 'dispatched': 3, 'completed': 0, 'consumed': 0, 'jobs_len': 3, 'jobs_set_len': 0}}
 0.004863 Thread-1 (worker)      task:start                 {'marker': 'doc0'}
 0.004874 Thread-1 (worker)      task:blocked               {'marker': 'doc0'}
 0.004941 Thread-2 (worker)      task:start                 {'marker': 'doc1'}
 0.004950 Thread-2 (worker)      task:end                   {'marker': 'doc1', 'duration': 8e-06}
 0.004968 Thread-2 (worker)      task:start                 {'marker': 'doc2'}
 0.004972 Thread-2 (worker)      task:blocked               {'marker': 'doc2'}
 0.005025 Thread-5 (_handle_results) result:register            {'markers': ['doc1'], 'status': 'Done', 'batch_tracker': 2037937092272, 'branch': {'ordered_queue': ['Pending', 'Done', 'Pending'], 'unordered_pending_set': 0, 'head_status': 'Pending', 'return_ordered': True, 'completed': 0, 'consumed': 0}}
 0.005049 MainThread             schedule:doc1_done         {'doc0_end': False, 'branch_after_registration': {'ordered_queue': ['Pending', 'Done', 'Pending'], 'unordered_pending_set': 0, 'head_status': 'Pending', 'return_ordered': True, 'completed': 0, 'consumed': 0}}
 0.005054 MainThread             schedule:ordered_wait      {'head': 'doc0', 'returned': False}
 0.005061 MainThread             schedule:release           {'marker': 'doc0'}
 0.005070 Thread-1 (worker)      task:release               {'marker': 'doc0', 'released': True}
 0.005079 Thread-1 (worker)      task:end                   {'marker': 'doc0', 'duration': 0.000216}
 0.005119 Thread-5 (_handle_results) result:register            {'markers': ['doc0'], 'status': 'Done', 'batch_tracker': 2037938257600, 'branch': {'ordered_queue': ['Done', 'Done', 'Pending'], 'unordered_pending_set': 0, 'head_status': 'Done', 'return_ordered': True, 'completed': 1, 'consumed': 0}}
 0.015457 consumer               next:return                {'marker': 'doc0', 'doc0_end': True}
 0.015532 MainThread             schedule:doc2_start        {'blocked': True}
 0.015565 MainThread             submit:while_open_rejected {'error': 'RuntimeError'}
 0.015610 owner-dispatch         close:call                 {'site': 'dispatch', 'recovery': False}
 0.015640 owner-dispatch         abort:enter                {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037937336016, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 2, 'jobs_set_len': 0}}
 0.015660 owner-dispatch         cleanup:begin              {'pool': 2037937336016, 'pool_info': {'id': 2037937336016, 'workers': ['Thread-1 (worker)', 'Thread-2 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-3 (_handle_workers)', '_task_handler': 'Thread-4 (_handle_tasks)', '_result_handler': 'Thread-5 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': 2037937336016, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 2, 'jobs_set_len': 0}}
 0.015711 MainThread             window:open                {'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': 2037937336016, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 2, 'jobs_set_len': 0}}
 5.026519 owner-dispatch         cleanup:resume             {'pool': 2037937336016, 'gate_opened': False, 'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': 2037937336016, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 2, 'jobs_set_len': 0}}
 5.027843 owner-dispatch         cleanup:end                {'pool': 2037937336016, 'pool_is_none': True, 'workers': ['Thread-1 (worker)', 'Thread-2 (worker)'], 'workers_still_alive_at_end': ['Thread-2 (worker)'], 'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': None, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 2, 'jobs_set_len': 0}}
 5.027865 owner-dispatch         abort:exit                 {'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 2, 'jobs_set_len': 0}}
 5.027872 owner-dispatch         warn:exit_early            {'ready': 1, 'dispatched': 3, 'completed': 2, 'consumed': 1}
 5.027912 owner-dispatch         call:reset:enter           {'state': {'running': False, 'calling': True, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
 5.027919 owner-dispatch         cleanup:noop               {'state': {'running': False, 'calling': False, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
 5.027922 owner-dispatch         call:reset:exit            {'state': {'running': False, 'calling': False, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
 5.027930 owner-dispatch         close:return               {'site': 'dispatch'}
15.005325 Thread-2 (worker)      task:release               {'marker': 'doc2', 'released': False}
15.005356 Thread-2 (worker)      task:end                   {'marker': 'doc2', 'duration': 15.000384}
15.021061 MainThread             window:pre_accepted_seen   {'accepted': False, 'started': False, 'state': {'running': False, 'calling': False, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
15.221319 MainThread             schedule:release           {'marker': 'doc2', 'cleanup_end_before_release': True}
15.221363 MainThread             window:cleanup_end         {'state': {'running': False, 'calling': False, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': '959face0', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
15.224720 MainThread             pool:created               {'pool_info': {'id': 2037938427120, 'workers': ['Thread-6 (worker)', 'Thread-7 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-8 (_handle_workers)', '_task_handler': 'Thread-9 (_handle_tasks)', '_result_handler': 'Thread-10 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938427120, 'call_id': 'aa42824f', 'dispatched': 1, 'completed': 0, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
15.224808 Thread-6 (worker)      task:start                 {'marker': 'POST'}
15.224816 Thread-6 (worker)      task:end                   {'marker': 'POST', 'duration': 7e-06}
15.224857 Thread-10 (_handle_results) result:register            {'markers': ['POST'], 'status': 'Done', 'batch_tracker': 2037937092272, 'branch': {'ordered_queue': ['Done'], 'unordered_pending_set': 0, 'head_status': 'Done', 'return_ordered': True, 'completed': 0, 'consumed': 0}}
15.235376 MainThread             call:reset:enter           {'state': {'running': False, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938427120, 'call_id': 'aa42824f', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
15.235438 MainThread             cleanup:begin              {'pool': 2037938427120, 'pool_info': {'id': 2037938427120, 'workers': ['Thread-6 (worker)', 'Thread-7 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-8 (_handle_workers)', '_task_handler': 'Thread-9 (_handle_tasks)', '_result_handler': 'Thread-10 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': 2037938427120, 'call_id': 'aa42824f', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
15.236369 MainThread             cleanup:end                {'pool': 2037938427120, 'pool_is_none': True, 'workers': ['Thread-6 (worker)', 'Thread-7 (worker)'], 'workers_still_alive_at_end': [], 'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': None, 'call_id': 'aa42824f', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
15.236472 MainThread             call:reset:exit            {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': None, 'call_id': 'aa42824f', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
```

### generator / close from foreign thread

- warning `UserWarning`: A generator produced by joblib.Parallel has been gc'ed in an unexpected thread. This behavior should not cause major -issues but to make sure, please report thi
- warning `UserWarning`: 1 tasks have been successfully executed  but not used. You could benefit from adjusting the input task iterator to limit unnecessary computation time.

```
 0.000604 owner-dispatch         owner:create               {}
 0.003008 owner-dispatch         pool:created               {'pool_info': {'id': 2037938429904, 'workers': ['Thread-11 (worker)', 'Thread-12 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-13 (_handle_workers)', '_task_handler': 'Thread-14 (_handle_tasks)', '_result_handler': 'Thread-15 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938429904, 'call_id': '74590828', 'dispatched': 1, 'completed': 0, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
 0.003087 owner-dispatch         owner:generator_ready      {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938429904, 'call_id': '74590828', 'dispatched': 3, 'completed': 0, 'consumed': 0, 'jobs_len': 3, 'jobs_set_len': 0}}
 0.003181 Thread-11 (worker)     task:start                 {'marker': 'doc0'}
 0.003189 Thread-11 (worker)     task:blocked               {'marker': 'doc0'}
 0.003206 Thread-12 (worker)     task:start                 {'marker': 'doc1'}
 0.003210 Thread-12 (worker)     task:end                   {'marker': 'doc1', 'duration': 4e-06}
 0.003226 Thread-12 (worker)     task:start                 {'marker': 'doc2'}
 0.003229 Thread-12 (worker)     task:blocked               {'marker': 'doc2'}
 0.003303 Thread-15 (_handle_results) result:register            {'markers': ['doc1'], 'status': 'Done', 'batch_tracker': 2037938431488, 'branch': {'ordered_queue': ['Pending', 'Done', 'Pending'], 'unordered_pending_set': 0, 'head_status': 'Pending', 'return_ordered': True, 'completed': 0, 'consumed': 0}}
 0.003337 MainThread             schedule:doc1_done         {'doc0_end': False, 'branch_after_registration': {'ordered_queue': ['Pending', 'Done', 'Pending'], 'unordered_pending_set': 0, 'head_status': 'Pending', 'return_ordered': True, 'completed': 0, 'consumed': 0}}
 0.003343 MainThread             schedule:ordered_wait      {'head': 'doc0', 'returned': False}
 0.003351 MainThread             schedule:release           {'marker': 'doc0'}
 0.003365 Thread-11 (worker)     task:release               {'marker': 'doc0', 'released': True}
 0.003368 Thread-11 (worker)     task:end                   {'marker': 'doc0', 'duration': 0.000187}
 0.003391 Thread-15 (_handle_results) result:register            {'markers': ['doc0'], 'status': 'Done', 'batch_tracker': 2037938430336, 'branch': {'ordered_queue': ['Done', 'Done', 'Pending'], 'unordered_pending_set': 0, 'head_status': 'Done', 'return_ordered': True, 'completed': 1, 'consumed': 0}}
 0.013487 consumer               next:return                {'marker': 'doc0', 'doc0_end': True}
 0.013624 MainThread             schedule:doc2_start        {'blocked': True}
 0.013662 MainThread             submit:while_open_rejected {'error': 'RuntimeError'}
 0.014009 closer-foreign         close:call                 {'site': 'foreign'}
 0.014186 owner-dispatch         owner:leave_close_to_foreign {}
 0.014327 GeneratorExitThread    abort:enter                {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938429904, 'call_id': '74590828', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 2, 'jobs_set_len': 0}}
 0.014358 GeneratorExitThread    cleanup:begin              {'pool': 2037938429904, 'pool_info': {'id': 2037938429904, 'workers': ['Thread-11 (worker)', 'Thread-12 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-13 (_handle_workers)', '_task_handler': 'Thread-14 (_handle_tasks)', '_result_handler': 'Thread-15 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': 2037938429904, 'call_id': '74590828', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 2, 'jobs_set_len': 0}}
 0.014421 MainThread             window:open                {'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': 2037938429904, 'call_id': '74590828', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 2, 'jobs_set_len': 0}}
 0.014522 closer-foreign         close:return               {'site': 'foreign'}
 0.014719 submit-pre             window:pre_accepted        {'accepted': True}
 0.014811 Thread-11 (worker)     task:start                 {'marker': 'PRE'}
 0.014825 Thread-11 (worker)     task:end                   {'marker': 'PRE', 'duration': 1.2e-05}
 0.014875 Thread-15 (_handle_results) result:register            {'markers': ['PRE'], 'status': 'Done', 'batch_tracker': 2037938433696, 'branch': {'ordered_queue': ['Done'], 'unordered_pending_set': 0, 'head_status': 'Done', 'return_ordered': True, 'completed': 0, 'consumed': 0}}
 0.014905 MainThread             window:pre_accepted_seen   {'accepted': True, 'started': True, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938429904, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
 0.014929 GeneratorExitThread    cleanup:resume             {'pool': 2037938429904, 'gate_opened': True, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938429904, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
 0.015260 GeneratorExitThread    cleanup:end                {'pool': 2037938429904, 'pool_is_none': True, 'workers': ['Thread-11 (worker)', 'Thread-12 (worker)'], 'workers_still_alive_at_end': ['Thread-12 (worker)'], 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': None, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
 0.015270 GeneratorExitThread    abort:exit                 {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
 0.015273 GeneratorExitThread    warn:exit_early            {'ready': 1, 'dispatched': 1, 'completed': 1, 'consumed': 0}
 0.015287 GeneratorExitThread    call:reset:enter           {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
 0.015290 GeneratorExitThread    cleanup:noop               {'state': {'running': True, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
 0.015292 GeneratorExitThread    call:reset:exit            {'state': {'running': True, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
 0.024878 submit-pre             call:reset:enter           {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.024903 submit-pre             cleanup:noop               {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.024909 submit-pre             call:reset:exit            {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.024935 submit-pre             window:pre_next            {'marker': 'PRE', 'error': None, 'cleanup_end': True}
 0.215484 MainThread             schedule:release           {'marker': 'doc2', 'cleanup_end_before_release': True}
 0.215549 MainThread             window:cleanup_end         {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '07b892b3', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.215622 Thread-12 (worker)     task:release               {'marker': 'doc2', 'released': True}
 0.215659 Thread-12 (worker)     task:end                   {'marker': 'doc2', 'duration': 0.21243}
 0.220060 MainThread             pool:created               {'pool_info': {'id': 2037938433696, 'workers': ['Thread-16 (worker)', 'Thread-17 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-18 (_handle_workers)', '_task_handler': 'Thread-19 (_handle_tasks)', '_result_handler': 'Thread-20 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938433696, 'call_id': '3a92b35a', 'dispatched': 1, 'completed': 0, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 0}}
 0.220352 Thread-16 (worker)     task:start                 {'marker': 'POST'}
 0.220370 Thread-16 (worker)     task:end                   {'marker': 'POST', 'duration': 1.7e-05}
 0.220450 Thread-20 (_handle_results) result:register            {'markers': ['POST'], 'status': 'Done', 'batch_tracker': 2037938431536, 'branch': {'ordered_queue': ['Done'], 'unordered_pending_set': 0, 'head_status': 'Done', 'return_ordered': True, 'completed': 0, 'consumed': 0}}
 0.230248 MainThread             call:reset:enter           {'state': {'running': False, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938433696, 'call_id': '3a92b35a', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.230301 MainThread             cleanup:begin              {'pool': 2037938433696, 'pool_info': {'id': 2037938433696, 'workers': ['Thread-16 (worker)', 'Thread-17 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-18 (_handle_workers)', '_task_handler': 'Thread-19 (_handle_tasks)', '_result_handler': 'Thread-20 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': 2037938433696, 'call_id': '3a92b35a', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.231043 MainThread             cleanup:end                {'pool': 2037938433696, 'pool_is_none': True, 'workers': ['Thread-16 (worker)', 'Thread-17 (worker)'], 'workers_still_alive_at_end': [], 'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': None, 'call_id': '3a92b35a', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.231124 MainThread             call:reset:exit            {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': None, 'call_id': '3a92b35a', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
```

### generator_unordered / close from dispatch thread

- warning `UserWarning`: 2 tasks which were still being processed by the workers have been cancelled. You could benefit from adjusting the input task iterator to limit unnecessary compu

```
 0.000659 owner-dispatch         owner:create               {}
 0.002578 owner-dispatch         pool:created               {'pool_info': {'id': 2037938427552, 'workers': ['Thread-21 (worker)', 'Thread-22 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-23 (_handle_workers)', '_task_handler': 'Thread-24 (_handle_tasks)', '_result_handler': 'Thread-25 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938427552, 'call_id': 'c9f14879', 'dispatched': 1, 'completed': 0, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 1}}
 0.002703 owner-dispatch         owner:generator_ready      {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938427552, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 0, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 3}}
 0.002864 Thread-21 (worker)     task:start                 {'marker': 'doc0'}
 0.002877 Thread-21 (worker)     task:blocked               {'marker': 'doc0'}
 0.002908 Thread-22 (worker)     task:start                 {'marker': 'doc1'}
 0.002916 Thread-22 (worker)     task:end                   {'marker': 'doc1', 'duration': 7e-06}
 0.002946 Thread-22 (worker)     task:start                 {'marker': 'doc2'}
 0.002952 Thread-22 (worker)     task:blocked               {'marker': 'doc2'}
 0.003074 Thread-25 (_handle_results) result:register            {'markers': ['doc1'], 'status': 'Done', 'batch_tracker': 2037938433936, 'branch': {'ordered_queue': ['Done'], 'unordered_pending_set': 3, 'head_status': 'Done', 'return_ordered': False, 'completed': 0, 'consumed': 0}}
 0.003111 MainThread             schedule:doc1_done         {'doc0_end': False, 'branch_after_registration': {'ordered_queue': ['Done'], 'unordered_pending_set': 3, 'head_status': 'Done', 'return_ordered': False, 'completed': 0, 'consumed': 0}}
 0.013084 consumer               next:return                {'marker': 'doc1', 'doc0_end': False}
 0.013154 MainThread             schedule:unordered_first   {'returned': True}
 0.013172 MainThread             schedule:release           {'marker': 'doc0'}
 0.013188 MainThread             schedule:doc2_start        {'blocked': True}
 0.013215 MainThread             submit:while_open_rejected {'error': 'RuntimeError'}
 0.013248 owner-dispatch         close:call                 {'site': 'dispatch', 'recovery': False}
 0.013274 owner-dispatch         abort:enter                {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938427552, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 2}}
 0.013292 owner-dispatch         cleanup:begin              {'pool': 2037938427552, 'pool_info': {'id': 2037938427552, 'workers': ['Thread-21 (worker)', 'Thread-22 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-23 (_handle_workers)', '_task_handler': 'Thread-24 (_handle_tasks)', '_result_handler': 'Thread-25 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': 2037938427552, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 2}}
 0.013318 Thread-21 (worker)     task:release               {'marker': 'doc0', 'released': True}
 0.013321 Thread-21 (worker)     task:end                   {'marker': 'doc0', 'duration': 0.010458}
 0.013395 MainThread             window:open                {'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': 2037938427552, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 2}}
 5.015786 owner-dispatch         cleanup:resume             {'pool': 2037938427552, 'gate_opened': False, 'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': 2037938427552, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 2}}
 5.016548 owner-dispatch         cleanup:end                {'pool': 2037938427552, 'pool_is_none': True, 'workers': ['Thread-21 (worker)', 'Thread-22 (worker)'], 'workers_still_alive_at_end': ['Thread-22 (worker)'], 'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': None, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 2}}
 5.016564 owner-dispatch         abort:exit                 {'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 2}}
 5.016568 owner-dispatch         warn:exit_early            {'ready': 0, 'dispatched': 3, 'completed': 1, 'consumed': 1}
 5.016598 owner-dispatch         call:reset:enter           {'state': {'running': False, 'calling': True, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
 5.016603 owner-dispatch         cleanup:noop               {'state': {'running': False, 'calling': False, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
 5.016606 owner-dispatch         call:reset:exit            {'state': {'running': False, 'calling': False, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
 5.016615 owner-dispatch         close:return               {'site': 'dispatch'}
15.007550 Thread-22 (worker)     task:release               {'marker': 'doc2', 'released': False}
15.007581 Thread-22 (worker)     task:end                   {'marker': 'doc2', 'duration': 15.004632}
15.023081 MainThread             window:pre_accepted_seen   {'accepted': False, 'started': False, 'state': {'running': False, 'calling': False, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
15.223530 MainThread             schedule:release           {'marker': 'doc2', 'cleanup_end_before_release': True}
15.223616 MainThread             window:cleanup_end         {'state': {'running': False, 'calling': False, 'aborting': True, 'aborted': True, 'pool_id': None, 'call_id': 'c9f14879', 'dispatched': 3, 'completed': 1, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
15.227873 MainThread             pool:created               {'pool_info': {'id': 2037938430192, 'workers': ['Thread-26 (worker)', 'Thread-27 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-28 (_handle_workers)', '_task_handler': 'Thread-29 (_handle_tasks)', '_result_handler': 'Thread-30 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938430192, 'call_id': '9f965b7e', 'dispatched': 1, 'completed': 0, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 1}}
15.228331 Thread-26 (worker)     task:start                 {'marker': 'POST'}
15.228363 Thread-26 (worker)     task:end                   {'marker': 'POST', 'duration': 3.5e-05}
15.228478 Thread-30 (_handle_results) result:register            {'markers': ['POST'], 'status': 'Done', 'batch_tracker': 2037938432976, 'branch': {'ordered_queue': ['Done'], 'unordered_pending_set': 1, 'head_status': 'Done', 'return_ordered': False, 'completed': 0, 'consumed': 0}}
15.238309 MainThread             call:reset:enter           {'state': {'running': False, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938430192, 'call_id': '9f965b7e', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
15.238340 MainThread             cleanup:begin              {'pool': 2037938430192, 'pool_info': {'id': 2037938430192, 'workers': ['Thread-26 (worker)', 'Thread-27 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-28 (_handle_workers)', '_task_handler': 'Thread-29 (_handle_tasks)', '_result_handler': 'Thread-30 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': 2037938430192, 'call_id': '9f965b7e', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
15.238851 MainThread             cleanup:end                {'pool': 2037938430192, 'pool_is_none': True, 'workers': ['Thread-26 (worker)', 'Thread-27 (worker)'], 'workers_still_alive_at_end': [], 'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': None, 'call_id': '9f965b7e', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
15.238910 MainThread             call:reset:exit            {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': None, 'call_id': '9f965b7e', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
```

### generator_unordered / close from foreign thread

- warning `UserWarning`: A generator produced by joblib.Parallel has been gc'ed in an unexpected thread. This behavior should not cause major -issues but to make sure, please report thi
- warning `UserWarning`: 1 tasks have been successfully executed  but not used. You could benefit from adjusting the input task iterator to limit unnecessary computation time.

```
 0.000335 owner-dispatch         owner:create               {}
 0.001540 owner-dispatch         pool:created               {'pool_info': {'id': 2037938433744, 'workers': ['Thread-31 (worker)', 'Thread-32 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-33 (_handle_workers)', '_task_handler': 'Thread-34 (_handle_tasks)', '_result_handler': 'Thread-35 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938433744, 'call_id': '92a08c2e', 'dispatched': 1, 'completed': 0, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 1}}
 0.001693 Thread-31 (worker)     task:start                 {'marker': 'doc0'}
 0.001699 Thread-31 (worker)     task:blocked               {'marker': 'doc0'}
 0.001816 owner-dispatch         owner:generator_ready      {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938433744, 'call_id': '92a08c2e', 'dispatched': 3, 'completed': 0, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 3}}
 0.001868 Thread-32 (worker)     task:start                 {'marker': 'doc1'}
 0.001875 Thread-32 (worker)     task:end                   {'marker': 'doc1', 'duration': 6e-06}
 0.001893 Thread-32 (worker)     task:start                 {'marker': 'doc2'}
 0.001896 Thread-32 (worker)     task:blocked               {'marker': 'doc2'}
 0.001982 Thread-35 (_handle_results) result:register            {'markers': ['doc1'], 'status': 'Done', 'batch_tracker': 2037938434032, 'branch': {'ordered_queue': ['Done'], 'unordered_pending_set': 3, 'head_status': 'Done', 'return_ordered': False, 'completed': 0, 'consumed': 0}}
 0.002069 consumer               next:return                {'marker': 'doc1', 'doc0_end': False}
 0.002098 MainThread             schedule:doc1_done         {'doc0_end': False, 'branch_after_registration': {'ordered_queue': ['Done'], 'unordered_pending_set': 3, 'head_status': 'Done', 'return_ordered': False, 'completed': 0, 'consumed': 0}}
 0.002106 MainThread             schedule:unordered_first   {'returned': True}
 0.002114 MainThread             schedule:release           {'marker': 'doc0'}
 0.002129 MainThread             schedule:doc2_start        {'blocked': True}
 0.002145 MainThread             submit:while_open_rejected {'error': 'RuntimeError'}
 0.002192 Thread-31 (worker)     task:release               {'marker': 'doc0', 'released': True}
 0.002196 Thread-31 (worker)     task:end                   {'marker': 'doc0', 'duration': 0.000503}
 0.002232 Thread-35 (_handle_results) result:register            {'markers': ['doc0'], 'status': 'Done', 'batch_tracker': 2037938434176, 'branch': {'ordered_queue': ['Done'], 'unordered_pending_set': 2, 'head_status': 'Done', 'return_ordered': False, 'completed': 1, 'consumed': 1}}
 0.002308 owner-dispatch         owner:leave_close_to_foreign {}
 0.002334 closer-foreign         close:call                 {'site': 'foreign'}
 0.002509 GeneratorExitThread    abort:enter                {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938433744, 'call_id': '92a08c2e', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 1, 'jobs_set_len': 2}}
 0.002527 GeneratorExitThread    cleanup:begin              {'pool': 2037938433744, 'pool_info': {'id': 2037938433744, 'workers': ['Thread-31 (worker)', 'Thread-32 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-33 (_handle_workers)', '_task_handler': 'Thread-34 (_handle_tasks)', '_result_handler': 'Thread-35 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': 2037938433744, 'call_id': '92a08c2e', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 1, 'jobs_set_len': 2}}
 0.002561 closer-foreign         close:return               {'site': 'foreign'}
 0.002609 MainThread             window:open                {'state': {'running': False, 'calling': True, 'aborting': True, 'aborted': False, 'pool_id': 2037938433744, 'call_id': '92a08c2e', 'dispatched': 3, 'completed': 2, 'consumed': 1, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.002844 submit-pre             window:pre_accepted        {'accepted': True}
 0.002911 Thread-31 (worker)     task:start                 {'marker': 'PRE'}
 0.002920 Thread-31 (worker)     task:end                   {'marker': 'PRE', 'duration': 9e-06}
 0.002955 Thread-35 (_handle_results) result:register            {'markers': ['PRE'], 'status': 'Done', 'batch_tracker': 2037938427408, 'branch': {'ordered_queue': ['Done'], 'unordered_pending_set': 1, 'head_status': 'Done', 'return_ordered': False, 'completed': 0, 'consumed': 0}}
 0.002982 MainThread             window:pre_accepted_seen   {'accepted': True, 'started': True, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938433744, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 1}}
 0.003009 GeneratorExitThread    cleanup:resume             {'pool': 2037938433744, 'gate_opened': True, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938433744, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 1}}
 0.003344 GeneratorExitThread    cleanup:end                {'pool': 2037938433744, 'pool_is_none': True, 'workers': ['Thread-31 (worker)', 'Thread-32 (worker)'], 'workers_still_alive_at_end': ['Thread-32 (worker)'], 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': None, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 1}}
 0.003361 GeneratorExitThread    abort:exit                 {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 1}}
 0.003366 GeneratorExitThread    warn:exit_early            {'ready': 1, 'dispatched': 1, 'completed': 1, 'consumed': 0}
 0.003383 GeneratorExitThread    call:reset:enter           {'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 1}}
 0.003387 GeneratorExitThread    cleanup:noop               {'state': {'running': True, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 1}}
 0.003389 GeneratorExitThread    call:reset:exit            {'state': {'running': True, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 1, 'jobs_set_len': 1}}
 0.013186 submit-pre             call:reset:enter           {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.013203 submit-pre             cleanup:noop               {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.013206 submit-pre             call:reset:exit            {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.013222 submit-pre             window:pre_next            {'marker': 'PRE', 'error': None, 'cleanup_end': True}
 0.203097 MainThread             schedule:release           {'marker': 'doc2', 'cleanup_end_before_release': True}
 0.203161 MainThread             window:cleanup_end         {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': True, 'pool_id': None, 'call_id': '243520ff', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.203232 Thread-32 (worker)     task:release               {'marker': 'doc2', 'released': True}
 0.203260 Thread-32 (worker)     task:end                   {'marker': 'doc2', 'duration': 0.201364}
 0.207610 MainThread             pool:created               {'pool_info': {'id': 2037938432496, 'workers': ['Thread-36 (worker)', 'Thread-37 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-38 (_handle_workers)', '_task_handler': 'Thread-39 (_handle_tasks)', '_result_handler': 'Thread-40 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': True, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938432496, 'call_id': '178bc35b', 'dispatched': 1, 'completed': 0, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 1}}
 0.208004 Thread-36 (worker)     task:start                 {'marker': 'POST'}
 0.208015 Thread-36 (worker)     task:end                   {'marker': 'POST', 'duration': 1.2e-05}
 0.208058 Thread-40 (_handle_results) result:register            {'markers': ['POST'], 'status': 'Done', 'batch_tracker': 2037938256352, 'branch': {'ordered_queue': ['Done'], 'unordered_pending_set': 1, 'head_status': 'Done', 'return_ordered': False, 'completed': 0, 'consumed': 0}}
 0.218303 MainThread             call:reset:enter           {'state': {'running': False, 'calling': True, 'aborting': False, 'aborted': False, 'pool_id': 2037938432496, 'call_id': '178bc35b', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.218373 MainThread             cleanup:begin              {'pool': 2037938432496, 'pool_info': {'id': 2037938432496, 'workers': ['Thread-36 (worker)', 'Thread-37 (worker)'], 'workers_alive': [True, True], 'handlers': {'_worker_handler': 'Thread-38 (_handle_workers)', '_task_handler': 'Thread-39 (_handle_tasks)', '_result_handler': 'Thread-40 (_handle_results)'}, 'handlers_alive': {'_worker_handler': True, '_task_handler': True, '_result_handler': True}}, 'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': 2037938432496, 'call_id': '178bc35b', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.219734 MainThread             cleanup:end                {'pool': 2037938432496, 'pool_is_none': True, 'workers': ['Thread-36 (worker)', 'Thread-37 (worker)'], 'workers_still_alive_at_end': [], 'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': None, 'call_id': '178bc35b', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
 0.219854 MainThread             call:reset:exit            {'state': {'running': False, 'calling': False, 'aborting': False, 'aborted': False, 'pool_id': None, 'call_id': '178bc35b', 'dispatched': 1, 'completed': 1, 'consumed': 0, 'jobs_len': 0, 'jobs_set_len': 0}}
```
