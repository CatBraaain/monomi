import asyncio
import importlib
import io
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast
from unittest.mock import Mock

import pytest

from stealthserp import display as display_module
from stealthserp import login as login_module
from stealthserp.browser import session as session_module
from stealthserp.browser.xvfb import XvfbProcess
from stealthserp.display import run_display
from stealthserp.login import (
    LOGIN_POLL_INTERVAL_SEC,
    LOGIN_WAIT_TIMEOUT_SEC,
    TWITTER_LOGIN_URL,
    VNC_ENDPOINT,
    VNC_HOST,
    VNC_PORT,
    X11VNC_STARTUP_TIMEOUT_SEC,
    LoginTwitterState,
    is_vnc_port_in_use,
    read_login_state,
    remove_login_state,
    run_login_twitter,
    write_login_state,
)


@pytest.fixture(autouse=True, scope="session")
def load_camoucat_utils() -> None:
    importlib.import_module("camoucat.utils")


class FakePopen:
    def __init__(
        self,
        *,
        pid: int = 8001,
        poll_results: list[int | None] | None = None,
        exit_on_terminate: bool = True,
        exit_on_kill: bool = True,
    ) -> None:
        self.pid = pid
        self._poll_results = list(poll_results) if poll_results is not None else []
        self._exit_on_terminate = exit_on_terminate
        self._exit_on_kill = exit_on_kill
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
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
        raise subprocess.TimeoutExpired(cmd=["x11vnc"], timeout=timeout or 0)


class FakePage:
    def __init__(
        self,
        *,
        on_goto: Callable[[str, dict[str, Any]], Any] | None = None,
    ) -> None:
        self._on_goto = on_goto
        self.goto_calls: list[tuple[str, dict[str, Any]]] = []

    async def goto(self, url: str, **kwargs: Any) -> None:
        self.goto_calls.append((url, kwargs))
        if self._on_goto is not None:
            result = self._on_goto(url, kwargs)
            if asyncio.iscoroutine(result):
                await result


class FakeContext:
    def __init__(
        self,
        *,
        cookie_batches: list[list[dict[str, Any]]] | None = None,
        on_cookies: Callable[[list[str]], Any] | None = None,
        on_goto: Callable[[str, dict[str, Any]], Any] | None = None,
        close_error: Exception | None = None,
    ) -> None:
        self._cookie_batches = list(cookie_batches) if cookie_batches is not None else []
        self._on_cookies = on_cookies
        self._close_error = close_error
        self.page = FakePage(on_goto=on_goto)
        self.cookie_calls: list[list[str]] = []
        self.close_calls = 0

    async def new_page(self) -> FakePage:
        return self.page

    async def cookies(self, urls: list[str] | None = None) -> list[dict[str, Any]]:
        requested = list(urls) if urls is not None else []
        self.cookie_calls.append(requested)
        if self._on_cookies is not None:
            result = self._on_cookies(requested)
            if asyncio.iscoroutine(result):
                return await result
            return result
        if self._cookie_batches:
            return self._cookie_batches.pop(0)
        return []

    async def close(self) -> None:
        self.close_calls += 1
        if self._close_error is not None:
            raise self._close_error


class FakeBrowser:
    def __init__(
        self,
        context: FakeContext,
        *,
        connected: bool = True,
        close_error: Exception | None = None,
    ) -> None:
        self._context = context
        self.connected = connected
        self.close_error = close_error
        self.close_calls = 0

    def is_connected(self) -> bool:
        return self.connected

    async def new_context(self, **_kwargs: Any) -> FakeContext:
        return self._context

    async def close(self) -> None:
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error
        self.connected = False


class FakeFirefox:
    def __init__(self, launch_impl: Callable[[dict[str, Any]], Any]) -> None:
        self._launch_impl = launch_impl
        self.launch_calls: list[dict[str, Any]] = []

    async def launch(self, **kwargs: Any) -> FakeBrowser:
        self.launch_calls.append(kwargs)
        result = self._launch_impl(kwargs)
        if asyncio.iscoroutine(result):
            return await result
        return result


class FakePlaywright:
    def __init__(
        self,
        launch_impl: Callable[[dict[str, Any]], Any],
        *,
        stop_error: Exception | None = None,
    ) -> None:
        self.firefox = FakeFirefox(launch_impl)
        self.stop_error = stop_error
        self.stop_calls = 0

    async def stop(self) -> None:
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error


class FakePlaywrightStarter:
    def __init__(self, playwright: FakePlaywright) -> None:
        self._playwright = playwright

    async def start(self) -> FakePlaywright:
        return self._playwright


def _make_xvfb(display_number: int = 91, pid: int = 7001) -> XvfbProcess:
    return XvfbProcess(
        display=f":{display_number}",
        display_number=display_number,
        pid=pid,
        process=cast("subprocess.Popen[bytes]", FakePopen(pid=pid)),
    )


def _configure_temp_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[Path, Path, Path]:
    state_path = tmp_path / "state" / "login-twitter.json"
    log_path = tmp_path / "state" / "login-twitter.log"
    cookies_path = tmp_path / "cache" / "twitter-cookies.json"
    monkeypatch.setattr(login_module, "_PROC_ROOT", tmp_path / "proc")
    monkeypatch.setattr(login_module, "get_login_twitter_state_path", lambda: state_path)
    monkeypatch.setattr(login_module, "get_login_twitter_log_path", lambda: log_path)
    monkeypatch.setattr(login_module, "get_twitter_cookies_path", lambda: cookies_path)
    monkeypatch.setattr(login_module, "LOGIN_POLL_INTERVAL_SEC", 0.01)
    monkeypatch.setattr(login_module, "_X11VNC_POLL_INTERVAL_SEC", 0.005)
    return state_path, log_path, cookies_path


def _mock_identities(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        login_module,
        "_process_identity",
        lambda pid, *_args, **_kwargs: f"12345678-1234-4321-8765-123456789abc:{pid}:1:2:3:4",
    )


