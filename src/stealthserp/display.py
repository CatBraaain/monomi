import shutil
import sys
from typing import Literal, TextIO

from stealthserp import login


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

    state = login.read_running_login_state()
    if state is None:
        _write_error(err_stream, "login twitter is not running.")
        return 1

    try:
        if action == "show":
            commands = ("nodeny",)
        elif action == "hide":
            commands = ("deny", "disconnect:all")
        else:
            raise DisplayError(f"Unsupported display action: {action}")

        for command in commands:
            if not login.x11vnc_pid_matches(x11vnc_executable, state.display, state.x11vnc_pid):
                raise DisplayError(f"Cannot verify x11vnc on display {state.display}.")
            login.send_x11vnc_command(x11vnc_executable, state.display, command, state.x11vnc_pid)
    except (DisplayError, login.LoginTwitterError) as exc:
        _write_error(err_stream, str(exc))
        return 1

    if action == "show":
        print(login.VNC_ENDPOINT, file=out_stream, flush=True)
    return 0


def _write_error(err_stream: TextIO, message: str) -> None:
    print(_single_line(message), file=err_stream, flush=True)


def _single_line(message: str) -> str:
    return " ".join(message.split()) or "unknown error"
