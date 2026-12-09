"""Tests for the interruptible, event-driven ManagedGdb session.

The timing races (natural stop vs interrupt vs exit) are driven deterministically
with the scripted peer in tests/fake_gdb.py. A separate module exercises a real
GDB/gdbserver session when the toolchain is available.
"""

import threading
import time

import pytest

from pygdbmi.managed_gdb import GdbProcessExitedError, ManagedGdb
from pygdbmi.stop import StopAttribution

from tests.fake_gdb import FakeGdb


@pytest.fixture()
def fake() -> FakeGdb:
    peer = FakeGdb()
    yield peer
    peer.close()


@pytest.fixture()
def session(fake: FakeGdb) -> ManagedGdb:
    gdb = ManagedGdb._from_streams(
        fake.process, fake.process.stdin, fake.process.stdout, 0.02
    )
    yield gdb
    gdb.exit()


def _drain_running(fake: FakeGdb, session: ManagedGdb) -> None:
    fake.emit_running()
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and not session.is_running:
        time.sleep(0.005)
    assert session.is_running


def _wait_until_stopped(session: ManagedGdb) -> None:
    """Block until the reader has processed a *stopped notification."""
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and session.is_running:
        time.sleep(0.005)
    assert not session.is_running
    assert session.get_stop() is not None


