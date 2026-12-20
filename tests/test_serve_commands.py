import asyncio
import io
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

import pytest

from stealthweb import x11vnc as x11vnc_module
from stealthweb.args import ServeCommand
from stealthweb.browser.xvfb import XvfbProcess
from stealthweb.serve import commands as commands_module
from stealthweb.serve import playwright_node as node_module
from stealthweb.serve import server as server_module
from stealthweb.serve import slots as slots_module
from stealthweb.serve import state as state_module
from stealthweb.serve.commands import (
    browser_slot,
    dispatch_serve,
    ensure_server,
    ensure_server_async,
    run_serve_restart,
    run_serve_start,
    run_serve_stop,
)
from stealthweb.serve.playwright_node import (
    PlaywrightCoreNotFoundError,
    PlaywrightLaunchTimeoutError,
    PortInUseError,
)
from stealthweb.serve.server import (
    SERVE_LAUNCH_ID_ENV,
    SERVE_LOG_FILE_ENV,
    SERVE_STARTUP_ERROR_FILE_ENV,
    StartupFiles,
    check_port_available,
    run_serve,
)
from stealthweb.serve.state import (
    ProcessSnapshot,
    ServeState,
    ServeStateError,
    read_serve_state,
    write_serve_state,
)

PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE = "Could not load playwright-core bundled with Python Playwright."


class FakeServerHandle:
    def __init__(
        self,
        *,
        pid: int = 2002,
        browser_pid: int | None = 3003,
        ws_endpoint: str = "ws://127.0.0.1:9379/camoufox",
        wait_outcome: Literal["stopped", "closed"] = "stopped",
        on_wait: Callable[[threading.Event], Literal["stopped", "closed"]] | None = None,
        on_close: Callable[[], None] | None = None,
        close_result: tuple[bool, str | None] = (True, None),
    ) -> None:
        self.pid = pid
        self.browser_pid = browser_pid
        self.ws_endpoint = ws_endpoint
        self._wait_outcome = wait_outcome
        self._on_wait = on_wait
        self._on_close = on_close
        self._close_result = close_result
        self.closed_called = False
        self._running = True

    def is_running(self) -> bool:
        return self._running

    def wait_for_close_or_stop(self, stop_event: threading.Event) -> Literal["stopped", "closed"]:
        if self._on_wait is not None:
            return self._on_wait(stop_event)
        return self._wait_outcome

    def close(self) -> tuple[bool, str | None]:
        self.closed_called = True
        self._running = False
        if self._on_close is not None:
            self._on_close()
        return self._close_result


class FakeBackgroundPopen:
    def __init__(
        self,
        *,
        pid: int = 5050,
        poll_results: list[int | None] | None = None,
        on_poll: Callable[[int], None] | None = None,
        exit_on_terminate: bool = True,
        exit_on_kill: bool = True,
    ) -> None:
        self.pid = pid
        self._poll_results = list(poll_results) if poll_results is not None else []
        self._on_poll = on_poll
        self._exit_on_terminate = exit_on_terminate
        self._exit_on_kill = exit_on_kill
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
        raise subprocess.TimeoutExpired(cmd=["python"], timeout=timeout or 0)


def _configure_serve_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[Path, Path]:
    state_dir = tmp_path / "state"
    monkeypatch.setattr(
        server_module,
        "get_serve_state_path",
        lambda port: state_dir / f"serve-{port}.json",
    )
    monkeypatch.setattr(
        server_module,
        "get_serve_log_path",
        lambda port: state_dir / f"serve-{port}.log",
    )
    monkeypatch.setattr(
        commands_module,
        "get_serve_state_path",
        lambda port: state_dir / f"serve-{port}.json",
    )
    monkeypatch.setattr(
        commands_module,
        "get_serve_log_path",
        lambda port: state_dir / f"serve-{port}.log",
    )
    monkeypatch.setattr(x11vnc_module, "stop_x11vnc_sharing", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(commands_module, "SERVE_POLL_INTERVAL_SEC", 0.005)
    return state_dir / "serve-9379.json", state_dir / "serve-9379.log"


def _fake_xvfb(pid: int = 4004, display: str = ":95") -> XvfbProcess:
    fake_proc = cast("subprocess.Popen[bytes]", FakeBackgroundPopen(pid=pid))
    return XvfbProcess(display=display, display_number=95, pid=pid, process=fake_proc)


def _patch_foreground_happy_deps(
    monkeypatch: pytest.MonkeyPatch,
    *,
    use_xvfb: bool = True,
    handle: FakeServerHandle | None = None,
    xvfb: XvfbProcess | None = None,
    xvfb_stop_result: bool = True,
    launch_calls: list[dict[str, Any]] | None = None,
    xvfb_calls: list[dict[str, Any]] | None = None,
) -> tuple[FakeServerHandle, XvfbProcess]:
    chosen_handle = handle if handle is not None else FakeServerHandle()
    chosen_xvfb = xvfb if xvfb is not None else _fake_xvfb()

    monkeypatch.setattr(
        server_module,
        "resolve_playwright_core",
        lambda: Path("/fake/playwright-core/index.js"),
    )
    monkeypatch.setattr(server_module, "resolve_node_executable", lambda: "/usr/bin/node")
    monkeypatch.setattr(server_module, "check_port_available", lambda _port: None)
    monkeypatch.setattr(
        server_module, "ensure_camoufox_installed", lambda **kw: "/fake/camoufox-bin"
    )
    monkeypatch.setattr(
        server_module,
        "resolve_display_mode",
        lambda *, force_headed=False: (not use_xvfb, use_xvfb),
    )

    def fake_start_xvfb(**kwargs: Any) -> XvfbProcess:
        if xvfb_calls is not None:
            xvfb_calls.append(kwargs)
        return chosen_xvfb

    monkeypatch.setattr(server_module, "start_xvfb", fake_start_xvfb)
    monkeypatch.setattr(server_module, "stop_xvfb", lambda _xvfb: xvfb_stop_result)
    monkeypatch.setattr(
        server_module,
        "build_launch_options",
        lambda **kwargs: {"headless": kwargs["headless"], "camelCase": kwargs["camel_case"]},
    )

    def fake_launch(**kwargs: Any) -> FakeServerHandle:
        if launch_calls is not None:
            launch_calls.append(kwargs)
        return chosen_handle

    monkeypatch.setattr(server_module, "launch_playwright_server", fake_launch)
    monkeypatch.setattr(server_module, "cleanup_recorded_processes", lambda _pids: [])
    monkeypatch.setattr(server_module, "process_start_time", lambda pid: f"boot:{pid}")
    monkeypatch.setattr(
        server_module,
        "inspect_process",
        lambda pid: ProcessSnapshot(
            command_line="python -m stealthweb.serve.server --port 9379",
            started_at="638000000000000100",
        ),
    )
    return chosen_handle, chosen_xvfb


async def test_slots_are_shared_across_processes_and_released_on_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    script = f"""
import asyncio, os, sys
from contextlib import AsyncExitStack
from pathlib import Path
from stealthweb.serve import browser_slot, commands
commands.get_serve_state_path = lambda port: Path({str(state_path)!r})

async def hold_slots():
    async with AsyncExitStack() as stack:
        for _ in range(4):
            await stack.enter_async_context(browser_slot())
        print("ready", flush=True)
        sys.stdin.read(1)
        os._exit(0)

asyncio.run(hold_slots())
"""
    holder = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
    )
    assert holder.stdout is not None and holder.stdin is not None
    try:
        ready = await asyncio.wait_for(holder.stdout.readline(), timeout=5)
        assert ready.strip() == b"ready"
        async with AsyncExitStack() as stack:
            fifth = asyncio.create_task(stack.enter_async_context(browser_slot()))
            await asyncio.sleep(0)
            assert not fifth.done()
            fifth.cancel()
            with pytest.raises(asyncio.CancelledError):
                await fifth
            async with asyncio.timeout(2):
                async with browser_slot(port=9380):
                    pass
            holder.stdin.close()
            async with asyncio.timeout(5):
                assert await holder.wait() == 0
                for _ in range(4):
                    await stack.enter_async_context(browser_slot())
    finally:
        if holder.returncode is None:
            holder.kill()
            await holder.wait()


async def test_foreground_shutdown_waits_for_clients_and_blocks_new_use_during_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    waiting, closing, finish = threading.Event(), threading.Event(), threading.Event()

    def on_close() -> None:
        closing.set()
        assert finish.wait(timeout=5)

    handle = FakeServerHandle(on_close=on_close)
    _patch_foreground_happy_deps(monkeypatch, handle=handle)
    monkeypatch.setattr(server_module, "managed_signals", lambda **kwargs: nullcontext())
    monkeypatch.setattr(slots_module, "time", SimpleNamespace(sleep=lambda _: waiting.set()))
    async with browser_slot():
        server = asyncio.create_task(asyncio.to_thread(run_serve))
        assert await asyncio.to_thread(waiting.wait, 5)
        assert not closing.is_set() and state_path.exists()
    try:
        assert await asyncio.to_thread(closing.wait, 5)
        async with AsyncExitStack() as stack:
            arrival = asyncio.create_task(stack.enter_async_context(browser_slot()))
            await asyncio.sleep(0)
            assert not arrival.done()
            finish.set()
            await asyncio.wait_for(arrival, timeout=5)
            assert not state_path.exists()
    finally:
        finish.set()
    assert await server == 0


async def test_crashed_browser_does_not_wait_for_client_reconnection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    _patch_foreground_happy_deps(monkeypatch, handle=FakeServerHandle(wait_outcome="closed"))
    monkeypatch.setattr(slots_module, "time", SimpleNamespace(sleep=lambda _: pytest.fail("wait")))
    async with browser_slot():
        assert run_serve() == 1


def test_run_serve_foreground_starts_with_xvfb_prints_endpoint_and_cleans_up_on_signal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    monkeypatch.delenv(SERVE_LOG_FILE_ENV, raising=False)
    monkeypatch.delenv(SERVE_STARTUP_ERROR_FILE_ENV, raising=False)

    launch_calls: list[dict[str, Any]] = []
    xvfb_calls: list[dict[str, Any]] = []
    observed_state_while_running: list[ServeState | None] = []

    def wait_and_capture(stop_event: threading.Event) -> Literal["stopped", "closed"]:
        observed_state_while_running.append(read_serve_state(9379, state_path))
        stop_event.set()
        return "stopped"

    handle = FakeServerHandle(on_wait=wait_and_capture)
    _patch_foreground_happy_deps(
        monkeypatch,
        use_xvfb=True,
        handle=handle,
        launch_calls=launch_calls,
        xvfb_calls=xvfb_calls,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert out_stream.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
    assert err_stream.getvalue() == ""
    assert handle.closed_called is True
    assert state_path.exists() is False
    assert log_path.exists() is False
    assert xvfb_calls[0]["log_file"] is None
    assert xvfb_calls[0]["stderr_to_devnull"] is False
    assert xvfb_calls[0]["start_new_session"] is True
    assert launch_calls[0]["log_file"] is None
    assert launch_calls[0]["start_new_session"] is True

    running_state = observed_state_while_running[0]
    assert running_state is not None
    assert running_state.pid == os.getpid()
    assert running_state.playwright_server_pid == 2002
    assert running_state.browser_pid == 3003
    assert running_state.xvfb_pid == 4004
    assert running_state.ws_endpoint == "ws://127.0.0.1:9379/camoufox"


def test_run_serve_stops_screen_sharing_before_xvfb_on_exit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    _, xvfb = _patch_foreground_happy_deps(monkeypatch, use_xvfb=True)
    shutdown_order: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        x11vnc_module,
        "stop_x11vnc_sharing",
        lambda screen, started_at, *, log_path: (
            shutdown_order.append(("x11vnc", screen is xvfb, started_at, log_path)) or True
        ),
    )
    monkeypatch.setattr(
        server_module,
        "stop_xvfb",
        lambda stopped_xvfb: shutdown_order.append(("Xvfb", stopped_xvfb is xvfb)) or True,
    )

    err_stream = io.StringIO()
    assert run_serve(port=9379, stdout=io.StringIO(), stderr=err_stream) == 0

    assert err_stream.getvalue() == ""
    assert shutdown_order == [("x11vnc", True, "boot:4004", log_path), ("Xvfb", True)]
    assert state_path.exists() is False


