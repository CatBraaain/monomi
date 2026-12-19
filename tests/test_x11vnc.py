import os
import signal
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from stealthweb import x11vnc as x11vnc_module
from stealthweb.x11vnc import (
    VNC_ENDPOINT,
    VNC_HOST,
    VNC_PORT,
    X11VNC_STARTUP_TIMEOUT_SEC,
    is_vnc_port_in_use,
)

BOOT_ID = "12345678-1234-4321-8765-123456789abc"


class FakePopen:
    def __init__(self, *, pid: int = 8001) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is not None:
            return self.returncode
        raise subprocess.TimeoutExpired(cmd=["x11vnc"], timeout=timeout or 0)


def test_x11vnc_constants_match_spec() -> None:
    assert VNC_HOST == "127.0.0.1"
    assert VNC_PORT == 5900
    assert VNC_ENDPOINT == "127.0.0.1:5900"
    assert X11VNC_STARTUP_TIMEOUT_SEC == 10.0


def test_is_vnc_port_in_use_detects_active_and_free_tcp_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        bound_port = listener.getsockname()[1]
        assert is_vnc_port_in_use(port=bound_port, host="127.0.0.1") is True

    assert is_vnc_port_in_use(port=bound_port, host="127.0.0.1") is False


def _write_x11vnc_process(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, str]:
    proc = tmp_path / "proc"
    monkeypatch.setattr(x11vnc_module, "_PROC_ROOT", proc)
    boot_file = proc / "sys/kernel/random/boot_id"
    boot_file.parent.mkdir(parents=True)
    boot_file.write_text(BOOT_ID)
    log = tmp_path / "serve-9379.log"
    log.touch()
    pid = 5501
    helper = proc / str(pid)
    (helper / "fd").mkdir(parents=True)
    (helper / "fd/2").hardlink_to(log)
    executable = proc / "x11vnc"
    executable.touch()
    (helper / "exe").symlink_to(executable)
    (helper / "cmdline").write_bytes(b"x11vnc\0-display\0:93\0")
    (helper / "stat").write_text(f"{pid} (x11vnc) S 5500 " + "0 " * 17 + "12345")
    identity = x11vnc_module._process_identity(pid, "x11vnc", ":93", log_path=log)
    assert identity is not None
    return log, identity


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process identity")
def test_pidfd_confirms_exit_even_if_pid_still_appears_alive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log, identity = _write_x11vnc_process(monkeypatch, tmp_path)
    monkeypatch.setattr(
        os, "pidfd_open", lambda pid: os.open(os.devnull, os.O_RDONLY), raising=False
    )
    send_signal = Mock()
    monkeypatch.setattr(signal, "pidfd_send_signal", send_signal, raising=False)
    monkeypatch.setattr(x11vnc_module, "is_pid_alive", lambda pid: True)

    assert x11vnc_module._stop_stale_helper(5501, "x11vnc", ":93", identity, log_path=log)
    assert send_signal.call_count == 1
    assert send_signal.call_args.args[1] == signal.SIGTERM


def test_x11vnc_query_uses_remaining_budget_and_rejects_late_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log_path = tmp_path / "serve-9379.log"
    process = FakePopen()
    monkeypatch.setattr(x11vnc_module.subprocess, "Popen", lambda *_args, **_kwargs: process)
    monkeypatch.setattr(x11vnc_module, "_can_bind_tcp", lambda *_args: False)
    clock = [0.0]
    timeouts: list[float] = []

    def late_query(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeouts.append(kwargs["timeout"])
        clock[0] = 0.11
        return subprocess.CompletedProcess(cmd, 0, stdout=f"aro=pid:{process.pid}")

    monkeypatch.setattr(x11vnc_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(x11vnc_module.subprocess, "run", late_query)
    with pytest.raises(x11vnc_module.X11vncError, match="did not become ready"):
        x11vnc_module._start_x11vnc_guarded("x11vnc", ":91", log_path, 0.1)
    assert timeouts == [0.1]
    assert process.terminated