def _install_linux_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    xvfb: XvfbProcess,
    x11vnc_process: FakePopen,
    browser: FakeBrowser,
    playwright: FakePlaywright | None = None,
    stop_xvfb_result: bool = True,
    x11vnc_ready: bool = True,
) -> dict[str, Any]:
    recorded: dict[str, Any] = {
        "xvfb_start_calls": [],
        "xvfb_stop_calls": [],
        "x11vnc_popen_calls": [],
        "x11vnc_run_calls": [],
        "build_launch_calls": [],
    }
    fake_pw = playwright or FakePlaywright(launch_impl=lambda _kw: browser)

    monkeypatch.setattr(
        login_module.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in {"Xvfb", "x11vnc"} else None,
    )
    monkeypatch.setattr(
        login_module, "is_vnc_port_in_use", lambda port=VNC_PORT, host=VNC_HOST: False
    )
    monkeypatch.setattr(login_module, "prepare_camoufox_launch", lambda: "/opt/camoufox")

    def fake_start_xvfb(**kwargs: Any) -> XvfbProcess:
        recorded["xvfb_start_calls"].append(kwargs)
        log_file = kwargs.get("log_file")
        if log_file is not None:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with log_file.open("ab") as handle:
                handle.write(b"xvfb-started\n")
        return xvfb

    def fake_stop_xvfb(proc: XvfbProcess) -> bool:
        recorded["xvfb_stop_calls"].append(proc)
        return stop_xvfb_result

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        _mock_identities(monkeypatch)
        recorded["x11vnc_popen_calls"].append({"cmd": cmd, "kwargs": kwargs})
        stderr_handle = kwargs.get("stderr")
        if stderr_handle is not None:
            stderr_handle.write(b"x11vnc-started\n")
            stderr_handle.flush()
        return x11vnc_process

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded["x11vnc_run_calls"].append({"cmd": cmd, "kwargs": kwargs})
        if cmd[-1] == "nodeny":
            return subprocess.CompletedProcess(cmd, 0, stdout="ack=1", stderr="")
        if x11vnc_ready:
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=f"aro=pid:{x11vnc_process.pid}\n",
                stderr="",
            )
        return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="not ready")

    def fake_build_launch_options(**kwargs: Any) -> dict[str, Any]:
        recorded["build_launch_calls"].append(kwargs)
        return {
            "headless": kwargs["headless"],
            "executable_path": kwargs["executable_path"],
            "env": {"DISPLAY": kwargs["virtual_display"]} if kwargs["virtual_display"] else {},
        }

    monkeypatch.setattr(login_module, "start_xvfb", fake_start_xvfb)
    monkeypatch.setattr(login_module, "stop_xvfb", fake_stop_xvfb)
    monkeypatch.setattr(login_module.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(login_module.subprocess, "run", fake_run)
    monkeypatch.setattr(login_module, "_can_bind_tcp", lambda host, port: not x11vnc_ready)
    monkeypatch.setattr(login_module, "verify_vnc_listeners", lambda pid: None)
    monkeypatch.setattr(session_module, "build_launch_options", fake_build_launch_options)
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(fake_pw),
    )

    recorded["playwright"] = fake_pw
    return recorded


def test_login_constants_match_spec() -> None:
    assert VNC_HOST == "127.0.0.1"
    assert VNC_PORT == 5900
    assert VNC_ENDPOINT == "127.0.0.1:5900"
    assert X11VNC_STARTUP_TIMEOUT_SEC == 10.0
    assert LOGIN_WAIT_TIMEOUT_SEC == 600.0
    assert LOGIN_POLL_INTERVAL_SEC == 5.0
    assert TWITTER_LOGIN_URL == "https://x.com/login"


def test_login_state_roundtrip_and_removal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _mock_identities(monkeypatch)
    state_path = tmp_path / "nested" / "login-twitter.json"
    expected = LoginTwitterState(pid=101, x11vnc_pid=202, xvfb_pid=303, display=":99")

    assert read_login_state(state_path) is None

    write_login_state(expected, state_path)
    assert read_login_state(state_path) == expected

    updated = LoginTwitterState(pid=102, x11vnc_pid=203, xvfb_pid=304, display=":100")
    write_login_state(updated, state_path)
    assert read_login_state(state_path) == updated

    remove_login_state(state_path)
    assert state_path.exists() is False
    remove_login_state(state_path)


@pytest.mark.parametrize(
    "raw_content",
    [
        "not json",
        "[]",
        "{}",
        json.dumps({"pid": 0, "x11vnc_pid": 2, "xvfb_pid": 3, "display": ":99"}),
        json.dumps({"pid": True, "x11vnc_pid": 2, "xvfb_pid": 3, "display": ":99"}),
        json.dumps({"pid": 1, "x11vnc_pid": -2, "xvfb_pid": 3, "display": ":99"}),
        json.dumps({"pid": 1, "x11vnc_pid": 2, "xvfb_pid": 3, "display": "99"}),
        json.dumps({"pid": 1, "x11vnc_pid": 2, "xvfb_pid": 3, "display": "-flag"}),
    ],
)
def test_read_login_state_returns_none_for_invalid_payloads(
    tmp_path: Path,
    raw_content: str,
) -> None:
    state_path = tmp_path / "login-twitter.json"
    state_path.write_text(raw_content, encoding="utf-8")

    assert read_login_state(state_path) is None, f"raw_content: {raw_content!r}"


def test_is_vnc_port_in_use_detects_active_and_free_tcp_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        bound_port = listener.getsockname()[1]
        assert is_vnc_port_in_use(port=bound_port, host="127.0.0.1") is True

    assert is_vnc_port_in_use(port=bound_port, host="127.0.0.1") is False


