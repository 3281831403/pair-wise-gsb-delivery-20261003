#!/usr/bin/env python3
"""Diagnose the lifecycle of a ``joblib.Parallel`` result generator.

Question
--------
When batches of documents are produced by ONE ``Parallel`` object and the caller
closes the result generator after consuming only part of it, four facts are easy
to conflate:

    * a *worker* finished computing a task,
    * the *result* was registered back in the caller's process,
    * the *caller* closed the generator (``GeneratorExit``),
    * the *backend* finished reclaiming its pool.

This tool separates those four facts for the threading backend, for both
``return_as="generator"`` (ordered) and ``return_as="generator_unordered"``,
running the SAME event schedule for each. It also contrasts a close performed in
the dispatching thread with a close performed in a different thread, and it
probes reusable submission both before and after a real "cleanup finished"
signal.

How completion is observed
--------------------------
No ``sleep`` decides that something *has completed*. Every ordering decision is
made on a real ``threading.Event``:

    * ``task:start`` / ``task:end`` are signalled from inside the worker task,
    * ``result:register`` is signalled from the BatchCompletionCallBack hook,
    * ``cleanup:begin`` / ``cleanup:end`` are signalled from inside
      ``PoolManagerMixin.terminate``,
    * the pool's ``terminate()`` is held open (gated) so the window between
      ``close()`` returning and teardown finishing can be probed.

A bounded ``sleep`` (``SETTLE``) is used in one place only: to give teardown a
chance to make progress before releasing a blocked task. The resulting fact
("did teardown end while the task was blocked?") is read from a real event.

Reproducibility / fault handling
--------------------------------
* Blocked tasks wait on events with a bounded timeout; every finally path calls
  ``release_all()`` so a failure cannot strand a worker.
* Every join is bounded; an overrunning scenario is recorded as
  ``scenario_error`` and the run continues to the next one.
* Only the events/signals produced by this process are used; no external jobs.

Usage::

    python diag/generator_lifecycle_probe.py --out diag/out
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback
import warnings

import multiprocessing.pool as mp_pool

import joblib.parallel as jp
from joblib import Parallel
from joblib._parallel_backends import PoolManagerMixin, ThreadingBackend

WAIT = 15.0      # bounded wait for a genuine event
SETTLE = 0.20    # bounded grace before releasing a blocked task
GATE_WAIT = 5.0  # bounded hold on terminate(); a real signal, not a sleep
JOIN = 25.0      # bounded join for helper threads


# ---------------------------------------------------------------------------
# ledger + small helpers
# ---------------------------------------------------------------------------
class Ledger:
    def __init__(self):
        self.rows = []
        self._lock = threading.Lock()
        self.t0 = time.perf_counter()

    def add(self, event, **fields):
        with self._lock:
            self.rows.append({"t": round(time.perf_counter() - self.t0, 6),
                              "thread": threading.current_thread().name,
                              "tid": threading.get_ident(), "event": event,
                              **fields})

    def snapshot(self):
        with self._lock:
            return list(self.rows)


def state(p):
    if p is None:
        return None
    pool = getattr(p._backend, "_pool", None)
    return {"running": p._running,
            "calling": getattr(p, "_calling", None),
            "aborting": getattr(p, "_aborting", None),
            "aborted": getattr(p, "_aborted", None),
            "pool_id": id(pool) if pool is not None else None,
            "call_id": (getattr(p, "_call_id", None) or "")[:8],
            "dispatched": p.n_dispatched_tasks,
            "completed": p.n_completed_tasks,
            "consumed": p._nb_consumed,
            "jobs_len": len(getattr(p, "_jobs", ())),
            "jobs_set_len": len(getattr(p, "_jobs_set", ()))}


def pool_info(pool):
    if pool is None:
        return None
    handlers, alive = {}, {}
    for attr in ("_worker_handler", "_task_handler", "_result_handler"):
        th = getattr(pool, attr, None)
        handlers[attr] = getattr(th, "name", None)
        alive[attr] = bool(th is not None and th.is_alive())
    return {"id": id(pool),
            "workers": [pt.name for pt in pool._pool],
            "workers_alive": [bool(pt.is_alive()) for pt in pool._pool],
            "handlers": handlers, "handlers_alive": alive}


def ei(e):
    return {"type": type(e).__name__, "message": str(e)}


def jobs_snapshot(p):
    """Evidence for the result branch: the queue _retrieve() will pop from."""
    jobs = list(getattr(p, "_jobs", ()))
    return {
        "ordered_queue": [getattr(j, "status", None) for j in jobs],
        "unordered_pending_set": len(getattr(p, "_jobs_set", ())),
        "head_status": getattr(jobs[0], "status", None) if jobs else None,
        "return_ordered": getattr(p, "return_ordered", None),
        "completed": p.n_completed_tasks,
        "consumed": p._nb_consumed,
    }


def idx(rows, event):
    for i, r in enumerate(rows):
        if r["event"] == event:
            return i
    return None


def thread_of(rows, event):
    for r in rows:
        if r["event"] == event:
            return r["thread"]
    return None


# ---------------------------------------------------------------------------
# schedule shared with the worker tasks (threads share memory)
# ---------------------------------------------------------------------------
class Schedule:
    def __init__(self, ledger, markers, blockers):
        self.ledger = ledger
        self._lock = threading.Lock()
        self.start = {m: threading.Event() for m in markers}
        self.end = {m: threading.Event() for m in markers}
        self.registered = {m: threading.Event() for m in markers}
        self.release = {m: threading.Event() for m in blockers}
        self.registration = {}
        self.first_end = None
        self.first_branch = None

    def release_all(self):
        for ev in self.release.values():
            ev.set()


CTX = None
PROBE = None


def doc_task(marker):
    ctx = CTX
    t0 = time.perf_counter()
    ctx.ledger.add("task:start", marker=marker)
    ctx.start[marker].set()
    gate = ctx.release.get(marker)
    if gate is not None:
        ctx.ledger.add("task:blocked", marker=marker)
        released = gate.wait(WAIT)
        ctx.ledger.add("task:release", marker=marker, released=released)
    ctx.ledger.add("task:end", marker=marker,
                   duration=round(time.perf_counter() - t0, 6))
    with ctx._lock:
        if ctx.first_end is None:
            ctx.first_end = {"marker": marker,
                             "thread": threading.current_thread().name}
    ctx.end[marker].set()
    return {"marker": marker, "worker": threading.current_thread().name}

# ---------------------------------------------------------------------------
# instrumentation
# ---------------------------------------------------------------------------
class CleanupProbe:
    """Holds one pool's ``terminate()`` open and emits real teardown signals."""

    def __init__(self):
        self.pool_id = None
        self.armed = False
        self.begin = threading.Event()
        self.end = threading.Event()
        self.gate = threading.Event()
        self.created_info = []

    def arm(self, pool_id):
        self.pool_id = pool_id
        self.armed = True
        for ev in (self.begin, self.end, self.gate):
            ev.clear()

    def disarm(self):
        self.armed = False
        self.gate.set()


