import io
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from collections.abc import Generator
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal
from unittest.mock import Mock

import pytest

from stealthserp import display as display_module
from stealthserp import login as login_module
from stealthserp.browser.xvfb import XvfbProcess, is_pid_alive, start_xvfb, stop_xvfb
from stealthserp.display import run_display
from stealthserp.login import VNC_ENDPOINT, LoginTwitterState, write_login_state
from stealthserp.serve import state as state_module
from stealthserp.serve.state import ProcessSnapshot, ServeState, ServeStateError, write_serve_state

LOGIN_PID = 1001
LOGIN_X11VNC_PID = 2002
LOGIN_XVFB_PID = 3003
SERVE_PORT = 9379
SERVE_PID = 8001
SERVE_XVFB_PID = 8004
SERVE_X11VNC_PID = 5555
BOOT_ID = "12345678-1234-4321-8765-123456789abc"
XVFB_STARTED_AT = f"{BOOT_ID}:1"
SERVE_SHARE = login_module.X11vncShare(
    SERVE_X11VNC_PID, f"{BOOT_ID}:{SERVE_X11VNC_PID}:1:2:3:4", f"{BOOT_ID}:{SERVE_XVFB_PID}:1:2:3:4"
)
X11VNC_PATH = "/usr/bin/x11vnc"
NOTHING_TO_SHOW = "Nothing to show: no login twitter or serve is running on a virtual display.\n"
NOTHING_TO_HIDE = f"Nothing to hide: no x11vnc is listening on {VNC_ENDPOINT}.\n"
REQUIRES_X11 = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("Xvfb") is None or shutil.which("x11vnc") is None,
    reason="Requires Linux with Xvfb and x11vnc on PATH",
)


def _configure_state_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(display_module, "get_state_dir", lambda: state_dir)
    monkeypatch.setattr(
        display_module, "get_serve_state_path", lambda port: state_dir / f"serve-{port}.json"
    )
    monkeypatch.setattr(
        display_module, "get_serve_log_path", lambda port: state_dir / f"serve-{port}.log"
    )
    monkeypatch.setattr(
        login_module, "get_login_twitter_state_path", lambda: state_dir / "login-twitter.json"
    )
    monkeypatch.setattr(
        login_module, "get_login_twitter_log_path", lambda: state_dir / "login-twitter.log"
    )
    return state_dir


def _fake_x11vnc_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: X11VNC_PATH)


def _configure_running_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, display: str) -> None:
    state_dir = _configure_state_dir(monkeypatch, tmp_path)
    _fake_x11vnc_path(monkeypatch)
    monkeypatch.setattr(
        login_module,
        "_process_identity",
        lambda pid, *_args, **_kwargs: f"12345678-1234-4321-8765-123456789abc:{pid}:1:2:3:4",
    )
    write_login_state(
        LoginTwitterState(
            pid=LOGIN_PID, x11vnc_pid=LOGIN_X11VNC_PID, xvfb_pid=LOGIN_XVFB_PID, display=display
        ),
        state_dir / "login-twitter.json",
    )
    monkeypatch.setattr(
        login_module, "is_pid_alive", lambda pid: pid in {LOGIN_PID, LOGIN_X11VNC_PID}
    )


def _write_running_serve_state(
    state_dir: Path,
    *,
    xvfb_pid: int | None = SERVE_XVFB_PID,
    xvfb_started_at: str | None = XVFB_STARTED_AT,
) -> Path:
    state_path = state_dir / f"serve-{SERVE_PORT}.json"
    write_serve_state(
        ServeState(
            pid=SERVE_PID,
            ws_endpoint=f"ws://127.0.0.1:{SERVE_PORT}/camoufox",
            playwright_server_pid=SERVE_PID + 1,
            browser_pid=SERVE_PID + 2,
            xvfb_pid=xvfb_pid,
            xvfb_started_at=xvfb_started_at if xvfb_pid is not None else None,
            port=SERVE_PORT,
        ),
        SERVE_PORT,
        state_path,
    )
    return state_path


def _xvfb_snapshot(display: str, *, started_at: str = XVFB_STARTED_AT) -> ProcessSnapshot:
    argv = ("/usr/bin/Xvfb", display, "-screen", "0", "1920x1080x24", "-nolisten", "tcp")
    return ProcessSnapshot(command_line="\x00".join(argv), argv=argv, started_at=started_at)


def _configure_running_serve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, display: str = ":97"
) -> Path:
    state_dir = _configure_state_dir(monkeypatch, tmp_path)
    _fake_x11vnc_path(monkeypatch)
    _write_running_serve_state(state_dir)
    monkeypatch.setattr(display_module, "is_stealthserp_serve_process", lambda _state, _port: True)
    monkeypatch.setattr(display_module, "inspect_process", lambda _pid: _xvfb_snapshot(display))
    monkeypatch.setattr(login_module, "_PROC_ROOT", tmp_path / "proc")
    monkeypatch.setattr(
        login_module, "_process_identity", lambda pid, *_a, **_kw: f"{BOOT_ID}:{pid}:1:2:3:4"
    )
    monkeypatch.setattr(login_module, "is_pid_alive", lambda _pid: True)
    return state_dir


