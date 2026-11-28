from __future__ import annotations

import signal
import socket
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep

import pytest
from pytest_mock import MockerFixture

from tests.utils import as_cwd
from uvicorn.config import STARTUP_FAILURE, Config
from uvicorn.server import Server
from uvicorn.supervisors.basereload import BaseReload, StartupStatus, _display_path
from uvicorn.supervisors.statreload import StatReload

try:
    from uvicorn.supervisors.watchfilesreload import FileFilter, WatchFilesReload
except ImportError:  # pragma: no cover
    WatchFilesReload = None  # type: ignore[misc,assignment]


# TODO: Investigate why this is flaky on MacOS, and Windows.
skip_non_linux = pytest.mark.skipif(sys.platform in ("darwin", "win32"), reason="Flaky on Windows and MacOS")


def run(sockets: list[socket.socket] | None) -> None:
    pass  # pragma: no cover


def touch_repeatedly(stop_event: Event, *paths: Path) -> None:
    while not stop_event.wait(0.1):
        for path in paths:
            path.touch()


@pytest.fixture
def touch_soon() -> Generator[Callable[..., Event]]:
    threads: list[tuple[Thread, Event]] = []

    def start(*paths: Path) -> Event:
        stop_event = Event()
        thread = Thread(target=touch_repeatedly, args=(stop_event, *paths), daemon=True)
        thread.start()
        threads.append((thread, stop_event))
        return stop_event

    yield start

    for _, stop_event in threads:
        stop_event.set()
    for thread, _ in threads:
        thread.join(timeout=10)
        assert not thread.is_alive(), "Touch worker did not shut down in time"