def test_run_serve_warns_but_removes_state_when_x11vnc_exit_is_unconfirmed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=True)
    monkeypatch.setattr(x11vnc_module, "stop_x11vnc_sharing", lambda *_args, **_kwargs: False)

    err_stream = io.StringIO()
    assert run_serve(port=9379, stdout=io.StringIO(), stderr=err_stream) == 0

    assert err_stream.getvalue() == "Warning: Could not confirm x11vnc exit on display :95.\n"
    assert state_path.exists() is False


@pytest.mark.parametrize("resource", ["Xvfb", "Playwright server"])
def test_serve_waits_for_interrupted_spawn_and_warns_if_stop_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, resource: str
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    _, xvfb = _patch_foreground_happy_deps(monkeypatch, use_xvfb=resource == "Xvfb")
    node = FakeBackgroundPopen(exit_on_terminate=False, exit_on_kill=False)
    stopped = threading.Event()
    release = threading.Event()
    timer = threading.Timer(0.3, release.set)

    def spawn(*args, **kwargs):
        signal.raise_signal(signal.SIGTERM)
        timer.start()
        assert release.wait(2)
        return xvfb if resource == "Xvfb" else node

    def stop_display(display):
        assert display is xvfb
        stopped.set()
        return False

    monkeypatch.setattr(server_module, "start_xvfb", spawn)
    monkeypatch.setattr(server_module, "stop_xvfb", stop_display)
    monkeypatch.setattr(
        server_module, "launch_playwright_server", node_module.launch_playwright_server
    )
    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(node, "stdin", None, raising=False)
    out, err = io.StringIO(), io.StringIO()
    try:
        assert run_serve(stdout=out, stderr=err) == 0
        assert stopped.is_set() if resource == "Xvfb" else node.killed
        assert out.getvalue() == ""
        assert "Warning:" in err.getvalue()
        assert resource in err.getvalue()
        assert "browser" not in err.getvalue()
    finally:
        release.set()
        timer.cancel()


def test_run_serve_reports_a_keyboard_interrupt_before_launch_as_one_error_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)
    monkeypatch.delenv(SERVE_LOG_FILE_ENV, raising=False)
    monkeypatch.delenv(SERVE_STARTUP_ERROR_FILE_ENV, raising=False)
    handle, _xvfb = _patch_foreground_happy_deps(monkeypatch)

    def interrupt_before_launch(_port: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(server_module, "check_port_available", interrupt_before_launch)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue().endswith("\n")
    assert len(err_stream.getvalue().splitlines()) == 1
    assert handle.closed_called is False
    assert state_path.exists() is False


def test_run_serve_foreground_omits_xvfb_when_headless(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)
    xvfb_calls: list[dict[str, Any]] = []
    captured_states: list[ServeState | None] = []

    def wait_and_capture(_stop_event: threading.Event) -> Literal["stopped", "closed"]:
        captured_states.append(read_serve_state(9379, state_path))
        return "stopped"

    _patch_foreground_happy_deps(
        monkeypatch,
        use_xvfb=False,
        handle=FakeServerHandle(on_wait=wait_and_capture),
        xvfb_calls=xvfb_calls,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert xvfb_calls == []
    assert captured_states[0] is not None
    assert captured_states[0].xvfb_pid is None


def test_foreground_ignores_internal_log_file_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    target_log = tmp_path / "bg.log"
    monkeypatch.setenv(SERVE_LOG_FILE_ENV, str(target_log))

    launch_calls: list[dict[str, Any]] = []
    xvfb_calls: list[dict[str, Any]] = []
    _patch_foreground_happy_deps(
        monkeypatch,
        use_xvfb=True,
        launch_calls=launch_calls,
        xvfb_calls=xvfb_calls,
    )

    exit_code = run_serve(port=9379, stdout=io.StringIO(), stderr=io.StringIO())

    assert exit_code == 0
    assert xvfb_calls[0]["log_file"] is None
    assert launch_calls[0]["log_file"] is None
    assert not target_log.exists()


def test_run_serve_returns_error_when_playwright_core_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    startup_err_file = tmp_path / "startup.error"
    monkeypatch.setenv(SERVE_STARTUP_ERROR_FILE_ENV, str(startup_err_file))

    def fail_resolve() -> Path:
        raise PlaywrightCoreNotFoundError(PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE)

    monkeypatch.setattr(server_module, "resolve_playwright_core", fail_resolve)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == f"{PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE}\n"
    assert not startup_err_file.exists()


def test_run_serve_returns_error_when_port_is_in_use(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(
        server_module,
        "resolve_playwright_core",
        lambda: Path("/fake/index.js"),
    )
    monkeypatch.setattr(server_module, "resolve_node_executable", lambda: "/usr/bin/node")

    def fail_port(port: int) -> None:
        raise PortInUseError(f"Port {port} is already in use. Use --port to choose another port.")

    monkeypatch.setattr(server_module, "check_port_available", fail_port)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve(port=9410, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == (
        "Port 9410 is already in use. Use --port to choose another port.\n"
    )


def test_run_serve_stops_xvfb_and_errors_on_launch_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=True)
    stopped_xvfb: list[int] = []
    monkeypatch.setattr(
        server_module,
        "stop_xvfb",
        lambda xvfb: (stopped_xvfb.append(xvfb.pid), True)[1],
    )

    def fail_timeout(**_kwargs: Any) -> Any:
        raise PlaywrightLaunchTimeoutError("Browser launch timed out after 60s.")

    monkeypatch.setattr(server_module, "launch_playwright_server", fail_timeout)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert len(err_stream.getvalue().splitlines()) == 1
    assert "timed out" in err_stream.getvalue()
    assert stopped_xvfb == [4004]


def test_run_serve_exits_with_code_1_and_does_not_restart_when_browser_crashes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)
    launch_calls: list[dict[str, Any]] = []
    handle = FakeServerHandle(wait_outcome="closed")
    _patch_foreground_happy_deps(
        monkeypatch,
        use_xvfb=True,
        handle=handle,
        launch_calls=launch_calls,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
    assert len(launch_calls) == 1
    assert err_stream.getvalue() == "Camoucat browser exited unexpectedly.\n"
    assert handle.closed_called is True
    assert state_path.exists() is False


def test_run_serve_preserves_state_file_and_warns_when_cleanup_cannot_confirm_stop(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)
    _patch_foreground_happy_deps(
        monkeypatch,
        use_xvfb=True,
        handle=FakeServerHandle(wait_outcome="stopped"),
        xvfb_stop_result=False,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert out_stream.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
    assert state_path.exists() is True
    assert "Warning:" in err_stream.getvalue()
    assert "Xvfb" in err_stream.getvalue()


def test_cold_start_does_not_import_camoucat_in_parent(tmp_path: Path) -> None:
    script = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from stealthweb.serve.commands import run_serve_start

os.environ.pop("CAMOUFOX_EXECUTABLE_PATH", None)
with (
    patch("stealthweb.paths.get_state_dir", return_value=Path(sys.argv[1])),
    patch("stealthweb.serve.commands._spawn_background_server", side_effect=OSError("spawn")) as spawn,
):
    assert run_serve_start() == 1
    spawn.assert_called_once()
if "camoucat" in sys.modules:
    sys.exit("Unexpected import: camoucat")
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)], check=False, capture_output=True, text=True
    )
    assert completed.returncode == 0, completed.stderr


async def test_automatic_start_returns_endpoint_and_only_reports_install_progress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda *_: True)

    def spawn(*, startup_error_path: Path, **kwargs: Any) -> FakeBackgroundPopen:
        StartupFiles(startup_error_path).installing.touch()
        _write_sample_state(state_path)
        return FakeBackgroundPopen(pid=9000)

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    monkeypatch.setattr(commands_module, "is_same_process_alive", lambda *_: True)
    stderr = io.StringIO()
    async with AsyncExitStack() as stack:
        for _ in range(4):
            await stack.enter_async_context(browser_slot())
        endpoint = await ensure_server_async(stderr=stderr)
        assert endpoint == "ws://127.0.0.1:9379/camoufox"
        assert await ensure_server_async(stderr=stderr) == endpoint
        assert ensure_server(stderr=stderr) == endpoint
    assert capsys.readouterr() == ("", "")
    assert len(stderr.getvalue().splitlines()) == 1
    assert "several minutes" in stderr.getvalue() and "Log:" not in stderr.getvalue()


@pytest.mark.parametrize(("dead_pid", "state_removed"), [(9002, True), (9001, False)])
async def test_reconnect_waits_for_crashed_server_cleanup_before_starting_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dead_pid: int, state_removed: bool
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    state = ServeState(
        pid=9000,
        started_at="parent",
        ws_endpoint="ws://127.0.0.1:9379/camoufox",
        playwright_server_pid=9001,
        playwright_server_started_at="node",
        browser_pid=9002,
        browser_started_at="browser",
    )
    write_serve_state(state, 9379, state_path)
    cleanup_finished = False
    launches = []

    def is_alive(pid: int, started_at: str) -> bool:
        assert started_at == {9001: "node", 9002: "browser"}[pid]
        return pid != dead_pid

    def finish_cleanup(_seconds: float) -> None:
        nonlocal cleanup_finished
        cleanup_finished = True
        if state_removed:
            state_path.unlink()

    def spawn(**kwargs: Any) -> FakeBackgroundPopen:
        assert cleanup_finished and not state_path.exists()
        launches.append(kwargs["port"])
        _write_sample_state(state_path)
        return FakeBackgroundPopen(pid=9000)

    monkeypatch.setattr(
        commands_module, "time", SimpleNamespace(monotonic=time.monotonic, sleep=finish_cleanup)
    )
    monkeypatch.setattr(
        commands_module,
        "is_stealthweb_serve_process",
        lambda *_: state_removed or not cleanup_finished,
    )
    monkeypatch.setattr(commands_module, "is_same_process_alive", is_alive)
    monkeypatch.setattr(commands_module, "cleanup_recorded_processes", lambda _: [])
    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    async with browser_slot():
        assert await ensure_server_async() == state.ws_endpoint
    assert launches == [9379]


async def test_crash_cleanup_wait_is_bounded_and_does_not_change_explicit_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    state = _write_sample_state(state_path)
    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda *_: True)
    monkeypatch.setattr(commands_module, "is_same_process_alive", lambda *_: False)
    monkeypatch.setattr(commands_module, "_CRASH_CLEANUP_TIMEOUT_SEC", 0.01)
    with pytest.raises(TimeoutError, match="crashed server"):
        await ensure_server_async()
    assert read_serve_state(9379, state_path) == state
    out = io.StringIO()
    assert run_serve_start(stdout=out) == 0
    assert out.getvalue().strip() == state.ws_endpoint


async def test_cancelling_crash_cleanup_wait_releases_startup_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    state = _write_sample_state(state_path)
    waiting = threading.Event()

    def dead_child(*args: Any) -> bool:
        waiting.set()
        return False

    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda *_: True)
    monkeypatch.setattr(commands_module, "is_same_process_alive", dead_child)
    async with browser_slot():
        start = asyncio.create_task(ensure_server_async())
        assert await asyncio.to_thread(waiting.wait, 2)
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(start, timeout=1)
        with commands_module.open_startup_lock(state_path) as lock:
            assert commands_module.try_lock(lock)
        assert read_serve_state(9379, state_path) == state


async def test_cancelling_installation_probe_stops_child_and_releases_startup_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    probing = threading.Event()
    child = FakeBackgroundPopen(on_poll=lambda _: probing.set())

    def spawn(*, startup_error_path: Path, **kwargs: Any) -> FakeBackgroundPopen:
        StartupFiles(startup_error_path).checking.touch()
        return child

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    start = asyncio.create_task(ensure_server_async())
    assert await asyncio.to_thread(probing.wait, 5)
    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(start, timeout=2)
    assert child.terminated
    assert not list(state_path.parent.glob(".serve-startup-*"))
    with commands_module.open_startup_lock(state_path) as lock:
        assert commands_module.try_lock(lock)