def _write_vnc_listeners(
    proc: Path, pid: int, *, inode4: int = 123, inode6: int = 456, address4: str = "0100007F"
) -> None:
    net = proc / "net"
    net.mkdir(parents=True)
    header = (
        "sl local_address rem_address st tx_queue rx_queue tr tm->when retrnsmt uid timeout inode\n"
    )
    (net / "tcp").write_text(header + _tcp_row(address4, inode4))
    (net / "tcp6").write_text(header + _tcp_row("00000000000000000000000001000000", inode6))
    fd = proc / str(pid) / "fd"
    fd.mkdir(parents=True)
    (fd / "3").symlink_to(f"socket:[{inode4}]")
    (fd / "4").symlink_to(f"socket:[{inode6}]")


def _configure_no_vnc_listeners(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    net = proc / "net"
    net.mkdir(parents=True)
    header = (
        "sl local_address rem_address st tx_queue rx_queue tr tm->when retrnsmt uid timeout inode\n"
    )
    (net / "tcp").write_text(header)
    (net / "tcp6").write_text(header)
    monkeypatch.setattr(login_module, "_PROC_ROOT", proc)


def _tcp_row(address: str, inode: int) -> str:
    return f"0: {address}:170C 00000000:0000 0A 0:0 00:0 0 1000 0 {inode}\n"


def _record_x11vnc_commands(monkeypatch: pytest.MonkeyPatch, *, pid: int) -> list[list[str]]:
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        if cmd[-1] == "pid":
            return subprocess.CompletedProcess(cmd, 0, stdout=f"aro=pid:{pid}", stderr="")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ack=1\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return commands


def _forbid_subprocess_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("x11vnc must not be invoked")

    monkeypatch.setattr(subprocess, "run", fail_if_called)


def _pick_free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _run(action: Literal["show", "hide"]) -> tuple[int, str, str]:
    out_stream, err_stream = io.StringIO(), io.StringIO()
    exit_code = run_display(action, platform="linux", stdout=out_stream, stderr=err_stream)
    return exit_code, out_stream.getvalue(), err_stream.getvalue()


@pytest.mark.parametrize("platform_name", ["darwin", "win32"])
@pytest.mark.parametrize("action", ["show", "hide"])
def test_run_display_fails_on_non_linux_platforms(
    monkeypatch: pytest.MonkeyPatch,
    platform_name: str,
    action: Literal["show", "hide"],
) -> None:
    _forbid_subprocess_run(monkeypatch)

    out_stream = io.StringIO()
    err_stream = io.StringIO()
    exit_code = run_display(action, platform=platform_name, stdout=out_stream, stderr=err_stream)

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
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    exit_code, out, err = _run(action)

    assert exit_code == 1
    assert out == ""
    err_lines = err.splitlines()
    assert len(err_lines) == 1
    assert "x11vnc" in err_lines[0]


@pytest.mark.parametrize(
    ("action", "expected_error"),
    [("show", NOTHING_TO_SHOW), ("hide", NOTHING_TO_HIDE)],
)
def test_run_display_reports_nothing_to_share_when_no_state_file_exists(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    action: Literal["show", "hide"],
    expected_error: str,
) -> None:
    _configure_state_dir(monkeypatch, tmp_path)
    _configure_no_vnc_listeners(monkeypatch, tmp_path)
    _fake_x11vnc_path(monkeypatch)
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run(action)

    assert exit_code == 1
    assert out == ""
    assert err == expected_error


@pytest.mark.parametrize("contents", [b"{invalid json", b"\xff"])
def test_run_display_show_fails_on_corrupt_login_state_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    contents: bytes,
) -> None:
    state_dir = _configure_state_dir(monkeypatch, tmp_path)
    state_path = state_dir / "login-twitter.json"
    state_path.write_bytes(contents)
    _fake_x11vnc_path(monkeypatch)
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run("show")

    assert exit_code == 1
    assert out == ""
    assert err == f"Cannot verify processes in corrupt login state file {state_path}.\n"


def test_run_display_hide_ignores_corrupt_login_state_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_dir = _configure_state_dir(monkeypatch, tmp_path)
    (state_dir / "login-twitter.json").write_bytes(b"{invalid json")
    _configure_no_vnc_listeners(monkeypatch, tmp_path)
    _fake_x11vnc_path(monkeypatch)
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run("hide")

    assert exit_code == 1
    assert out == ""
    assert err == NOTHING_TO_HIDE


@pytest.mark.parametrize("alive_pids", [{LOGIN_X11VNC_PID}, {LOGIN_PID}, set()])
@pytest.mark.parametrize(
    ("action", "expected_error"),
    [("show", NOTHING_TO_SHOW), ("hide", NOTHING_TO_HIDE)],
)
def test_run_display_reports_nothing_to_share_when_login_process_is_dead(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    alive_pids: set[int],
    action: Literal["show", "hide"],
    expected_error: str,
) -> None:
    _configure_running_login(monkeypatch, tmp_path, ":95")
    _configure_no_vnc_listeners(monkeypatch, tmp_path)
    monkeypatch.setattr(login_module, "is_pid_alive", lambda pid: pid in alive_pids)
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run(action)

    assert exit_code == 1
    assert out == ""
    assert err == expected_error