class TestBaseReload:
    @pytest.fixture(autouse=True)
    def setup(self, reload_directory_structure: Path, reloader_class: type[BaseReload] | None):
        if reloader_class is None:  # pragma: no cover
            pytest.skip("Needed dependency not installed")
        self.reload_path = reload_directory_structure
        self.reloader_class = reloader_class

    def _setup_reloader(self, config: Config) -> BaseReload:
        config.reload_delay = 0  # save time

        reloader = self.reloader_class(config, target=run, sockets=[])

        assert config.should_reload
        reloader.startup()
        return reloader

    def _reload_tester(self, touch_soon: Callable[..., Event], reloader: BaseReload, *files: Path) -> list[Path] | None:
        reloader.restart()
        if WatchFilesReload is not None and isinstance(reloader, WatchFilesReload):
            stop_touching = touch_soon(*files)
            try:
                expected = set(files)
                deadline = monotonic() + 5
                seen: set[Path] = set()
                while monotonic() < deadline:
                    changes = next(reloader)
                    if changes:
                        seen.update(p for p in changes if p in expected)
                        if seen == expected:
                            break
                return sorted(seen) if seen else None
            finally:
                stop_touching.set()
        assert not next(reloader)
        sleep(0.1)
        for file in files:
            file.touch()
        return next(reloader)

    @pytest.mark.parametrize("reloader_class", [StatReload, WatchFilesReload])
    def test_reloader_should_initialize(self) -> None:
        """
        A basic sanity check.

        Simply run the reloader against a no-op server, and signal for it to
        quit immediately.
        """
        with as_cwd(self.reload_path):
            config = Config(app="tests.test_config:asgi_app", reload=True)
            reloader = self._setup_reloader(config)
            reloader.shutdown()

    @pytest.mark.parametrize("reloader_class", [StatReload, pytest.param(WatchFilesReload, marks=skip_non_linux)])
    def test_reload_when_python_file_is_changed(self, touch_soon: Callable[..., Event]):
        file = self.reload_path / "main.py"

        with as_cwd(self.reload_path):
            config = Config(app="tests.test_config:asgi_app", reload=True)
            reloader = self._setup_reloader(config)

            changes = self._reload_tester(touch_soon, reloader, file)
            assert changes == [file]

            reloader.shutdown()

    @pytest.mark.parametrize("reloader_class", [StatReload, WatchFilesReload])
    def test_should_reload_when_python_file_in_subdir_is_changed(self, touch_soon: Callable[..., Event]):
        file = self.reload_path / "app" / "sub" / "sub.py"

        with as_cwd(self.reload_path):
            config = Config(app="tests.test_config:asgi_app", reload=True)
            reloader = self._setup_reloader(config)

            assert self._reload_tester(touch_soon, reloader, file)

            reloader.shutdown()

    @pytest.mark.parametrize("reloader_class", [WatchFilesReload])
    def test_should_not_reload_when_python_file_in_excluded_subdir_is_changed(self, touch_soon: Callable[..., Event]):
        sub_dir = self.reload_path / "app" / "sub"
        sub_file = sub_dir / "sub.py"

        with as_cwd(self.reload_path):
            config = Config(
                app="tests.test_config:asgi_app",
                reload=True,
                reload_excludes=[str(sub_dir)],
            )
            reloader = self._setup_reloader(config)

            assert not self._reload_tester(touch_soon, reloader, sub_file)

            reloader.shutdown()

    @pytest.mark.parametrize(
        "reloader_class, result", [(StatReload, False), pytest.param(WatchFilesReload, True, marks=skip_non_linux)]
    )
    def test_reload_when_pattern_matched_file_is_changed(
        self, result: bool, touch_soon: Callable[..., Event]
    ):  # pragma: py-not-linux
        file = self.reload_path / "app" / "js" / "main.js"

        with as_cwd(self.reload_path):
            config = Config(app="tests.test_config:asgi_app", reload=True, reload_includes=["*.js"])
            reloader = self._setup_reloader(config)

            assert bool(self._reload_tester(touch_soon, reloader, file)) == result

            reloader.shutdown()

    @pytest.mark.parametrize("reloader_class", [pytest.param(WatchFilesReload, marks=skip_non_linux)])
    def test_should_not_reload_when_exclude_pattern_match_file_is_changed(
        self, touch_soon: Callable[..., Event]
    ):  # pragma: py-not-linux
        python_file = self.reload_path / "app" / "src" / "main.py"
        css_file = self.reload_path / "app" / "css" / "main.css"
        js_file = self.reload_path / "app" / "js" / "main.js"

        with as_cwd(self.reload_path):
            config = Config(
                app="tests.test_config:asgi_app",
                reload=True,
                reload_includes=["*"],
                reload_excludes=["*.js"],
            )
            reloader = self._setup_reloader(config)

            assert self._reload_tester(touch_soon, reloader, python_file)
            assert self._reload_tester(touch_soon, reloader, css_file)
            assert not self._reload_tester(touch_soon, reloader, js_file)

            reloader.shutdown()

    @pytest.mark.parametrize("reloader_class", [StatReload, WatchFilesReload])
    def test_should_not_reload_when_dot_file_is_changed(self, touch_soon: Callable[..., Event]):
        file = self.reload_path / ".dotted"

        with as_cwd(self.reload_path):
            config = Config(app="tests.test_config:asgi_app", reload=True)
            reloader = self._setup_reloader(config)

            assert not self._reload_tester(touch_soon, reloader, file)

            reloader.shutdown()

    @pytest.mark.parametrize("reloader_class", [StatReload, pytest.param(WatchFilesReload, marks=skip_non_linux)])
    def test_should_reload_when_directories_have_same_prefix(
        self, touch_soon: Callable[..., Event]
    ):  # pragma: py-not-linux
        app_dir = self.reload_path / "app"
        app_file = app_dir / "src" / "main.py"
        app_first_dir = self.reload_path / "app_first"
        app_first_file = app_first_dir / "src" / "main.py"

        with as_cwd(self.reload_path):
            config = Config(
                app="tests.test_config:asgi_app",
                reload=True,
                reload_dirs=[str(app_dir), str(app_first_dir)],
            )
            reloader = self._setup_reloader(config)

            assert self._reload_tester(touch_soon, reloader, app_file)
            assert self._reload_tester(touch_soon, reloader, app_first_file)

            reloader.shutdown()

    @pytest.mark.parametrize(
        "reloader_class",
        [StatReload, pytest.param(WatchFilesReload, marks=skip_non_linux)],
    )
    def test_should_not_reload_when_only_subdirectory_is_watched(
        self, touch_soon: Callable[..., Event]
    ):  # pragma: py-not-linux
        app_dir = self.reload_path / "app"
        app_dir_file = self.reload_path / "app" / "src" / "main.py"
        root_file = self.reload_path / "main.py"

        config = Config(
            app="tests.test_config:asgi_app",
            reload=True,
            reload_dirs=[str(app_dir)],
        )
        reloader = self._setup_reloader(config)

        assert self._reload_tester(touch_soon, reloader, app_dir_file)
        assert not self._reload_tester(touch_soon, reloader, root_file, app_dir / "~ignored")

        reloader.shutdown()

    @pytest.mark.parametrize("reloader_class", [pytest.param(WatchFilesReload, marks=skip_non_linux)])
    def test_override_defaults(self, touch_soon: Callable[..., Event]) -> None:  # pragma: py-not-linux
        dotted_file = self.reload_path / ".dotted"
        dotted_dir_file = self.reload_path / ".dotted_dir" / "file.txt"
        python_file = self.reload_path / "main.py"

        with as_cwd(self.reload_path):
            config = Config(
                app="tests.test_config:asgi_app",
                reload=True,
                # We need to add *.txt otherwise no regular files will match
                reload_includes=[".*", "*.txt"],
                reload_excludes=["*.py"],
            )
            reloader = self._setup_reloader(config)

            assert self._reload_tester(touch_soon, reloader, dotted_file)
            assert self._reload_tester(touch_soon, reloader, dotted_dir_file)
            assert not self._reload_tester(touch_soon, reloader, python_file)

            reloader.shutdown()

    @pytest.mark.parametrize("reloader_class", [pytest.param(WatchFilesReload, marks=skip_non_linux)])
    def test_explicit_paths(self, touch_soon: Callable[..., Event]) -> None:  # pragma: py-not-linux
        dotted_file = self.reload_path / ".dotted"
        non_dotted_file = self.reload_path / "ext" / "ext.jpg"
        python_file = self.reload_path / "main.py"

        with as_cwd(self.reload_path):
            config = Config(
                app="tests.test_config:asgi_app",
                reload=True,
                reload_includes=[".dotted", "ext/ext.jpg"],
            )
            reloader = self._setup_reloader(config)

            assert self._reload_tester(touch_soon, reloader, dotted_file)
            assert self._reload_tester(touch_soon, reloader, non_dotted_file)
            assert self._reload_tester(touch_soon, reloader, python_file)

            reloader.shutdown()

    @pytest.mark.skipif(WatchFilesReload is None, reason="watchfiles not available")
    @pytest.mark.parametrize("reloader_class", [WatchFilesReload])
    def test_watchfiles_no_changes(self) -> None:
        sub_dir = self.reload_path / "app" / "sub"

        with as_cwd(self.reload_path):
            config = Config(
                app="tests.test_config:asgi_app",
                reload=True,
                reload_excludes=[str(sub_dir)],
            )
            reloader = self._setup_reloader(config)

            from watchfiles import watch

            assert isinstance(reloader, WatchFilesReload)
            # just so we can make rust_timeout 100ms
            reloader.watcher = watch(
                sub_dir,
                watch_filter=None,
                stop_event=reloader.should_exit,
                yield_on_timeout=True,
                rust_timeout=100,
            )

            assert reloader.should_restart() is None

            reloader.shutdown()


