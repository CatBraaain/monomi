import io
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Literal

import pytest

from stealthserp import display as display_module
from stealthserp import login as login_module
from stealthserp.browser.xvfb import start_xvfb, stop_xvfb
from stealthserp.display import run_display
from stealthserp.login import VNC_ENDPOINT, LoginTwitterState, write_login_state


def _configure_state_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    state_path = tmp_path / "state" / "login-twitter.json"
    monkeypatch.setattr(login_module, "get_login_twitter_state_path", lambda: state_path)
    return state_path


def _pick_free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.parametrize("platform_name", ["darwin", "win32"])
@pytest.mark.parametrize("action", ["show", "hide"])
def test_run_display_fails_on_non_linux_platforms(
    monkeypatch: pytest.MonkeyPatch,
    platform_name: str,
    action: Literal["show", "hide"],
) -> None:
    def fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("x11vnc must not be called on non-Linux platforms")

    monkeypatch.setattr(display_module.subprocess, "run", fail_if_called)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display(
        action,
        platform=platform_name,
        stdout=out_stream,
        stderr=err_stream,
    )

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "only supported on Linux" in err_lines[0]


@pytest.mark.parametrize("action", ["show", "hide"])
def test_run_display_fails_when_x11vnc_missing_from_path(
    monkeypatch: pytest.MonkeyPatch,
    action: Literal["show", "hide"],
) -> None:
    monkeypatch.setattr(display_module.shutil, "which", lambda _name: None)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display(
        action,
        platform="linux",
        stdout=out_stream,
        stderr=err_stream,
    )

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "x11vnc" in err_lines[0]


@pytest.mark.parametrize("action", ["show", "hide"])
def test_run_display_reports_not_running_when_state_file_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    action: Literal["show", "hide"],
) -> None:
    _configure_state_path(monkeypatch, tmp_path)
    monkeypatch.setattr(display_module.shutil, "which", lambda _name: "/usr/bin/x11vnc")

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display(
        action,
        platform="linux",
        stdout=out_stream,
        stderr=err_stream,
    )

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == "login twitter is not running.\n"