@pytest.mark.parametrize("action", ["show", "hide"])
def test_display_rejects_another_control_pid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: Literal["show", "hide"]
) -> None:
    _configure_running_login(monkeypatch, tmp_path, ":95")
    proc = tmp_path / "proc"
    _write_vnc_listeners(proc, LOGIN_X11VNC_PID)
    monkeypatch.setattr(login_module, "_PROC_ROOT", proc)
    commands = []

    def wrong_pid(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="aro=pid:4004", stderr="")

    monkeypatch.setattr(subprocess, "run", wrong_pid)
    exit_code, out, err = _run(action)
    assert exit_code == 1
    assert out == ""
    assert len(err.splitlines()) == 1
    assert commands == [[X11VNC_PATH, "-display", ":95", "-Q", "pid"]]


@pytest.mark.skipif(sys.platform != "linux", reason="Linux procfs socket links")
@pytest.mark.parametrize(
    "unsafe",
    [
        "ipv4-wildcard",
        "ipv6-wildcard",
        "foreign-ipv4",
        "foreign-ipv6",
        "missing-endpoint",
        "missing-tcp6",
        "malformed-tcp6",
        "missing-fd",
    ],
)
def test_display_show_never_opens_unverified_listeners(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, unsafe: str
) -> None:
    _configure_running_login(monkeypatch, tmp_path, ":95")
    proc = tmp_path / "proc"
    _write_vnc_listeners(proc, LOGIN_X11VNC_PID)
    monkeypatch.setattr(login_module, "_PROC_ROOT", proc)
    tcp = proc / "net/tcp"
    tcp6 = proc / "net/tcp6"
    if unsafe == "ipv4-wildcard":
        tcp.write_text(tcp.read_text() + _tcp_row("00000000", 123))
    elif unsafe == "ipv6-wildcard":
        tcp6.write_text(tcp6.read_text() + _tcp_row("0" * 32, 456))
    elif unsafe == "foreign-ipv4":
        tcp.write_text(tcp.read_text() + _tcp_row("0200007F", 789))
    elif unsafe == "foreign-ipv6":
        tcp6.write_text(tcp6.read_text() + _tcp_row("00000000000000000000000001000000", 789))
    elif unsafe == "missing-endpoint":
        tcp.write_text(tcp.read_text().replace("0100007F", "0200007F"))
    elif unsafe == "missing-tcp6":
        tcp6.unlink()
    elif unsafe == "malformed-tcp6":
        tcp6.write_text("truncated")
    elif unsafe == "missing-fd":
        (proc / "2002/fd/4").unlink()

    commands = _record_x11vnc_commands(monkeypatch, pid=LOGIN_X11VNC_PID)
    exit_code, out, err = _run("show")
    assert exit_code == 1
    assert out == ""
    assert len(err.splitlines()) == 1
    assert commands == [[X11VNC_PATH, "-display", ":95", "-Q", "pid"]]


def test_run_display_show_opens_login_vnc_and_prints_endpoint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_running_login(monkeypatch, tmp_path, ":95")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(login_module, "verify_vnc_listeners", lambda _pid: None)

    recorded_calls: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_calls.append({"cmd": cmd, "kwargs": kwargs})
        if cmd[-1] == "pid":
            return subprocess.CompletedProcess(cmd, 0, stdout="aro=pid:2002", stderr="")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ack=1\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    exit_code, out, err = _run("show")

    assert exit_code == 0
    assert out == f"{VNC_ENDPOINT}\n"
    assert err == ""
    assert len(recorded_calls) == 2
    assert recorded_calls[0]["cmd"] == [X11VNC_PATH, "-display", ":95", "-Q", "pid"]
    assert recorded_calls[1]["cmd"] == [X11VNC_PATH, "-display", ":95", "-sync", "-R", "nodeny"]
    assert all("WAYLAND_DISPLAY" not in call["kwargs"]["env"] for call in recorded_calls)