ORIG = {}


def _ledger():
    return CTX.ledger if CTX is not None else _FALLBACK


_FALLBACK = Ledger()


def install_hooks():
    ORIG["terminate"] = PoolManagerMixin.terminate
    ORIG["abort"] = jp.Parallel._abort
    ORIG["terminate_and_reset"] = jp.Parallel._terminate_and_reset
    ORIG["warn_exit_early"] = jp.Parallel._warn_exit_early
    ORIG["register_outcome"] = jp.BatchCompletionCallBack._register_outcome
    ORIG["get_pool"] = ThreadingBackend._get_pool

    def terminate(self):
        pool = self._pool
        par = getattr(self, "parallel", None)
        if pool is None:
            _ledger().add("cleanup:noop", state=state(par))
            return ORIG["terminate"](self)
        pid = id(pool)
        _ledger().add("cleanup:begin", pool=pid, pool_info=pool_info(pool),
                      state=state(par))
        if PROBE is not None and PROBE.armed and PROBE.pool_id == pid:
            PROBE.begin.set()
            opened = PROBE.gate.wait(GATE_WAIT)
            _ledger().add("cleanup:resume", pool=pid, gate_opened=opened,
                          state=state(par))
        try:
            return ORIG["terminate"](self)
        finally:
            try:
                alive = [pt.name for pt in pool._pool if pt.is_alive()]
                workers = [pt.name for pt in pool._pool]
            except Exception:
                alive, workers = None, None
            _ledger().add("cleanup:end", pool=pid, pool_is_none=self._pool is None,
                          workers=workers, workers_still_alive_at_end=alive,
                          state=state(par))
            if PROBE is not None and PROBE.pool_id == pid:
                PROBE.end.set()

    def abort(self):
        _ledger().add("abort:enter", state=state(self))
        try:
            return ORIG["abort"](self)
        finally:
            _ledger().add("abort:exit", state=state(self))

    def terminate_and_reset(self):
        _ledger().add("call:reset:enter", state=state(self))
        try:
            return ORIG["terminate_and_reset"](self)
        finally:
            _ledger().add("call:reset:exit", state=state(self))

    def warn_exit_early(self):
        _ledger().add("warn:exit_early", ready=self.n_completed_tasks - self._nb_consumed,
                      dispatched=self.n_dispatched_tasks,
                      completed=self.n_completed_tasks, consumed=self._nb_consumed)
        return ORIG["warn_exit_early"](self)

    def register_outcome(self, outcome):
        try:
            return ORIG["register_outcome"](self, outcome)
        finally:
            result = outcome.get("result")
            markers = ([it["marker"] for it in result
                        if isinstance(it, dict) and "marker" in it]
                       if isinstance(result, list) else [])
            ctx = CTX
            if ctx is not None and markers:
                # snapshot AFTER the outcome is registered, so _jobs reflects the
                # exact state _retrieve() will use for this batch.
                branch = jobs_snapshot(self.parallel)
                with ctx._lock:
                    for m in markers:
                        ctx.registration.setdefault(
                            m, {"thread": threading.current_thread().name,
                                "status": outcome.get("status"),
                                "batch_tracker": id(self)})
                        ctx.registration[m]["branch_after_registration"] = branch
                        if ctx.first_branch is None:
                            ctx.first_branch = {"markers": list(markers),
                                                "branch": branch}
                        if m in ctx.registered:
                            ctx.registered[m].set()
                ctx.ledger.add("result:register", markers=markers,
                               status=outcome.get("status"), batch_tracker=id(self),
                               branch=branch)

    def get_pool(self):
        before = self._pool
        pool = ORIG["get_pool"](self)
        if before is None and pool is not None:
            _ledger().add("pool:created", pool_info=pool_info(pool),
                          state=state(self.parallel))
            if PROBE is not None:
                PROBE.created_info.append(pool_info(pool))
        return pool

    PoolManagerMixin.terminate = terminate
    jp.Parallel._abort = abort
    jp.Parallel._terminate_and_reset = terminate_and_reset
    jp.Parallel._warn_exit_early = warn_exit_early
    jp.BatchCompletionCallBack._register_outcome = register_outcome
    ThreadingBackend._get_pool = get_pool