async def test_run_login_twitter_linux_happy_path_writes_state_and_saves_cookies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, log_path, cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    cookies_path.parent.mkdir(parents=True, exist_ok=True)
    cookies_path.write_text('{"old": "cookie"}', encoding="utf-8")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")

    state_seen_during_goto: list[LoginTwitterState | None] = []
    xvfb = _make_xvfb(display_number=91, pid=7001)
    x11vnc_proc = FakePopen(pid=8001)

    context = FakeContext(
        on_goto=lambda _url, _kw: state_seen_during_goto.append(read_login_state(state_path)),
        cookie_batches=[
            [{"name": "auth_token", "value": "", "domain": ".x.com"}],
            [{"name": "auth_token", "value": "foreign", "domain": ".example.com"}],
            [{"name": "auth_token", "value": "missing-domain"}],
            [{"name": "auth_token", "value": "subdomain", "domain": "other.x.com"}],
            [{"name": "auth_token", "value": "spoof", "domain": "notx.com"}],
            [
                {"name": "auth_token", "value": "legacy-tok", "domain": ".twitter.com"},
                {"name": "auth_token", "value": "fresh-tok", "domain": ".x.com"},
                {"name": "ct0", "value": "csrf-val", "domain": ".x.com", "path": "/settings"},
                {"name": "twid", "value": "u=123", "domain": ".twitter.com"},
                {"name": "ignored", "value": "nope", "domain": ".google.com"},
            ],
        ],
    )
    browser = FakeBrowser(context)
    recorded = _install_linux_fakes(
        monkeypatch,
        xvfb=xvfb,
        x11vnc_process=x11vnc_proc,
        browser=browser,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert out_stream.getvalue() == f"Logged in. Cookies saved to {cookies_path}\n"

    err_output = err_stream.getvalue()
    assert "Waiting for X login" in err_output
    assert VNC_ENDPOINT in err_output
    assert "stealthserp display show" in err_output
    assert "stealthserp display hide" in err_output

    assert state_seen_during_goto == [
        LoginTwitterState(pid=os.getpid(), x11vnc_pid=8001, xvfb_pid=7001, display=":91")
    ]
    assert state_path.exists() is False

    if sys.platform == "win32":
        ntsecuritycon = importlib.import_module("ntsecuritycon")
        win32security = importlib.import_module("win32security")

        security = win32security.GetNamedSecurityInfo(
            str(cookies_path),
            win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
        )
        acl = security.GetSecurityDescriptorDacl()
        assert acl.GetAceCount() == 1
        assert acl.GetAce(0)[1] == ntsecuritycon.FILE_ALL_ACCESS
        assert acl.GetAce(0)[2] == security.GetSecurityDescriptorOwner()
    else:
        assert stat.S_IMODE(cookies_path.stat().st_mode) == 0o600
    saved_cookies = json.loads(cookies_path.read_text(encoding="utf-8"))
    assert saved_cookies == {
        "auth_token": "fresh-tok",
        "ct0": "csrf-val",
        "twid": "u=123",
    }

    assert recorded["xvfb_start_calls"][0]["log_file"] == log_path
    assert recorded["xvfb_start_calls"][0]["stderr_to_devnull"] is False
    assert recorded["x11vnc_popen_calls"][0]["cmd"] == [
        "/usr/bin/x11vnc",
        "-display",
        ":91",
        "-localhost",
        "-deny_all",
        "-rfbport",
        "5900",
        "-forever",
        "-shared",
        "-nopw",
    ]
    assert "WAYLAND_DISPLAY" not in recorded["x11vnc_popen_calls"][0]["kwargs"]["env"]
    assert [call["cmd"] for call in recorded["x11vnc_run_calls"]] == [
        ["/usr/bin/x11vnc", "-display", ":91", "-Q", "pid"],
        ["/usr/bin/x11vnc", "-display", ":91", "-sync", "-R", "nodeny"],
    ]
    assert log_path.read_bytes() == b"xvfb-started\nx11vnc-started\n"
    assert recorded["build_launch_calls"] == [
        {
            "headless": False,
            "virtual_display": ":91",
            "executable_path": "/opt/camoufox",
        }
    ]
    assert context.page.goto_calls == [
        (TWITTER_LOGIN_URL, {"wait_until": "domcontentloaded", "timeout": 30_000.0})
    ]
    assert context.cookie_calls == [[]] * 6
    assert browser.close_calls == 1
    assert recorded["playwright"].stop_calls == 1
    assert x11vnc_proc.terminated is True
    assert recorded["xvfb_stop_calls"] == [xvfb]


@pytest.mark.parametrize(
    ("available_bins", "expected_missing"),
    [
        ({"x11vnc"}, "Xvfb"),
        ({"Xvfb"}, "x11vnc"),
        (set(), "Xvfb and x11vnc"),
    ],
)
async def test_run_login_twitter_linux_fails_when_dependencies_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    available_bins: set[str],
    expected_missing: str,
) -> None:
    _configure_temp_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(
        login_module.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in available_bins else None,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert expected_missing in err_lines[0]


@pytest.mark.parametrize("phase", ["_prepare_linux_state", "_cleanup_resources"])
async def test_linux_login_rejects_duplicates_through_preparation_and_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, phase: str
) -> None:
    state_path, _, _ = _configure_temp_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(login_module.shutil, "which", lambda name: f"/usr/bin/{name}")

    async def fail_preparation(path: Path) -> None:
        raise login_module.LoginTwitterError("Preparation failed.")

    monkeypatch.setattr(login_module, "_prepare_linux_state", fail_preparation)
    original = getattr(login_module, phase)
    duplicate_err = io.StringIO()

    async def try_duplicate(arg: Any) -> Any:
        monkeypatch.setattr(login_module, phase, original)
        assert not state_path.exists()
        assert await run_login_twitter(platform="linux", stderr=duplicate_err) == 1
        return await original(arg)

    monkeypatch.setattr(login_module, phase, try_duplicate)
    assert await run_login_twitter(platform="linux", stderr=io.StringIO()) == 1
    assert duplicate_err.getvalue() == "login twitter is already running.\n"

    err = io.StringIO()
    assert await run_login_twitter(platform="linux", stderr=err) == 1
    assert err.getvalue() == "Preparation failed.\n"