def test_run_display_show_writes_single_line_error_on_command_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_running_login(monkeypatch, tmp_path, ":95")
    monkeypatch.setattr(login_module, "verify_vnc_listeners", lambda _pid: None)
    monkeypatch.setattr(login_module, "x11vnc_pid_matches", lambda *_args, **_kw: True)
    monkeypatch.setattr(
        subprocess,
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

    exit_code, out, err = _run("show")

    assert exit_code == 1
    assert out == ""
    err_lines = err.splitlines()
    assert len(err_lines) == 1
    assert "could not connect to x11vnc server" in err_lines[0]
    assert "sending remote command" not in err_lines[0]


def test_run_display_show_writes_single_line_error_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_running_login(monkeypatch, tmp_path, ":95")

    monkeypatch.setattr(login_module, "verify_vnc_listeners", lambda _pid: None)
    monkeypatch.setattr(login_module, "x11vnc_pid_matches", lambda *_args, **_kw: True)

    def raise_timeout(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5.0)

    monkeypatch.setattr(subprocess, "run", raise_timeout)

    exit_code, out, err = _run("show")

    assert exit_code == 1
    assert out == ""
    err_lines = err.splitlines()
    assert len(err_lines) == 1
    assert "timed out" in err_lines[0]


def _configure_login_listeners(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, display: str
) -> None:
    _configure_running_login(monkeypatch, tmp_path, display)
    proc = tmp_path / "proc"
    _write_vnc_listeners(proc, LOGIN_X11VNC_PID)
    monkeypatch.setattr(login_module, "_PROC_ROOT", proc)


def test_run_display_hide_denies_and_disconnects_without_stopping_login_x11vnc(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_login_listeners(monkeypatch, tmp_path, ":96")
    commands = _record_x11vnc_commands(monkeypatch, pid=LOGIN_X11VNC_PID)
    stop_calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        login_module,
        "stop_x11vnc_process",
        lambda *args, **kwargs: stop_calls.append((args, kwargs)) or True,
    )

    exit_code, out, err = _run("hide")

    assert exit_code == 0
    assert out == ""
    assert err == ""
    assert commands == [
        [X11VNC_PATH, "-display", ":96", "-Q", "pid"],
        [X11VNC_PATH, "-display", ":96", "-sync", "-R", "deny"],
        [X11VNC_PATH, "-display", ":96", "-Q", "pid"],
        [X11VNC_PATH, "-display", ":96", "-sync", "-R", "disconnect:all"],
    ]
    assert stop_calls == []


def test_run_display_hide_stops_and_errors_when_deny_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_login_listeners(monkeypatch, tmp_path, ":96")

    commands_sent: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[-1] == "pid":
            return subprocess.CompletedProcess(cmd, 0, stdout="aro=pid:2002", stderr="")
        commands_sent.append(cmd)
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=1,
            stdout="",
            stderr="deny failed\n",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    exit_code, out, err = _run("hide")

    assert exit_code == 1
    assert out == ""
    assert len(commands_sent) == 1
    err_lines = err.splitlines()
    assert len(err_lines) == 1
    assert "deny failed" in err_lines[0]


def test_run_display_hide_errors_when_disconnect_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_login_listeners(monkeypatch, tmp_path, ":96")

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[-1] == "pid":
            return subprocess.CompletedProcess(cmd, 0, stdout="aro=pid:2002", stderr="")
        if cmd[-1] == "deny":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="ack=1\n", stderr="")
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=1,
            stdout="",
            stderr="disconnect failed\n",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    exit_code, out, err = _run("hide")

    assert exit_code == 1
    assert out == ""
    err_lines = err.splitlines()
    assert len(err_lines) == 1
    assert "disconnect failed" in err_lines[0]


