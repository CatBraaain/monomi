import io
import os
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest

from stealthweb.browser import xvfb as xvfb_module
from stealthweb.browser.xvfb import (
    XvfbError,
    XvfbProcess,
    is_pid_alive,
    is_xvfb_available,
    list_used_x11_displays,
    pick_free_display,
    start_xvfb,
    stop_pid,
    stop_xvfb,
)


class FakePopen:
    def __init__(
        self,
        *,
        pid: int = 4200,
        poll_results: list[int | None] | None = None,
        exit_on_terminate: bool = True,
        exit_on_kill: bool = True,
        on_poll: Any = None,
    ) -> None:
        self.pid = pid
        self._poll_results = list(poll_results) if poll_results is not None else []
        self._exit_on_terminate = exit_on_terminate
        self._exit_on_kill = exit_on_kill
        self._on_poll = on_poll
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False
        self.poll_count = 0

    def poll(self) -> int | None:
        self.poll_count += 1
        if self._on_poll is not None:
            self._on_poll(self.poll_count)
        if self.returncode is not None:
            return self.returncode
        if self._poll_results:
            result = self._poll_results.pop(0)
            if result is not None:
                self.returncode = result
            return result
        return None

    def terminate(self) -> None:
        self.terminated = True
        if self._exit_on_terminate:
            self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        if self._exit_on_kill:
            self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is not None:
            return self.returncode
        raise subprocess.TimeoutExpired(cmd=["Xvfb"], timeout=timeout or 0)