def uninstall_hooks():
    PoolManagerMixin.terminate = ORIG["terminate"]
    jp.Parallel._abort = ORIG["abort"]
    jp.Parallel._terminate_and_reset = ORIG["terminate_and_reset"]
    jp.Parallel._warn_exit_early = ORIG["warn_exit_early"]
    jp.BatchCompletionCallBack._register_outcome = ORIG["register_outcome"]
    ThreadingBackend._get_pool = ORIG["get_pool"]

# ---------------------------------------------------------------------------
# one scenario
# ---------------------------------------------------------------------------
MODES = ("generator", "generator_unordered")
SITES = ("dispatch", "foreign")


def _run_one(mode, site, fault=None):
    global CTX, PROBE
    ledger = Ledger()
    schedule = Schedule(ledger, markers=("doc0", "doc1", "doc2", "PRE", "POST"),
                        blockers=("doc0", "doc2"))
    probe = CleanupProbe()
    CTX, PROBE = schedule, probe

    out = {"mode": mode, "close_site": site, "first_result": {},
           "completed_first": {}, "submit_while_open": {}, "close": {},
           "cleanup": {}, "pre_signal_submit": {}, "post_signal_submit": {},
           "remaining_next": {}, "errors": [], "warnings": []}

    parallel = Parallel(n_jobs=2, backend="threading", batch_size=1,
                        pre_dispatch="all", return_as=mode)

    box = {"gen": None, "pool_ready": threading.Event(),
           "first_returned": threading.Event(),
           "close_request": threading.Event(),
           "close_returned": threading.Event(),
           "abort_owner": threading.Event(),
           "force_owner_close": threading.Event()}
    threads = []

    def owner():
        try:
            ledger.add("owner:create")
            box["gen"] = parallel([(doc_task, ("doc0",), {}),
                                   (doc_task, ("doc1",), {}),
                                   (doc_task, ("doc2",), {})])
            ledger.add("owner:generator_ready", state=state(parallel))
            while parallel._backend._pool is None:
                time.sleep(0.0005)
            box["pool_ready"].set()
            # Wait for an explicit close request. In the normal dispatch-thread
            # scenario the owner performs the measured close inline. In the
            # foreign scenario the foreign thread performs it; the owner just
            # waits so the generator stays open until then. ``force_owner_close``
            # lets the finally-path recover a faulted scenario by closing from
            # this (dispatching) thread, keeping teardown inline.
            while True:
                if box["close_request"].wait(0.01):
                    break
                if box["abort_owner"].is_set() and not box["force_owner_close"].is_set():
                    ledger.add("owner:abandon")
                    return
            if site != "dispatch" and not box["force_owner_close"].is_set():
                ledger.add("owner:leave_close_to_foreign")
                return
            ledger.add("close:call", site=site,
                       recovery=box["force_owner_close"].is_set())
            t0 = time.perf_counter()
            try:
                box["gen"].close()
                out["close"]["returned"] = True
            except BaseException as e:
                out["close"]["returned"] = False
                out["errors"].append({"where": "close", "error": ei(e)})
            out["close"]["return_seconds"] = round(time.perf_counter() - t0, 6)
            ledger.add("close:return", site=site)
            box["close_returned"].set()
        except BaseException as e:
            out["errors"].append({"where": "owner", "error": ei(e),
                                  "traceback": traceback.format_exc()})
            box["pool_ready"].set()
            box["close_returned"].set()

    def consumer():
        try:
            value = next(box["gen"])
            outcome = {
                "marker": value.get("marker"),
                "worker": value.get("worker"),
                "consumer_thread": threading.current_thread().name,
                "doc0_end_at_return": schedule.end["doc0"].is_set(),
                "doc1_end_at_return": schedule.end["doc1"].is_set(),
            }
            if not out["first_result"]:
                out["first_result"] = outcome
            else:
                out["first_result"].update(
                    {k: v for k, v in outcome.items() if v is not None})
            ledger.add("next:return", marker=outcome["marker"],
                       doc0_end=schedule.end["doc0"].is_set())
        except BaseException as e:
            out["first_result"]["error"] = ei(e)
            ledger.add("next:raise", error=type(e).__name__)
        finally:
            box["first_returned"].set()

    def foreign_closer():
        box["close_request"].wait(WAIT)
        ledger.add("close:call", site=site)
        t0 = time.perf_counter()
        try:
            box["gen"].close()
            out["close"]["returned"] = True
        except BaseException as e:
            out["close"]["returned"] = False
            out["errors"].append({"where": "close", "error": ei(e)})
        out["close"]["return_seconds"] = round(time.perf_counter() - t0, 6)
        ledger.add("close:return", site=site)
        box["close_returned"].set()

    owner_t = threading.Thread(target=owner, name="owner-dispatch")
    owner_t.start()
    threads.append(owner_t)

    try:
        if not box["pool_ready"].wait(WAIT):
            raise RuntimeError("pool never created")
        old_pool = pool_info(parallel._backend._pool)
        old_pool_id = old_pool["id"]
        out["cleanup"]["pool_at_start"] = old_pool

        consumer_t = threading.Thread(target=consumer, name="consumer")
        consumer_t.start()
        threads.append(consumer_t)

        # --- schedule: doc1 has ENDED, doc0 is still blocked --------------
        out["completed_first"]["doc1_end_seen"] = schedule.end["doc1"].wait(WAIT)
        out["completed_first"]["doc1_registered"] = schedule.registered["doc1"].wait(WAIT)
        out["completed_first"]["first_finished_in_worker"] = dict(schedule.first_end or {})
        out["completed_first"]["first_registered"] = dict(
            schedule.registration.get("doc1") or {})
        out["completed_first"]["doc0_still_blocked"] = not schedule.end["doc0"].is_set()
        out["completed_first"]["result_branch_after_doc1_registration"] = (
            (schedule.registration.get("doc1") or {}).get("branch_after_registration"))
        out["completed_first"]["first_registration_event"] = schedule.first_branch
        ledger.add("schedule:doc1_done", doc0_end=schedule.end["doc0"].is_set(),
                   branch_after_registration=out["completed_first"]["result_branch_after_doc1_registration"])

        # --- fault injection: abandon at the control point -----------------
        if fault == "abandon_control_point":
            ledger.add("fault:abandon", where="control_point")
            return out
        if fault == "raise_in_scenario":
            ledger.add("fault:raise")
            raise RuntimeError("injected scenario failure")

        # --- first next() observation, driven by real events ---------------
        if mode == "generator_unordered":
            returned = box["first_returned"].wait(WAIT)
            out["first_result"]["returned_before_doc0_release"] = returned
            ledger.add("schedule:unordered_first", returned=returned)
        else:
            # doc1 done+registered while the head job doc0 is still blocked:
            # the ordered generator is deterministically unable to yield yet,
            # so this is a state check, not a timed guess.
            returned = box["first_returned"].is_set()
            out["first_result"]["returned_before_doc0_release"] = returned
            ledger.add("schedule:ordered_wait", head="doc0", returned=returned)
        out["first_result"]["doc0_end_at_return"] = schedule.end["doc0"].is_set()

        # --- only now release doc0 -----------------------------------------
        schedule.release["doc0"].set()
        ledger.add("schedule:release", marker="doc0")
        box["first_returned"].wait(WAIT)
        consumer_t.join(JOIN)

        out["cleanup"]["doc2_at_control_point"] = schedule.start["doc2"].wait(WAIT)
        ledger.add("schedule:doc2_start",
                   blocked=not schedule.end["doc2"].is_set())

        # --- submit while the generator is still open (expect rejection) ---
        try:
            g = parallel([(doc_task, ("REJECT",), {})])
            out["submit_while_open"] = {"accepted": True, "state": state(parallel)}
            try:
                list(g)
            finally:
                g.close()
        except BaseException as e:
            out["submit_while_open"] = {"accepted": False, "exception": ei(e),
                                        "state_at_reject": state(parallel)}
            ledger.add("submit:while_open_rejected", error=type(e).__name__)

        # --- close, with teardown gated open -------------------------------
        probe.arm(old_pool_id)
        if site == "foreign":
            other = threading.Thread(target=foreign_closer, name="closer-foreign")
            other.start()
            threads.append(other)
        box["close_request"].set()

        if not probe.begin.wait(WAIT):
            raise RuntimeError("teardown never started")
        out["cleanup"]["window_state"] = state(parallel)
        out["cleanup"]["window_threads"] = [t.name for t in threading.enumerate()]
        out["cleanup"]["window_pool"] = pool_info(parallel._backend._pool)
        ledger.add("window:open", state=state(parallel))

        # --- batch PRE submitted before the cleanup-finished signal --------
        pre = {"call_returned": threading.Event(),
               "next_done": threading.Event()}

        def pre_submit():
            t0 = time.perf_counter()
            try:
                pre["gen"] = parallel([(doc_task, ("PRE",), {})])
                pre["accepted"] = True
            except BaseException as e:
                pre["accepted"] = False
                pre["exception"] = ei(e)
                pre["call_returned"].set()
                pre["next_done"].set()
                pre["done"] = threading.Event()
                pre["done"].set()
                return
            pre["submit_seconds"] = round(time.perf_counter() - t0, 6)
            pre["cleanup_end_at_accept"] = probe.end.is_set()
            ledger.add("window:pre_accepted", accepted=True)
            pre["call_returned"].set()
            t1 = time.perf_counter()
            try:
                pre["first"] = next(pre["gen"])
            except BaseException as e:
                pre["first_error"] = ei(e)
            pre["next_seconds"] = round(time.perf_counter() - t1, 6)
            pre["cleanup_end_at_next"] = probe.end.is_set()
            ledger.add("window:pre_next",
                       marker=(pre.get("first") or {}).get("marker")
                       if isinstance(pre.get("first"), dict) else None,
                       error=(pre.get("first_error") or {}).get("type"),
                       cleanup_end=probe.end.is_set())
            pre["next_done"].set()

        pre_t = threading.Thread(target=pre_submit, name="submit-pre")
        pre_t.start()
        threads.append(pre_t)

        # A real signal that the in-window submit call has been accepted.
        pre["call_returned"].wait(WAIT)
        pre_state = None
        if pre.get("gen") is not None:
            pre_state = state(parallel)
        pre_first = pre.get("first") if isinstance(pre.get("first"), dict) else None
        out["pre_signal_submit"] = {
            "cleanup_end_seen_at_accept": pre.get("cleanup_end_at_accept"),
            "accepted": pre.get("accepted"),
            "exception": pre.get("exception"),
            "submit_seconds": pre.get("submit_seconds"),
            "pre_task_started": schedule.start["PRE"].is_set(),
            "state_after_accept": pre_state,
        }
        old_workers = set(old_pool["workers"])
        # the PRE task runs asynchronously; wait for its start (real event)
        out["pre_signal_submit"]["pre_task_started"] = schedule.start["PRE"].wait(WAIT)
        out["pre_signal_submit"]["_pre"] = pre  # carried forward internally
        ledger.add("window:pre_accepted_seen",
                   accepted=pre.get("accepted"),
                   started=schedule.start["PRE"].is_set(),
                   state=state(parallel))

        # --- let the gated teardown finish; doc2 still blocked -------------
        probe.gate.set()
        time.sleep(SETTLE)
        out["cleanup"]["end_while_doc2_blocked"] = probe.end.is_set()
        out["cleanup"]["end_state_while_doc2_blocked"] = state(parallel)
        out["cleanup"]["workers_alive_while_doc2_blocked"] = (
            pool_info(parallel._backend._pool) or {}).get("workers_alive")
        ledger.add("schedule:release", marker="doc2",
                   cleanup_end_before_release=probe.end.is_set())
        schedule.release["doc2"].set()

        out["cleanup"]["end_seen"] = probe.end.wait(WAIT)
        out["cleanup"]["end_state"] = state(parallel)
        ledger.add("window:cleanup_end", state=state(parallel))

        # let doc2 return and any residual worker exit
        schedule.end["doc2"].wait(WAIT)
        # --- finish the PRE probe: did its next() see the result? ----------
        pre["next_done"].wait(WAIT)
        pre_first = pre.get("first") if isinstance(pre.get("first"), dict) else None
        pre_worker = pre_first.get("worker") if pre_first else None
        out["pre_signal_submit"].update({
            "first_result": pre_first,
            "first_error": pre.get("first_error"),
            "next_seconds": pre.get("next_seconds"),
            "cleanup_end_seen_at_next": pre.get("cleanup_end_at_next"),
            "ran_on_old_pool_worker": bool(pre_worker in old_workers),
            "old_pool_workers": sorted(old_workers),
        })
        out["pre_signal_submit"].pop("_pre", None)
        # did any old worker survive past cleanup:end? (threading backend)
        end_rows = [r for r in ledger.snapshot() if r["event"] == "cleanup:end"]
        out["cleanup"]["workers_still_alive_at_cleanup_end"] = (
            end_rows[0].get("workers_still_alive_at_end") if end_rows else None)
        out["cleanup"]["old_workers_alive_now"] = [
            name for name in old_pool["workers"]
            if any(t.name == name and t.is_alive() for t in threading.enumerate())]
        box["close_returned"].wait(WAIT)
        for t in list(threads):
            if t.name in ("owner-dispatch", "closer-foreign"):
                t.join(JOIN)
        if pre.get("gen") is not None:
            try:
                pre["gen"].close()
            except BaseException:
                pass
        pre_t.join(JOIN)

        rows = ledger.snapshot()
        out["close"]["thread"] = thread_of(rows, "close:call")
        out["close"]["returned_before_cleanup_end"] = (
            idx(rows, "close:return") is not None
            and (idx(rows, "cleanup:end") is None
                 or idx(rows, "close:return") < idx(rows, "cleanup:end")))
        out["cleanup"]["cancel_thread"] = thread_of(rows, "abort:enter")
        out["cleanup"]["teardown_thread"] = thread_of(rows, "cleanup:begin")
        out["cleanup"]["teardown_begin_count"] = sum(
            1 for r in rows if r["event"] == "cleanup:begin")
        out["cleanup"]["teardown_threads"] = sorted(
            {r["thread"] for r in rows if r["event"] in ("abort:enter", "cleanup:begin")})
        out["cleanup"]["detached_to_generator_exit_thread"] = (
            "GeneratorExitThread" in out["cleanup"]["teardown_threads"])

        # --- batch POST submitted after the cleanup-finished signal --------
        created_before = len(PROBE.created_info) if PROBE.created_info else 0
        post = {}
        try:
            post["value"] = list(parallel([(doc_task, ("POST",), {})]))
            post["accepted"], post["ok"] = True, True
        except BaseException as e:
            post["accepted"], post["ok"] = False, False
            post["exception"] = ei(e)
        post["worker"] = post["value"][0]["worker"] if post.get("value") else None
        # a fresh pool is created (and torn down) by the POST call; confirm it
        post["new_pool_created_for_post"] = len(PROBE.created_info or []) > created_before
        out["post_signal_submit"] = post

        # --- remaining next() calls after close ----------------------------
        try:
            value = next(box["gen"])
            out["remaining_next"] = {"terminated": False, "value": repr(value)}
        except StopIteration:
            out["remaining_next"] = {"terminated": True, "event": "StopIteration"}
        except BaseException as e:
            out["remaining_next"] = {"terminated": True, "event": type(e).__name__,
                                     "message": str(e)}

        for t in threads:
            t.join(JOIN)
        out["residual_threads"] = [t.name for t in threading.enumerate()
                                   if t is not threading.main_thread()]
        return out
    except BaseException as e:
        out["errors"].append({"where": "scenario", "error": ei(e),
                              "traceback": traceback.format_exc()})
        return out
    finally:
        schedule.release_all()
        probe.disarm()
        owner = next((t for t in threads if t.name == "owner-dispatch"), None)
        consumer_t = next((t for t in threads if t.name == "consumer"), None)
        # Recovery: first release every blocked task and let the consumer's
        # in-flight next() return -- closing a generator while another thread is
        # executing it raises ValueError("generator already executing"), which is
        # itself a real constraint worth surfacing rather than hitting blindly.
        if consumer_t is not None:
            consumer_t.join(JOIN)
        # Then, if the measured close did not happen (faulted/aborted scenario),
        # ask the OWNER thread to close so teardown runs inline and no detached
        # GeneratorExitThread can outlive the scenario.
        if box.get("gen") is not None and not box["close_returned"].is_set():
            box["force_owner_close"].set()
            box["close_request"].set()
            if owner is not None and owner.is_alive():
                owner.join(JOIN)
        box["abort_owner"].set()
        for t in threads:
            if not (owner is not None and t is owner):
                t.join(2.0)
        if owner is not None and owner.is_alive():
            owner.join(JOIN)
        if box.get("gen") is not None and not box["close_returned"].is_set():
            try:
                box["gen"].close()
            except ValueError as e:
                out.setdefault("recovery_notes", []).append(
                    "close during in-flight execution: " + str(e))
            except BaseException:
                pass
        # wait for all worker/handler/GeneratorExit threads to disappear so the
        # next scenario starts from a clean thread table
        deadline = time.perf_counter() + 10.0
        pool_tail = ("(worker)", "_handle_workers", "_handle_tasks",
                     "_handle_results", "GeneratorExitThread")
        while time.perf_counter() < deadline and any(
                any(tag in t.name for tag in pool_tail)
                for t in threading.enumerate()):
            time.sleep(0.01)
        out["ledger"] = ledger.snapshot()
        out["residual_threads"] = [t.name for t in threading.enumerate()
                                   if t is not threading.main_thread()]
        # proof that blocked tasks were released and are re-runnable:
        out["fault_recovery"] = {
            "fault": fault,
            "blocked_released": {
                m: schedule.release[m].is_set() for m in schedule.release},
            "tasks_that_ended": sorted(m for m in schedule.end if schedule.end[m].is_set()),
            "tasks_still_blocked": sorted(
                m for m in schedule.release if not schedule.release[m].is_set()),
        }
        CTX = PROBE = None