async def test_run_login_twitter_linux_rejects_already_running_instance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path, _cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    _mock_identities(monkeypatch)
    write_login_state(
        LoginTwitterState(pid=4444, x11vnc_pid=4445, xvfb_pid=4446, display=":92"),
        state_path,
    )
    monkeypatch.setattr(login_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(login_module, "is_pid_alive", lambda pid: pid == 4444)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == "login twitter is already running.\n"
    assert state_path.exists() is True


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process identity")
async def test_run_login_twitter_linux_cleans_up_stale_state_and_proceeds(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _, cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    alive_pids = {5501, 5502}
    stopped_pids: list[int] = []

    def fake_send_signal(pidfd: int, sig: int) -> None:
        assert state_path.exists()
        assert sig == signal.SIGTERM
        stopped_pids.append(opened_pids[pidfd])
        alive_pids.remove(opened_pids[pidfd])

    def check_port(*_args: Any) -> bool:
        assert not alive_pids
        assert not state_path.exists()
        return False

    opened_pids: dict[int, int] = {}

    def open_pid(pid: int) -> int:
        pidfd = os.open(os.devnull, os.O_RDONLY)
        opened_pids[pidfd] = pid
        return pidfd

    context = FakeContext(
        cookie_batches=[[{"name": "auth_token", "value": "tok-1", "domain": ".twitter.com"}]]
    )
    browser = FakeBrowser(context)
    _install_linux_fakes(
        monkeypatch,
        xvfb=_make_xvfb(display_number=94, pid=7002),
        x11vnc_process=FakePopen(pid=8002),
        browser=browser,
    )
    monkeypatch.setattr(login_module, "is_pid_alive", lambda pid: pid in alive_pids)
    monkeypatch.setattr(login_module, "is_vnc_port_in_use", check_port)
    monkeypatch.setattr(os, "pidfd_open", open_pid, raising=False)
    monkeypatch.setattr(signal, "pidfd_send_signal", fake_send_signal, raising=False)
    _write_process_state(monkeypatch, state_path)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert stopped_pids == [5501, 5502]
    assert out_stream.getvalue() == f"Logged in. Cookies saved to {cookies_path}\n"
    assert state_path.exists() is False


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process identity")
def test_pidfd_confirms_exit_even_if_pid_still_appears_alive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, _, _ = _configure_temp_paths(monkeypatch, tmp_path)
    _write_process_state(monkeypatch, state_path)
    identity = json.loads(state_path.read_text())["x11vnc_identity"]
    monkeypatch.setattr(
        os, "pidfd_open", lambda pid: os.open(os.devnull, os.O_RDONLY), raising=False
    )
    send_signal = Mock()
    monkeypatch.setattr(signal, "pidfd_send_signal", send_signal, raising=False)
    monkeypatch.setattr(login_module, "is_pid_alive", lambda pid: True)

    assert login_module._stop_stale_helper(5501, "x11vnc", ":93", identity)
    assert send_signal.call_count == 1
    assert send_signal.call_args.args[1] == signal.SIGTERM


def _write_process_state(monkeypatch: pytest.MonkeyPatch, state_path: Path) -> None:
    proc = login_module._PROC_ROOT
    boot_file = proc / "sys/kernel/random/boot_id"
    boot_file.parent.mkdir(parents=True)
    boot_file.write_text("12345678-1234-4321-8765-123456789abc")
    log = login_module.get_login_twitter_log_path()
    log.parent.mkdir(parents=True)
    log.touch()
    for pid, name, args in (
        (5500, "python", b"python\0"),
        (5501, "x11vnc", b"x11vnc\0-display\0:93\0"),
        (5502, "Xvfb", b"Xvfb\0:93\0"),
    ):
        helper = proc / str(pid)
        (helper / "fd").mkdir(parents=True)
        (helper / "fd/2").hardlink_to(log)
        (proc / name).touch()
        (helper / "exe").hardlink_to(proc / name)
        (helper / "cmdline").write_bytes(args)
        (helper / "stat").write_text(f"{pid} ({name}) S 5500 " + "0 " * 17 + "123456")
    monkeypatch.setattr(login_module.shutil, "which", lambda name: str(proc / name))
    write_login_state(
        LoginTwitterState(pid=5500, x11vnc_pid=5501, xvfb_pid=5502, display=":93"), state_path
    )


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process identity")
@pytest.mark.parametrize("pid", [5500, 5501, 5502])
async def test_login_ignores_reused_pids_without_signalling_replacements(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pid: int
) -> None:
    state_path, _, _ = _configure_temp_paths(monkeypatch, tmp_path)
    _write_process_state(monkeypatch, state_path)
    proc = login_module._PROC_ROOT / str(pid)
    (proc / "stat").write_text(f"{pid} (replacement) S 1 " + "0 " * 17 + "123457")
    (proc / "exe").unlink()
    monkeypatch.setattr(login_module, "is_pid_alive", lambda candidate: candidate == pid)
    send_signal = Mock()
    monkeypatch.setattr(signal, "pidfd_send_signal", send_signal, raising=False)
    monkeypatch.setattr(login_module, "is_vnc_port_in_use", lambda *_: True)

    stderr = io.StringIO()
    assert await run_login_twitter(platform="linux", stderr=stderr) == 1
    assert stderr.getvalue() == "VNC port 5900 is already in use.\n"
    assert not state_path.exists()
    send_signal.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process identity")
@pytest.mark.parametrize(
    "mismatch", ["owner", "executable", "unreadable", "missing", "invalid", "invalid-boot"]
)
async def test_login_preserves_state_when_login_identity_is_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mismatch: str
) -> None:
    state_path, _, _ = _configure_temp_paths(monkeypatch, tmp_path)
    _write_process_state(monkeypatch, state_path)
    login = login_module._PROC_ROOT / "5500"
    if mismatch == "owner":
        monkeypatch.setattr(os, "geteuid", lambda: -1)
    elif mismatch == "executable":
        (login / "exe").unlink()
        (login / "exe").touch()
    elif mismatch == "unreadable":
        (login / "stat").unlink()
    else:
        payload = json.loads(state_path.read_text())
        if mismatch == "missing":
            payload.pop("login_identity", None)
        elif mismatch == "invalid-boot":
            payload["login_identity"] = "invalid:5500:123456:1:2:3"
        else:
            payload["login_identity"] = "invalid"
        state_path.write_text(json.dumps(payload))

    original = state_path.read_bytes()
    monkeypatch.setattr(login_module, "is_pid_alive", lambda pid: True)
    stop = Mock()
    monkeypatch.setattr(login_module, "_stop_stale_helper", stop)
    monkeypatch.setattr(login_module, "is_vnc_port_in_use", lambda *_: pytest.fail("port probe"))
    stderr = io.StringIO()
    assert await run_login_twitter(platform="linux", stderr=stderr) == 1
    assert len(stderr.getvalue().splitlines()) == 1
    assert "Cannot verify" in stderr.getvalue()
    assert state_path.read_bytes() == original
    stop.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process identity")
@pytest.mark.parametrize("action", ["show", "hide"])
@pytest.mark.parametrize("pid", [5500, 5501])
@pytest.mark.parametrize("mismatch", ["start", "executable", "missing"])
def test_display_rejects_reused_or_unverified_login_and_x11vnc(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    action: Literal["show", "hide"],
    pid: int,
    mismatch: str,
) -> None:
    state_path, _, _ = _configure_temp_paths(monkeypatch, tmp_path)
    _write_process_state(monkeypatch, state_path)
    proc = login_module._PROC_ROOT / str(pid)
    if mismatch == "start":
        (proc / "stat").write_text(f"{pid} (replacement) S 5500 " + "0 " * 17 + "123457")
    elif mismatch == "executable":
        (proc / "exe").unlink()
        (proc / "exe").touch()
    else:
        payload = json.loads(state_path.read_text())
        payload.pop("login_identity" if pid == 5500 else "x11vnc_identity", None)
        state_path.write_text(json.dumps(payload))

    monkeypatch.setattr(login_module, "is_pid_alive", lambda pid: True)
    monkeypatch.setattr(display_module, "get_state_dir", lambda: tmp_path / "empty-state")
    monkeypatch.setattr(login_module, "read_vnc_listeners", lambda: [("127.0.0.1", "123")])
    monkeypatch.setattr(login_module, "verify_vnc_listeners", lambda pid: None)
    command = Mock(side_effect=AssertionError("unexpected display command"))
    monkeypatch.setattr(subprocess, "run", command)
    stderr = io.StringIO()
    assert run_display(action, stderr=stderr) == 1
    if action == "hide":
        expected = (
            f"Cannot identify the x11vnc listening on {login_module.VNC_ENDPOINT}: "
            "it does not belong to login twitter or serve.\n"
        )
    elif mismatch == "start":
        expected = "Nothing to show: no login twitter or serve is running on a virtual display.\n"
    else:
        expected = "Cannot verify the running login twitter screen.\n"
    assert stderr.getvalue() == expected
    command.assert_not_called()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process identity")
@pytest.mark.parametrize("mismatch", ["display", "executable", "log", "no-identity"])
async def test_stale_login_does_not_signal_unverified_processes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mismatch: str
) -> None:
    state_path, _, _ = _configure_temp_paths(monkeypatch, tmp_path)
    _write_process_state(monkeypatch, state_path)
    helper = login_module._PROC_ROOT / "5501"
    if mismatch == "display":
        (helper / "cmdline").write_bytes(b"x11vnc\0-display\0:94\0")
    elif mismatch == "executable":
        (helper / "exe").unlink()
        (helper / "exe").touch()
    elif mismatch == "log":
        (helper / "fd/2").unlink()
        (helper / "fd/2").touch()
    else:
        payload = json.loads(state_path.read_text())
        del payload["x11vnc_identity"]
        state_path.write_text(json.dumps(payload))

    original = state_path.read_bytes()
    send_signal = Mock()
    monkeypatch.setattr(login_module, "is_pid_alive", lambda pid: pid == 5501)
    monkeypatch.setattr(
        os, "pidfd_open", lambda pid: os.open(os.devnull, os.O_RDONLY), raising=False
    )
    monkeypatch.setattr(signal, "pidfd_send_signal", send_signal, raising=False)
    stderr = io.StringIO()
    stdout = io.StringIO()
    assert await run_login_twitter(platform="linux", stdout=stdout, stderr=stderr) == 1
    assert not stdout.getvalue()
    assert len(stderr.getvalue().splitlines()) == 1
    assert state_path.read_bytes() == original
    send_signal.assert_not_called()


