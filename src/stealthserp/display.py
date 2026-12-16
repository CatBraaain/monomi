import os
import re
import shutil
import sys
import time
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, TextIO

from stealthserp import login
from stealthserp.paths import (
    get_serve_log_path,
    get_serve_state_path,
    get_state_dir,
)
from stealthserp.serve.state import (
    ServeStateError,
    ValidState,
    inspect_process,
    inspect_serve_state,
    is_same_process_alive,
    is_stealthserp_serve_process,
)

_DISPLAY_RE = re.compile(r":[0-9]+(?:\.[0-9]+)?")
_SERVE_STATE_NAME_RE = re.compile(r"serve-([0-9]+)\.json")


class DisplayError(Exception):
    pass


_UNVERIFIABLE_STATE_ERRORS = (DisplayError, login.LoginTwitterError, ServeStateError, OSError)


@dataclass(frozen=True)
class _LoginScreen:
    state: login.LoginTwitterState

    @property
    def label(self) -> str:
        return "login twitter"

    @property
    def display(self) -> str:
        return self.state.display

    @property
    def x11vnc_pid(self) -> int:
        return self.state.x11vnc_pid


@dataclass(frozen=True)
class _ServeScreen:
    port: int
    display: str
    xvfb_identity: str
    share: login.X11vncShare | None

    @property
    def label(self) -> str:
        return f"serve on port {self.port}"

    @property
    def log_path(self) -> Path:
        return get_serve_log_path(self.port)

    @property
    def x11vnc_pid(self) -> int | None:
        return self.share.pid if self.share else None


_Screen = _LoginScreen | _ServeScreen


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

    try:
        if action == "show":
            _show(x11vnc_executable, out_stream)
        elif action == "hide":
            _hide(x11vnc_executable)
        else:
            raise DisplayError(f"Unsupported display action: {action}")
    except _UNVERIFIABLE_STATE_ERRORS as exc:
        _write_error(err_stream, str(exc))
        return 1
    return 0


def _show(x11vnc_executable: str, out_stream: TextIO) -> None:
    screens = _list_screens()
    if len(screens) != 1:
        raise DisplayError(_describe_show_targets(screens))

    screen = screens[0]
    if isinstance(screen, _ServeScreen) and screen.share is None:
        if login.is_vnc_port_in_use(login.VNC_PORT) or login.read_vnc_listeners():
            raise DisplayError(f"VNC port {login.VNC_PORT} is already in use.")
        with login.start_x11vnc(
            x11vnc_executable, screen.display, screen.log_path, screen.xvfb_identity
        ) as (share, deadline):
            shared_screen = replace(screen, share=share)
            _send_to_x11vnc(x11vnc_executable, shared_screen, "nodeny", deadline)
            if time.monotonic() >= deadline or _serve_screen(screen.port) != shared_screen:
                raise DisplayError(f"Could not confirm x11vnc startup on display {screen.display}.")
            print(login.VNC_ENDPOINT, file=out_stream, flush=True)
        return
    _send_to_x11vnc(x11vnc_executable, screen, "nodeny")
    print(login.VNC_ENDPOINT, file=out_stream, flush=True)


def _hide(x11vnc_executable: str) -> None:
    if not login.read_vnc_listeners():
        raise DisplayError(f"Nothing to hide: no x11vnc is listening on {login.VNC_ENDPOINT}.")

    targets = [
        screen
        for screen in _list_screens(for_hide=True)
        if screen.x11vnc_pid is not None and _owns_vnc_listener(screen.x11vnc_pid)
    ]
    if not targets:
        raise DisplayError(
            f"Cannot identify the x11vnc listening on {login.VNC_ENDPOINT}: "
            "it does not belong to login twitter or serve."
        )
    if len(targets) > 1:
        raise DisplayError(
            f"Cannot uniquely identify the x11vnc listening on {login.VNC_ENDPOINT}."
        )

    screen = targets[0]
    for remote_command in ("deny", "disconnect:all"):
        _send_to_x11vnc(x11vnc_executable, screen, remote_command)
    if isinstance(screen, _ServeScreen) and screen.share is not None:
        if _serve_screen(screen.port) != screen:
            raise DisplayError(f"Cannot verify {screen.label} on display {screen.display}.")
        if not login.stop_x11vnc_process(screen.share, screen.display, log_path=screen.log_path):
            raise DisplayError(f"Could not confirm x11vnc (pid {screen.share.pid}) exit.")