@pytest.mark.skipif(WatchFilesReload is None, reason="watchfiles not available")
def test_should_watch_cwd(mocker: MockerFixture, reload_directory_structure: Path):
    mock_watch = mocker.patch("uvicorn.supervisors.watchfilesreload.watch")

    config = Config(app="tests.test_config:asgi_app", reload=True, reload_dirs=[])
    WatchFilesReload(config, target=run, sockets=[])
    mock_watch.assert_called_once()
    assert mock_watch.call_args[0] == (Path.cwd(),)


@pytest.mark.skipif(WatchFilesReload is None, reason="watchfiles not available")
def test_should_watch_multiple_dirs(mocker: MockerFixture, reload_directory_structure: Path):
    mock_watch = mocker.patch("uvicorn.supervisors.watchfilesreload.watch")
    app_dir = reload_directory_structure / "app"
    app_first_dir = reload_directory_structure / "app_first"
    config = Config(
        app="tests.test_config:asgi_app",
        reload=True,
        reload_dirs=[str(app_dir), str(app_first_dir)],
    )
    WatchFilesReload(config, target=run, sockets=[])
    mock_watch.assert_called_once()
    assert set(mock_watch.call_args[0]) == {
        app_dir,
        app_first_dir,
    }


def test_display_path_relative(tmp_path: Path):
    with as_cwd(tmp_path):
        p = tmp_path / "app" / "foobar.py"
        # accept windows paths as wells as posix
        assert _display_path(p) in ("'app/foobar.py'", "'app\\foobar.py'")