def _setup_fake_x11_fs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[Path, Path, Path]:
    tmp_dir = tmp_path / "tmp"
    socket_dir = tmp_dir / ".X11-unix"
    proc_net_unix = tmp_path / "proc_net_unix"
    tmp_dir.mkdir()
    socket_dir.mkdir()
    proc_net_unix.write_text(
        "Num       RefCount Protocol Flags    Type St Inode Path\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(xvfb_module, "_TMP_DIR", tmp_dir)
    monkeypatch.setattr(xvfb_module, "_X11_SOCKET_DIR", socket_dir)
    monkeypatch.setattr(xvfb_module, "_PROC_NET_UNIX_PATH", proc_net_unix)
    monkeypatch.setattr(xvfb_module, "_POLL_INTERVAL_SEC", 0.001)
    return tmp_dir, socket_dir, proc_net_unix


@pytest.fixture
def listen_x11(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Generator[Callable[[int, bool], None]]:
    if sys.platform != "linux":
        pytest.skip("Xvfb uses Linux Unix socket credentials")
    _setup_fake_x11_fs(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    socket_dir = Path(uuid4().hex)
    socket_dir.mkdir()
    monkeypatch.setattr(xvfb_module, "_X11_SOCKET_DIR", socket_dir)
    monkeypatch.setattr(xvfb_module, "_RESERVATION_PREFIX", f"\0{socket_dir}-")
    monkeypatch.setattr(xvfb_module.shutil, "which", lambda name: "/usr/bin/Xvfb")

    with ExitStack() as listeners:

        def listen(display: int, abstract: bool) -> None:
            listener = listeners.enter_context(socket.socket(socket.AF_UNIX))
            path = str(socket_dir / f"X{display}")
            listener.bind(f"\0{path}" if abstract else path)
            listener.listen()

        yield listen


def test_is_xvfb_available_returns_true_on_linux_with_xvfb_on_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(xvfb_module.sys, "platform", "linux")
    monkeypatch.setattr(xvfb_module.shutil, "which", lambda name: "/usr/bin/Xvfb")

    assert is_xvfb_available() is True


def test_is_xvfb_available_returns_false_on_linux_without_xvfb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(xvfb_module.sys, "platform", "linux")
    monkeypatch.setattr(xvfb_module.shutil, "which", lambda name: None)

    assert is_xvfb_available() is False


@pytest.mark.parametrize("platform_name", ["darwin", "win32"])
def test_is_xvfb_available_returns_false_on_non_linux(
    monkeypatch: pytest.MonkeyPatch,
    platform_name: str,
) -> None:
    monkeypatch.setattr(xvfb_module.sys, "platform", platform_name)
    monkeypatch.setattr(xvfb_module.shutil, "which", lambda name: "/usr/bin/Xvfb")

    assert is_xvfb_available() is False


def test_list_used_x11_displays_combines_lock_socket_and_abstract_sources(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tmp_dir, socket_dir, proc_net_unix = _setup_fake_x11_fs(monkeypatch, tmp_path)
    (tmp_dir / ".X10-lock").write_text("1234\n", encoding="utf-8")
    (tmp_dir / ".Xinvalid-lock").write_text("1234\n", encoding="utf-8")
    (tmp_dir / ".X-lock").write_text("1234\n", encoding="utf-8")
    (socket_dir / "X0").write_text("", encoding="utf-8")
    (socket_dir / "Xfoo").write_text("", encoding="utf-8")
    proc_net_unix.write_text(
        "Num       RefCount Protocol Flags    Type St Inode Path\n"
        "0000000000000000: 00000002 00000000 00010000 0001 01 1146408 @/tmp/.X11-unix/X99\n"
        "0000000000000000: 00000002 00000000 00010000 0001 01 1146409 /tmp/.X11-unix/X42\n"
        "0000000000000000: 00000002 00000000 00010000 0001 01 1146410 @/tmp/.X11-unix/Xbad\n"
        "0000000000000000: 00000003 00000000 00000000 0001 03 19678\n",
        encoding="utf-8",
    )

    used_displays = list_used_x11_displays()

    assert used_displays == {0, 10, 42, 99}


def test_list_used_x11_displays_returns_empty_when_sources_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(xvfb_module, "_TMP_DIR", tmp_path / "missing_tmp")
    monkeypatch.setattr(xvfb_module, "_X11_SOCKET_DIR", tmp_path / "missing_sock")
    monkeypatch.setattr(xvfb_module, "_PROC_NET_UNIX_PATH", tmp_path / "missing_proc")

    assert list_used_x11_displays() == set()


def test_pick_free_display_avoids_used_and_excluded_displays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(xvfb_module, "list_used_x11_displays", lambda: {65, 66})

    picked = pick_free_display(min_display=65, max_display=68, exclude={67})

    assert picked == 68


def test_pick_free_display_raises_when_range_is_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(xvfb_module, "list_used_x11_displays", lambda: {70, 71})

    with pytest.raises(XvfbError, match="No free X11 display"):
        pick_free_display(min_display=70, max_display=71)


def test_pick_free_display_raises_for_invalid_range() -> None:
    with pytest.raises(XvfbError, match="Invalid X11 display range"):
        pick_free_display(min_display=100, max_display=90)


def test_start_xvfb_raises_on_non_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xvfb_module.sys, "platform", "darwin")

    with pytest.raises(XvfbError, match="only supported on Linux"):
        start_xvfb()


def test_start_xvfb_raises_when_binary_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xvfb_module.sys, "platform", "linux")
    monkeypatch.setattr(xvfb_module.shutil, "which", lambda name: None)

    with pytest.raises(XvfbError, match="not found in PATH"):
        start_xvfb()


def test_start_xvfb_launches_and_detects_file_socket_readiness(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
) -> None:
    monkeypatch.setattr(xvfb_module, "pick_free_display", lambda exclude=None: 120)

    spawn_calls: list[dict[str, Any]] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        spawn_calls.append({"cmd": cmd, "kwargs": kwargs})

        def create_socket_on_second_poll(poll_count: int) -> None:
            if poll_count == 2:
                listen_x11(120, False)

        return FakePopen(pid=os.getpid(), on_poll=create_socket_on_second_poll)

    monkeypatch.setattr(xvfb_module.subprocess, "Popen", fake_popen)

    xvfb = start_xvfb(startup_timeout_sec=2.0)

    assert xvfb.display == ":120"
    assert xvfb.display_number == 120
    assert xvfb.pid == os.getpid()
    assert xvfb._log_handle is None
    assert spawn_calls[0]["cmd"] == [
        "/usr/bin/Xvfb",
        ":120",
        "-screen",
        "0",
        "1920x1080x24",
        "-nolisten",
        "tcp",
    ]
    assert spawn_calls[0]["kwargs"] == {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "start_new_session": False,
    }


def test_start_xvfb_detects_abstract_socket_readiness(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
) -> None:
    monkeypatch.setattr(xvfb_module, "pick_free_display", lambda exclude=None: 121)

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        def write_abstract_socket(poll_count: int) -> None:
            if poll_count == 2:
                listen_x11(121, True)

        return FakePopen(pid=os.getpid(), on_poll=write_abstract_socket)

    monkeypatch.setattr(xvfb_module.subprocess, "Popen", fake_popen)

    xvfb = start_xvfb(startup_timeout_sec=2.0)

    assert xvfb.display == ":121"
    assert xvfb.display_number == 121


def test_start_xvfb_retries_new_display_on_immediate_exit(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
) -> None:

    picked_sequence = iter([130, 131])
    observed_excludes: list[set[int]] = []

    def fake_pick(*, exclude: set[int] | None = None) -> int:
        observed_excludes.append(set(exclude or set()))
        return next(picked_sequence)

    monkeypatch.setattr(xvfb_module, "pick_free_display", fake_pick)

    attempt = 0

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            return FakePopen(pid=6001, poll_results=[1])
        listen_x11(131, False)
        return FakePopen(pid=os.getpid())

    monkeypatch.setattr(xvfb_module.subprocess, "Popen", fake_popen)

    xvfb = start_xvfb(startup_timeout_sec=2.0)

    assert xvfb.display == ":131"
    assert xvfb.pid == os.getpid()
    assert observed_excludes == [set(), {130}]


def test_simultaneous_starts_reserve_distinct_displays_before_spawning(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
) -> None:
    first_choice = threading.Barrier(2, timeout=3)
    spawning = threading.Barrier(2, timeout=3)

    def choose(displays: list[int]) -> int:
        if displays[0] == 65:
            first_choice.wait()
        return displays[0]

    def spawn(cmd: list[str], **kwargs: Any) -> FakePopen:
        spawning.wait()
        listen_x11(int(cmd[1][1:]), False)
        return FakePopen(pid=os.getpid())

    monkeypatch.setattr(xvfb_module.random, "choice", choose)
    monkeypatch.setattr(xvfb_module.subprocess, "Popen", spawn)
    with ThreadPoolExecutor(max_workers=2) as pool:
        starts = [pool.submit(start_xvfb) for _ in range(2)]
        displays = {start.result().display_number for start in starts}

    assert displays == {65, 66}


@pytest.mark.parametrize("abstract", [False, True])
def test_foreign_socket_is_not_ready_even_while_the_child_is_alive(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
    abstract: bool,
) -> None:
    monkeypatch.setattr(xvfb_module.random, "choice", min)

    def spawn(cmd: list[str], **kwargs: Any) -> FakePopen:
        display = int(cmd[1][1:])
        listen_x11(display, abstract)
        if display == 65:
            return FakePopen(pid=os.getpid() + 1, poll_results=[None, None, 1])
        return FakePopen(pid=os.getpid())

    monkeypatch.setattr(xvfb_module.subprocess, "Popen", spawn)
    assert start_xvfb().display_number == 66


def test_start_xvfb_raises_after_exhausting_retries(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
) -> None:

    candidates = iter([140, 141, 142, 143, 144])
    monkeypatch.setattr(xvfb_module, "pick_free_display", lambda exclude=None: next(candidates))
    monkeypatch.setattr(
        xvfb_module.subprocess,
        "Popen",
        lambda cmd, **kwargs: FakePopen(pid=6100, poll_results=[1]),
    )

    with pytest.raises(XvfbError, match="Failed to start Xvfb after 5 attempt") as error:
        start_xvfb(startup_timeout_sec=2.0)
    assert error.value.__cause__ is None


def test_start_xvfb_deadline_before_attempt_preserves_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(xvfb_module.sys, "platform", "linux")
    monkeypatch.setattr(xvfb_module.shutil, "which", lambda name: "/usr/bin/Xvfb")
    times = iter([0.0, 2.0])
    monkeypatch.setattr(xvfb_module.time, "monotonic", lambda: next(times))
    with pytest.raises(XvfbError, match="Failed to start Xvfb") as error:
        start_xvfb(startup_timeout_sec=2.0)
    assert isinstance(error.value.__cause__, TimeoutError)


def test_start_xvfb_kills_process_and_raises_on_startup_timeout(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
) -> None:
    monkeypatch.setattr(xvfb_module, "pick_free_display", lambda exclude=None: 150)

    hung_process = FakePopen(pid=7001)
    monkeypatch.setattr(
        xvfb_module.subprocess,
        "Popen",
        lambda cmd, **kwargs: hung_process,
    )

    with pytest.raises(XvfbError, match="did not become ready") as error:
        start_xvfb(startup_timeout_sec=0.02)

    assert isinstance(error.value.__cause__, TimeoutError)
    assert hung_process.terminated is True


def test_xvfb_interrupt_during_readiness_stops_process_and_reports_failed_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
) -> None:
    stop = threading.Event()
    process = FakePopen(exit_on_terminate=False, exit_on_kill=False, on_poll=lambda _: stop.set())
    monkeypatch.setattr(xvfb_module.subprocess, "Popen", lambda *args, **kwargs: process)
    err = io.StringIO()
    with pytest.raises(XvfbError, match="interrupt"):
        start_xvfb(startup_timeout_sec=1, stop_event=stop, stderr=err)
    assert process.killed
    assert "Warning: Failed to stop Xvfb" in err.getvalue()


def test_xvfb_startup_failure_reports_failed_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    process = FakePopen(pid=12345, exit_on_terminate=False, exit_on_kill=False)
    monkeypatch.setattr(xvfb_module.subprocess, "Popen", lambda *args, **kwargs: process)
    with pytest.raises(XvfbError, match="did not become ready"):
        start_xvfb(startup_timeout_sec=0.02)

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Warning: Failed to stop Xvfb" in captured.err
    assert "12345" in captured.err


def test_start_xvfb_appends_to_log_file_and_tracks_handle(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(xvfb_module, "pick_free_display", lambda exclude=None: 160)

    log_file = tmp_path / "logs" / "xvfb.log"
    log_file.parent.mkdir(parents=True)
    log_file.write_bytes(b"existing-line\n")

    captured_kwargs: dict[str, Any] = {}

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        captured_kwargs.update(kwargs)
        kwargs["stderr"].write(b"xvfb-line\n")
        kwargs["stderr"].flush()
        listen_x11(160, False)
        return FakePopen(pid=os.getpid())

    monkeypatch.setattr(xvfb_module.subprocess, "Popen", fake_popen)

    xvfb = start_xvfb(log_file=log_file, startup_timeout_sec=2.0)

    assert xvfb._log_handle is not None
    assert captured_kwargs["stdout"] is xvfb._log_handle
    assert captured_kwargs["stderr"] is xvfb._log_handle

    stopped = stop_xvfb(xvfb)
    assert stopped is True
    assert xvfb._log_handle is None
    assert log_file.read_bytes() == b"existing-line\nxvfb-line\n"


def test_start_xvfb_passes_stderr_through_when_stderr_to_devnull_is_false(
    monkeypatch: pytest.MonkeyPatch,
    listen_x11: Callable[[int, bool], None],
) -> None:
    monkeypatch.setattr(xvfb_module, "pick_free_display", lambda exclude=None: 161)

    captured_kwargs: dict[str, Any] = {}

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        captured_kwargs.update(kwargs)
        listen_x11(161, False)
        return FakePopen(pid=os.getpid())

    monkeypatch.setattr(xvfb_module.subprocess, "Popen", fake_popen)

    start_xvfb(log_file=None, stderr_to_devnull=False, startup_timeout_sec=2.0)

    assert captured_kwargs["stdout"] == subprocess.DEVNULL
    assert captured_kwargs["stderr"] is None


def test_stop_xvfb_escalates_to_sigkill_and_removes_own_lock_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tmp_dir, _socket_dir, _proc_net_unix = _setup_fake_x11_fs(monkeypatch, tmp_path)
    lock_file = tmp_dir / ".X170-lock"
    lock_file.write_text("      8100\n", encoding="utf-8")

    fake_process = FakePopen(pid=8100, exit_on_terminate=False, exit_on_kill=True)
    log_handle = io.BytesIO()
    xvfb = XvfbProcess(
        display=":170",
        display_number=170,
        pid=8100,
        process=cast("subprocess.Popen[bytes]", fake_process),
        _log_handle=log_handle,
    )

    stopped = stop_xvfb(xvfb, term_timeout_sec=0.01, kill_timeout_sec=0.01)

    assert stopped is True
    assert fake_process.terminated is True
    assert fake_process.killed is True
    assert lock_file.exists() is False
    assert log_handle.closed is True
    assert xvfb._log_handle is None


def test_stop_xvfb_preserves_lock_file_owned_by_another_pid(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tmp_dir, _socket_dir, _proc_net_unix = _setup_fake_x11_fs(monkeypatch, tmp_path)
    lock_file = tmp_dir / ".X171-lock"
    lock_file.write_text("      9999\n", encoding="utf-8")

    fake_process = FakePopen(pid=8101)
    xvfb = XvfbProcess(
        display=":171",
        display_number=171,
        pid=8101,
        process=cast("subprocess.Popen[bytes]", fake_process),
    )

    stopped = stop_xvfb(xvfb)

    assert stopped is True
    assert lock_file.exists() is True


def test_stop_xvfb_returns_false_when_process_survives_sigkill(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _setup_fake_x11_fs(monkeypatch, tmp_path)
    fake_process = FakePopen(pid=8102, exit_on_terminate=False, exit_on_kill=False)
    log_handle = io.BytesIO()
    xvfb = XvfbProcess(
        display=":172",
        display_number=172,
        pid=8102,
        process=cast("subprocess.Popen[bytes]", fake_process),
        _log_handle=log_handle,
    )

    stopped = stop_xvfb(xvfb, term_timeout_sec=0.01, kill_timeout_sec=0.01)

    assert stopped is False
    assert fake_process.terminated is True
    assert fake_process.killed is True
    assert log_handle.closed is True


@pytest.mark.parametrize("invalid_pid", [0, -1, -999])
def test_is_pid_alive_returns_false_for_non_positive_pids(invalid_pid: int) -> None:
    assert is_pid_alive(invalid_pid) is False


def test_is_pid_alive_detects_linux_zombie_as_dead(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_dir = tmp_path / "proc"
    pid_dir = proc_dir / "12345"
    pid_dir.mkdir(parents=True)
    (pid_dir / "status").write_text("Name:\tXvfb\nState:\tZ (zombie)\n", encoding="utf-8")

    monkeypatch.setattr(xvfb_module.sys, "platform", "linux")
    monkeypatch.setattr(xvfb_module, "_PROC_DIR", proc_dir)
    monkeypatch.setattr(os, "kill", lambda pid, sig: None)

    assert is_pid_alive(12345) is False


def test_is_pid_alive_returns_true_for_running_linux_process(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_dir = tmp_path / "proc"
    pid_dir = proc_dir / "12346"
    pid_dir.mkdir(parents=True)
    (pid_dir / "status").write_text("Name:\tXvfb\nState:\tS (sleeping)\n", encoding="utf-8")

    monkeypatch.setattr(xvfb_module.sys, "platform", "linux")
    monkeypatch.setattr(xvfb_module, "_PROC_DIR", proc_dir)
    monkeypatch.setattr(os, "kill", lambda pid, sig: None)

    assert is_pid_alive(12346) is True


def test_is_pid_alive_returns_false_on_process_lookup_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(xvfb_module.sys, "platform", "linux")

    def raise_lookup(_pid: int, _sig: int) -> None:
        raise ProcessLookupError()

    monkeypatch.setattr(os, "kill", raise_lookup)

    assert is_pid_alive(999999) is False


def test_is_pid_alive_returns_true_on_permission_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(xvfb_module.sys, "platform", "linux")
    monkeypatch.setattr(xvfb_module, "_PROC_DIR", tmp_path / "missing_proc")

    def raise_permission(_pid: int, _sig: int) -> None:
        raise PermissionError()

    monkeypatch.setattr(os, "kill", raise_permission)

    assert is_pid_alive(1) is True


def test_stop_pid_returns_true_immediately_when_already_dead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(xvfb_module, "is_pid_alive", lambda pid: False)
    sent_signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent_signals.append((pid, sig)))

    assert stop_pid(54321) is True
    assert sent_signals == []


def test_stop_pid_sends_sigterm_and_waits_for_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(xvfb_module, "_POLL_INTERVAL_SEC", 0.001)
    alive_states = iter([True, True, False])
    monkeypatch.setattr(xvfb_module, "is_pid_alive", lambda pid: next(alive_states, False))

    sent_signals: list[int] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent_signals.append(sig))

    stopped = stop_pid(54322, term_timeout_sec=1.0, kill_timeout_sec=0.5)

    assert stopped is True
    assert sent_signals == [signal.SIGTERM]


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL is POSIX-only")
def test_stop_pid_escalates_to_sigkill_when_sigterm_times_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sigkill = getattr(signal, "SIGKILL", None)
    assert sigkill is not None
    monkeypatch.setattr(xvfb_module, "_POLL_INTERVAL_SEC", 0.001)
    sent_signals: list[int] = []
    is_alive = True

    def fake_kill(_pid: int, sig: int) -> None:
        nonlocal is_alive
        sent_signals.append(sig)
        if sig == sigkill:
            is_alive = False

    monkeypatch.setattr(os, "kill", fake_kill)
    monkeypatch.setattr(xvfb_module, "is_pid_alive", lambda pid: is_alive)

    stopped = stop_pid(54323, term_timeout_sec=0.01, kill_timeout_sec=0.5)

    assert stopped is True
    assert sent_signals == [signal.SIGTERM, sigkill]


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL is POSIX-only")
def test_stop_pid_returns_false_when_process_survives_sigkill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sigkill = getattr(signal, "SIGKILL", None)
    assert sigkill is not None
    monkeypatch.setattr(xvfb_module, "_POLL_INTERVAL_SEC", 0.001)
    sent_signals: list[int] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent_signals.append(sig))
    monkeypatch.setattr(xvfb_module, "is_pid_alive", lambda pid: True)

    stopped = stop_pid(54324, term_timeout_sec=0.01, kill_timeout_sec=0.01)

    assert stopped is False
    assert sent_signals == [signal.SIGTERM, sigkill]