async def test_cancelled_start_stops_its_child_before_releasing_startup_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    started, blocked = threading.Event(), threading.Event()
    child = FakeBackgroundPopen(on_poll=lambda _: started.set())

    def spawn(*, startup_error_path: Path, **kwargs: Any) -> FakeBackgroundPopen:
        StartupFiles(startup_error_path).installing.touch()
        return child

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    try_lock = commands_module.try_lock

    def observe_lock(handle: Any) -> bool:
        if try_lock(handle):
            return True
        blocked.set()
        return False

    monkeypatch.setattr(commands_module, "try_lock", observe_lock)

    async with browser_slot():
        start = asyncio.create_task(ensure_server_async())
        assert await asyncio.to_thread(started.wait, 5)
        follower = asyncio.create_task(ensure_server_async())
        assert await asyncio.to_thread(blocked.wait, 5)
        follower.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(follower, timeout=5)
        assert not child.terminated
        start.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(start, timeout=5)
        assert child.terminated
        with commands_module.open_startup_lock(state_path) as lock:
            assert commands_module.try_lock(lock)


async def test_aborted_launch_does_not_wait_for_slots_held_by_its_own_start_and_followers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(server_module, "managed_signals", lambda **kwargs: nullcontext())
    monkeypatch.setattr(slots_module, "time", SimpleNamespace(sleep=lambda _: pytest.fail("wait")))
    started, terminate = threading.Event(), threading.Event()

    def wait_for_termination(_stop: threading.Event) -> Literal["stopped"]:
        started.set()
        assert terminate.wait(timeout=5)
        return "stopped"

    handle = FakeServerHandle(on_wait=wait_for_termination)
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=False, handle=handle)
    with ThreadPoolExecutor(max_workers=1) as executor:

        def spawn(*, startup_error_path: Path, **kwargs: Any) -> FakeBackgroundPopen:
            monkeypatch.setenv(SERVE_STARTUP_ERROR_FILE_ENV, str(startup_error_path))
            server = executor.submit(run_serve, log_file=log_path, stdout=io.StringIO())

            class Child(FakeBackgroundPopen):
                def terminate(self) -> None:
                    terminate.set()
                    assert server.result(timeout=5) == 0
                    super().terminate()

            return Child(pid=os.getpid() + 1)

        monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
        async with browser_slot(), browser_slot():
            start = asyncio.create_task(ensure_server_async())
            assert await asyncio.to_thread(started.wait, 5)
            start.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(start, timeout=5)
            assert handle.closed_called and not state_path.exists()


@pytest.mark.parametrize("first_succeeds", [True, False])
def test_concurrent_start_checks_state_after_first_start_finishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, first_succeeds: bool
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(commands_module, "managed_signals", lambda **kwargs: nullcontext())
    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda *_: True)
    polling, waiting = threading.Event(), threading.Event()
    children: list[FakeBackgroundPopen] = []

    def publish_on_poll(count: int) -> None:
        if count == 1:
            polling.set()
            assert waiting.wait(timeout=5)
            if first_succeeds:
                _write_sample_state(state_path)

    def spawn(**kwargs: Any) -> FakeBackgroundPopen:
        if not children:
            child = FakeBackgroundPopen(
                pid=9000, on_poll=publish_on_poll, poll_results=[] if first_succeeds else [1]
            )
        else:
            assert waiting.is_set(), "Second start spawned before the first one finished"
            _write_sample_state(state_path)
            child = FakeBackgroundPopen(pid=9000)
        children.append(child)
        return child

    sleep = time.sleep

    def notify_wait(seconds: float) -> None:
        waiting.set()
        sleep(seconds)

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    monkeypatch.setattr(commands_module.time, "sleep", notify_wait)
    out, err = io.StringIO(), io.StringIO()
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(run_serve_start, stdout=io.StringIO(), stderr=io.StringIO())
        try:
            assert polling.wait(timeout=5)
            assert run_serve_start(stdout=out, stderr=err) == 0
        finally:
            waiting.set()
        assert first.result() == (0 if first_succeeds else 1)

    assert len(children) == (1 if first_succeeds else 2)
    assert out.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
    assert err.getvalue() == f"Log: {log_path}\n"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux PID namespaces")
@pytest.mark.parametrize(
    "action", ["start", "sync", "async", "stop", "restart", "rebound", "copy", "other", "reused"]
)
def test_serve_checks_publisher_and_listener_across_pid_namespaces(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    proc = tmp_path / "proc"
    (proc / "self/ns").mkdir(parents=True)
    (proc / "self/ns/pid").touch()
    (proc / "net").symlink_to("/proc/net")
    (proc / "2002").mkdir()
    if action != "other":
        (proc / "2002/fd").symlink_to("/proc/self/fd")
    monkeypatch.setattr(state_module, "_PROC_DIR", proc)
    monkeypatch.setattr(state_module, "is_pid_alive", lambda pid: False)
    monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("signal"))

    def unexpected_spawn(*, port: int, **kwargs: Any) -> None:
        assert commands_module.get_serve_state_path(port).exists(), "deleted live server state"
        pytest.fail("started a second server")

    monkeypatch.setattr(commands_module, "_spawn_background_server", unexpected_spawn)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        endpoint = node_module.build_ws_endpoint(port)
        path = commands_module.get_serve_state_path(port)

        def use_server(stop_event: threading.Event) -> Literal["stopped"]:
            contents = path.read_bytes()
            if action == "reused":
                monkeypatch.setattr(state_module, "is_pid_alive", lambda pid: True)
                monkeypatch.setattr(
                    state_module,
                    "inspect_process",
                    lambda pid: ProcessSnapshot("other", started_at="boot:2"),
                )
            else:
                (proc / "self/ns/pid").rename(proc / "owner")
                (proc / "self/ns/pid").touch()
            out, err = io.StringIO(), io.StringIO()
            if action == "start":
                assert run_serve_start(port=port, stdout=out, stderr=err) == 0
                assert out.getvalue() == endpoint + "\n"
                assert err.getvalue() == f"Log: {commands_module.get_serve_log_path(port)}\n"
            elif action == "sync":
                assert ensure_server(port=port) == endpoint
            elif action == "async":
                assert asyncio.run(ensure_server_async(port=port)) == endpoint
            elif action in ("stop", "restart"):
                stop = run_serve_stop if action == "stop" else run_serve_restart
                assert stop(port=port, stderr=err) == 1
                assert (
                    err.getvalue()
                    == f"Could not confirm process exit: serve (pid {os.getpid()}).\n"
                )
            elif action == "rebound":
                listener.close()
                with socket.create_server(("127.0.0.1", port)):
                    assert run_serve_start(port=port, stdout=out, stderr=err) == 1
                    assert not out.getvalue()
            else:
                if action == "copy":
                    path.rename(tmp_path / "locked")
                    path.write_bytes(contents)
                assert run_serve_start(port=port, stdout=out, stderr=err) == 1
                assert not out.getvalue()
            assert path.read_bytes() == contents
            return "stopped"

        handle = FakeServerHandle(ws_endpoint=endpoint, on_wait=use_server)
        _patch_foreground_happy_deps(monkeypatch, handle=handle, use_xvfb=False)
        monkeypatch.setattr(
            server_module,
            "inspect_process",
            lambda pid: ProcessSnapshot(
                f"python -m stealthweb.serve.server --port {port}", started_at="boot:1"
            ),
        )
        assert run_serve(port=port) == 0


@pytest.fixture
def abandoned_server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[int, Path]:
    if sys.platform != "linux":
        pytest.skip("Linux PID namespaces")
    _configure_serve_paths(monkeypatch, tmp_path)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        path = commands_module.get_serve_state_path(port)
        state = ServeState(
            pid=10,
            playwright_server_pid=11,
            browser_pid=12,
            ws_endpoint=node_module.build_ws_endpoint(port),
            command_line=f"python -m stealthweb.serve.server --port {port}",
            pid_namespace="1234",
            listener_inode=str(os.fstat(listener.fileno()).st_ino),
        )
        write_serve_state(state, port, path)
    monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("signaled a foreign PID"))
    monkeypatch.setattr(
        commands_module, "cleanup_recorded_processes", lambda _: pytest.fail("foreign cleanup")
    )
    monkeypatch.setattr(
        commands_module, "_spawn_background_server", lambda **kw: pytest.fail("unexpected spawn")
    )
    return port, path


@pytest.mark.parametrize("start", [run_serve_start, run_serve_restart])
def test_start_replaces_abandoned_server_without_signaling_foreign_pids(
    monkeypatch: pytest.MonkeyPatch, abandoned_server: tuple[int, Path], start: Callable[..., int]
) -> None:
    port, path = abandoned_server
    endpoint = node_module.build_ws_endpoint(port)

    child = FakeBackgroundPopen()
    replacement = ServeState(
        pid=child.pid, playwright_server_pid=22, browser_pid=23, ws_endpoint=endpoint
    )

    def spawn(**kwargs: Any) -> FakeBackgroundPopen:
        assert not path.exists()
        write_serve_state(replacement, port, path)
        return child

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    out = io.StringIO()
    assert start(port=port, stdout=out) == 0
    assert out.getvalue() == endpoint + "\n"
    assert read_serve_state(port, path) == replacement


def test_stop_removes_only_abandoned_server_state(abandoned_server: tuple[int, Path]) -> None:
    port, path = abandoned_server
    assert run_serve_stop(port=port) == 0
    assert not path.exists()


@pytest.mark.parametrize("command", [run_serve_start, run_serve_stop])
def test_unreadable_listener_table_preserves_unlocked_foreign_state(
    monkeypatch: pytest.MonkeyPatch,
    abandoned_server: tuple[int, Path],
    tmp_path: Path,
    command: Callable[..., int],
) -> None:
    port, path = abandoned_server
    contents = path.read_bytes()
    proc = tmp_path / "proc"
    (proc / "self/ns").mkdir(parents=True)
    (proc / "self/ns/pid").touch()
    monkeypatch.setattr(state_module, "_PROC_DIR", proc)
    err = io.StringIO()
    assert command(port=port, stderr=err) == 1
    assert len(err.getvalue().splitlines()) == 1
    assert path.read_bytes() == contents


def test_run_serve_start_is_idempotent_when_serve_process_already_running(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    write_serve_state(
        ServeState(
            pid=7001,
            ws_endpoint="ws://127.0.0.1:9379/camoufox",
            playwright_server_pid=7002,
            browser_pid=7003,
        ),
        9379,
        state_path,
    )
    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda _s, _p: True)

    def fail_spawn(**_kwargs: Any) -> Any:
        raise AssertionError("Background server must not be spawned when already running")

    monkeypatch.setattr(commands_module, "_spawn_background_server", fail_spawn)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve_start(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert out_stream.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
    assert err_stream.getvalue() == f"Log: {log_path}\n"


def test_run_serve_start_cleans_stale_state_and_starts_new_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    write_serve_state(
        ServeState(
            pid=7001,
            ws_endpoint="ws://127.0.0.1:9379/camoufox",
            playwright_server_pid=7002,
            browser_pid=7003,
            xvfb_pid=7004,
        ),
        9379,
        state_path,
    )
    cleaned_records: list[Any] = []
    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda _s, _p: False)
    monkeypatch.setattr(
        commands_module,
        "cleanup_recorded_processes",
        lambda recorded: (cleaned_records.append(recorded), [])[1],
    )

    spawn_calls: list[dict[str, Any]] = []

    def fake_spawn(**kwargs: Any) -> subprocess.Popen[bytes]:
        spawn_calls.append(kwargs)
        assert state_path.exists() is False

        def publish_state_on_poll(poll_count: int) -> None:
            if poll_count == 1:
                write_serve_state(
                    ServeState(
                        pid=8888,
                        ws_endpoint="ws://127.0.0.1:9379/camoufox",
                        playwright_server_pid=8889,
                        browser_pid=8890,
                    ),
                    9379,
                    state_path,
                )

        return cast(
            "subprocess.Popen[bytes]",
            FakeBackgroundPopen(pid=8888, on_poll=publish_state_on_poll),
        )

    monkeypatch.setattr(commands_module, "_spawn_background_server", fake_spawn)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve_start(
        port=9379,
        stdout=out_stream,
        stderr=err_stream,
    )

    assert exit_code == 0
    assert len(cleaned_records) == 1
    assert spawn_calls[0]["port"] == 9379
    assert out_stream.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
    assert err_stream.getvalue() == f"Log: {log_path}\n"