def _describe_show_targets(screens: list[_Screen]) -> str:
    if not screens:
        return "Nothing to show: no login twitter or serve is running on a virtual display."
    labels = ", ".join(screen.label for screen in screens)
    return f"Cannot choose a screen to show: {labels} are running. Stop all but one."


def _send_to_x11vnc(
    x11vnc_executable: str, screen: _Screen, remote_command: str, deadline: float | None = None
) -> None:
    pid = screen.x11vnc_pid
    if pid is None or not login.x11vnc_pid_matches(
        x11vnc_executable, screen.display, pid, deadline=deadline
    ):
        raise DisplayError(f"Cannot verify x11vnc on display {screen.display}.")

    def verify_target() -> None:
        if remote_command == "nodeny":
            if _list_screens() != [screen]:
                raise DisplayError(f"The screen to share changed for {screen.label}.")
        elif screen not in _list_screens(for_hide=True):
            raise DisplayError(f"Cannot verify {screen.label} on display {screen.display}.")

    login.send_x11vnc_command(
        x11vnc_executable,
        screen.display,
        remote_command,
        pid,
        deadline=deadline,
        verify_target=verify_target,
    )


def _owns_vnc_listener(pid: int) -> bool:
    try:
        login.verify_vnc_listeners(pid)
    except login.LoginTwitterError:
        return False
    return True


def _list_screens(*, for_hide: bool = False) -> list[_Screen]:
    screens: list[_Screen] = []
    ignored = _UNVERIFIABLE_STATE_ERRORS if for_hide else ()
    with suppress(*ignored):
        state = login.read_running_login_state()
        if state is not None:
            screens.append(_LoginScreen(state))
    for port in _serve_state_ports():
        with suppress(*ignored):
            screen = _serve_screen(port)
            if screen is not None:
                screens.append(screen)
    return screens


def _serve_screen(port: int) -> _ServeScreen | None:
    state_path = get_serve_state_path(port)
    inspection = inspect_serve_state(port, state_path)
    if not isinstance(inspection, ValidState):
        raise DisplayError(f"Cannot verify processes in corrupt serve state file {state_path}.")
    state = inspection.state
    if not is_stealthserp_serve_process(state, port) or state.xvfb_pid is None:
        return None
    xvfb_pid = state.xvfb_pid
    if state.xvfb_started_at is None:
        raise DisplayError(
            f"Cannot verify Xvfb (pid {xvfb_pid}) of serve on port {port}: "
            "its start time is not recorded."
        )
    snapshot = inspect_process(xvfb_pid)
    if snapshot is None or not snapshot.started_at:
        if not is_same_process_alive(xvfb_pid, state.xvfb_started_at):
            return None
        raise DisplayError(f"Cannot verify Xvfb (pid {xvfb_pid}) of serve on port {port}.")
    if snapshot.started_at != state.xvfb_started_at:
        return None
    argv = snapshot.argv or ()
    if len(argv) < 2 or Path(argv[0]).name != "Xvfb" or not _DISPLAY_RE.fullmatch(argv[1]):
        raise DisplayError(f"Cannot verify Xvfb (pid {xvfb_pid}) of serve on port {port}.")
    display = argv[1]
    identity = login.serve_xvfb_identity(xvfb_pid, display, state.pid, state.xvfb_started_at)
    share = login.read_x11vnc_share(display, get_serve_log_path(port), identity)
    return _ServeScreen(port, display, identity, share)


def _serve_state_ports() -> list[int]:
    try:
        with os.scandir(get_state_dir()) as entries:
            ports = [_SERVE_STATE_NAME_RE.fullmatch(entry.name) for entry in entries]
    except FileNotFoundError:
        return []
    return sorted(int(match.group(1)) for match in ports if match is not None)


def _write_error(err_stream: TextIO, message: str) -> None:
    print(_single_line(message), file=err_stream, flush=True)


def _single_line(message: str) -> str:
    return " ".join(message.split()) or "unknown error"