@pytest.mark.parametrize("action", ["show", "hide"])
@pytest.mark.parametrize("contents", [b"{invalid json", b"\xff"])
def test_run_display_reports_not_running_when_state_file_corrupt(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    action: Literal["show", "hide"],
    contents: bytes,
) -> None:
    state_path = _configure_state_path(monkeypatch, tmp_path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_bytes(contents)
    monkeypatch.setattr(display_module.shutil, "which", lambda _name: "/usr/bin/x11vnc")

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display(
        action,
        platform="linux",
        stdout=out_stream,
        stderr=err_stream,
    )

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == "login twitter is not running.\n"


@pytest.mark.parametrize("alive_pids", [{2002}, {1001}, set()])
@pytest.mark.parametrize("action", ["show", "hide"])
def test_run_display_reports_not_running_when_required_process_dead(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    alive_pids: set[int],
    action: Literal["show", "hide"],
) -> None:
    state_path = _configure_state_path(monkeypatch, tmp_path)
    write_login_state(
        LoginTwitterState(pid=1001, x11vnc_pid=2002, xvfb_pid=3003, display=":95"),
        state_path,
    )
    monkeypatch.setattr(display_module.shutil, "which", lambda _name: "/usr/bin/x11vnc")
    monkeypatch.setattr(display_module, "is_pid_alive", lambda pid: pid in alive_pids)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display(
        action,
        platform="linux",
        stdout=out_stream,
        stderr=err_stream,
    )

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == "login twitter is not running.\n"


def test_run_display_show_opens_vnc_and_prints_endpoint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path = _configure_state_path(monkeypatch, tmp_path)
    write_login_state(
        LoginTwitterState(pid=1001, x11vnc_pid=2002, xvfb_pid=3003, display=":95"),
        state_path,
    )
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(display_module.shutil, "which", lambda _name: "/usr/bin/x11vnc")
    monkeypatch.setattr(display_module, "is_pid_alive", lambda pid: pid in {1001, 2002})

    recorded_calls: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_calls.append({"cmd": cmd, "kwargs": kwargs})
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ack=1\n", stderr="")

    monkeypatch.setattr(display_module.subprocess, "run", fake_run)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display("show", platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert out_stream.getvalue() == f"{VNC_ENDPOINT}\n"
    assert err_stream.getvalue() == ""
    assert len(recorded_calls) == 1
    assert recorded_calls[0]["cmd"] == [
        "/usr/bin/x11vnc",
        "-display",
        ":95",
        "-sync",
        "-R",
        "nodeny",
    ]
    assert "WAYLAND_DISPLAY" not in recorded_calls[0]["kwargs"]["env"]


def test_run_display_show_writes_single_line_error_on_command_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path = _configure_state_path(monkeypatch, tmp_path)
    write_login_state(
        LoginTwitterState(pid=1001, x11vnc_pid=2002, xvfb_pid=3003, display=":95"),
        state_path,
    )
    monkeypatch.setattr(display_module.shutil, "which", lambda _name: "/usr/bin/x11vnc")
    monkeypatch.setattr(display_module, "is_pid_alive", lambda pid: pid in {1001, 2002})
    monkeypatch.setattr(
        display_module.subprocess,
        "run",
        lambda cmd, **_kwargs: subprocess.CompletedProcess(
            args=cmd,
            returncode=1,
            stdout="",
            stderr=(
                '>>> sending remote command: "cmd=nodeny" via X11VNC_REMOTE X property.\n'
                "error: could not connect\nto x11vnc server\n"
            ),
        ),
    )

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display("show", platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "could not connect to x11vnc server" in err_lines[0]
    assert "sending remote command" not in err_lines[0]


def test_run_display_show_writes_single_line_error_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path = _configure_state_path(monkeypatch, tmp_path)
    write_login_state(
        LoginTwitterState(pid=1001, x11vnc_pid=2002, xvfb_pid=3003, display=":95"),
        state_path,
    )
    monkeypatch.setattr(display_module.shutil, "which", lambda _name: "/usr/bin/x11vnc")
    monkeypatch.setattr(display_module, "is_pid_alive", lambda pid: pid in {1001, 2002})

    def raise_timeout(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5.0)

    monkeypatch.setattr(display_module.subprocess, "run", raise_timeout)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display("show", platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "timed out" in err_lines[0]


def test_run_display_hide_denies_and_disconnects_without_stdout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path = _configure_state_path(monkeypatch, tmp_path)
    write_login_state(
        LoginTwitterState(pid=1001, x11vnc_pid=2002, xvfb_pid=3003, display=":96"),
        state_path,
    )
    monkeypatch.setattr(display_module.shutil, "which", lambda _name: "/usr/bin/x11vnc")
    monkeypatch.setattr(display_module, "is_pid_alive", lambda pid: pid in {1001, 2002})

    commands_sent: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands_sent.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ack=1\n", stderr="")

    monkeypatch.setattr(display_module.subprocess, "run", fake_run)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display("hide", platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 0
    assert out_stream.getvalue() == ""
    assert err_stream.getvalue() == ""
    assert commands_sent == [
        ["/usr/bin/x11vnc", "-display", ":96", "-sync", "-R", "deny"],
        ["/usr/bin/x11vnc", "-display", ":96", "-sync", "-R", "disconnect:all"],
    ]


def test_run_display_hide_stops_and_errors_when_deny_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path = _configure_state_path(monkeypatch, tmp_path)
    write_login_state(
        LoginTwitterState(pid=1001, x11vnc_pid=2002, xvfb_pid=3003, display=":96"),
        state_path,
    )
    monkeypatch.setattr(display_module.shutil, "which", lambda _name: "/usr/bin/x11vnc")
    monkeypatch.setattr(display_module, "is_pid_alive", lambda pid: pid in {1001, 2002})

    commands_sent: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands_sent.append(cmd)
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=1,
            stdout="",
            stderr="deny failed\n",
        )

    monkeypatch.setattr(display_module.subprocess, "run", fake_run)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display("hide", platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    assert len(commands_sent) == 1
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "deny failed" in err_lines[0]


def test_run_display_hide_errors_when_disconnect_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path = _configure_state_path(monkeypatch, tmp_path)
    write_login_state(
        LoginTwitterState(pid=1001, x11vnc_pid=2002, xvfb_pid=3003, display=":96"),
        state_path,
    )
    monkeypatch.setattr(display_module.shutil, "which", lambda _name: "/usr/bin/x11vnc")
    monkeypatch.setattr(display_module, "is_pid_alive", lambda pid: pid in {1001, 2002})

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[-1] == "deny":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ack=1\n", stderr="")
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=1,
            stdout="",
            stderr="disconnect failed\n",
        )

    monkeypatch.setattr(display_module.subprocess, "run", fake_run)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display("hide", platform="linux", stdout=out_stream, stderr=err_stream)

    assert exit_code == 1
    assert out_stream.getvalue() == ""
    err_lines = err_stream.getvalue().splitlines()
    assert len(err_lines) == 1
    assert "disconnect failed" in err_lines[0]


def _read_until_disconnect(sock: socket.socket) -> bytes:
    received = b""
    try:
        while True:
            chunk = sock.recv(64)
            if not chunk:
                return received
            received += chunk
    except ConnectionResetError:
        return received


@pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("Xvfb") is None or shutil.which("x11vnc") is None,
    reason="Requires Linux with Xvfb and x11vnc on PATH",
)
def test_run_display_controls_real_x11vnc_connections(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_path = _configure_state_path(monkeypatch, tmp_path)
    log_path = tmp_path / "x11vnc.log"
    port = _pick_free_tcp_port()
    xvfb = start_xvfb(log_file=log_path)
    x11vnc_proc: subprocess.Popen[bytes] | None = None
    env = dict(os.environ)
    env.pop("WAYLAND_DISPLAY", None)

    with log_path.open("ab") as log_handle:
        try:
            x11vnc_proc = subprocess.Popen(
                [
                    "x11vnc",
                    "-display",
                    xvfb.display,
                    "-localhost",
                    "-rfbport",
                    str(port),
                    "-forever",
                    "-shared",
                    "-nopw",
                ],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=log_handle,
            )

            deadline = time.monotonic() + 10.0
            is_ready = False
            while time.monotonic() < deadline:
                if x11vnc_proc.poll() is not None:
                    break
                try:
                    query = subprocess.run(
                        ["x11vnc", "-display", xvfb.display, "-Q", "pid"],
                        env=env,
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=0.5,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    time.sleep(0.05)
                    continue
                if query.returncode == 0 and query.stdout.strip() == f"aro=pid:{x11vnc_proc.pid}":
                    is_ready = True
                    break
                time.sleep(0.05)

            assert is_ready is True

            write_login_state(
                LoginTwitterState(
                    pid=os.getpid(),
                    x11vnc_pid=x11vnc_proc.pid,
                    xvfb_pid=xvfb.pid,
                    display=xvfb.display,
                ),
                state_path,
            )

            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as active_client:
                active_client.settimeout(2.0)
                banner = active_client.recv(64)
                assert banner.startswith(b"RFB ")
                active_client.sendall(banner)
                assert active_client.recv(64) != b""

                hide_out = io.StringIO()
                hide_err = io.StringIO()
                assert run_display("hide", platform="linux", stdout=hide_out, stderr=hide_err) == 0
                assert hide_out.getvalue() == ""
                assert hide_err.getvalue() == ""
                assert x11vnc_proc.poll() is None
                assert _read_until_disconnect(active_client) == b""

            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as denied_client:
                denied_client.settimeout(2.0)
                denied_banner = denied_client.recv(64)
                if denied_banner:
                    denied_client.sendall(denied_banner)
                    assert _read_until_disconnect(denied_client) == b""

            show_out = io.StringIO()
            show_err = io.StringIO()
            assert run_display("show", platform="linux", stdout=show_out, stderr=show_err) == 0
            assert show_out.getvalue() == f"{VNC_ENDPOINT}\n"
            assert show_err.getvalue() == ""

            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as reopened_client:
                reopened_client.settimeout(2.0)
                reopened_banner = reopened_client.recv(64)
                assert reopened_banner.startswith(b"RFB ")
                reopened_client.sendall(reopened_banner)
                assert reopened_client.recv(64) != b""
        finally:
            if x11vnc_proc is not None:
                x11vnc_proc.terminate()
                try:
                    x11vnc_proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    x11vnc_proc.kill()
                    x11vnc_proc.wait(timeout=2.0)
            stop_xvfb(xvfb)