def test_run_serve_start_preserves_stale_state_and_fails_when_cleanup_cannot_confirm_stop(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text('{"pid":"bad","browserPid":3003}', encoding="utf-8")

    monkeypatch.setattr(
        commands_module,
        "cleanup_recorded_processes",
        lambda _rec: ["browser (pid 3003)"],
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve_start(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert state_path.exists() is True
    assert len(err_stream.getvalue().splitlines()) == 1
    assert "browser (pid 3003)" in err_stream.getvalue()


def test_run_serve_start_waits_without_timeout_and_prints_notice_when_camoufox_not_installed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    clock = [0.0]
    monkeypatch.setattr(
        commands_module, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda _: None)
    )
    out_stream, err_stream = io.StringIO(), io.StringIO()

    def fake_spawn(*, startup_error_path: Path, **kwargs: Any) -> FakeBackgroundPopen:
        files = StartupFiles(startup_error_path)
        files.checking.touch()

        def publish_later(poll_count: int) -> None:
            if poll_count == 1:
                clock[0] += 300
                assert not err_stream.getvalue()
            elif poll_count == 2:
                files.installing.touch()
            elif poll_count == 3:
                assert "several minutes" in err_stream.getvalue()
                files.checking.unlink()
                clock[0] += 300
                _write_sample_state(state_path)

        return FakeBackgroundPopen(pid=9000, on_poll=publish_later)

    monkeypatch.setattr(commands_module, "_spawn_background_server", fake_spawn)
    exit_code = run_serve_start(stdout=out_stream, stderr=err_stream, ready_timeout_sec=0.001)

    assert exit_code == 0
    assert not list(state_path.parent.glob(".serve-startup-*"))
    assert out_stream.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
    err_lines = err_stream.getvalue().splitlines()
    assert err_lines[0] == f"Log: {log_path}"
    assert "several minutes" in err_lines[1]
    assert len(err_lines) == 2


def test_start_reports_install_before_immediate_download_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=False)

    def spawn(*, startup_error_path: Path, **kwargs: Any) -> FakeBackgroundPopen:
        files = StartupFiles(startup_error_path)
        monkeypatch.setenv(SERVE_STARTUP_ERROR_FILE_ENV, str(startup_error_path))

        def fail_install(*, on_install: Callable[[], None]) -> None:
            assert files.checking.exists()
            on_install()
            assert files.installing.exists() and not files.error.exists()
            raise server_module.CamoufoxError("Download failed.")

        def exit_on_poll(count: int) -> None:
            if count == 1:
                assert run_serve(log_file=log_path, stderr=io.StringIO()) == 1

        monkeypatch.setattr(server_module, "ensure_camoufox_installed", fail_install)
        return FakeBackgroundPopen(on_poll=exit_on_poll, poll_results=[1])

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    out, err = io.StringIO(), io.StringIO()
    assert run_serve_start(stdout=out, stderr=err) == 1
    assert not out.getvalue()
    log, notice, error = err.getvalue().splitlines()
    assert log == f"Log: {log_path}"
    assert "several minutes" in notice
    assert error == "Download failed."
    assert not list(state_path.parent.glob(".serve-startup-*"))


def test_background_child_exits_on_signal_during_installation_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=False)
    files = StartupFiles(tmp_path / "startup.error")
    monkeypatch.setenv(SERVE_STARTUP_ERROR_FILE_ENV, str(files.error))
    release, finished = threading.Event(), threading.Event()

    def blocked_check(*, on_install: Callable[[], None]) -> None:
        try:
            signal.raise_signal(signal.SIGTERM)
            release.wait(5)
            on_install()
        finally:
            finished.set()

    monkeypatch.setattr(server_module, "ensure_camoufox_installed", blocked_check)
    try:
        assert run_serve(log_file=log_path) == 0
        assert not finished.is_set()
    finally:
        release.set()
        assert finished.wait(2)

    assert not files.checking.exists()
    assert not files.installing.exists()
    assert not files.error.exists()


@pytest.mark.parametrize("launch_seconds", [89, 90])
def test_start_excludes_installation_check_from_installed_ready_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, launch_seconds: int
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(commands_module, "cleanup_recorded_processes", lambda rec: [])
    clock = [0.0]
    monkeypatch.setattr(
        commands_module, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda _: None)
    )

    def spawn(*, startup_error_path: Path, **kwargs: Any) -> FakeBackgroundPopen:
        files = StartupFiles(startup_error_path)
        files.checking.touch()

        def finish_check(count: int) -> None:
            if count == 1:
                clock[0] += 300
            elif count == 2:
                files.checking.unlink()
            elif count == 3:
                clock[0] += launch_seconds
                _write_sample_state(state_path)

        return FakeBackgroundPopen(pid=9000, on_poll=finish_check)

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    out, err = io.StringIO(), io.StringIO()
    result = run_serve_start(stdout=out, stderr=err)
    if launch_seconds == 89:
        assert result == 0
        assert out.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
        assert err.getvalue() == f"Log: {log_path}\n"
    else:
        assert result == 1
        assert err.getvalue() == "Timed out waiting for background server after 90s.\n"
        assert not out.getvalue()
    assert not list(state_path.parent.glob(".serve-startup-*"))


def test_run_serve_start_stops_child_and_errors_on_installed_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)

    fake_child = FakeBackgroundPopen(pid=9100)
    monkeypatch.setattr(
        commands_module,
        "_spawn_background_server",
        lambda **_kwargs: cast("subprocess.Popen[bytes]", fake_child),
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve_start(
        port=9379,
        stdout=out_stream,
        stderr=err_stream,
        ready_timeout_sec=0.03,
    )

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert fake_child.terminated is True
    assert len(err_stream.getvalue().splitlines()) == 1
    assert "Timed out" in err_stream.getvalue()


def test_run_serve_start_reports_startup_error_file_when_background_exits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)

    def fake_spawn(*, startup_error_path: Path, **_kwargs: Any) -> subprocess.Popen[bytes]:
        startup_error_path.parent.mkdir(parents=True, exist_ok=True)
        startup_error_path.write_text(f"{PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE}\n", encoding="utf-8")
        return cast("subprocess.Popen[bytes]", FakeBackgroundPopen(pid=9200, poll_results=[1]))

    monkeypatch.setattr(commands_module, "_spawn_background_server", fake_spawn)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve_start(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == f"{PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE}\n"


async def test_automatic_start_preserves_browser_launch_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=False)
    monkeypatch.setattr(server_module, "managed_signals", lambda **kwargs: nullcontext())

    def timeout(**kwargs: Any) -> None:
        raise PlaywrightLaunchTimeoutError("Browser launch timed out.")

    def spawn(*, startup_error_path: Path, **kwargs: Any) -> FakeBackgroundPopen:
        monkeypatch.setenv(SERVE_STARTUP_ERROR_FILE_ENV, str(startup_error_path))
        assert run_serve(log_file=log_path, stderr=io.StringIO()) == 1
        return FakeBackgroundPopen(poll_results=[1])

    monkeypatch.setattr(server_module, "launch_playwright_server", timeout)
    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    stderr = io.StringIO()
    with pytest.raises(TimeoutError, match="Browser launch timed out"):
        await ensure_server_async(stderr=stderr)
    assert not stderr.getvalue()


def test_start_does_not_report_old_or_new_log_warnings_as_startup_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("old-error-from-previous-run\n", encoding="utf-8")

    monkeypatch.setattr(
        commands_module,
        "_spawn_background_server",
        lambda **_kwargs: cast(
            "subprocess.Popen[bytes]", FakeBackgroundPopen(pid=9201, poll_results=[1])
        ),
    )

    err_default = io.StringIO()
    assert run_serve_start(port=9379, stdout=io.StringIO(), stderr=err_default) == 1
    assert err_default.getvalue() == "Background server exited before it was ready.\n"

    def fake_spawn_writing_log(**_kwargs: Any) -> subprocess.Popen[bytes]:
        with log_path.open("ab") as handle:
            handle.write(b"Warning: no optional addon\nBackground setup in progress\n")
        return cast("subprocess.Popen[bytes]", FakeBackgroundPopen(pid=9202, poll_results=[1]))

    monkeypatch.setattr(commands_module, "_spawn_background_server", fake_spawn_writing_log)

    err_from_log = io.StringIO()
    assert run_serve_start(port=9379, stdout=io.StringIO(), stderr=err_from_log) == 1
    assert err_from_log.getvalue() == "Background server exited before it was ready.\n"


_SIGNAL_EXIT_CASES: list[tuple[int, int]] = [
    (int(signal.SIGINT), 130),
    (int(signal.SIGTERM), 143),
]
_SIGHUP = getattr(signal, "SIGHUP", None)
if _SIGHUP is not None:
    _SIGNAL_EXIT_CASES.append((int(_SIGHUP), 129))


@pytest.mark.parametrize(("signum", "expected_code"), _SIGNAL_EXIT_CASES)
def test_only_same_port_waits_and_signal_does_not_stop_first_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, signum: int, expected_code: int
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda *_: True)
    child = FakeBackgroundPopen(pid=9000)
    spawned = []

    def spawn(*, port: int, **kwargs: Any) -> FakeBackgroundPopen:
        spawned.append(port)
        if port == 9380:
            endpoint = "ws://127.0.0.1:9380/camoufox"
            state = ServeState(
                pid=8000, ws_endpoint=endpoint, playwright_server_pid=8001, browser_pid=8002
            )
            write_serve_state(state, port, commands_module.get_serve_state_path(port))
            return FakeBackgroundPopen(pid=8000)

        _write_sample_state(state_path)
        with monkeypatch.context() as patch:
            patch.setattr(commands_module.time, "sleep", lambda _: signal.raise_signal(signum))
            assert run_serve_start(port=9380) == 0
            out = io.StringIO()
            assert run_serve_start(port=9379, stdout=out) == expected_code
            assert out.getvalue() == ""
        return child

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    assert run_serve_start(port=9379) == 0
    assert spawned == [9379, 9380]
    assert not child.terminated and not child.killed


@pytest.mark.parametrize(("signum", "expected_code"), _SIGNAL_EXIT_CASES)
def test_run_serve_start_stops_child_and_returns_signal_exit_code_when_interrupted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    signum: int,
    expected_code: int,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)

    fake_child = FakeBackgroundPopen(pid=9300)
    monkeypatch.setattr(
        commands_module,
        "_spawn_background_server",
        lambda **_kwargs: cast("subprocess.Popen[bytes]", fake_child),
    )

    timer = threading.Timer(0.03, lambda: signal.raise_signal(signum))
    timer.start()
    try:
        out_stream = io.StringIO()
        err_stream = io.StringIO()
        exit_code = run_serve_start(
            port=9379,
            stdout=out_stream,
            stderr=err_stream,
            ready_timeout_sec=5.0,
        )
    finally:
        timer.cancel()

    assert exit_code == expected_code
    assert fake_child.terminated is True
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == ""


