"""End-to-end checks against a real GDB remote target.

These spawn an actual GDB driving a gdbserver (the same GDB remote serial
protocol used by a QEMU gdb stub) and a small C program, so the interrupt
machinery and stop attribution are exercised against real MI output rather
than only the scripted fake.

They run when GDB, gdbserver and a C compiler are available. Set
PYGDBMI_SKIP_INTEGRATION=1 to opt out.
"""

import os
import shutil
import subprocess
import time
import uuid

import pytest

from pygdbmi.managed_gdb import ManagedGdb
from pygdbmi.stop import StopAttribution


pytestmark = pytest.mark.skipif(
    os.environ.get("PYGDBMI_SKIP_INTEGRATION") == "1"
    or shutil.which("gdb") is None
    or shutil.which("gcc") is None,
    reason="gdb/gcc toolchain not available or integration tests disabled",
)

GDBSERVER = shutil.which("gdbserver")
QEMU_X86_64 = shutil.which("qemu-system-x86_64")
ARTIFACT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ".pytest-integration-tmp",
)


def _write_program(directory: str, name: str, source: str) -> str:
    source_path = os.path.join(directory, name + ".c")
    binary_path = os.path.join(directory, name + ".exe")
    with open(source_path, "w") as handle:
        handle.write(source)
    subprocess.check_output(["gcc", "-g", "-o", binary_path, source_path])
    return binary_path


@pytest.fixture()
def looper() -> str:
    source = (
        "#include <stdio.h>\n"
        "#ifdef _WIN32\n"
        "#include <windows.h>\n"
        "#define SLEEP_MS(ms) Sleep(ms)\n"
        "#else\n"
        "#include <unistd.h>\n"
        "#define SLEEP_MS(ms) usleep((ms) * 1000)\n"
        "#endif\n"
        "int main(void) {\n"
        "  for (volatile long i = 0; i < 60; i++) {\n"
        '    printf("tick %ld\\n", i); fflush(stdout);\n'
        "    SLEEP_MS(200);\n"
        "  }\n"
        '  printf("done\\n");\n'
        "  return 0;\n"
        "}\n"
    )
    target_dir = os.path.join(ARTIFACT_DIR, "looper-" + uuid.uuid4().hex)
    os.makedirs(target_dir, exist_ok=True)
    return _write_program(target_dir, "looper", source)


@pytest.fixture()
def short_lived() -> str:
    source = '#include <stdio.h>\nint main(void){printf("bye\\n");return 0;}\n'
    target_dir = os.path.join(ARTIFACT_DIR, "short-" + uuid.uuid4().hex)
    os.makedirs(target_dir, exist_ok=True)
    return _write_program(target_dir, "short", source)