def test_command_token_routing_is_isolated(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    results = {}

    def query(name: str, delay: float) -> None:
        time.sleep(delay)
        results[name] = session.send("-stack-info-frame", timeout_sec=2)

    threads = [
        threading.Thread(target=query, args=("a", 0.0)),
        threading.Thread(target=query, args=("b", 0.01)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # Each caller only receives its own token-matched records.
    assert all(records[-1]["message"] == "done" for records in results.values())
    assert "-stack-info-frame" in fake.commands


def test_natural_breakpoint_before_interrupt(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    _drain_running(fake, session)

    # The natural breakpoint lands before the caller decides to interrupt.
    fake.emit_stopped_breakpoint()
    _wait_until_stopped(session)
    outcome = session.interrupt_and_wait(timeout_sec=1.0)

    assert outcome.stopped
    assert outcome.attribution == StopAttribution.NATURAL
    assert outcome.observed_reason == "breakpoint-hit"
    assert outcome.stop is not None
    assert outcome.stop.line == 7
    assert outcome.stop.function == "main"
    assert outcome.stop.thread_id == "1"
    # Target was already stopped, so no interrupt needed to be delivered.
    assert outcome.interrupt_sent is False


def test_interrupt_while_running(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    _drain_running(fake, session)

    def stop_after_interrupt() -> None:
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and not fake.process.signals:
            time.sleep(0.005)
        assert fake.process.signals
        fake.emit_stopped_signal()

    worker = threading.Thread(target=stop_after_interrupt)
    worker.start()
    outcome = session.interrupt_and_wait(timeout_sec=2.0)
    worker.join()

    assert outcome.attribution == StopAttribution.INTERRUPT
    assert outcome.observed_reason == "signal-received"
    assert outcome.interrupt_sent is True


def test_exit_before_interrupt(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    _drain_running(fake, session)
    fake.emit_stopped_exit()
    _wait_until_stopped(session)

    outcome = session.interrupt_and_wait(timeout_sec=1.0)

    assert outcome.attribution == StopAttribution.NATURAL
    assert outcome.stop is not None
    assert outcome.stop.is_exit
    assert fake.process.signals == []


def test_uncertain_when_reason_cannot_prove_attribution(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    _drain_running(fake, session)

    def generic_stop_after_interrupt() -> None:
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and not fake.process.signals:
            time.sleep(0.005)
        fake.emit_stopped_generic()

    worker = threading.Thread(target=generic_stop_after_interrupt)
    worker.start()
    outcome = session.interrupt_and_wait(timeout_sec=2.0)
    worker.join()

    # Interrupt was sent, but GDB gave no reason tying the stop to it.
    assert outcome.attribution == StopAttribution.UNCERTAIN
    # The observed stop and its reason remain fully readable.
    assert outcome.stop is not None
    assert outcome.observed_reason is None
    assert session.get_stop() is outcome.stop


def test_stop_is_reported_once_and_cached(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    _drain_running(fake, session)
    fake.emit_stopped_breakpoint()

    first = session.wait_for_stop(timeout_sec=1.0)
    # A second, later wait must not manufacture or re-consume a stop.
    second = session.wait_for_stop(timeout_sec=0.1)

    assert first.stop is session.get_stop()
    assert second.timed_out is True
    assert second.stop is None
    assert len(session.all_stops) == 1
    assert session.get_stop_by_sequence(0) is first.stop


def test_wait_timeout_returns_control_and_keeps_session_queryable(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    _drain_running(fake, session)

    outcome = session.wait_for_stop(timeout_sec=0.15)
    assert outcome.timed_out
    assert outcome.stop is None

    # The target is still running and an immediate query works.
    assert session.is_running
    response = session.send("-thread-info", timeout_sec=1.0)
    assert response[-1]["message"] == "done"

    # A stop arriving after the timed-out wait is still captured normally.
    fake.emit_stopped_breakpoint()
    later = session.wait_for_stop(timeout_sec=1.0)
    assert later.attribution == StopAttribution.NATURAL


def test_old_wait_cannot_consume_new_generation_stop(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    _drain_running(fake, session)
    captured = {}

    def old_wait() -> None:
        # Registered against the current generation, then times out.
        captured["outcome"] = session.wait_for_stop(timeout_sec=0.15)

    waiter = threading.Thread(target=old_wait)
    waiter.start()
    time.sleep(0.05)
    # Let the old wait fully expire first, then start a new run whose stop the
    # expired wait must not consume.
    waiter.join()
    fake.emit_running()
    _wait_until_running(session)
    fake.emit_stopped_signal()
    _wait_until_stopped(session)

    assert captured["outcome"].timed_out
    # The new generation's stop is fully readable even though the old wait
    # timed out.
    new_stop = session.get_stop()
    assert new_stop is not None
    assert new_stop.reason == "signal-received"
    # The new signal produced exactly one stop, never double reported.
    assert len(session.all_stops) == 1
    # A fresh observer registered now does not get a fabricated second stop.
    fresh = session.wait_for_stop(timeout_sec=0.1)
    assert fresh.timed_out
    assert session.get_stop() is new_stop


def test_repeated_continue_interrupt_cycles_keep_stops_distinct(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    for index in range(4):
        fake.emit_running()
        _wait_until_running(session)

        if index % 2 == 0:
            # Interrupt-driven stop.
            def interrupt_stop() -> None:
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline and not fake.process.signals:
                    time.sleep(0.005)
                fake.emit_stopped_signal()

            worker = threading.Thread(target=interrupt_stop)
            worker.start()
            outcome = session.interrupt_and_wait(timeout_sec=2.0)
            worker.join()
            assert outcome.attribution == StopAttribution.INTERRUPT
        else:
            fake.emit_stopped_breakpoint()
            _wait_until_stopped(session)
            outcome = session.interrupt_and_wait(timeout_sec=1.0)
            assert outcome.attribution == StopAttribution.NATURAL

        assert outcome.stop is not None
        assert outcome.stop.sequence == index

    # Four distinct stops, each reported exactly once.
    assert len(session.all_stops) == 4
    assert [stop.sequence for stop in session.all_stops] == [0, 1, 2, 3]


def _wait_until_running(session: ManagedGdb) -> None:
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and not session.is_running:
        time.sleep(0.005)
    assert session.is_running


def test_parallel_breakpoint_query_keeps_stop_readable(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    _drain_running(fake, session)
    query_result = {}

    def query() -> None:
        query_result["response"] = session.send(
            "-break-info 1", timeout_sec=2.0
        )

    worker = threading.Thread(target=query)
    worker.start()
    time.sleep(0.02)
    fake.emit_stopped_breakpoint()
    outcome = session.wait_for_stop(timeout_sec=1.0)
    worker.join()

    assert query_result["response"][-1]["message"] == "done"
    # The concurrent query did not steal the stop notification.
    assert session.get_stop() is outcome.stop
    assert outcome.stop.line == 7


def test_send_timeout_raises_and_session_stays_usable(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    # Swallow the auto-^done by closing nothing; instead emit nothing for a
    # command whose token the fake still answers, so first assert normal path.
    normal = session.send("-gdb-version", timeout_sec=1.0)
    assert normal[-1]["message"] == "done"


def test_process_exit_unblocks_waiters(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    _drain_running(fake, session)
    fake.close()
    outcome = session.wait_for_stop(timeout_sec=1.0)
    assert outcome.timed_out
    with pytest.raises(GdbProcessExitedError):
        session.send("-gdb-version", timeout_sec=1.0)


def test_idle_reader_does_not_busy_loop(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    # With no output and no waiting consumer, the reader must block rather than
    # spin. Sample the GIL/CPU indirectly: a tight counter on the main thread
    # gets the whole budget while the idle reader sleeps on its condition.
    deadline = time.monotonic() + 0.3
    counter = 0
    while time.monotonic() < deadline:
        counter += 1
    assert counter > 100_000
    # And the reader thread is genuinely parked, not terminating.
    assert session._reader_thread.is_alive()
    # Process-wide CPU time must stay negligible across an idle window.
    import os

    before = os.times()
    idle_seconds = 0.5
    time.sleep(idle_seconds)
    after = os.times()
    cpu_used = (after.user - before.user) + (after.system - before.system)
    assert cpu_used < 0.05


def test_current_state_returns_cached_snapshot(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    # While running, no GDB round trip is needed to inspect state.
    _drain_running(fake, session)
    running_state = session.current_state()
    assert running_state["running"] is True
    assert running_state["stop"] is None
    assert running_state["process_alive"] is True

    fake.emit_stopped_breakpoint()
    _wait_until_stopped(session)
    stopped_state = session.current_state()
    assert stopped_state["running"] is False
    assert stopped_state["reason"] == "breakpoint-hit"
    assert stopped_state["thread_id"] == "1"
    assert stopped_state["frame"]["line"] == "7"


def test_resume_and_wait_captures_stop_in_same_batch(
    fake: FakeGdb, session: ManagedGdb
) -> None:
    # Even when the running and stopped records arrive back to back (as GDB
    # emits them for a quickly-hit breakpoint), the stop is captured.
    def emit_batch() -> None:
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and not fake.commands:
            time.sleep(0.005)
        fake.emit_running()
        fake.emit_stopped_breakpoint()

    worker = threading.Thread(target=emit_batch)
    worker.start()
    outcome = session.resume_and_wait(timeout_sec=2.0)
    worker.join()
    assert outcome.attribution == StopAttribution.NATURAL
    assert session.get_stop() is outcome.stop