# ---------------------------------------------------------------------------
# reporting
# ---------------------------------------------------------------------------
def summarise(results):
    rows = []
    for r in results:
        fr, cf = r.get("first_result", {}), r.get("completed_first", {})
        cl, cu = r.get("close", {}), r.get("cleanup", {})
        pre, post = r.get("pre_signal_submit", {}), r.get("post_signal_submit", {})
        rej, rn = r.get("submit_while_open", {}), r.get("remaining_next", {})
        rows.append({
            "scenario": f'{r["mode"]}/{r["close_site"]}' + (f' [fault={r["fault"]}]' if r.get("fault") else ""),
            "first_worker_end": (cf.get("first_finished_in_worker") or {}).get("marker"),
            "first_registered": (cf.get("first_registered") or {}).get("status"),
            "first_next_marker": fr.get("marker"),
            "first_next_before_doc0_release": fr.get("returned_before_doc0_release"),
            "close_thread": cl.get("thread"),
            "close_returned": cl.get("returned"),
            "close_before_cleanup_end": cl.get("returned_before_cleanup_end"),
            "cancel_thread": cu.get("cancel_thread"),
            "teardown_thread": cu.get("teardown_thread"),
            "n_teardown": cu.get("teardown_begin_count"),
            "detached": cu.get("detached_to_generator_exit_thread"),
            "cleanup_end_seen": cu.get("end_seen"),
            "cleanup_end_while_doc2_blocked": cu.get("end_while_doc2_blocked"),
            "workers_alive_at_cleanup_end": cu.get("workers_still_alive_at_cleanup_end"),
            "submit_while_open": ("rejected:" + (rej.get("exception") or {}).get("type", "")
                                  if rej.get("accepted") is False else str(rej.get("accepted"))),
            "pre_accepted": pre.get("accepted"),
            "pre_exception": (pre.get("exception") or {}).get("type"),
            "pre_started": pre.get("pre_task_started"),
            "pre_on_old_pool": pre.get("ran_on_old_pool_worker"),
            "pre_next_ok": bool(pre.get("first_result")),
            "post_ok": post.get("ok"),
            "post_worker": post.get("worker"),
            "remaining_next": rn.get("event"),
            "errors": [e["where"] for e in r.get("errors", [])],
        })
    return rows