@pytest.mark.parametrize(
    ("failure", "expected_warning"),
    [
        ("inspection", "state unavailable"),
        ("corrupt", "state file"),
        ("launcher", "pid 9300"),
        ("forced", "Playwright server, browser and Xvfb"),
        ("browser", "browser (pid 9302)"),
    ],
)
def test_interrupted_start_warns_when_cleanup_is_unconfirmed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str, expected_warning: str
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    child = FakeBackgroundPopen(
        pid=9300,
        exit_on_terminate=failure not in ("launcher", "forced"),
        exit_on_kill=failure == "forced",
    )

    def fail_inspection(*args: Any) -> None:
        raise ServeStateError("state unavailable")

    def spawn(**kwargs: Any) -> FakeBackgroundPopen:
        if failure == "inspection":
            monkeypatch.setattr(commands_module, "inspect_serve_state", fail_inspection)
        elif failure == "corrupt":
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text("{", encoding="utf-8")
        elif failure == "browser":
            write_serve_state(
                ServeState(
                    pid=child.pid,
                    ws_endpoint="ws://127.0.0.1:9379/camoufox",
                    playwright_server_pid=9301,
                    browser_pid=9302,
                    launch_id=kwargs["launch_id"],
                ),
                9379,
                state_path,
            )
            monkeypatch.setattr(
                commands_module, "cleanup_recorded_processes", lambda _: ["browser (pid 9302)"]
            )
        signal.raise_signal(signal.SIGTERM)
        return child

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    out, err = io.StringIO(), io.StringIO()
    assert run_serve_start(stdout=out, stderr=err) == 143
    assert child.terminated
    assert out.getvalue() == ""
    assert err.getvalue().startswith("Warning:")
    assert expected_warning in err.getvalue()
    if failure in ("browser", "corrupt"):
        assert state_path.exists()


@pytest.mark.parametrize("platform", ["linux", "win32"])
async def test_stop_waits_for_late_clients_before_request_and_force(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    state = _write_sample_state(state_path)
    request = state_module.windows_stop_path(state, 9379, state_path)
    waiting, graceful, expire = threading.Event(), threading.Event(), threading.Event()
    signals: list[int] = []

    def wait_for_exit(_pid: int, _start: str, seconds: float) -> bool:
        if seconds == 10:
            graceful.set()
            assert expire.wait(timeout=5)
            return False
        assert seconds == 2
        return True

    def send(_pid: int, sig: int) -> bool:
        signals.append(sig)
        return True

    monkeypatch.setattr(commands_module.sys, "platform", platform)
    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda *_: True)
    monkeypatch.setattr(commands_module, "cleanup_recorded_processes", lambda _: [])
    monkeypatch.setattr(commands_module, "_send_signal_to_pid", send)
    monkeypatch.setattr(commands_module, "_wait_for_process_exit", wait_for_exit)
    monkeypatch.setattr(slots_module, "time", SimpleNamespace(sleep=lambda _: waiting.set()))

    async with AsyncExitStack() as late:
        async with browser_slot():
            stop = asyncio.create_task(asyncio.to_thread(run_serve_stop))
            assert await asyncio.to_thread(waiting.wait, 5)
            await late.enter_async_context(browser_slot())
        waiting.clear()
        assert await asyncio.to_thread(waiting.wait, 5)
        assert not graceful.is_set() and not signals and not request.exists()

    assert await asyncio.to_thread(graceful.wait, 5)
    assert request.exists() == (platform == "win32")
    assert signals == ([] if platform == "win32" else [signal.SIGTERM])
    async with browser_slot():
        waiting.clear()
        expire.set()
        assert await asyncio.to_thread(waiting.wait, 5)
        assert not stop.done()
        assert signals == ([] if platform == "win32" else [signal.SIGTERM])
    assert await asyncio.wait_for(stop, timeout=5) == 0
    force = getattr(signal, "SIGKILL", signal.SIGTERM)
    assert signals == ([signal.SIGTERM] if platform == "win32" else [signal.SIGTERM, force])
    assert not state_path.exists()


def test_run_serve_stop_returns_zero_silently_when_state_file_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)

    err_stream = io.StringIO()
    exit_code = run_serve_stop(port=9379, stderr=err_stream)

    assert exit_code == 0
    assert err_stream.getvalue() == ""


def test_run_serve_stop_gracefully_stops_serve_and_deletes_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(commands_module.sys, "platform", "linux")
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)
    write_serve_state(
        ServeState(
            pid=6001,
            ws_endpoint="ws://127.0.0.1:9379/camoufox",
            playwright_server_pid=6002,
            browser_pid=6003,
            xvfb_pid=6004,
        ),
        9379,
        state_path,
    )
    sent_signals: list[tuple[int, int]] = []
    serve_alive = True

    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda _s, _p: True)

    def fake_send(pid: int, sig: int) -> bool:
        nonlocal serve_alive
        sent_signals.append((pid, sig))
        if sig == signal.SIGTERM:
            serve_alive = False
        return True

    monkeypatch.setattr(commands_module, "_send_signal_to_pid", fake_send)
    monkeypatch.setattr(
        commands_module,
        "is_same_process_alive",
        lambda pid, _started=None: serve_alive if pid == 6001 else False,
    )
    monkeypatch.setattr(commands_module, "cleanup_recorded_processes", lambda _rec: [])

    err_stream = io.StringIO()
    exit_code = run_serve_stop(
        port=9379,
        stderr=err_stream,
        graceful_timeout_sec=0.2,
        force_timeout_sec=0.1,
    )

    assert exit_code == 0
    assert err_stream.getvalue() == ""
    assert sent_signals == [(6001, signal.SIGTERM)]
    assert state_path.exists() is False


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL is POSIX-only")
def test_run_serve_stop_escalates_sigterm_to_sigkill_and_cleans_children(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sigkill = getattr(signal, "SIGKILL", None)
    assert sigkill is not None
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)
    write_serve_state(
        ServeState(
            pid=6101,
            ws_endpoint="ws://127.0.0.1:9379/camoufox",
            playwright_server_pid=6102,
            browser_pid=6103,
            xvfb_pid=6104,
        ),
        9379,
        state_path,
    )
    sent_signals: list[tuple[int, int]] = []
    serve_alive = True
    cleaned_children: list[ServeState] = []

    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda _s, _p: serve_alive)

    def fake_send(pid: int, sig: int) -> bool:
        nonlocal serve_alive
        sent_signals.append((pid, sig))
        if sig == sigkill:
            serve_alive = False
        return True

    monkeypatch.setattr(commands_module, "_send_signal_to_pid", fake_send)
    monkeypatch.setattr(
        commands_module,
        "is_same_process_alive",
        lambda pid, _started=None: serve_alive if pid == 6101 else False,
    )
    monkeypatch.setattr(
        commands_module,
        "cleanup_recorded_processes",
        lambda state: (cleaned_children.append(state), [])[1],
    )

    started = time.monotonic()
    err_stream = io.StringIO()
    exit_code = run_serve_stop(
        port=9379,
        stderr=err_stream,
        graceful_timeout_sec=0.03,
        force_timeout_sec=0.05,
    )
    elapsed = time.monotonic() - started

    assert exit_code == 0
    assert elapsed >= 0.025
    assert sent_signals == [(6101, signal.SIGTERM), (6101, sigkill)]
    assert len(cleaned_children) == 1
    assert state_path.exists() is False


def test_run_serve_stop_preserves_state_and_fails_when_process_cannot_be_confirmed_stopped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)
    write_serve_state(
        ServeState(
            pid=6201,
            ws_endpoint="ws://127.0.0.1:9379/camoufox",
            playwright_server_pid=6202,
            browser_pid=6203,
            started_at="638000000000000100",
        ),
        9379,
        state_path,
    )
    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda _s, _p: True)
    monkeypatch.setattr(commands_module, "_send_signal_to_pid", lambda _pid, _sig: True)
    monkeypatch.setattr(commands_module, "is_same_process_alive", lambda _pid, _s=None: True)
    monkeypatch.setattr(
        commands_module,
        "cleanup_recorded_processes",
        lambda _state: ["browser (pid 6203)"],
    )

    err_stream = io.StringIO()
    exit_code = run_serve_stop(
        port=9379,
        stderr=err_stream,
        graceful_timeout_sec=0.02,
        force_timeout_sec=0.02,
    )

    assert exit_code == 1
    assert state_path.exists() is True
    assert len(err_stream.getvalue().splitlines()) == 1
    assert "serve (pid 6201)" in err_stream.getvalue()
    assert "browser (pid 6203)" in err_stream.getvalue()


def test_run_serve_stop_cleans_corrupt_state_without_killing_unknown_main_pid(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        '{"pid":9999,"browserPid":3333,"xvfbPid":4444,"browserStartedAt":"a","xvfbStartedAt":"b"}',
        encoding="utf-8",
    )

    killed_main: list[int] = []
    monkeypatch.setattr(
        commands_module,
        "_send_signal_to_pid",
        lambda pid, _sig: (killed_main.append(pid), True)[1],
    )
    snapshots = {
        3333: state_module.ProcessSnapshot("camoufox -profile temp -juggler-pipe", started_at="a"),
        4444: state_module.ProcessSnapshot("Xvfb :95", started_at="b"),
    }
    monkeypatch.setattr(state_module, "is_pid_alive", lambda pid: pid in snapshots)
    monkeypatch.setattr(state_module, "inspect_process", snapshots.get)
    stopped_children: list[int] = []

    def stop_child(pid, sig):
        stopped_children.append(pid)
        del snapshots[pid]

    monkeypatch.setattr(state_module.os, "kill", stop_child)

    err_stream = io.StringIO()
    exit_code = run_serve_stop(port=9379, stderr=err_stream)

    assert exit_code == 0
    assert killed_main == []
    assert stopped_children == [3333, 4444]
    assert state_path.exists() is False


def test_run_serve_restart_runs_stop_then_start_with_forwarded_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    call_order: list[tuple[str, dict[str, Any]]] = []

    def fake_stop(**kwargs: Any) -> int:
        call_order.append(("stop", kwargs))
        return 0

    def fake_start(**kwargs: Any) -> int:
        call_order.append(("start", kwargs))
        return 0

    monkeypatch.setattr(commands_module, "run_serve_stop", fake_stop)
    monkeypatch.setattr(commands_module, "run_serve_start", fake_start)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve_restart(
        port=9455,
        stdout=out_stream,
        stderr=err_stream,
    )

    assert exit_code == 0
    assert [name for name, _ in call_order] == ["stop", "start"]
    assert call_order[0][1]["port"] == 9455
    assert call_order[1][1]["port"] == 9455


def test_run_serve_restart_aborts_when_stop_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_stop(*, stderr: Any = None, **_kwargs: Any) -> int:
        if stderr is not None:
            print("Could not confirm process exit.", file=stderr)
        return 1

    def fail_start(**_kwargs: Any) -> int:
        raise AssertionError("run_serve_start must not run when stop fails")

    monkeypatch.setattr(commands_module, "run_serve_stop", fake_stop)
    monkeypatch.setattr(commands_module, "run_serve_start", fail_start)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve_restart(port=9455, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == "Could not confirm process exit.\n"


@pytest.mark.parametrize("action", ["run", "start", "stop", "restart"])
def test_dispatch_serve_routes_each_action(
    monkeypatch: pytest.MonkeyPatch,
    action: Literal["run", "start", "stop", "restart"],
) -> None:
    recorded: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        commands_module,
        "run_serve",
        lambda **kwargs: (recorded.append(("run", kwargs)), 11)[1],
    )
    monkeypatch.setattr(
        commands_module,
        "run_serve_start",
        lambda **kwargs: (recorded.append(("start", kwargs)), 12)[1],
    )
    monkeypatch.setattr(
        commands_module,
        "run_serve_stop",
        lambda **kwargs: (recorded.append(("stop", kwargs)), 13)[1],
    )
    monkeypatch.setattr(
        commands_module,
        "run_serve_restart",
        lambda **kwargs: (recorded.append(("restart", kwargs)), 14)[1],
    )

    cmd = ServeCommand(
        action=action,
        port=9500,
    )
    expected_codes = {"run": 11, "start": 12, "stop": 13, "restart": 14}

    actual_code = dispatch_serve(cmd, stdout=io.StringIO(), stderr=io.StringIO())

    assert actual_code == expected_codes[action]
    assert len(recorded) == 1
    assert recorded[0][0] == action
    assert recorded[0][1]["port"] == 9500
    assert "playwright_core" not in recorded[0][1]


def test_check_port_available_detects_listening_socket_and_allows_free_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        busy_port = int(listener.getsockname()[1])

        with pytest.raises(PortInUseError) as exc_info:
            check_port_available(busy_port)

        assert str(exc_info.value) == (
            f"Port {busy_port} is already in use. Use --port to choose another port."
        )

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = int(probe.getsockname()[1])

    check_port_available(free_port)