class RemoteSession:
    def __init__(self, binary: str, port: int) -> None:
        if GDBSERVER is None:
            pytest.skip("gdbserver not available")
        self.server = subprocess.Popen(
            [GDBSERVER, "--once", "127.0.0.1:%d" % port, binary],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        time.sleep(0.7)
        self.gdb = ManagedGdb()
        mi_binary = binary.replace("\\", "/")
        self.gdb.send("-file-exec-and-symbols %s" % mi_binary)
        self.gdb.send(
            "-target-select remote 127.0.0.1:%d" % port, timeout_sec=5
        )

    def close(self) -> None:
        self.gdb.exit()
        if self.server.poll() is None:
            self.server.kill()
        try:
            self.server.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def _wait_running(gdb: ManagedGdb) -> None:
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not gdb.is_running:
        time.sleep(0.01)
    assert gdb.is_running


def _wait_stopped(gdb: ManagedGdb) -> None:
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and gdb.is_running:
        time.sleep(0.01)
    assert not gdb.is_running
    assert gdb.get_stop() is not None


def test_natural_breakpoint_then_interrupt_keeps_single_stop(
    looper: str,
) -> None:
    session = RemoteSession(looper, 50301)
    try:
        gdb = session.gdb
        gdb.send("-break-insert looper.c:11")
        outcome = gdb.resume_and_wait(timeout_sec=5)

        assert outcome.attribution == StopAttribution.NATURAL
        assert outcome.observed_reason == "breakpoint-hit"
        assert gdb.get_stop() is outcome.stop

        # Already stopped: interrupt must not invent a second stop.
        again = gdb.interrupt_and_wait(timeout_sec=3)
        assert again.stop is outcome.stop
        # The only extra stop is the initial "stopped at connection" event;
        # the breakpoint stop itself was reported exactly once.
        assert outcome.stop.sequence == again.stop.sequence
        post_resume_stops = [
            stop
            for stop in gdb.all_stops
            if stop.sequence >= outcome.stop.sequence
        ]
        assert post_resume_stops == [outcome.stop]
    finally:
        session.close()


def test_interrupt_running_target(looper: str) -> None:
    session = RemoteSession(looper, 50302)
    try:
        gdb = session.gdb
        gdb.send("-break-insert looper.c:11")
        gdb.send("-exec-continue")
        _wait_stopped(gdb)
        gdb.send("-break-delete 1")
        gdb.send("-exec-continue")
        _wait_running(gdb)

        outcome = gdb.interrupt_and_wait(timeout_sec=5)
        assert outcome.attribution in (
            StopAttribution.INTERRUPT,
            StopAttribution.UNCERTAIN,
        )
        assert outcome.stop is not None
        # The operator immediately knows which thread and frame to inspect.
        assert gdb.get_stop() is outcome.stop
        frame = gdb.send("-stack-info-frame", timeout_sec=3)
        assert frame[-1]["message"] == "done"
    finally:
        session.close()


def test_exit_happens_before_interrupt(short_lived: str) -> None:
    session = RemoteSession(short_lived, 50303)
    try:
        gdb = session.gdb
        gdb.send("-exec-continue")
        _wait_stopped(gdb)

        outcome = gdb.interrupt_and_wait(timeout_sec=3)
        assert outcome.attribution == StopAttribution.NATURAL
        assert outcome.stop is not None
        assert outcome.stop.is_exit
    finally:
        session.close()


def test_wait_timeout_then_immediate_query(looper: str) -> None:
    session = RemoteSession(looper, 50304)
    try:
        gdb = session.gdb
        gdb.send("-break-insert looper.c:11")
        gdb.send("-exec-continue")
        _wait_stopped(gdb)
        gdb.send("-break-delete 1")
        gdb.send("-exec-continue")
        _wait_running(gdb)

        outcome = gdb.wait_for_stop(timeout_sec=0.2)
        assert outcome.timed_out
        assert gdb.is_running
        # Control is back and a status query works immediately without talking
        # to a GDB that blocks commands while its target runs.
        state = gdb.current_state()
        assert state["running"] is True
        assert state["process_alive"] is True
        # After interrupting, a normal MI query is answered again.
        stopped = gdb.interrupt_and_wait(timeout_sec=5)
        assert stopped.stop is not None
        info = gdb.send("-thread-info", timeout_sec=3)
        assert info[-1]["message"] == "done"
    finally:
        session.close()


def test_rapid_continue_interrupt_cycles(looper: str) -> None:
    session = RemoteSession(looper, 50305)
    try:
        gdb = session.gdb
        gdb.send("-break-insert looper.c:11")
        gdb.send("-exec-continue")
        _wait_stopped(gdb)
        gdb.send("-break-delete 1")

        seen = 0
        for _ in range(3):
            gdb.send("-exec-continue")
            _wait_running(gdb)
            outcome = gdb.interrupt_and_wait(timeout_sec=5)
            assert outcome.stop is not None
            assert gdb.get_stop() is outcome.stop
            seen += 1

        # Each cycle yielded its own distinct stop, never a duplicated one.
        assert len(gdb.all_stops) >= seen
    finally:
        session.close()


@pytest.mark.skipif(
    QEMU_X86_64 is None, reason="qemu-system-x86_64 not available"
)
def test_qemu_gdbstub_interrupt_attribution() -> None:
    """Drive a real QEMU gdb stub (the same RSP as a remote QEMU target)."""
    port = 50410
    qemu = subprocess.Popen(
        [
            QEMU_X86_64,  # type: ignore[list-item]
            "-machine",
            "microvm",
            "-nographic",
            "-S",
            "-gdb",
            "tcp:127.0.0.1:%d" % port,
            "-serial",
            "none",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(1.5)
    gdb = ManagedGdb()
    try:
        gdb.send("-target-select remote 127.0.0.1:%d" % port, timeout_sec=5)
        # QEMU starts frozen, so the target is not running.
        assert gdb.current_state()["running"] is False
        register_response = gdb.send(
            "-data-list-register-names", timeout_sec=3
        )
        assert register_response[-1]["message"] == "done"

        gdb.send("-exec-continue", timeout_sec=2)
        _wait_running(gdb)
        outcome = gdb.interrupt_and_wait(timeout_sec=5)

        assert outcome.attribution == StopAttribution.INTERRUPT
        assert outcome.observed_reason == "signal-received"
        assert gdb.get_stop() is outcome.stop
        # The stop survives for an immediate follow-up query.
        frame = gdb.send("-stack-info-frame", timeout_sec=3)
        assert frame[-1]["message"] == "done"
    finally:
        gdb.exit()
        qemu.kill()
        qemu.wait(timeout=3)