def test_display_path_non_relative():
    p = Path("/foo/bar.py")
    assert _display_path(p) in ("'/foo/bar.py'", "'\\foo\\bar.py'")


def test_base_reloader_run(tmp_path: Path):
    calls: list[str] = []
    step = 0

    class CustomReload(BaseReload):
        def startup(self):
            calls.append("startup")

        def restart(self):
            calls.append("restart")

        def shutdown(self):
            calls.append("shutdown")

        def should_restart(self):
            nonlocal step
            step += 1
            if step == 1:
                return None
            elif step == 2:
                return [tmp_path / "foobar.py"]
            else:
                raise StopIteration()

    config = Config(app="tests.test_config:asgi_app", reload=True)
    reloader = CustomReload(config, target=run, sockets=[])
    reloader.run()

    assert calls == ["startup", "restart", "shutdown"]


def test_base_reloader_should_exit(tmp_path: Path):
    config = Config(app="tests.test_config:asgi_app", reload=True)
    reloader = BaseReload(config, target=run, sockets=[])
    assert not reloader.should_exit.is_set()
    reloader.pause()

    if sys.platform == "win32":
        reloader.signal_handler(signal.CTRL_C_EVENT, None)  # pragma: py-not-win32
    else:
        reloader.signal_handler(signal.SIGINT, None)  # pragma: py-win32

    assert reloader.should_exit.is_set()
    with pytest.raises(StopIteration):
        reloader.pause()


def test_base_reloader_closes_sockets_on_shutdown():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    config = Config(app="tests.test_config:asgi_app", reload=True)
    reloader = BaseReload(config, target=run, sockets=[sock])
    reloader.startup()
    assert sock.fileno() != -1
    reloader.shutdown()
    assert sock.fileno() == -1


@pytest.mark.skipif(WatchFilesReload is None, reason="watchfiles not available")
def test_file_filter_excluded_directory(tmp_path: Path) -> None:
    """A glob include inside an excluded directory is not watched.

    Pins the branch directly: the reload tests that exercise it through real
    file watching are skipped on Windows and macOS, which left it uncovered
    on some CI runs (see #2974).
    """
    excluded_dir = tmp_path / "vendor"
    excluded_dir.mkdir()

    config = Config(
        app="tests.test_config:asgi_app",
        reload=True,
        reload_excludes=[str(excluded_dir)],
    )
    file_filter = FileFilter(config)

    assert file_filter(tmp_path / "app.py")
    assert not file_filter(excluded_dir / "app.py")