def test_run_serve_cleans_up_and_errors_when_state_file_write_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    stopped_xvfb: list[int] = []
    handle = FakeServerHandle()
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=True, handle=handle)
    monkeypatch.setattr(
        server_module,
        "stop_xvfb",
        lambda xvfb: (stopped_xvfb.append(xvfb.pid), True)[1],
    )

    def fail_write(*_args: Any, **_kwargs: Any) -> str:
        raise PermissionError("read-only state dir")

    monkeypatch.setattr(server_module, "write_serve_state", fail_write)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert handle.closed_called is True
    assert stopped_xvfb == [4004]
    assert len(err_stream.getvalue().splitlines()) == 1
    assert "Failed to write serve state file" in err_stream.getvalue()


@pytest.mark.parametrize(("signum", "_expected_start_code"), _SIGNAL_EXIT_CASES)
def test_run_serve_foreground_exits_zero_on_os_signal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    signum: int,
    _expected_start_code: int,
) -> None:
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)

    def wait_for_real_signal(stop_event: threading.Event) -> Literal["stopped", "closed"]:
        timer = threading.Timer(0.02, lambda: signal.raise_signal(signum))
        timer.start()
        try:
            deadline = time.monotonic() + 2.0
            while not stop_event.is_set() and time.monotonic() < deadline:
                stop_event.wait(timeout=0.02)
        finally:
            timer.cancel()
        return "stopped" if stop_event.is_set() else "closed"

    handle = FakeServerHandle(on_wait=wait_for_real_signal)
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=True, handle=handle)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert out_stream.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
    assert err_stream.getvalue() == ""
    assert handle.closed_called is True
    assert state_path.exists() is False


