import os
import shutil
import subprocess
import sys
from typing import Literal, TextIO

from stealthserp.browser.xvfb import is_pid_alive
from stealthserp.login import VNC_ENDPOINT, read_login_state

_X11VNC_COMMAND_TIMEOUT_SEC = 5.0
_X11VNC_REMOTE_INFO_PREFIX = ">>> sending remote command:"


class DisplayError(Exception):
    pass


def run_display(
    action: Literal["show", "hide"],
    *,
    platform: str | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    resolved_platform = platform if platform is not None else sys.platform
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr

    if resolved_platform != "linux":
        _write_error(
            err_stream,
            f"stealthserp display is only supported on Linux (current platform: {resolved_platform}).",
        )
        return 1

    x11vnc_executable = shutil.which("x11vnc")
    if x11vnc_executable is None:
        _write_error(
            err_stream,
            "x11vnc is required for stealthserp display, but x11vnc was not found in PATH.",
        )
        return 1

    state = read_login_state()
    if state is None or not is_pid_alive(state.pid) or not is_pid_alive(state.x11vnc_pid):
        _write_error(err_stream, "login twitter is not running.")
        return 1

    try:
        if action == "show":
            _show_display(x11vnc_executable, state.display)
            print(VNC_ENDPOINT, file=out_stream, flush=True)
            return 0
        if action == "hide":
            _hide_display(x11vnc_executable, state.display)
            return 0
        raise DisplayError(f"Unsupported display action: {action}")
    except DisplayError as exc:
        _write_error(err_stream, str(exc))
        return 1


def _show_display(x11vnc_executable: str, display: str) -> None:
    _send_x11vnc_command(x11vnc_executable, display, "nodeny")


def _hide_display(x11vnc_executable: str, display: str) -> None:
    _send_x11vnc_command(x11vnc_executable, display, "deny")
    _send_x11vnc_command(x11vnc_executable, display, "disconnect:all")


def _send_x11vnc_command(
    x11vnc_executable: str,
    display: str,
    remote_command: str,
    *,
    timeout_sec: float = _X11VNC_COMMAND_TIMEOUT_SEC,
) -> str:
    env = _build_x11vnc_env()
    command = [
        x11vnc_executable,
        "-display",
        display,
        "-sync",
        "-R",
        remote_command,
    ]
    try:
        completed = subprocess.run(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DisplayError(
            f"x11vnc remote command '{remote_command}' on display {display} "
            f"timed out after {timeout_sec:g}s."
        ) from exc
    except OSError as exc:
        raise DisplayError(
            f"Failed to run x11vnc remote command '{remote_command}' on display {display}: {exc}"
        ) from exc

    if completed.returncode != 0:
        detail = _extract_command_error(completed.stderr, completed.stdout, completed.returncode)
        raise DisplayError(
            f"x11vnc remote command '{remote_command}' on display {display} failed: {detail}"
        )

    return completed.stdout.strip()


def _build_x11vnc_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("WAYLAND_DISPLAY", None)
    return env


def _extract_command_error(stderr: str, stdout: str, returncode: int) -> str:
    stderr_lines = [
        line.strip()
        for line in stderr.splitlines()
        if line.strip() and not line.strip().startswith(_X11VNC_REMOTE_INFO_PREFIX)
    ]
    if stderr_lines:
        return _single_line(" ".join(stderr_lines))
    if stderr.strip():
        return _single_line(stderr)
    if stdout.strip():
        return _single_line(stdout)
    return f"exit status {returncode}"


def _write_error(err_stream: TextIO, message: str) -> None:
    print(_single_line(message), file=err_stream, flush=True)


def _single_line(message: str) -> str:
    return " ".join(message.split()) or "unknown error"