def wait_for(predicate: Callable[[], bool], timeout: float = 15.0) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        sleep(0.05)
    raise AssertionError("Timed out waiting for condition")  # pragma: no cover


def wait_for_status(reloader: BaseReload, status: StartupStatus, timeout: float = 15.0) -> None:
    wait_for(lambda: reloader.startup_status is status, timeout)


class FakeChildProcess:
    """Mimics the parts of `multiprocess.Process` that the reloader relies on.

    The test drives the child's lifecycle by setting `ready` and `exitcode`,
    which also decides when each child's exit notification "arrives".
    """

    def __init__(
        self,
        config: Config,
        sockets: list[socket.socket],
        target: Callable[..., None] | None = None,
    ) -> None:
        self.exitcode: int | None = None
        self.ready = False
        self._was_ready = False
        self.pid = id(self)
        self.process = self  # the reloader's monitor checks `process.process.is_alive()`

    def start(self) -> None:
        pass

    def join(self) -> None:
        pass

    def terminate(self) -> None:
        pass  # death is simulated by the test setting `exitcode`

    def is_alive(self) -> bool:
        return self.exitcode is None

    def is_ready(self, timeout: float = 5) -> bool:
        if self.ready:
            self._was_ready = True
        return self.ready

    @property
    def was_ready(self) -> bool:
        return self._was_ready


def test_startup_status_tracks_the_current_child(monkeypatch: pytest.MonkeyPatch) -> None:
    """`startup_status` reports the current child generation's startup result.

    A config load failure (child exits before ready), a new round starting or
    ready, and a ready child exiting are told apart; a stale notification from
    a previous child must not pollute the current child's result.
    """
    children: list[FakeChildProcess] = []

    def fake_process(
        config: Config, sockets: list[socket.socket], target: Callable[..., None] | None = None
    ) -> FakeChildProcess:
        child = FakeChildProcess(config, sockets, target)
        children.append(child)
        return child

    monkeypatch.setattr("uvicorn.supervisors.basereload.Process", fake_process)
    if sys.platform == "win32":  # pragma: py-not-win32
        # The reloader kills the old child through `os.kill` on Windows; route it
        # to the fake child's `terminate` so the test decides when each exit
        # notification arrives.
        def fake_kill(pid: int, sig: int) -> None:
            for child in children:
                if child.pid == pid:
                    child.terminate()

        monkeypatch.setattr("os.kill", fake_kill)

    config = Config(app="tests.test_config:asgi_app", reload=True)
    reloader = StatReload(config, target=run, sockets=[])

    # Nothing has been spawned yet: a new round is about to start.
    assert reloader.startup_status is StartupStatus.STARTING

    reloader.startup()
    gen1 = reloader.process
    assert gen1 is not None
    assert reloader.startup_status is StartupStatus.STARTING

    # The config fails to load: the child exits before it is ready.
    gen1.exitcode = STARTUP_FAILURE
    assert reloader.startup_status is StartupStatus.STARTUP_FAILED

    # A file change spawns a second child...
    reloader.restart()
    gen2 = reloader.process
    assert gen2 is not None
    assert gen2 is not gen1
    assert reloader.startup_status is StartupStatus.STARTING

    # ...and another change during its startup spawns a third one.
    reloader.restart()
    gen3 = reloader.process
    assert gen3 is not None
    assert gen3 is not gen2
    assert reloader.startup_status is StartupStatus.STARTING

    # The third child finishes startup.
    gen3.ready = True
    wait_for_status(reloader, StartupStatus.READY)

    # Only now does the second child's failure notification arrive: it is stale
    # and must not pollute the third child's result.
    gen2.exitcode = STARTUP_FAILURE
    assert not gen2.was_ready
    assert reloader.process is gen3
    assert reloader.startup_status is StartupStatus.READY

    # A ready child exits with the same exit code as a config failure. The two
    # failures are told apart by the phase the child was in when it exited.
    gen3.exitcode = STARTUP_FAILURE
    assert reloader.startup_status is StartupStatus.EXITED

    reloader.should_exit.set()
    reloader.shutdown()