@pytest.mark.parametrize(
    "contents",
    [
        b"{corrupt json",
        b"\xff",
        b'{"x11vnc_pid": 5601, "xvfb_pid": 5602, "display": "invalid"}',
    ],
)
async def test_login_preserves_corrupt_state_without_signalling_any_pid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, contents: bytes
) -> None:
    state_path, _, _ = _configure_temp_paths(monkeypatch, tmp_path)
    state_path.parent.mkdir(parents=True)
    state_path.write_bytes(contents)
    monkeypatch.setattr(login_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        login_module, "is_pid_alive", lambda pid: pytest.fail("unexpected PID probe")
    )
    monkeypatch.setattr(
        login_module, "is_vnc_port_in_use", lambda *args: pytest.fail("unexpected port probe")
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    assert await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream) == 1
    assert out_stream.getvalue() == ""
    assert len(err_stream.getvalue().splitlines()) == 1
    assert state_path.read_bytes() == contents


async def test_run_login_twitter_linux_keeps_state_when_stale_process_cannot_be_stopped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path, _cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    _mock_identities(monkeypatch)
    write_login_state(
        LoginTwitterState(pid=6600, x11vnc_pid=6601, xvfb_pid=6602, display=":96"),
        state_path,
    )
    monkeypatch.setattr(login_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(login_module, "is_pid_alive", lambda pid: pid in {6601, 6602})
    monkeypatch.setattr(login_module, "_stop_stale_helper", lambda pid, *_args: pid == 6601)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "6602" in err_lines[0]
    assert state_path.exists() is True


async def test_run_login_twitter_linux_rejects_port_5900_in_use(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_temp_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(login_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        login_module, "is_vnc_port_in_use", lambda port=VNC_PORT, host=VNC_HOST: True
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == "VNC port 5900 is already in use.\n"


async def test_run_login_twitter_linux_cleans_up_xvfb_when_x11vnc_exits_early(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path, _cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    xvfb = _make_xvfb(display_number=97, pid=7004)
    x11vnc_proc = FakePopen(pid=8004, poll_results=[1])
    recorded = _install_linux_fakes(
        monkeypatch,
        xvfb=xvfb,
        x11vnc_process=x11vnc_proc,
        browser=FakeBrowser(FakeContext()),
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "x11vnc exited with code 1" in err_lines[0]
    assert recorded["xvfb_stop_calls"] == [xvfb]
    assert state_path.exists() is False


async def test_run_login_twitter_linux_cleans_up_when_x11vnc_times_out(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path, _cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(login_module, "X11VNC_STARTUP_TIMEOUT_SEC", 0.03)
    xvfb = _make_xvfb(display_number=98, pid=7005)
    x11vnc_proc = FakePopen(pid=8005)
    recorded = _install_linux_fakes(
        monkeypatch,
        xvfb=xvfb,
        x11vnc_process=x11vnc_proc,
        browser=FakeBrowser(FakeContext()),
        x11vnc_ready=False,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "did not become ready" in err_lines[0]
    assert x11vnc_proc.terminated is True
    assert recorded["xvfb_stop_calls"] == [xvfb]
    assert state_path.exists() is False


async def test_login_stops_helpers_without_opening_unverified_vnc(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, _, _ = _configure_temp_paths(monkeypatch, tmp_path)
    xvfb = _make_xvfb()
    process = FakePopen()
    recorded = _install_linux_fakes(
        monkeypatch, xvfb=xvfb, x11vnc_process=process, browser=FakeBrowser(FakeContext())
    )

    def fail_verification(pid: int) -> None:
        assert pid == process.pid
        raise login_module.LoginTwitterError("Cannot verify VNC listeners.")

    monkeypatch.setattr(login_module, "verify_vnc_listeners", fail_verification)
    stderr = io.StringIO()
    assert await run_login_twitter(platform="linux", stdout=io.StringIO(), stderr=stderr) == 1
    assert stderr.getvalue() == "Cannot verify VNC listeners.\n"
    assert [call["cmd"][-1] for call in recorded["x11vnc_run_calls"]] == ["pid"]
    assert recorded["build_launch_calls"] == []
    assert process.terminated
    assert recorded["xvfb_stop_calls"] == [xvfb]
    assert not state_path.exists()


async def test_cancelling_vnc_verification_waits_for_cleanup_without_opening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, log_path, _ = _configure_temp_paths(monkeypatch, tmp_path)
    process = FakePopen()
    recorded = _install_linux_fakes(
        monkeypatch, xvfb=_make_xvfb(), x11vnc_process=process, browser=FakeBrowser(FakeContext())
    )
    loop = asyncio.get_running_loop()
    verifying = asyncio.Event()
    release = threading.Event()

    def wait_for_cancel(pid: int) -> None:
        loop.call_soon_threadsafe(verifying.set)
        assert release.wait(timeout=2)

    monkeypatch.setattr(login_module, "verify_vnc_listeners", wait_for_cancel)
    starting = asyncio.create_task(
        login_module._start_x11vnc_async(
            x11vnc_executable="x11vnc", display=":91", log_file=log_path, startup_timeout_sec=10
        )
    )
    await asyncio.wait_for(verifying.wait(), timeout=2)
    starting.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await starting
    assert process.terminated
    assert [call["cmd"][-1] for call in recorded["x11vnc_run_calls"]] == ["pid"]


async def test_run_login_twitter_excludes_camoufox_install_from_launch_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _state_path, _log_path, cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(login_module, "BROWSER_LAUNCH_TIMEOUT_SEC", 0.08)

    context = FakeContext(
        cookie_batches=[[{"name": "auth_token", "value": "tok-install", "domain": ".x.com"}]]
    )
    _install_linux_fakes(
        monkeypatch,
        xvfb=_make_xvfb(display_number=99, pid=7006),
        x11vnc_process=FakePopen(pid=8006),
        browser=FakeBrowser(context),
    )

    def slow_install() -> str:
        time.sleep(0.12)
        return "/opt/camoufox"

    monkeypatch.setattr(login_module, "prepare_camoufox_launch", slow_install)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert out_stream.getvalue() == f"Logged in. Cookies saved to {cookies_path}\n"


@pytest.mark.parametrize("late_reply", [False, True])
async def test_cookie_read_cannot_outlast_login_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, late_reply: bool
) -> None:
    state_path, _, cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(login_module, "LOGIN_WAIT_TIMEOUT_SEC", 0.02)

    clock = [0.0]
    monkeypatch.setattr(login_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def slow_read(_urls: list[str]) -> list[dict[str, Any]]:
        if late_reply:
            clock[0] += 0.04
        else:
            await asyncio.sleep(1)
        return [{"name": "auth_token", "value": "late", "domain": "x.com"}]

    browser = FakeBrowser(FakeContext(on_cookies=slow_read))
    _install_linux_fakes(
        monkeypatch, xvfb=_make_xvfb(), x11vnc_process=FakePopen(), browser=browser
    )
    stderr = io.StringIO()
    async with asyncio.timeout(0.5):
        assert await run_login_twitter(platform="linux", stdout=io.StringIO(), stderr=stderr) == 1
    assert "Timed out waiting for X login" in stderr.getvalue()
    assert not cookies_path.exists()
    assert not state_path.exists()


async def test_poll_interval_is_measured_between_cookie_read_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure_temp_paths(monkeypatch, tmp_path)
    clock = [0.0]
    starts: list[float] = []

    def read_cookies(_urls: list[str]) -> list[dict[str, Any]]:
        starts.append(clock[0])
        clock[0] += 1.0
        if len(starts) == 3:
            return [{"name": "auth_token", "value": "sample", "domain": ".twitter.com"}]
        return []

    async def advance(delay: float) -> None:
        clock[0] += delay

    browser = FakeBrowser(FakeContext(on_cookies=read_cookies))
    _install_linux_fakes(
        monkeypatch, xvfb=_make_xvfb(), x11vnc_process=FakePopen(), browser=browser
    )
    monkeypatch.setattr(login_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(login_module, "LOGIN_POLL_INTERVAL_SEC", 5.0)
    monkeypatch.setattr(login_module.asyncio, "sleep", advance)
    assert (
        await run_login_twitter(platform="linux", stdout=io.StringIO(), stderr=io.StringIO()) == 0
    )
    assert starts == [0.0, 5.0, 10.0]


def test_x11vnc_query_uses_remaining_budget_and_rejects_late_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, log_path, _ = _configure_temp_paths(monkeypatch, tmp_path)
    process = FakePopen()
    _install_linux_fakes(
        monkeypatch, xvfb=_make_xvfb(), x11vnc_process=process, browser=FakeBrowser(FakeContext())
    )
    clock = [0.0]
    timeouts: list[float] = []

    def late_query(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeouts.append(kwargs["timeout"])
        clock[0] = 0.11
        return subprocess.CompletedProcess(cmd, 0, stdout=f"aro=pid:{process.pid}")

    monkeypatch.setattr(login_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(login_module.subprocess, "run", late_query)
    with pytest.raises(login_module.LoginTwitterError, match="did not become ready"):
        login_module._start_x11vnc_guarded(threading.Event(), "x11vnc", ":91", log_path, 0.1)
    assert timeouts == [0.1]
    assert process.terminated


def test_x11vnc_open_uses_remaining_budget_and_rejects_late_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, log_path, _ = _configure_temp_paths(monkeypatch, tmp_path)
    process = FakePopen()
    _install_linux_fakes(
        monkeypatch, xvfb=_make_xvfb(), x11vnc_process=process, browser=FakeBrowser(FakeContext())
    )
    clock = [0.0]
    timeouts: list[float] = []

    def late_open(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[-1] == "pid":
            clock[0] = 0.06
            return subprocess.CompletedProcess(cmd, 0, stdout=f"aro=pid:{process.pid}")
        timeouts.append(kwargs["timeout"])
        clock[0] = 0.11
        return subprocess.CompletedProcess(cmd, 0, stdout="ack=1", stderr="")

    monkeypatch.setattr(login_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(login_module.subprocess, "run", late_open)
    with pytest.raises(login_module.LoginTwitterError, match="did not become ready"):
        login_module._start_x11vnc_guarded(threading.Event(), "x11vnc", ":91", log_path, 0.1)
    assert timeouts == [pytest.approx(0.04)]
    assert process.terminated


async def test_run_login_twitter_linux_times_out_waiting_for_auth_token(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path, cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(login_module, "LOGIN_WAIT_TIMEOUT_SEC", 0.04)

    xvfb = _make_xvfb(display_number=100, pid=7007)
    x11vnc_proc = FakePopen(pid=8007)
    browser = FakeBrowser(FakeContext())
    recorded = _install_linux_fakes(
        monkeypatch,
        xvfb=xvfb,
        x11vnc_process=x11vnc_proc,
        browser=browser,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert cookies_path.exists() is False
    assert state_path.exists() is False
    assert "Timed out waiting for X login" in err_stream.getvalue()
    assert browser.close_calls == 1
    assert x11vnc_proc.terminated is True
    assert recorded["xvfb_stop_calls"] == [xvfb]


async def test_run_login_twitter_linux_preserves_state_and_warns_when_cleanup_incomplete(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path, cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    context = FakeContext(
        cookie_batches=[[{"name": "auth_token", "value": "tok-warn", "domain": ".x.com"}]]
    )
    _install_linux_fakes(
        monkeypatch,
        xvfb=_make_xvfb(display_number=101, pid=7008),
        x11vnc_process=FakePopen(pid=8008),
        browser=FakeBrowser(context),
        stop_xvfb_result=False,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert out_stream.getvalue() == f"Logged in. Cookies saved to {cookies_path}\n"
    assert state_path.exists() is True
    err_output = err_stream.getvalue()
    assert "Warning:" in err_output
    assert "Failed to stop Xvfb" in err_output


async def test_cancelling_after_xvfb_start_stops_display_before_login_exits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_temp_paths(monkeypatch, tmp_path)
    xvfb = _make_xvfb()
    recorded = _install_linux_fakes(
        monkeypatch,
        xvfb=xvfb,
        x11vnc_process=FakePopen(pid=8001),
        browser=FakeBrowser(FakeContext()),
    )
    to_thread = asyncio.to_thread

    async def interrupt_after_worker(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        result = await to_thread(func, *args, **kwargs)
        if result is xvfb:
            # Deliver cancellation after the worker returns but before login gets the display.
            login_task.cancel()
            await asyncio.sleep(0)
        return result

    monkeypatch.setattr(asyncio, "to_thread", interrupt_after_worker)
    login_task = asyncio.create_task(run_login_twitter(platform="linux"))
    with pytest.raises(asyncio.CancelledError):
        await login_task

    assert recorded["xvfb_stop_calls"] == [xvfb]
    assert recorded["x11vnc_popen_calls"] == []


@pytest.mark.parametrize(
    ("sig", "expected_exit_code"),
    [
        (signal.SIGINT, 130),
        (signal.SIGTERM, 143),
        *([(signal.SIGHUP, 129)] if hasattr(signal, "SIGHUP") else []),
    ],
)
async def test_run_login_twitter_returns_signal_exit_code_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    sig: signal.Signals,
    expected_exit_code: int,
) -> None:
    state_path, _log_path, cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(login_module, "LOGIN_POLL_INTERVAL_SEC", 5.0)

    signal_sent = False

    def send_signal_on_first_poll(_urls: list[str]) -> list[dict[str, Any]]:
        nonlocal signal_sent
        if not signal_sent:
            signal_sent = True
            signal.raise_signal(sig)
        return []

    xvfb = _make_xvfb(display_number=102, pid=7009)
    x11vnc_proc = FakePopen(pid=8009)
    browser = FakeBrowser(FakeContext(on_cookies=send_signal_on_first_poll))
    recorded = _install_linux_fakes(
        monkeypatch,
        xvfb=xvfb,
        x11vnc_process=x11vnc_proc,
        browser=browser,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == expected_exit_code
    assert out_stream.getvalue() == ""
    assert cookies_path.exists() is False
    assert state_path.exists() is False
    assert browser.close_calls == 1
    assert recorded["playwright"].stop_calls == 1
    assert x11vnc_proc.terminated is True
    assert recorded["xvfb_stop_calls"] == [xvfb]


@pytest.mark.parametrize("desktop_platform", ["darwin", "win32"])
async def test_run_login_twitter_desktop_skips_xvfb_x11vnc_state_and_log(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    desktop_platform: str,
) -> None:
    state_path, log_path, cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    _mock_identities(monkeypatch)
    write_login_state(
        LoginTwitterState(pid=os.getpid(), x11vnc_pid=9991, xvfb_pid=9992, display=":99"),
        state_path,
    )

    build_calls: list[dict[str, Any]] = []
    context = FakeContext(
        cookie_batches=[[{"name": "auth_token", "value": "desktop-tok", "domain": ".x.com"}]]
    )
    browser = FakeBrowser(context)
    fake_pw = FakePlaywright(launch_impl=lambda _kw: browser)

    monkeypatch.setattr(login_module, "prepare_camoufox_launch", lambda: "/Applications/Camoufox")
    monkeypatch.setattr(
        session_module,
        "build_launch_options",
        lambda **kwargs: (
            build_calls.append(kwargs),
            {"headless": kwargs["headless"], "executable_path": kwargs["executable_path"]},
        )[1],
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(fake_pw),
    )

    def fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Linux-only helper must not be called on macOS/Windows")

    monkeypatch.setattr(login_module, "get_login_twitter_state_path", fail_if_called)
    monkeypatch.setattr(login_module, "start_xvfb", fail_if_called)
    monkeypatch.setattr(login_module.subprocess, "Popen", fail_if_called)
    monkeypatch.setattr(login_module, "is_vnc_port_in_use", fail_if_called)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(
        platform=desktop_platform,
        stdout=out_stream,
        stderr=err_stream,
    )

    assert exit_code == 0
    assert out_stream.getvalue() == f"Logged in. Cookies saved to {cookies_path}\n"
    assert build_calls == [
        {
            "headless": False,
            "virtual_display": None,
            "executable_path": "/Applications/Camoufox",
        }
    ]
    assert "Waiting for X login" in err_stream.getvalue()
    assert VNC_ENDPOINT not in err_stream.getvalue()
    assert "display show" not in err_stream.getvalue()
    assert log_path.exists() is False
    assert state_path.exists() is True
    assert json.loads(cookies_path.read_text(encoding="utf-8")) == {"auth_token": "desktop-tok"}
    assert browser.close_calls == 1
    assert fake_pw.stop_calls == 1


async def test_signal_during_cleanup_waits_for_all_helpers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path, _, _ = _configure_temp_paths(monkeypatch, tmp_path)
    context = FakeContext(
        cookie_batches=[[{"name": "auth_token", "value": "test", "domain": "x.com"}]]
    )
    browser = FakeBrowser(context)
    xvfb = _make_xvfb()
    vnc = FakePopen()
    recorded = _install_linux_fakes(monkeypatch, xvfb=xvfb, x11vnc_process=vnc, browser=browser)

    async def interrupt_close() -> None:
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(0.01)
        browser.connected = False

    monkeypatch.setattr(browser, "close", interrupt_close)
    stdout = io.StringIO()
    assert await run_login_twitter(platform="linux", stdout=stdout, stderr=io.StringIO()) == 130
    assert not browser.connected
    assert recorded["playwright"].stop_calls == 1
    assert vnc.terminated
    assert recorded["xvfb_stop_calls"] == [xvfb]
    assert not state_path.exists()
    assert stdout.getvalue() == ""


async def test_run_login_twitter_linux_cleans_up_when_browser_launch_times_out(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path, _cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(login_module, "BROWSER_LAUNCH_TIMEOUT_SEC", 0.05)

    async def hanging_launch(_kwargs: dict[str, Any]) -> FakeBrowser:
        await asyncio.sleep(10)
        return FakeBrowser(FakeContext())

    xvfb = _make_xvfb(display_number=104, pid=7011)
    x11vnc_proc = FakePopen(pid=8011)
    fake_pw = FakePlaywright(launch_impl=hanging_launch)
    recorded = _install_linux_fakes(
        monkeypatch,
        xvfb=xvfb,
        x11vnc_process=x11vnc_proc,
        browser=FakeBrowser(FakeContext()),
        playwright=fake_pw,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "Browser launch timed out" in err_lines[0]
    assert fake_pw.stop_calls == 1
    assert x11vnc_proc.terminated is True
    assert recorded["xvfb_stop_calls"] == [xvfb]
    assert state_path.exists() is False


async def test_run_login_twitter_linux_fails_promptly_when_browser_closes_during_wait(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path, _log_path, cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    xvfb = _make_xvfb(display_number=105, pid=7012)
    x11vnc_proc = FakePopen(pid=8012)
    context = FakeContext()
    browser = FakeBrowser(context)

    def disconnect_on_first_poll(_urls: list[str]) -> list[dict[str, Any]]:
        browser.connected = False
        return []

    context._on_cookies = disconnect_on_first_poll
    recorded = _install_linux_fakes(
        monkeypatch,
        xvfb=xvfb,
        x11vnc_process=x11vnc_proc,
        browser=browser,
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert cookies_path.exists() is False
    assert state_path.exists() is False
    assert "Browser closed before login completed." in err_stream.getvalue()
    assert x11vnc_proc.terminated is True
    assert recorded["xvfb_stop_calls"] == [xvfb]


async def test_run_login_twitter_desktop_warns_when_browser_close_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _state_path, _log_path, cookies_path = _configure_temp_paths(monkeypatch, tmp_path)
    context = FakeContext(
        cookie_batches=[[{"name": "auth_token", "value": "tok-close-err", "domain": ".x.com"}]]
    )
    browser = FakeBrowser(context, close_error=RuntimeError("close failed"))
    fake_pw = FakePlaywright(launch_impl=lambda _kw: browser)

    monkeypatch.setattr(login_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(
        session_module,
        "build_launch_options",
        lambda **_kwargs: {"headless": False},
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(fake_pw),
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = await run_login_twitter(platform="darwin", stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert out_stream.getvalue() == f"Logged in. Cookies saved to {cookies_path}\n"
    assert "Warning: Failed to close browser: close failed" in err_stream.getvalue()