def check_invariants(results):
    """Assert the mechanism this tool documents. Returns a list of failures."""
    problems = []
    for r in results:
        if r.get("fault"):
            continue  # faulted runs intentionally stop early
        name = f'{r["mode"]}/{r["close_site"]}'
        fr, cf = r["first_result"], r["completed_first"]
        cu, cl = r["cleanup"], r["close"]
        pre, post = r["pre_signal_submit"], r["post_signal_submit"]

        def need(cond, msg):
            if not cond:
                problems.append(f"{name}: {msg}")

        # both modes: doc1 finished first, while doc0 was blocked
        need((cf.get("first_finished_in_worker") or {}).get("marker") == "doc1",
             "first worker end should be doc1")
        need(cf.get("doc0_still_blocked") is True, "doc0 should still be blocked")
        # ordered waits for the head; unordered yields doc1 immediately
        if r["mode"] == "generator":
            need(fr.get("marker") == "doc0", "ordered first result should be doc0")
            need(fr.get("returned_before_doc0_release") is False,
                 "ordered must not yield before doc0 release")
            branch = cf.get("result_branch_after_doc1_registration") or {}
            need(branch.get("return_ordered") is True, "ordered branch expected")
        else:
            need(fr.get("marker") == "doc1", "unordered first result should be doc1")
            need(fr.get("returned_before_doc0_release") is True,
                 "unordered should yield before doc0 release")
        # close vs teardown and the executing thread
        need(cl.get("returned") is True, "close should return")
        if r["close_site"] == "dispatch":
            need(cl.get("thread") == "owner-dispatch", "close runs in dispatch thread")
            need(cl.get("returned_before_cleanup_end") is False,
                 "dispatch-thread close returns after teardown")
            need(cu.get("detached_to_generator_exit_thread") is False,
                 "dispatch-thread close must not detach")
            need(pre.get("accepted") is False and
                 (pre.get("exception") or {}).get("type") == "RuntimeError",
                 "dispatch-thread window submit should be rejected")
        else:
            need(cu.get("detached_to_generator_exit_thread") is True,
                 "foreign close should detach to GeneratorExitThread")
            need(cl.get("returned_before_cleanup_end") is True,
                 "foreign close returns before teardown")
            need(pre.get("accepted") is True, "foreign window submit should be accepted")
            need(pre.get("ran_on_old_pool_worker") is True,
                 "accepted window submit should run on an old-pool worker")
        # cleanup:end can precede a still-running worker
        need(cu.get("end_while_doc2_blocked") is True,
             "teardown should return while doc2 is still blocked")
        # submit while open is always rejected
        need(r["submit_while_open"].get("accepted") is False,
             "submit while generator open must be rejected")
        # post-signal submit always succeeds on a fresh pool
        need(post.get("ok") is True, "post-cleanup submit should succeed")
        need(post.get("new_pool_created_for_post") is True,
             "post-cleanup submit should create a new pool")
        # remaining next() terminates
        need(r["remaining_next"].get("terminated") is True, "generator should terminate")
        need(not r.get("errors"), "no scenario errors expected")
        need(not r.get("residual_threads"), "no residual pool/handler threads")
    return problems