# A module that imports fine but has no `app` attribute: loading it fails with
# `ImportFromStringError`, which makes the child exit with `STARTUP_FAILURE`.
APP_FAIL = 'not_the_app = 1\n'
# Touches a marker file when the import starts, then blocks for a while before
# failing the same way: the child stays in the starting phase, and the marker
# tells the test when the rewrite below can no longer reach this child.
APP_SLOW_FAIL = '''\
import time
from pathlib import Path

Path({marker!r}).touch()
time.sleep(5)
not_the_app = 1
'''
APP_OK = '''\
import os
import threading
import time
from pathlib import Path

_FLAG = Path({flag!r})


def _exit_when_flagged() -> None:
    while not _FLAG.exists():
        time.sleep(0.05)
    os._exit(3)  # the same exit code as a config load failure


threading.Thread(target=_exit_when_flagged, daemon=True).start()


async def app(scope, receive, send):
    pass
'''


def test_reload_startup_status_with_real_children(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end: the reloader reports each child generation's startup result.

    First a config failure, then a slow second startup interrupted by another
    file change, then a healthy third child. The second child's failure
    notification is only inspected after the third child is ready, and finally
    the ready child exits with the config-failure exit code.
    """
    monkeypatch.syspath_prepend(str(tmp_path))
    # Keep each child generation from reading a stale bytecode cache.
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    flag = tmp_path / "exit.flag"
    marker = tmp_path / "import_started.flag"
    app_file = tmp_path / "reload_status_app.py"
    app_file.write_text(APP_FAIL)

    config = Config(app="reload_status_app:app", reload=True, reload_dirs=[str(tmp_path)])
    config.reload_delay = 0.05
    server = Server(config)
    reloader = StatReload(config, target=server.run, sockets=[])

    reloader.startup()
    try:
        # The config is broken: the first child dies before it is ready.
        wait_for_status(reloader, StartupStatus.STARTUP_FAILED)
        gen1 = reloader.process
        assert gen1 is not None
        assert gen1.exitcode == STARTUP_FAILURE
        assert not gen1.was_ready

        # A file change spawns a second child; the config is still broken and
        # slow to fail, so the child stays in the starting phase.
        assert not next(reloader)  # baseline scan
        sleep(0.1)
        app_file.write_text(APP_SLOW_FAIL.format(marker=str(marker)))
        assert next(reloader)
        reloader.restart()
        gen2 = reloader.process
        assert gen2 is not None
        assert reloader.startup_status is StartupStatus.STARTING
        # Wait until the second child has started importing the (still broken)
        # app, so the rewrite below cannot reach it anymore.
        wait_for(lambda: marker.exists())

        # Another change while the second child is starting spawns a third
        # child, this time with a fixed config.
        assert not next(reloader)  # baseline scan after the restart
        sleep(0.1)
        app_file.write_text(APP_OK.format(flag=str(flag)))
        assert next(reloader)
        reloader.restart()
        gen3 = reloader.process
        assert gen3 is not None
        wait_for_status(reloader, StartupStatus.READY)

        # The second child's failure notification is only delivered now: it is
        # stale and must not pollute the third child's result.
        assert gen2.exitcode is not None
        assert not gen2.was_ready
        assert reloader.process is gen3
        assert reloader.startup_status is StartupStatus.READY

        # The ready child exits with the same exit code as a config failure;
        # the phase differs, so the reported status differs.
        flag.touch()
        wait_for(lambda: gen3.exitcode is not None)
        assert gen3.exitcode == STARTUP_FAILURE
        assert reloader.startup_status is StartupStatus.EXITED
    finally:
        reloader.should_exit.set()
        process = reloader.process
        if process is not None:
            if process.exitcode is None:  # pragma: no cover
                process.kill()
            process.join()