def test_run_serve_start_errors_when_spawning_background_process_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)

    def fail_spawn(**_kwargs: Any) -> Any:
        raise OSError("cannot execute python")

    monkeypatch.setattr(commands_module, "_spawn_background_server", fail_spawn)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve_start(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert len(err_stream.getvalue().splitlines()) == 1
    assert "cannot execute python" in err_stream.getvalue()


def test_spawn_background_server_uses_detached_session_and_log_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "logs" / "serve-9411.log"
    err_path = tmp_path / "logs" / "startup.error"
    captured: list[tuple[list[str], dict[str, Any]]] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        captured.append((cmd, kwargs))
        kwargs["stderr"].write(b"background-stderr\n")
        kwargs["stderr"].flush()
        return FakeBackgroundPopen(pid=7777)

    monkeypatch.setattr(commands_module.sys, "platform", "linux")
    monkeypatch.setattr(commands_module.subprocess, "Popen", fake_popen)

    commands_module._spawn_background_server(
        port=9411,
        log_path=log_path,
        startup_error_path=err_path,
    )

    assert len(captured) == 1
    cmd, kwargs = captured[0]
    assert cmd == [sys.executable, "-m", "stealthweb.serve.server", "--port", "9411"]
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["env"][SERVE_LOG_FILE_ENV] == str(log_path)
    assert kwargs["env"][SERVE_STARTUP_ERROR_FILE_ENV] == str(err_path)
    assert log_path.read_text(encoding="utf-8") == "background-stderr\n"


def test_run_serve_stop_preserves_corrupt_state_when_child_cannot_be_stopped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path = _configure_serve_paths(monkeypatch, tmp_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text('{"pid":"bad","xvfbPid":4444}', encoding="utf-8")

    monkeypatch.setattr(
        commands_module,
        "cleanup_recorded_processes",
        lambda _rec: ["Xvfb (pid 4444)"],
    )

    err_stream = io.StringIO()
    exit_code = run_serve_stop(port=9379, stderr=err_stream)

    assert exit_code == 1
    assert state_path.exists() is True
    assert len(err_stream.getvalue().splitlines()) == 1
    assert "Xvfb (pid 4444)" in err_stream.getvalue()


def test_two_clients_share_browser_after_start_exits_and_log_is_appended(tmp_path: Path) -> None:
    from stealthweb.browser.camoufox import resolve_executable_path
    from stealthweb.serve.playwright_node import resolve_node_executable, resolve_playwright_core

    binary = resolve_executable_path()
    if not binary:
        pytest.skip("Requires installed Camoucat")
    core = resolve_playwright_core()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "XDG_STATE_HOME": str(tmp_path),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "CAMOUFOX_EXECUTABLE_PATH": binary,
        "TMPDIR": str(tmp_path),
        "LANG": "C.UTF-8",
        "LOCALAPPDATA": str(tmp_path),
        "USERPROFILE": str(tmp_path),
    }
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    state_dir = tmp_path / "stealthweb"
    state_dir.mkdir(parents=True)
    log = state_dir / f"serve-{port}.log"
    state = state_dir / f"serve-{port}.json"
    log.write_text("earlier run\n")
    node_probe = tmp_path / "log-probe.cjs"
    node_probe.write_text('console.error("server stderr probe");')
    env["NODE_OPTIONS"] = f'--require="{node_probe.as_posix()}"'

    def serve(action: str):
        return subprocess.run(
            [sys.executable, "-m", "stealthweb", "serve", action, "--port", str(port)],
            env=env,
            cwd=tmp_path,
            timeout=110,
            capture_output=True,
            text=True,
            check=False,
        )

    try:
        started = serve("start")
        assert started.returncode == 0, started.stderr
        endpoint = f"ws://127.0.0.1:{port}/camoufox"
        assert started.stdout == f"{endpoint}\n"
        assert started.stderr == f"Log: {log}\n"
        record = json.loads(state.read_text())
        assert record["browserPid"] > 0
        assert record["wsEndpoint"] == endpoint
        if os.name == "posix":
            assert os.getpgid(record["playwrightServerPid"]) == record["pid"]
            if "xvfbPid" in record:
                assert os.getpgid(record["xvfbPid"]) == record["pid"]
        clients = """
        const {firefox} = require(process.argv[1]);
        async function inspect(browser) {
          const page = await browser.newPage({viewport:null});
          return page.evaluate(() => [navigator.userAgent,navigator.platform,navigator.languages,
            navigator.hardwareConcurrency, screen.width, screen.height]);
        }
        async function run() {
          const first = await firefox.connect(process.argv[2]);
          const second = await firefox.connect(process.argv[2]);
          try {
            console.log(JSON.stringify([await inspect(first), await inspect(second)]));
          } finally {
            await Promise.all([first.close(),second.close()]);
          }
        }
        run().catch(error => { console.error(error); process.exit(1); });
        """
        connected = subprocess.run(
            [resolve_node_executable(), "-e", clients, str(core), endpoint],
            cwd=tmp_path,
            env=env,
            timeout=45,
            capture_output=True,
            text=True,
            check=True,
        )
        first, second = json.loads(connected.stdout)
        assert first[0] and first == second
        assert json.loads(state.read_text())["browserPid"] == record["browserPid"]
        assert log.read_text().startswith("earlier run\n")
        assert "server stderr probe" in log.read_text()
    finally:
        stopped = serve("stop")
        assert stopped.returncode == 0, stopped.stderr
        assert not state.exists()


def _write_sample_state(state_path: Path) -> ServeState:
    state = ServeState(
        pid=9000,
        ws_endpoint="ws://127.0.0.1:9379/camoufox",
        playwright_server_pid=9001,
        browser_pid=9002,
        started_at="123",
    )
    write_serve_state(state, 9379, state_path)
    return state


@pytest.mark.parametrize("action", ["start", "stop"])
@pytest.mark.parametrize(
    "scenario", ["dead", "unrelated", "reused", "corrupt", "unreadable_process"]
)
def test_stale_state_does_not_signal_unknown_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: Literal["start", "stop"], scenario: str
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    _write_sample_state(state_path)
    if scenario == "corrupt":
        state_path.write_bytes(b"{broken\xff")
    before = state_path.read_bytes()
    snapshots = {
        "unrelated": state_module.ProcessSnapshot("other stealthweb serve", started_at="123"),
        "reused": state_module.ProcessSnapshot("stealthweb serve", started_at="456"),
    }

    def fake_inspect(pid: int) -> ProcessSnapshot | None:
        if pid != 9000:
            return None
        if scenario == "unreadable_process" and sys.platform != "linux":
            raise ServeStateError(f"Could not verify process {pid}.")
        return snapshots.get(scenario)

    monkeypatch.setattr(
        state_module, "is_pid_alive", lambda pid: pid == 9000 and scenario != "dead"
    )
    monkeypatch.setattr(state_module, "inspect_process", fake_inspect)
    monkeypatch.setattr(
        commands_module, "_send_signal_to_pid", lambda *args: pytest.fail("wrong owner")
    )
    spawned = []

    def spawn(**kwargs):
        assert not state_path.exists()
        spawned.append(True)
        _write_sample_state(state_path)
        return FakeBackgroundPopen(pid=9000)

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    out, err = io.StringIO(), io.StringIO()
    code = dispatch_serve(ServeCommand(action=action), stdout=out, stderr=err)
    if scenario == "unreadable_process":
        assert code == 1
        assert state_path.read_bytes() == before
        assert not spawned and not out.getvalue()
        assert err.getvalue() == "Could not verify process 9000.\n"
    else:
        assert code == 0
        assert bool(spawned) == (action == "start")
        assert state_path.exists() == (action == "start")


def test_start_rejects_state_published_at_ninety_second_deadline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    clock = [0.0]
    child = FakeBackgroundPopen(pid=9000)
    monkeypatch.setattr(commands_module, "cleanup_recorded_processes", lambda rec: [])
    monkeypatch.setattr(commands_module.time, "monotonic", lambda: clock[0])

    def spawn(**kwargs):
        clock[0] = 90.0
        _write_sample_state(state_path)
        return child

    monkeypatch.setattr(commands_module, "_spawn_background_server", spawn)
    out, err = io.StringIO(), io.StringIO()
    assert run_serve_start(stdout=out, stderr=err) == 1
    assert err.getvalue() == "Timed out waiting for background server after 90s.\n"
    assert not out.getvalue() and child.terminated


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL is POSIX-only")
def test_linux_stop_uses_ten_then_two_seconds_with_real_wait_loop(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    sigkill = getattr(signal, "SIGKILL", None)
    assert sigkill is not None
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    _write_sample_state(state_path)
    monkeypatch.setattr(commands_module.sys, "platform", "linux")
    monkeypatch.setattr(state_module.sys, "platform", "linux")
    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda state, port: True)
    monkeypatch.setattr(commands_module, "cleanup_recorded_processes", lambda state: [])

    clock = [0.0]
    alive = [True]
    sent: list[tuple[int, int, float]] = []

    def fake_sleep(duration: float) -> None:
        clock[0] += duration

    def fake_kill(pid: int, sig: int) -> None:
        sent.append((pid, sig, clock[0]))
        if sig == sigkill:
            alive[0] = False

    monkeypatch.setattr(commands_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(commands_module.time, "sleep", fake_sleep)
    monkeypatch.setattr(commands_module.os, "kill", fake_kill)
    monkeypatch.setattr(commands_module, "is_same_process_alive", lambda pid, started: alive[0])

    assert run_serve_stop() == 0
    assert len(sent) == 2
    assert sent[0][:2] == (9000, signal.SIGTERM)
    assert sent[1][:2] == (9000, sigkill)
    assert sent[1][2] == pytest.approx(10.0)
    assert not state_path.exists()


def test_windows_stop_creates_request_file_detected_and_deleted_by_real_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(state_module, "get_serve_state_path", lambda port: state_path)
    monkeypatch.setattr(server_module.sys, "platform", "win32")
    monkeypatch.setattr(commands_module.sys, "platform", "win32")
    monkeypatch.setattr(state_module.sys, "platform", "win32")
    monkeypatch.setattr(server_module, "_STOP_POLL_INTERVAL_SEC", 0.01)

    self_pid = os.getpid()
    self_started_at = "638000000000000100"
    server_alive = threading.Event()
    server_alive.set()
    stop_file_observed = threading.Event()
    stop_result: list[int] = []
    stop_err = io.StringIO()

    def fake_powershell(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        script = cmd[-1]
        if f"ProcessId = {self_pid}" in script:
            if not server_alive.is_set():
                return subprocess.CompletedProcess(cmd, 0, "", "")
            payload = {
                "startedAt": self_started_at,
                "commandLine": "python.exe -m stealthweb.serve.server --port 9379",
            }
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
        if "ProcessId = 2002" in script:
            payload = {
                "startedAt": "638000000000000200",
                "commandLine": "node.exe -e __STEALTHWEB_SERVE__:",
            }
            return subprocess.CompletedProcess(
                cmd, 0, json.dumps(payload) if server_alive.is_set() else "", ""
            )
        if "ProcessId = 3003" in script:
            payload = {
                "startedAt": "638000000000000300",
                "commandLine": "camoufox.exe -profile temp -juggler-pipe",
            }
            return subprocess.CompletedProcess(
                cmd, 0, json.dumps(payload) if server_alive.is_set() else "", ""
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(state_module.subprocess, "run", fake_powershell)
    monkeypatch.setattr(
        commands_module.os, "kill", lambda *args: pytest.fail("graceful stop must not kill")
    )
    monkeypatch.setattr(
        state_module.os, "kill", lambda *args: pytest.fail("exited children must not be killed")
    )

    def wait_until_stopped(stop_event: threading.Event) -> Literal["stopped", "closed"]:
        return "stopped" if stop_event.wait(timeout=5.0) else "closed"

    handle = FakeServerHandle(
        pid=2002,
        browser_pid=3003,
        on_wait=wait_until_stopped,
        on_close=server_alive.clear,
    )
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=False, handle=handle)
    monkeypatch.setattr(server_module, "inspect_process", state_module.inspect_process)
    monkeypatch.setattr(server_module, "process_start_time", state_module.process_start_time)
    monkeypatch.setattr(
        server_module, "cleanup_recorded_processes", state_module.cleanup_recorded_processes
    )

    expected_stop_file = state_path.with_suffix(f".{self_pid}.{self_started_at}.stop")
    real_exists = Path.exists

    def watch_exists(path_obj: Path) -> bool:
        exists = real_exists(path_obj)
        if path_obj == expected_stop_file and exists:
            stop_file_observed.set()
        return exists

    monkeypatch.setattr(Path, "exists", watch_exists)

    def trigger_stop() -> None:
        deadline = time.monotonic() + 3.0
        while not state_path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        stop_result.append(run_serve_stop(port=9379, stderr=stop_err))

    stopper = threading.Thread(target=trigger_stop, daemon=True)
    stopper.start()

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    serve_code = run_serve(port=9379, stdout=out_stream, stderr=err_stream)
    stopper.join(timeout=5.0)

    assert serve_code == 0
    assert stop_result == [0]
    assert stop_file_observed.is_set() is True
    assert not list(state_path.parent.glob("*.stop"))
    assert not state_path.exists()
    assert out_stream.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
    assert err_stream.getvalue() == ""
    assert stop_err.getvalue() == ""


def test_windows_stop_escalates_after_ten_seconds_and_waits_two_seconds_via_real_helpers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    state = _write_sample_state(state_path)
    monkeypatch.setattr(state_module, "get_serve_state_path", lambda port: state_path)
    monkeypatch.setattr(commands_module.sys, "platform", "win32")
    monkeypatch.setattr(state_module.sys, "platform", "win32")

    clock = [0.0]
    serve_alive = [True]
    kill_events: list[tuple[int, int, float, bool]] = []
    stop_file_seen_during_graceful = [False]
    expected_stop_file = state_path.with_suffix(f".{state.pid}.{state.started_at}.stop")

    def fake_powershell(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        script = cmd[-1]
        if f"ProcessId = {state.pid}" in script and serve_alive[0]:
            payload = {
                "startedAt": state.started_at,
                "commandLine": "python.exe -m stealthweb.serve.server --port 9379",
            }
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_sleep(duration: float) -> None:
        if expected_stop_file.exists():
            stop_file_seen_during_graceful[0] = True
        clock[0] += duration

    def fake_kill(pid: int, sig: int) -> None:
        kill_events.append((pid, sig, clock[0], expected_stop_file.exists()))
        if pid == state.pid and sig == signal.SIGTERM:
            serve_alive[0] = False

    monkeypatch.setattr(state_module.subprocess, "run", fake_powershell)
    monkeypatch.setattr(commands_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(commands_module.time, "sleep", fake_sleep)
    monkeypatch.setattr(commands_module.os, "kill", fake_kill)

    err_stream = io.StringIO()
    assert run_serve_stop(stderr=err_stream) == 0
    assert stop_file_seen_during_graceful[0] is True
    assert len(kill_events) == 1
    assert kill_events[0][0] == state.pid
    assert kill_events[0][1] == signal.SIGTERM
    assert kill_events[0][2] == pytest.approx(10.0)
    assert kill_events[0][3] is False
    assert not list(state_path.parent.glob("*.stop"))
    assert not state_path.exists()
    assert err_stream.getvalue() == ""


def test_windows_stop_fails_when_forced_kill_survives_two_seconds_via_real_helpers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    state = _write_sample_state(state_path)
    monkeypatch.setattr(state_module, "get_serve_state_path", lambda port: state_path)
    monkeypatch.setattr(commands_module.sys, "platform", "win32")
    monkeypatch.setattr(state_module.sys, "platform", "win32")

    clock = [0.0]

    def fake_powershell(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        script = cmd[-1]
        if f"ProcessId = {state.pid}" in script:
            payload = {
                "startedAt": state.started_at,
                "commandLine": "python.exe -m stealthweb.serve.server --port 9379",
            }
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(state_module.subprocess, "run", fake_powershell)
    monkeypatch.setattr(commands_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(commands_module.time, "sleep", lambda d: clock.__setitem__(0, clock[0] + d))
    monkeypatch.setattr(commands_module.os, "kill", lambda pid, sig: None)

    err_stream = io.StringIO()
    assert run_serve_stop(stderr=err_stream) == 1
    assert clock[0] == pytest.approx(12.0)
    assert state_path.exists() is True
    assert not list(state_path.parent.glob("*.stop"))
    assert f"serve (pid {state.pid})" in err_stream.getvalue()


def test_slow_install_is_excluded_and_xvfb_and_options_share_sixty_seconds(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    calls: list[dict[str, Any]] = []
    _patch_foreground_happy_deps(monkeypatch, launch_calls=calls)
    clock = [0.0]
    monkeypatch.setattr(server_module.time, "monotonic", lambda: clock[0])

    def install():
        clock[0] += 300

    def xvfb(**kwargs):
        clock[0] += 20
        return _fake_xvfb()

    def options(**kwargs):
        clock[0] += 15
        assert kwargs["camel_case"]
        return {}

    monkeypatch.setattr(server_module, "ensure_camoufox_installed", install)
    monkeypatch.setattr(server_module, "start_xvfb", xvfb)
    monkeypatch.setattr(server_module, "build_launch_options", options)
    assert run_serve(stdout=io.StringIO(), stderr=io.StringIO()) == 0
    assert calls[0]["timeout_sec"] == 25


def test_options_timeout_does_not_wait_for_blocked_builder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    calls: list[dict[str, Any]] = []
    stopped_xvfb: list[int] = []
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=True, launch_calls=calls)
    monkeypatch.setattr(
        server_module,
        "stop_xvfb",
        lambda xvfb: (stopped_xvfb.append(xvfb.pid), True)[1],
    )
    release = threading.Event()
    builder_finished = threading.Event()
    late_options: dict[str, Any] = {"headless": False, "env": {"DISPLAY": ":95"}}

    def slow_builder(**_kwargs: Any) -> dict[str, Any]:
        release.wait(3)
        builder_finished.set()
        return late_options

    monkeypatch.setattr(server_module, "build_launch_options", slow_builder)
    out = io.StringIO()
    err = io.StringIO()
    try:
        started = time.monotonic()
        assert run_serve(stdout=out, stderr=err, launch_timeout_sec=0.1) == 1
        assert time.monotonic() - started < 2
    finally:
        release.set()

    assert builder_finished.wait(2)
    deadline = time.monotonic() + 2.0
    while late_options and time.monotonic() < deadline:
        time.sleep(0.01)
    assert late_options == {}
    assert not calls
    assert stopped_xvfb == [4004]
    assert out.getvalue() == ""
    err_lines = err.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "timed out" in err_lines[0]


def test_options_signal_aborts_cleans_xvfb_discards_late_result_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    calls: list[dict[str, Any]] = []
    stopped_xvfb: list[int] = []
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=True, launch_calls=calls)
    monkeypatch.setattr(
        server_module,
        "stop_xvfb",
        lambda xvfb: (stopped_xvfb.append(xvfb.pid), True)[1],
    )
    release = threading.Event()
    builder_started = threading.Event()
    builder_finished = threading.Event()
    late_options: dict[str, Any] = {"headless": False}

    def blocked_builder(**_kwargs: Any) -> dict[str, Any]:
        builder_started.set()
        release.wait(5)
        builder_finished.set()
        return late_options

    monkeypatch.setattr(server_module, "build_launch_options", blocked_builder)

    def send_sigterm() -> None:
        if builder_started.wait(2):
            signal.raise_signal(signal.SIGTERM)

    signaler = threading.Thread(target=send_sigterm, daemon=True)
    signaler.start()
    out = io.StringIO()
    err = io.StringIO()
    try:
        started = time.monotonic()
        exit_code = run_serve(stdout=out, stderr=err, launch_timeout_sec=10.0)
        elapsed = time.monotonic() - started
    finally:
        release.set()
        signaler.join(timeout=2)

    assert exit_code == 0
    assert elapsed < 1.5
    assert not calls
    assert stopped_xvfb == [4004]
    assert out.getvalue() == ""
    assert err.getvalue() == ""
    assert builder_finished.wait(2)
    deadline = time.monotonic() + 2.0
    while late_options and time.monotonic() < deadline:
        time.sleep(0.01)
    assert late_options == {}


@pytest.mark.parametrize(
    "builder_failure",
    [
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("line1\nline2")),
        lambda **_kw: (_ for _ in ()).throw(KeyError("missing_key")),
        lambda **_kw: None,
    ],
)
def test_options_failure_or_invalid_result_writes_single_line_and_stops_launch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    builder_failure: Callable[..., Any],
) -> None:
    _configure_serve_paths(monkeypatch, tmp_path)
    calls: list[dict[str, Any]] = []
    stopped_xvfb: list[int] = []
    _patch_foreground_happy_deps(monkeypatch, use_xvfb=True, launch_calls=calls)
    monkeypatch.setattr(
        server_module,
        "stop_xvfb",
        lambda xvfb: (stopped_xvfb.append(xvfb.pid), True)[1],
    )
    monkeypatch.setattr(server_module, "build_launch_options", builder_failure)

    out = io.StringIO()
    err = io.StringIO()
    exit_code = run_serve(stdout=out, stderr=err)

    assert exit_code == 1
    assert out.getvalue() == ""
    assert len(err.getvalue().splitlines()) == 1
    assert not calls
    assert stopped_xvfb == [4004]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX SIGTERM subprocess test")
def test_foreground_process_exit_zero_not_delayed_by_blocked_options_thread(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "builder-started"
    script = f"""
import pathlib, time
from stealthweb.serve import server as server_module
server_module.resolve_playwright_core = lambda: pathlib.Path("/fake/index.js")
server_module.resolve_node_executable = lambda: "/usr/bin/node"
server_module.check_port_available = lambda _port: None
server_module.ensure_camoufox_installed = lambda: "/fake/camoufox"
server_module.resolve_display_mode = lambda *, force_headed=False: (True, False)
def blocked_builder(**_kwargs):
    pathlib.Path({str(marker)!r}).write_text("started", encoding="utf-8")
    time.sleep(30)
    return {{}}
server_module.build_launch_options = blocked_builder
raise SystemExit(server_module.run_serve(port=19499, launch_timeout_sec=30.0))
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 5.0
        while not marker.exists() and time.monotonic() < deadline:
            assert proc.poll() is None
            time.sleep(0.01)
        assert marker.exists() is True
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        stdout_text, stderr_text = proc.communicate(timeout=3.0)
        elapsed = time.monotonic() - started
        assert proc.returncode == 0
        assert elapsed < 2.0
        assert stdout_text == ""
        assert stderr_text == ""
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2.0)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc unreaped zombie stop test")
def test_serve_stop_succeeds_and_removes_state_for_unreaped_linux_zombie_child(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.monotonic() + 5.0
        stat_path = Path(f"/proc/{child.pid}/stat")
        became_zombie = False
        while time.monotonic() < deadline:
            text = stat_path.read_text(encoding="utf-8", errors="replace")
            fields = text[text.rfind(") ") + 2 :].strip().split(" ")
            if fields and fields[0] == "Z":
                became_zombie = True
                break
            time.sleep(0.01)
        assert became_zombie is True

        write_serve_state(
            ServeState(
                pid=999999,
                ws_endpoint="ws://127.0.0.1:9379/camoufox",
                playwright_server_pid=999998,
                browser_pid=child.pid,
                browser_started_at="boot:12345",
            ),
            9379,
            state_path,
        )
        err_stream = io.StringIO()
        assert run_serve_stop(port=9379, stderr=err_stream) == 0
        assert err_stream.getvalue() == ""
        assert not state_path.exists()
    finally:
        child.wait(timeout=5.0)


def test_final_verified_cleanup_removes_state_after_failed_close(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    handle = FakeServerHandle(close_result=(False, "close failed"))
    _patch_foreground_happy_deps(monkeypatch, handle=handle)
    assert run_serve(stdout=io.StringIO(), stderr=io.StringIO()) == 0
    assert handle.closed_called and not state_path.exists()


def test_run_serve_start_recognizes_ready_when_windows_launcher_pid_differs_from_body_pid(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)

    captured_launch_ids: list[str | None] = []

    def fake_spawn(*, launch_id: str | None = None, **_kwargs: Any) -> subprocess.Popen[bytes]:
        captured_launch_ids.append(launch_id)
        assert launch_id is not None

        def publish_body_state(poll_count: int) -> None:
            if poll_count == 1:
                write_serve_state(
                    ServeState(
                        pid=9400,
                        ws_endpoint="ws://127.0.0.1:9379/camoufox",
                        playwright_server_pid=9401,
                        browser_pid=9402,
                        launch_id="unrelated-launch-id",
                    ),
                    9379,
                    state_path,
                )
            elif poll_count == 2:
                write_serve_state(
                    ServeState(
                        pid=8500,
                        ws_endpoint="ws://127.0.0.1:9379/camoufox",
                        playwright_server_pid=8501,
                        browser_pid=8502,
                        started_at="638000000000000500",
                        launch_id=launch_id,
                    ),
                    9379,
                    state_path,
                )

        return cast(
            "subprocess.Popen[bytes]",
            FakeBackgroundPopen(pid=8400, on_poll=publish_body_state),
        )

    monkeypatch.setattr(commands_module, "_spawn_background_server", fake_spawn)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve_start(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert len(captured_launch_ids) == 1
    assert captured_launch_ids[0] is not None
    assert out_stream.getvalue() == "ws://127.0.0.1:9379/camoufox\n"
    assert err_stream.getvalue() == f"Log: {log_path}\n"
    loaded = read_serve_state(9379, state_path)
    assert loaded is not None
    assert loaded.pid == 8500
    assert loaded.launch_id == captured_launch_ids[0]


def test_run_serve_start_timeout_stops_launcher_body_children_and_removes_state_when_pids_differ(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    clock = [0.0]
    launcher = FakeBackgroundPopen(pid=8400)
    stopped_bodies: list[int] = []
    cleaned_states: list[ServeState] = []

    monkeypatch.setattr(commands_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        commands_module, "is_stealthweb_serve_process", lambda state, _p: state.pid == 8500
    )

    def fake_stop_body(*, state: ServeState, **_kwargs: Any) -> bool:
        stopped_bodies.append(state.pid)
        return True

    def fake_cleanup(recorded: ServeState) -> list[str]:
        cleaned_states.append(recorded)
        return []

    monkeypatch.setattr(commands_module, "_stop_serve_process", fake_stop_body)
    monkeypatch.setattr(commands_module, "cleanup_recorded_processes", fake_cleanup)

    def fake_spawn(*, launch_id: str | None = None, **_kwargs: Any) -> subprocess.Popen[bytes]:
        clock[0] = 90.0
        write_serve_state(
            ServeState(
                pid=8500,
                ws_endpoint="ws://127.0.0.1:9379/camoufox",
                playwright_server_pid=8501,
                browser_pid=8502,
                started_at="638000000000000500",
                launch_id=launch_id,
            ),
            9379,
            state_path,
        )
        return cast("subprocess.Popen[bytes]", launcher)

    monkeypatch.setattr(commands_module, "_spawn_background_server", fake_spawn)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_serve_start(port=9379, stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == "Timed out waiting for background server after 90s.\n"
    assert launcher.terminated is True
    assert stopped_bodies == [8500]
    assert [state.pid for state in cleaned_states] == [8500]
    assert state_path.exists() is False


def test_run_serve_start_timeout_preserves_state_when_body_fails_to_stop(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    clock = [0.0]
    launcher = FakeBackgroundPopen(pid=8400)

    monkeypatch.setattr(commands_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(commands_module, "is_stealthweb_serve_process", lambda state, _p: True)
    monkeypatch.setattr(commands_module, "_stop_serve_process", lambda **_kwargs: False)
    monkeypatch.setattr(commands_module, "cleanup_recorded_processes", lambda _rec: [])

    def fake_spawn(*, launch_id: str | None = None, **_kwargs: Any) -> subprocess.Popen[bytes]:
        clock[0] = 90.0
        write_serve_state(
            ServeState(
                pid=8500,
                ws_endpoint="ws://127.0.0.1:9379/camoufox",
                playwright_server_pid=8501,
                browser_pid=8502,
                started_at="638000000000000500",
                launch_id=launch_id,
            ),
            9379,
            state_path,
        )
        return cast("subprocess.Popen[bytes]", launcher)

    monkeypatch.setattr(commands_module, "_spawn_background_server", fake_spawn)

    err = io.StringIO()
    assert run_serve_start(port=9379, stdout=io.StringIO(), stderr=err) == 1
    assert launcher.terminated is True
    assert state_path.exists() is True
    assert "Warning: Could not confirm process exit: serve (pid 8500)." in err.getvalue()


def test_run_serve_start_exit_failure_cleans_body_children_and_removes_state_when_pids_differ(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    stopped_bodies: list[int] = []
    cleaned_states: list[ServeState] = []

    monkeypatch.setattr(
        commands_module, "is_stealthweb_serve_process", lambda state, _p: state.pid == 8500
    )
    monkeypatch.setattr(
        commands_module,
        "_stop_serve_process",
        lambda *, state, **_kwargs: (stopped_bodies.append(state.pid), True)[1],
    )
    monkeypatch.setattr(
        commands_module,
        "cleanup_recorded_processes",
        lambda state: (cleaned_states.append(state), [])[1],
    )

    def fake_spawn(*, launch_id: str | None = None, **_kwargs: Any) -> subprocess.Popen[bytes]:
        write_serve_state(
            ServeState(
                pid=8500,
                ws_endpoint="ws://127.0.0.1:9379/camoufox",
                playwright_server_pid=8501,
                browser_pid=8502,
                started_at="638000000000000500",
                launch_id=launch_id,
            ),
            9379,
            state_path,
        )
        return cast("subprocess.Popen[bytes]", FakeBackgroundPopen(pid=8400, poll_results=[1]))

    monkeypatch.setattr(commands_module, "_spawn_background_server", fake_spawn)

    err_stream = io.StringIO()
    assert run_serve_start(port=9379, stdout=io.StringIO(), stderr=err_stream) == 1
    assert err_stream.getvalue() == "Background server exited before it was ready.\n"
    assert stopped_bodies == [8500]
    assert [state.pid for state in cleaned_states] == [8500]
    assert state_path.exists() is False


def test_stop_background_child_kills_windows_process_tree_for_real_popen(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _ = _configure_serve_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(commands_module.sys, "platform", "win32")

    class _FakeRealPopen(subprocess.Popen[bytes]):
        def __init__(self, pid: int) -> None:
            self._child_created = False
            self.pid = pid
            self.returncode: int | None = None
            self.terminated = False

        def poll(self) -> int | None:
            return self.returncode

        def wait(self, timeout: float | None = None) -> int:
            if self.returncode is not None:
                return self.returncode
            raise subprocess.TimeoutExpired(cmd=["python"], timeout=timeout or 0)

        def terminate(self) -> None:
            self.terminated = True
            self.returncode = 1

    fake_popen = _FakeRealPopen(pid=8400)
    taskkill_commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        taskkill_commands.append(cmd)
        fake_popen.returncode = 1
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(commands_module.subprocess, "run", fake_run)

    commands_module._stop_background_child(
        fake_popen, port=9379, state_path=state_path, launch_id="launch-1"
    )

    assert taskkill_commands == [["taskkill.exe", "/PID", "8400", "/T", "/F"]]
    assert fake_popen.terminated is False


def test_spawn_background_server_passes_launch_id_and_run_serve_persists_it_only_in_background(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, log_path = _configure_serve_paths(monkeypatch, tmp_path)
    captured_env: list[dict[str, str]] = []

    def fake_popen(_cmd: list[str], **kwargs: Any) -> Any:
        captured_env.append(kwargs["env"])
        return FakeBackgroundPopen(pid=7777)

    monkeypatch.setattr(commands_module.subprocess, "Popen", fake_popen)
    commands_module._spawn_background_server(
        port=9379,
        log_path=log_path,
        startup_error_path=tmp_path / "startup.error",
        launch_id="launch-abc",
    )
    assert captured_env[0][SERVE_LAUNCH_ID_ENV] == "launch-abc"

    monkeypatch.setenv(SERVE_LAUNCH_ID_ENV, "launch-abc")
    captured_states: list[ServeState | None] = []

    def capture_state(_stop_event: threading.Event) -> Literal["stopped", "closed"]:
        captured_states.append(read_serve_state(9379, state_path))
        return "stopped"

    _patch_foreground_happy_deps(
        monkeypatch,
        use_xvfb=False,
        handle=FakeServerHandle(on_wait=capture_state),
    )

    assert run_serve(port=9379, stdout=io.StringIO(), stderr=io.StringIO()) == 0
    assert captured_states[0] is not None
    assert captured_states[0].launch_id is None

    _patch_foreground_happy_deps(
        monkeypatch, use_xvfb=False, handle=FakeServerHandle(on_wait=capture_state)
    )
    assert run_serve(port=9379, log_file=log_path, stdout=io.StringIO(), stderr=io.StringIO()) == 0
    assert captured_states[1] is not None
    assert captured_states[1].launch_id == "launch-abc"


def test_watch_stop_trigger_sets_the_event_at_entry_when_already_triggered() -> None:
    stop_event = threading.Event()

    with server_module._watch_stop_trigger(lambda: True, stop_event):
        assert stop_event.is_set()


def test_watch_stop_trigger_relays_a_trigger_raised_inside_the_context() -> None:
    stop_event = threading.Event()
    triggered = threading.Event()

    with server_module._watch_stop_trigger(triggered.is_set, stop_event):
        triggered.set()
        assert stop_event.wait(timeout=5.0)


def test_watch_stop_trigger_runs_on_exit_and_stops_watching() -> None:
    stop_event = threading.Event()
    exits: list[int] = []
    threads_before = threading.active_count()

    with server_module._watch_stop_trigger(lambda: False, stop_event, lambda: exits.append(1)):
        assert threading.active_count() == threads_before + 1

    assert exits == [1]
    assert stop_event.is_set() is False
    deadline = time.monotonic() + 5.0
    while threading.active_count() != threads_before and time.monotonic() < deadline:
        time.sleep(0.01)
    assert threading.active_count() == threads_before