def _prepare_serve_show(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[Path, Mock, list[list[str]]]:
    state_dir = _configure_running_serve(monkeypatch, tmp_path, display=":97")
    monkeypatch.setattr(login_module, "is_vnc_port_in_use", lambda *_args: False)
    monkeypatch.setattr(login_module, "read_vnc_listeners", list)
    monkeypatch.setattr(login_module, "verify_vnc_listeners", lambda _pid: None)
    monkeypatch.setattr(login_module, "_can_bind_tcp", lambda *_args: False)
    monkeypatch.setattr(
        os, "pidfd_open", lambda pid: os.open(os.devnull, os.O_RDONLY), raising=False
    )
    monkeypatch.setattr(login_module.signal, "pidfd_send_signal", Mock(), raising=False)
    process = Mock(pid=SERVE_X11VNC_PID)
    process.poll.return_value = None
    popen = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", popen)
    commands = _record_x11vnc_commands(monkeypatch, pid=SERVE_X11VNC_PID)
    return state_dir, popen, commands


def test_run_display_show_starts_detached_x11vnc_for_sole_serve_screen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_dir, popen, commands = _prepare_serve_show(monkeypatch, tmp_path)
    assert _run("show") == (0, f"{VNC_ENDPOINT}\n", "")
    assert popen.call_args.kwargs["start_new_session"] is True
    assert popen.call_args.kwargs["stderr"].name == str(state_dir / "serve-9379.log")
    assert popen.call_args.args[0][:5] == [
        X11VNC_PATH,
        "-display",
        ":97",
        "-localhost",
        "-deny_all",
    ]
    assert commands[-1][-1] == "nodeny"
    assert json.loads((state_dir / "serve-9379.vnc.json").read_text()) == asdict(SERVE_SHARE)


@pytest.mark.parametrize(
    "failure", ["pidfd", "write", "listeners", "server-gone", "second-screen", "nodeny"]
)
def test_failed_serve_show_stops_only_the_new_helper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str
) -> None:
    state_dir, popen, commands = _prepare_serve_show(monkeypatch, tmp_path)
    if failure == "pidfd":
        monkeypatch.setattr(os, "pidfd_open", Mock(side_effect=OSError("pidfd unavailable")))
    elif failure == "write":
        monkeypatch.setattr(
            login_module, "_atomic_write_json", Mock(side_effect=OSError("write\nfailed"))
        )
    elif failure == "listeners":
        monkeypatch.setattr(
            login_module, "verify_vnc_listeners", Mock(side_effect=OSError("bad\nlistener"))
        )
    elif failure == "server-gone":
        monkeypatch.setattr(
            login_module,
            "verify_vnc_listeners",
            lambda _pid: (state_dir / "serve-9379.json").unlink(),
        )
    elif failure == "second-screen":
        monkeypatch.setattr(
            login_module,
            "verify_vnc_listeners",
            lambda _pid: _configure_running_login(monkeypatch, tmp_path, ":95"),
        )
    else:

        def failed_command(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            commands.append(cmd)
            if cmd[-1] == "pid":
                return subprocess.CompletedProcess(cmd, 0, f"aro=pid:{SERVE_X11VNC_PID}", "")
            return subprocess.CompletedProcess(cmd, 1, "", "nodeny failed")

        monkeypatch.setattr(subprocess, "run", failed_command)

    code, out, err = _run("show")
    assert code == 1 and out == "" and len(err.splitlines()) == 1
    assert [cmd[-1] for cmd in commands if "-R" in cmd] == (
        ["nodeny"] if failure == "nodeny" else []
    )
    popen.return_value.terminate.assert_called_once()
    popen.return_value.wait.assert_called_once()
    assert not (state_dir / "serve-9379.vnc.json").exists()


def test_run_display_show_reopens_existing_serve_x11vnc(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_listeners(monkeypatch, tmp_path)
    start_calls: list[Any] = []
    monkeypatch.setattr(login_module, "start_x11vnc", lambda *a, **k: start_calls.append((a, k)))
    commands = _record_x11vnc_commands(monkeypatch, pid=SERVE_X11VNC_PID)

    exit_code, out, err = _run("show")

    assert exit_code == 0
    assert out == f"{VNC_ENDPOINT}\n"
    assert err == ""
    assert commands == [
        [X11VNC_PATH, "-display", ":97", "-Q", "pid"],
        [X11VNC_PATH, "-display", ":97", "-sync", "-R", "nodeny"],
    ]
    assert start_calls == []


def test_run_display_show_fails_when_vnc_port_is_in_use_for_unshared_serve_screen(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_running_serve(monkeypatch, tmp_path, display=":97")
    monkeypatch.setattr(login_module, "is_vnc_port_in_use", lambda *_args: True)
    start_calls: list[Any] = []
    monkeypatch.setattr(login_module, "start_x11vnc", lambda *a, **k: start_calls.append((a, k)))
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run("show")

    assert exit_code == 1
    assert out == ""
    assert err == f"VNC port {login_module.VNC_PORT} is already in use.\n"
    assert start_calls == []


def test_run_display_show_fails_when_login_and_serve_are_both_candidates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_running_login(monkeypatch, tmp_path, ":95")
    _configure_running_serve(monkeypatch, tmp_path, display=":97")
    start_calls: list[Any] = []
    monkeypatch.setattr(login_module, "start_x11vnc", lambda *a, **k: start_calls.append((a, k)))
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run("show")

    assert exit_code == 1
    assert out == ""
    assert err == (
        "Cannot choose a screen to show: login twitter, serve on port 9379 are running. "
        "Stop all but one.\n"
    )
    assert start_calls == []


@pytest.mark.parametrize("contents", [b"{invalid json", b'{"pid": 1, "playwrightServerPid": 2}'])
def test_run_display_show_fails_on_corrupt_serve_state_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    contents: bytes,
) -> None:
    state_dir = _configure_state_dir(monkeypatch, tmp_path)
    state_path = state_dir / "serve-9379.json"
    state_path.write_bytes(contents)
    _fake_x11vnc_path(monkeypatch)
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run("show")

    assert exit_code == 1
    assert out == ""
    assert err == f"Cannot verify processes in corrupt serve state file {state_path}.\n"


def test_run_display_show_fails_when_serve_process_cannot_be_verified(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_running_serve(monkeypatch, tmp_path, display=":97")

    def cannot_verify(_state: Any, _port: int) -> bool:
        raise ServeStateError(f"Could not verify process {SERVE_PID}.")

    monkeypatch.setattr(display_module, "is_stealthserp_serve_process", cannot_verify)
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run("show")

    assert exit_code == 1
    assert out == ""
    assert err == f"Could not verify process {SERVE_PID}.\n"


@pytest.mark.parametrize(
    "exclusion", ["headless", "serve-exited", "xvfb-exited", "xvfb-pid-reused"]
)
def test_run_display_show_excludes_serve_without_virtual_display(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    exclusion: str,
) -> None:
    state_dir = _configure_state_dir(monkeypatch, tmp_path)
    _fake_x11vnc_path(monkeypatch)
    _write_running_serve_state(
        state_dir, xvfb_pid=None if exclusion == "headless" else SERVE_XVFB_PID
    )
    monkeypatch.setattr(
        display_module,
        "is_stealthserp_serve_process",
        lambda _state, _port: exclusion != "serve-exited",
    )
    snapshot: ProcessSnapshot | None
    if exclusion == "xvfb-exited":
        monkeypatch.setattr(display_module, "is_same_process_alive", lambda *_args: False)
        snapshot = None
    elif exclusion == "xvfb-pid-reused":
        snapshot = _xvfb_snapshot(":97", started_at="boot-id:8004:111")
    else:
        snapshot = _xvfb_snapshot(":97")
    monkeypatch.setattr(display_module, "inspect_process", lambda _pid: snapshot)
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run("show")

    assert exit_code == 1
    assert out == ""
    assert err == NOTHING_TO_SHOW


def test_show_does_not_choose_login_when_another_live_display_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure_running_serve(monkeypatch, tmp_path)
    _configure_running_login(monkeypatch, tmp_path, ":95")
    monkeypatch.setattr(display_module, "inspect_process", lambda pid: None)
    monkeypatch.setattr(display_module, "is_same_process_alive", lambda *_args: True)
    _forbid_subprocess_run(monkeypatch)

    assert _run("show") == (
        1,
        "",
        f"Cannot verify Xvfb (pid {SERVE_XVFB_PID}) of serve on port 9379.\n",
    )


@pytest.mark.parametrize(
    ("mismatch", "expected_error"),
    [
        ("not-xvfb", f"Cannot verify Xvfb (pid {SERVE_XVFB_PID}) of serve on port 9379.\n"),
        (
            "start-time-unrecorded",
            (
                f"Cannot verify Xvfb (pid {SERVE_XVFB_PID}) of serve on port 9379: "
                "its start time is not recorded.\n"
            ),
        ),
    ],
)
def test_run_display_show_fails_when_recorded_xvfb_cannot_be_verified(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mismatch: str,
    expected_error: str,
) -> None:
    state_dir = _configure_state_dir(monkeypatch, tmp_path)
    _fake_x11vnc_path(monkeypatch)
    _write_running_serve_state(
        state_dir, xvfb_started_at=None if mismatch == "start-time-unrecorded" else XVFB_STARTED_AT
    )
    monkeypatch.setattr(display_module, "is_stealthserp_serve_process", lambda _state, _port: True)
    snapshot = ProcessSnapshot(
        command_line="/usr/bin/sleep\x00100",
        argv=("/usr/bin/sleep", "100"),
        started_at=XVFB_STARTED_AT,
    )
    monkeypatch.setattr(display_module, "inspect_process", lambda _pid: snapshot)
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run("show")

    assert exit_code == 1
    assert out == ""
    assert err == expected_error


@pytest.mark.skipif(sys.platform != "linux", reason="Linux procfs identity")
@pytest.mark.parametrize("mismatch", ["owner", "exe", "start"])
def test_display_rejects_xvfb_with_matching_argv_but_wrong_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mismatch: str
) -> None:
    state_dir = _configure_state_dir(monkeypatch, tmp_path)
    _fake_x11vnc_path(monkeypatch)
    _write_running_serve_state(state_dir)
    monkeypatch.setattr(display_module, "is_stealthserp_serve_process", lambda _state, _port: True)
    monkeypatch.setattr(display_module, "inspect_process", lambda _pid: _xvfb_snapshot(":97"))
    proc = tmp_path / "proc"
    monkeypatch.setattr(login_module, "_PROC_ROOT", proc)
    boot = proc / "sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text(BOOT_ID)
    xvfb = proc / str(SERVE_XVFB_PID)
    xvfb.mkdir()
    executable = tmp_path / "Xvfb"
    executable.touch()
    (xvfb / "cmdline").write_bytes(os.fsencode(executable) + b"\x00:97\x00")
    (xvfb / "exe").symlink_to(sys.executable if mismatch == "exe" else executable)
    ticks = 2 if mismatch == "start" else 1
    (xvfb / "stat").write_text(f"{SERVE_XVFB_PID} (Xvfb) S {SERVE_PID} " + "0 " * 17 + str(ticks))
    if mismatch == "owner":
        monkeypatch.setattr(os, "geteuid", lambda: xvfb.stat().st_uid + 1)
    _forbid_subprocess_run(monkeypatch)
    code, out, err = _run("show")
    assert code == 1 and out == "" and "Cannot verify Xvfb" in err


def _configure_serve_listeners(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    state_dir = _configure_running_serve(monkeypatch, tmp_path, display=":97")
    proc = tmp_path / "proc"
    _write_vnc_listeners(proc, SERVE_X11VNC_PID)
    monkeypatch.setattr(login_module, "_PROC_ROOT", proc)
    (state_dir / "serve-9379.vnc.json").write_text(json.dumps(asdict(SERVE_SHARE)))
    return state_dir


def test_two_serve_screens_block_show_but_hide_only_the_verified_listener(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_dir = _configure_serve_listeners(monkeypatch, tmp_path)
    write_serve_state(
        ServeState(
            pid=9001,
            ws_endpoint="ws://127.0.0.1:9380/camoufox",
            playwright_server_pid=9002,
            browser_pid=9003,
            xvfb_pid=9004,
            xvfb_started_at=XVFB_STARTED_AT,
            port=9380,
        ),
        9380,
        state_dir / "serve-9380.json",
    )
    monkeypatch.setattr(
        display_module,
        "inspect_process",
        lambda pid: _xvfb_snapshot(":97" if pid == SERVE_XVFB_PID else ":98"),
    )
    commands = _record_x11vnc_commands(monkeypatch, pid=SERVE_X11VNC_PID)
    stop = Mock(return_value=True)
    monkeypatch.setattr(login_module, "stop_x11vnc_process", stop)
    code, out, err = _run("show")
    assert code == 1 and out == "" and "9379" in err and "9380" in err
    assert commands == []
    assert _run("hide") == (0, "", "")
    stop.assert_called_once_with(SERVE_SHARE, ":97", log_path=state_dir / "serve-9379.log")


def test_run_display_hide_denies_disconnects_and_stops_serve_x11vnc(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_dir = _configure_serve_listeners(monkeypatch, tmp_path)
    commands = _record_x11vnc_commands(monkeypatch, pid=SERVE_X11VNC_PID)
    stop_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def fake_stop(*args: Any, **kwargs: Any) -> bool:
        stop_calls.append((args, kwargs))
        return True

    monkeypatch.setattr(login_module, "stop_x11vnc_process", fake_stop)

    exit_code, out, err = _run("hide")

    assert exit_code == 0
    assert out == ""
    assert err == ""
    assert commands == [
        [X11VNC_PATH, "-display", ":97", "-Q", "pid"],
        [X11VNC_PATH, "-display", ":97", "-sync", "-R", "deny"],
        [X11VNC_PATH, "-display", ":97", "-Q", "pid"],
        [X11VNC_PATH, "-display", ":97", "-sync", "-R", "disconnect:all"],
    ]
    assert stop_calls == [((SERVE_SHARE, ":97"), {"log_path": state_dir / "serve-9379.log"})]


@pytest.mark.parametrize(
    "corrupt_file", ["login-twitter.json", "serve-9378.json", "serve-9380.json"]
)
def test_run_display_hide_stops_serve_x11vnc_despite_other_corrupt_state_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    corrupt_file: str,
) -> None:
    state_dir = _configure_serve_listeners(monkeypatch, tmp_path)
    (state_dir / corrupt_file).write_bytes(b"\xff")
    commands = _record_x11vnc_commands(monkeypatch, pid=SERVE_X11VNC_PID)
    stop_calls: list[int] = []
    monkeypatch.setattr(
        login_module,
        "stop_x11vnc_process",
        lambda share, *_args, **_kwargs: stop_calls.append(share.pid) or True,
    )

    exit_code, out, err = _run("hide")

    assert exit_code == 0
    assert out == ""
    assert err == ""
    assert len(commands) == 4
    assert stop_calls == [SERVE_X11VNC_PID]


def test_run_display_hide_fails_when_listener_owner_is_not_a_known_screen(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_running_serve(monkeypatch, tmp_path, display=":97")
    proc = tmp_path / "proc"
    _write_vnc_listeners(proc, pid=9999)
    monkeypatch.setattr(login_module, "_PROC_ROOT", proc)
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run("hide")

    assert exit_code == 1
    assert out == ""
    assert err == (
        f"Cannot identify the x11vnc listening on {VNC_ENDPOINT}: "
        "it does not belong to login twitter or serve.\n"
    )


@pytest.mark.parametrize("wildcard", ["ipv4-wildcard", "ipv6-wildcard"])
def test_run_display_hide_fails_on_non_loopback_listener(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    wildcard: str,
) -> None:
    _configure_serve_listeners(monkeypatch, tmp_path)
    tcp = tmp_path / "proc/net/tcp" if wildcard == "ipv4-wildcard" else tmp_path / "proc/net/tcp6"
    address = "00000000" if wildcard == "ipv4-wildcard" else "0" * 32
    tcp.write_text(tcp.read_text() + _tcp_row(address, 789))
    _forbid_subprocess_run(monkeypatch)

    exit_code, out, err = _run("hide")

    assert exit_code == 1
    assert out == ""
    assert len(err.splitlines()) == 1
    assert "non-loopback address" in err


def test_run_display_hide_errors_when_serve_x11vnc_does_not_exit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_serve_listeners(monkeypatch, tmp_path)
    _record_x11vnc_commands(monkeypatch, pid=SERVE_X11VNC_PID)
    monkeypatch.setattr(login_module, "stop_x11vnc_process", lambda *_args, **_kwargs: False)

    exit_code, out, err = _run("hide")

    assert exit_code == 1
    assert out == ""
    assert err == f"Could not confirm x11vnc (pid {SERVE_X11VNC_PID}) exit.\n"


def _assert_vnc_denied(port: int) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=2.0) as denied_client:
        denied_client.settimeout(2.0)
        denied_banner = denied_client.recv(64)
        if denied_banner:
            denied_client.sendall(denied_banner)
            assert _read_until_disconnect(denied_client) == b""


def _assert_port_closed(port: int) -> None:
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2.0)


def _connect_vnc_client(port: int) -> socket.socket:
    client = socket.create_connection(("127.0.0.1", port), timeout=2.0)
    client.settimeout(2.0)
    banner = client.recv(64)
    assert banner.startswith(b"RFB ")
    client.sendall(banner)
    assert client.recv(64) != b""
    return client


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


@REQUIRES_X11
def test_run_display_controls_real_x11vnc_connections(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_dir = _configure_state_dir(monkeypatch, tmp_path)
    login_log = state_dir / "login-twitter.log"
    port = _pick_free_tcp_port()
    monkeypatch.setattr(login_module, "VNC_PORT", port)
    send_command = login_module.send_x11vnc_command

    def open_only_while_closed(
        x11vnc_executable: str,
        display: str,
        remote_command: str,
        expected_pid: int,
        **kwargs: Any,
    ) -> None:
        if remote_command == "nodeny":
            _assert_vnc_denied(port)
        send_command(x11vnc_executable, display, remote_command, expected_pid, **kwargs)

    monkeypatch.setattr(login_module, "send_x11vnc_command", open_only_while_closed)
    xvfb = start_xvfb(log_file=login_log)
    x11vnc = None
    try:
        x11vnc = login_module._start_x11vnc_guarded(
            threading.Event(), "x11vnc", xvfb.display, login_log, 10.0
        )
        write_login_state(
            LoginTwitterState(
                pid=os.getpid(),
                x11vnc_pid=x11vnc.pid,
                xvfb_pid=xvfb.pid,
                display=xvfb.display,
            ),
            state_dir / "login-twitter.json",
        )

        monkeypatch.setattr(sys, "executable", "/another/environment/python")
        with _connect_vnc_client(port) as active_client:
            assert _run("hide") == (0, "", "")
            assert x11vnc.process.poll() is None
            assert _read_until_disconnect(active_client) == b""

        _assert_vnc_denied(port)

        assert _run("show") == (0, f"{VNC_ENDPOINT}\n", "")

        with _connect_vnc_client(port):
            pass
    finally:
        if x11vnc is not None:
            login_module._stop_x11vnc(x11vnc)
        stop_xvfb(xvfb)


@pytest.fixture
def real_serve_screen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Generator[tuple[XvfbProcess, str, Path, int]]:
    state_dir = _configure_state_dir(monkeypatch, tmp_path)
    port = _pick_free_tcp_port()
    monkeypatch.setattr(login_module, "VNC_PORT", port)
    monkeypatch.setattr(display_module, "is_stealthserp_serve_process", lambda _state, _port: True)
    xvfb = start_xvfb()
    log_path = state_dir / f"serve-{SERVE_PORT}.log"
    try:
        started_at = state_module.process_start_time(xvfb.pid)
        assert started_at is not None
        write_serve_state(
            ServeState(
                pid=os.getpid(),
                ws_endpoint=f"ws://127.0.0.1:{SERVE_PORT}/camoufox",
                playwright_server_pid=SERVE_PID + 1,
                browser_pid=SERVE_PID + 2,
                xvfb_pid=xvfb.pid,
                xvfb_started_at=started_at,
                port=SERVE_PORT,
            ),
            SERVE_PORT,
            state_dir / f"serve-{SERVE_PORT}.json",
        )

        which = shutil.which
        monkeypatch.setattr(shutil, "which", lambda name: None if name == "Xvfb" else which(name))
        try:
            yield xvfb, started_at, log_path, port
        finally:
            login_module.stop_x11vnc_sharing(xvfb, started_at, log_path=log_path)
    finally:
        stop_xvfb(xvfb)


@REQUIRES_X11
def test_run_display_shares_and_releases_real_serve_screen(
    real_serve_screen: tuple[XvfbProcess, str, Path, int],
) -> None:
    xvfb, started_at, log_path, port = real_serve_screen
    record = log_path.with_suffix(".vnc.json")
    assert _run("show") == (0, f"{VNC_ENDPOINT}\n", "")
    shared_pid = json.loads(record.read_text())["pid"]
    assert is_pid_alive(shared_pid)
    assert log_path.exists() is True
    assert _run("show") == (0, f"{VNC_ENDPOINT}\n", "")
    assert json.loads(record.read_text())["pid"] == shared_pid

    with _connect_vnc_client(port) as active_client:
        assert _run("hide") == (0, "", "")
        assert _read_until_disconnect(active_client) == b""
    assert is_pid_alive(shared_pid) is False
    assert not record.exists()
    _assert_port_closed(port)

    assert _run("show") == (0, f"{VNC_ENDPOINT}\n", "")
    with _connect_vnc_client(port) as active_client:
        assert login_module.stop_x11vnc_sharing(xvfb, started_at, log_path=log_path) is True
        assert _read_until_disconnect(active_client) == b""
    assert not record.exists()
    _assert_port_closed(port)


@REQUIRES_X11
def test_display_rejects_xvfb_from_another_server(
    monkeypatch: pytest.MonkeyPatch, real_serve_screen: tuple[XvfbProcess, str, Path, int]
) -> None:
    _, _, log_path, _ = real_serve_screen
    state = log_path.with_suffix(".json")
    payload = json.loads(state.read_text())
    payload["pid"] = os.getppid()
    state.write_text(json.dumps(payload))
    _forbid_subprocess_run(monkeypatch)
    code, out, err = _run("show")
    assert code == 1 and out == "" and "Cannot verify Xvfb" in err
    assert not log_path.exists()


@REQUIRES_X11
@pytest.mark.parametrize("mismatch", ["unrecorded", "x11vnc-start", "xvfb-start"])
def test_unrelated_x11vnc_on_same_display_and_log_is_never_controlled_or_stopped(
    monkeypatch: pytest.MonkeyPatch,
    real_serve_screen: tuple[XvfbProcess, str, Path, int],
    mismatch: str,
) -> None:
    xvfb, started_at, log_path, port = real_serve_screen
    other = login_module._start_x11vnc_guarded(
        threading.Event(), "x11vnc", xvfb.display, log_path, 10.0
    )
    try:
        if mismatch != "unrecorded":
            identity = login_module._process_identity(
                other.pid, "x11vnc", xvfb.display, log_path=log_path
            )
            assert identity is not None
            xvfb_identity = login_module.serve_xvfb_identity(
                xvfb.pid, xvfb.display, os.getpid(), started_at
            )
            if mismatch == "x11vnc-start":
                identity = f"{BOOT_ID}:{other.pid}:0:2:3:4"
            else:
                xvfb_identity = f"{BOOT_ID}:{xvfb.pid}:0:2:3:4"
            record = login_module.X11vncShare(other.pid, identity, xvfb_identity)
            log_path.with_suffix(".vnc.json").write_text(json.dumps(asdict(record)))
        _forbid_subprocess_run(monkeypatch)
        assert _run("show")[0] == 1
        assert _run("hide")[0] == 1
        assert login_module.stop_x11vnc_sharing(xvfb, started_at, log_path=log_path)
        assert other.process.poll() is None
        with _connect_vnc_client(port):
            pass
    finally:
        login_module._stop_x11vnc(other)