REUSE_RULES = [
    "``close()`` returning only means the caller stopped consuming. It is NOT a "
    "signal that the backend may be reused.",
    "Closed in the dispatching thread: joblib runs ``_abort()`` (cancel + "
    "``terminate``) inline, so ``close()`` returns after teardown. But "
    "``Parallel._running`` / ``_calling`` stay set until the generator is "
    "finalized, so an immediate resubmit is rejected with ``RuntimeError``.",
    "Closed in any other thread: joblib detects the thread mismatch, warns, and "
    "detaches ``_abort()`` + ``_warn_exit_early()`` + ``_terminate_and_reset()`` "
    "to ``GeneratorExitThread``. ``close()`` returns while teardown is in "
    "flight, and a resubmit in that window is *accepted*.",
    "``cleanup:end`` is emitted when the pool's ``terminate()`` returns. With "
    "the threading backend ``ThreadPool`` does not join its workers, so "
    "``cleanup:end`` can fire while a blocked task's worker thread is still "
    "alive -- ``cleanup:end`` alone is weaker than 'all tasks done'.",
    "Submitting while the previous call's generator is still open is rejected: "
    "``RuntimeError('This Parallel instance is already running ! …')``.",
    "Caller-side reuse condition: only submit the next batch after teardown "
    "has finished for the previous call -- ``cleanup:end`` observed, "
    "``Parallel._running`` False / ``_calling`` False, ``backend._pool is "
    "None``, and no old worker thread still alive. In ordinary code use one "
    "``Parallel`` instance per batch, or consume the generator fully before "
    "reusing it.",
]


def _cell(v):
    if isinstance(v, dict):
        return ", ".join(f"{k}={_cell(x)}" for k, x in v.items())
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_cell(x) for x in v) + "]"
    return "-" if v is None else str(v)


def _md_table(rows, cols):
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for r in rows:
        out.append("| " + " | ".join(_cell(r.get(c)) for c in cols) + " |")
    return "\n".join(out)


def render(results, invariant_failures=()):
    rows = summarise(results)
    order_cols = ["scenario", "first_worker_end", "first_registered", "first_next_marker",
                  "first_next_before_doc0_release", "close_thread", "close_returned",
                  "close_before_cleanup_end", "cancel_thread", "teardown_thread",
                  "detached"]
    reuse_cols = ["scenario", "cleanup_end_while_doc2_blocked",
                  "workers_alive_at_cleanup_end", "submit_while_open",
                  "pre_accepted", "pre_exception", "pre_started", "pre_on_old_pool",
                  "pre_next_ok", "post_ok", "post_worker", "remaining_next", "errors"]
    lines = [
        "# joblib Parallel generator lifecycle diagnostic",
        "",
        f"- python: `{sys.version.splitlines()[0]}`",
        f"- joblib: `{__import__('joblib').__version__}`",
        f"- pid: `{os.getpid()}`",
        "- backend: `threading`, n_jobs=2, batch_size=1, pre_dispatch='all'",
        "- schedule: `doc0` blocks; `doc1` completes; first `next()`; release "
        "`doc0`; `doc2` blocks at its control point; submit while open; close; "
        "`PRE` submit inside the teardown window; let teardown finish; `POST` "
        "submit; remaining `next()`.",
        "",
        "## Ordered vs unordered, and close vs teardown",
        "",
        _md_table(rows, order_cols),
        "",
        "## Self-checks",
        "",
        ("All invariants held: ordered waits for the head job; unordered yields "
         "on completion; dispatch-thread close runs teardown inline and rejects "
         "an in-window resubmit; foreign-thread close detaches teardown, returns "
         "early and accepts an in-window resubmit on an old worker; teardown can "
         "finish while a worker is still blocked; the post-signal batch always "
         "runs on a fresh pool."
         if not invariant_failures else
         "**Invariant failures:**\n\n" + "\n".join(f"- {p}" for p in invariant_failures)),
        "",
        "## Reuse across the cleanup-finished signal",
        "",
        _md_table(rows, reuse_cols),
        "",
        "## Interpretation",
        "",
        "### First result (`first_*` columns)",
        "Same schedule for ordered and unordered: `doc1` is the first task the "
        "worker finishes (`first_worker_end=doc1`), it is registered while "
        "`doc0` is still blocked, and the result branch differs. Unordered: "
        "`_register_outcome` appends the finished job to `_jobs` in completion "
        "order, so `next()` yields `doc1` immediately "
        "(`first_next_marker=doc1`, `first_next_before_doc0_release=True`). "
        "Ordered: `_retrieve` only pops `_jobs[0]` and waits for its status to "
        "leave `TASK_PENDING` (`_jobs[0].get_status(...)`); the head is `doc0`, "
        "so `next()` blocks until `doc0` is released, then yields `doc0` -- even "
        "though `doc1` was already done and registered. The "
        "`result_branch_after_doc1_registration` field shows the exact queue "
        "state (`[Pending, Done, Pending]` for ordered vs. the completion-ordered "
        "`_jobs` for unordered) used to explain this.",
        "",
        "### Close vs teardown (`close_*`, `*_thread` columns)",
        "`close_thread` records which thread called `close()`. On the "
        "dispatch-thread path `close_before_cleanup_end=False`: abort + "
        "terminate run inline in that thread and `close()` returns after "
        "teardown. On the foreign-thread path joblib warns and detaches "
        "abort + terminate to `GeneratorExitThread`, so "
        "`close_before_cleanup_end=True` and `close()` returns while teardown is "
        "still in flight. `cancel_thread` / `teardown_thread` name the thread "
        "that actually cancelled and reclaimed the pool.",
        "",
        "### Reuse (`pre_*`, `post_*`)",
        "`PRE` is submitted before `cleanup:end`, `POST` after. On the "
        "dispatch-thread path `close()` has already completed teardown, yet "
        "`_running`/`_calling` remain set until the generator is finalized, so "
        "the PRE submit is rejected with `RuntimeError` "
        "(`pre_accepted=False`). On the foreign-thread path `close()` returns "
        "early, `cleanup:end` has not fired (`cleanup_end_seen_at_accept=False`), "
        "and the PRE submit is *accepted* and runs on an old-pool worker "
        "(`pre_on_old_pool=True`); its `next()` only returns after "
        "`cleanup:end` (`cleanup_end_seen_at_next=True`). "
        "`workers_alive_at_cleanup_end` records which worker threads were still "
        "alive the instant `terminate()` returned, and "
        "`cleanup_end_while_doc2_blocked` shows `terminate()` can return while a "
        "task is still blocked -- the threading `ThreadPool` does not join its "
        "workers, so `cleanup:end` alone is weaker than 'all tasks done'.",
        "",
        "### Caller-side reuse conditions",
        "",
        *[f"- {rule}" for rule in REUSE_RULES],
        "",
        "## Per-scenario event ledger",
        "",
    ]
    for r in results:
        lines.append(f'### {r["mode"]} / close from {r["close_site"]} thread')
        lines.append("")
        for e in r.get("errors", []):
            lines.append(f'- **error** `{e["where"]}`: {e["error"]["type"]}: '
                         f'{e["error"]["message"]}')
        for w in r.get("warnings", []):
            lines.append(f'- warning `{w["category"]}`: {w["message"][:160]}')
        lines.append("")
        lines.append("```")
        for row in r.get("ledger", []):
            extra = {k: v for k, v in row.items()
                     if k not in ("t", "thread", "tid", "event")}
            lines.append(f'{row["t"]:>9.6f} {row["thread"]:<22} {row["event"]:<26} {extra}')
        lines.append("```")
        lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "out"))
    ap.add_argument("--modes", default=",".join(MODES))
    ap.add_argument("--sites", default=",".join(SITES))
    ap.add_argument("--fault", default=None,
                    choices=[None, "abandon_control_point", "raise_in_scenario"],
                    help="inject a failure at the doc0 control point to prove "
                         "blocked tasks are released and later runs still pass")
    args = ap.parse_args(argv)
    fault = args.fault

    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    sites = [s.strip() for s in args.sites.split(",") if s.strip()]
    for m in modes:
        if m not in MODES:
            ap.error(f"unknown mode {m!r}")
    for s in sites:
        if s not in SITES:
            ap.error(f"unknown site {s!r}")

    results = []
    install_hooks()
    try:
        for mode in modes:
            for site in sites:
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    # A faulted pairwise run is followed by a healthy re-run of
                    # the same pair, proving the failure path leaves nothing
                    # stranded and is repeatable.
                    plan = [fault, None] if fault else [None]
                    for f in plan:
                        r = _run_one(mode, site, fault=f)
                        r["fault"] = f
                        for w in caught:
                            if "reference to the output generator" in str(w.message):
                                continue
                            r["warnings"].append({"category": w.category.__name__,
                                                  "message": str(w.message)})
                        results.append(r)
                        faults = r.get("fault_recovery") or {}
                        print(f"[{'OK ' if not r['errors'] else 'ERR'}] {mode}/{site}"
                              f"{' (fault=' + f + ')' if f else ''}: "
                              f"first={r['first_result'].get('marker')} "
                              f"close@{r['close'].get('thread')} "
                              f"pre={r['pre_signal_submit'].get('accepted')} "
                              f"post={r['post_signal_submit'].get('ok')} "
                              f"next={r['remaining_next'].get('event')}"
                              + (f" blocked_released={faults.get('blocked_released')}"
                                 if f else ""))
    finally:
        uninstall_hooks()

    report = {"python": sys.version, "joblib": __import__("joblib").__version__,
              "pid": os.getpid(), "backend": "threading",
              "fault": fault,
              "schedule": {"n_jobs": 2, "batch_size": 1, "pre_dispatch": "all",
                           "blocked": ["doc0", "doc2"]},
              "results": results, "summary": summarise(results),
              "invariant_failures": check_invariants(results),
              "reuse_conditions": REUSE_RULES}
    json_path = os.path.join(out_dir, "report.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    md_path = os.path.join(out_dir, "report.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(render(results, report["invariant_failures"]))
    print(f"\nwrote {json_path}\nwrote {md_path}")
    if report["invariant_failures"]:
        print("INVARIANT FAILURES:")
        for p in report["invariant_failures"]:
            print("  -", p)
        return 2
    print("all invariants held")
    return 0


if __name__ == "__main__":
    sys.exit(main())
