import ctypes
import errno
import os
import random
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TextIO

_TMP_DIR = Path("/tmp")
_X11_SOCKET_DIR = Path("/tmp/.X11-unix")
_PROC_DIR = Path("/proc")
_PROC_NET_UNIX_PATH = Path("/proc/net/unix")
_ABSTRACT_X11_PREFIX = "@/tmp/.X11-unix/X"
_FILE_X11_PREFIX = "/tmp/.X11-unix/X"
_LOCK_PREFIX = ".X"
_LOCK_SUFFIX = "-lock"
_XVFB_SCREEN = "1920x1080x24"
_RESERVATION_PREFIX = "\0stealthweb-xvfb-"
_PEER_CREDENTIALS = struct.Struct("iII")
_MAX_START_ATTEMPTS = 5
_POLL_INTERVAL_SEC = 0.05
_PROC_NET_UNIX_MIN_COLUMNS = 8
_PROC_NET_UNIX_PATH_COLUMN = 7
_WINDOWS_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WINDOWS_STILL_ACTIVE = 259
_ZOMBIE_PROC_STATES = frozenset({"Z", "X"})


class XvfbError(Exception):
    pass


@dataclass
class XvfbProcess:
    display: str
    display_number: int
    pid: int
    process: subprocess.Popen[bytes]
    _log_handle: IO[bytes] | None = None


def is_xvfb_available() -> bool:
    return sys.platform == "linux" and shutil.which("Xvfb") is not None


def list_used_x11_displays() -> set[int]:
    used: set[int] = set()
    used.update(_list_lock_file_displays())
    used.update(_list_socket_file_displays())
    used.update(_list_abstract_x11_displays())
    return used


def pick_free_display(
    min_display: int = 65,
    max_display: int = 249,
    exclude: set[int] | None = None,
) -> int:
    if min_display > max_display:
        raise XvfbError(f"Invalid X11 display range: {min_display}..{max_display}")

    used_displays = list_used_x11_displays()
    if exclude:
        used_displays.update(exclude)

    free_displays = [
        display_number
        for display_number in range(min_display, max_display + 1)
        if display_number not in used_displays
    ]
    if not free_displays:
        raise XvfbError(f"No free X11 display available in range {min_display}-{max_display}")
    return random.choice(free_displays)


def start_xvfb(
    *,
    log_file: Path | None = None,
    stderr_to_devnull: bool = True,
    start_new_session: bool = False,
    startup_timeout_sec: float = 10.0,
    stop_event: threading.Event | None = None,
    stderr: TextIO | None = None,
) -> XvfbProcess:
    if sys.platform != "linux":
        raise XvfbError(f"Xvfb is only supported on Linux (current platform: {sys.platform})")

    xvfb_executable = shutil.which("Xvfb")
    if xvfb_executable is None:
        raise XvfbError("Xvfb executable not found in PATH")

    if startup_timeout_sec <= 0:
        raise XvfbError(f"startup_timeout_sec must be positive, got {startup_timeout_sec}")

    deadline = time.monotonic() + startup_timeout_sec
    tried_displays: set[int] = set()
    last_failure = "unknown error"

    for _attempt in range(_MAX_START_ATTEMPTS):
        if time.monotonic() >= deadline:
            raise XvfbError(
                f"Failed to start Xvfb after {len(tried_displays)} attempt(s): {last_failure}"
            ) from TimeoutError()
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as reservation:
            display_number = _reserve_display(reservation, tried_displays)
            if display_number in list_used_x11_displays():
                last_failure = f"Display :{display_number} is already in use"
                continue
            display = f":{display_number}"

            if stop_event is not None and stop_event.is_set():
                raise XvfbError("Xvfb startup interrupted.")
            log_handle = _open_log_file(log_file) if log_file is not None else None
            process = _spawn_xvfb_process(
                xvfb_executable=xvfb_executable,
                display=display,
                log_handle=log_handle,
                stderr_to_devnull=stderr_to_devnull,
                start_new_session=start_new_session,
            )

            xvfb = XvfbProcess(
                display=display,
                display_number=display_number,
                pid=process.pid,
                process=process,
                _log_handle=log_handle,
            )

            try:
                readiness, return_code = _wait_for_xvfb_ready(
                    process, display_number, deadline, stop_event
                )
                if readiness == "ready":
                    return xvfb
                if readiness == "timeout":
                    raise XvfbError(
                        f"Xvfb on display {display} did not become ready within {startup_timeout_sec:g}s"
                    ) from TimeoutError()
            except BaseException:
                _stop_failed_xvfb(xvfb, stderr)
                raise

        _close_log_handle(xvfb)
        _remove_own_lock_file(display_number, process.pid)
        last_failure = f"Xvfb exited with code {return_code} on display {display}"

    raise XvfbError(f"Failed to start Xvfb after {len(tried_displays)} attempt(s): {last_failure}")


def _reserve_display(reservation: socket.socket, tried_displays: set[int]) -> int:
    while True:
        number = pick_free_display(exclude=tried_displays)
        tried_displays.add(number)
        try:
            reservation.bind(f"{_RESERVATION_PREFIX}{number}")
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                continue
            raise XvfbError(f"Cannot reserve X11 display :{number}: {exc}") from exc
        return number


def _stop_failed_xvfb(xvfb: XvfbProcess, stderr: TextIO | None) -> None:
    try:
        if stop_xvfb(xvfb):
            return
        reason = "process did not exit"
    except (OSError, subprocess.SubprocessError, XvfbError, RuntimeError) as exc:
        reason = " ".join(str(exc).split())
    print(
        f"Warning: Failed to stop Xvfb on {xvfb.display} (pid {xvfb.pid}): {reason}",
        file=stderr if stderr is not None else sys.stderr,
    )


def stop_xvfb(
    xvfb: XvfbProcess,
    *,
    term_timeout_sec: float = 5.0,
    kill_timeout_sec: float = 2.0,
) -> bool:
    try:
        if xvfb.process.poll() is not None:
            _remove_own_lock_file(xvfb.display_number, xvfb.pid)
            return True

        terminated = _terminate_process_with_wait(xvfb.process, term_timeout_sec)
        if terminated:
            _remove_own_lock_file(xvfb.display_number, xvfb.pid)
            return True

        killed = _kill_process_with_wait(xvfb.process, kill_timeout_sec)
        if killed:
            _remove_own_lock_file(xvfb.display_number, xvfb.pid)
            return True

        return False
    finally:
        _close_log_handle(xvfb)


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _is_windows_pid_alive(pid)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        if sys.platform == "linux" and _is_linux_zombie(pid):
            return False
        return True
    except OSError:
        return False

    if sys.platform == "linux" and _is_linux_zombie(pid):
        return False
    return True


def stop_pid(
    pid: int,
    *,
    term_timeout_sec: float = 5.0,
    kill_timeout_sec: float = 2.0,
) -> bool:
    if pid <= 0 or not is_pid_alive(pid):
        return True

    if not _send_signal(pid, signal.SIGTERM):
        return not is_pid_alive(pid)

    if _wait_for_pid_exit(pid, term_timeout_sec):
        return True

    sigkill = getattr(signal, "SIGKILL", None)
    if sigkill is not None:
        if not _send_signal(pid, sigkill):
            return not is_pid_alive(pid)
        return _wait_for_pid_exit(pid, kill_timeout_sec)

    return not is_pid_alive(pid)


def _list_lock_file_displays() -> set[int]:
    displays: set[int] = set()
    try:
        filenames = os.listdir(_TMP_DIR)
    except OSError:
        return displays

    for filename in filenames:
        display_number = _parse_lock_filename(filename)
        if display_number is not None:
            displays.add(display_number)
    return displays


def _list_socket_file_displays() -> set[int]:
    displays: set[int] = set()
    try:
        entries = list(_X11_SOCKET_DIR.iterdir())
    except OSError:
        return displays

    for entry in entries:
        display_number = _parse_socket_filename(entry.name)
        if display_number is not None:
            displays.add(display_number)
    return displays


def _list_abstract_x11_displays() -> set[int]:
    displays: set[int] = set()
    try:
        content = _PROC_NET_UNIX_PATH.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return displays

    for line in content.splitlines()[1:]:
        parts = line.split()
        if len(parts) < _PROC_NET_UNIX_MIN_COLUMNS:
            continue
        display_number = _parse_proc_net_unix_path(parts[_PROC_NET_UNIX_PATH_COLUMN])
        if display_number is not None:
            displays.add(display_number)
    return displays


def _parse_lock_filename(filename: str) -> int | None:
    if not (filename.startswith(_LOCK_PREFIX) and filename.endswith(_LOCK_SUFFIX)):
        return None
    digits = filename[len(_LOCK_PREFIX) : -len(_LOCK_SUFFIX)]
    return _parse_non_negative_int(digits)


def _parse_socket_filename(filename: str) -> int | None:
    if not filename.startswith("X"):
        return None
    return _parse_non_negative_int(filename[1:])


def _parse_proc_net_unix_path(socket_path: str) -> int | None:
    if socket_path.startswith(_ABSTRACT_X11_PREFIX):
        return _parse_non_negative_int(socket_path[len(_ABSTRACT_X11_PREFIX) :])
    if socket_path.startswith(_FILE_X11_PREFIX):
        return _parse_non_negative_int(socket_path[len(_FILE_X11_PREFIX) :])
    return None


def _parse_non_negative_int(raw_digits: str) -> int | None:
    if not (raw_digits and raw_digits.isascii() and raw_digits.isdigit()):
        return None
    return int(raw_digits)


def _open_log_file(log_file: Path) -> IO[bytes]:
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        return log_file.open("ab")
    except OSError as exc:
        raise XvfbError(f"Failed to open Xvfb log file {log_file}: {exc}") from exc


def _spawn_xvfb_process(
    *,
    xvfb_executable: str,
    display: str,
    log_handle: IO[bytes] | None,
    stderr_to_devnull: bool,
    start_new_session: bool,
) -> subprocess.Popen[bytes]:
    stdout_target: int | IO[bytes] = log_handle if log_handle is not None else subprocess.DEVNULL
    if log_handle is not None:
        stderr_target: int | IO[bytes] | None = log_handle
    elif stderr_to_devnull:
        stderr_target = subprocess.DEVNULL
    else:
        stderr_target = None

    command = [
        xvfb_executable,
        display,
        "-screen",
        "0",
        _XVFB_SCREEN,
        "-nolisten",
        "tcp",
    ]
    try:
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=stdout_target,
            stderr=stderr_target,
            start_new_session=start_new_session,
        )
    except OSError as exc:
        if log_handle is not None:
            _close_stream_safely(log_handle)
        raise XvfbError(f"Failed to launch Xvfb on display {display}: {exc}") from exc


def _wait_for_xvfb_ready(
    process: subprocess.Popen[bytes],
    display_number: int,
    deadline: float,
    stop_event: threading.Event | None,
) -> tuple[str, int | None]:
    while True:
        if stop_event is not None and stop_event.is_set():
            raise XvfbError("Xvfb startup interrupted.")
        return_code = process.poll()
        if return_code is not None:
            return "exited", return_code
        if _is_display_socket_ready(display_number, process.pid) and process.poll() is None:
            return "ready", None
        remaining_sec = deadline - time.monotonic()
        if remaining_sec <= 0:
            return "timeout", None
        time.sleep(min(_POLL_INTERVAL_SEC, remaining_sec))


def _is_display_socket_ready(display_number: int, pid: int) -> bool:
    if sys.platform != "linux":
        return False
    path = str(_X11_SOCKET_DIR / f"X{display_number}")
    for address in (f"\0{path}", path):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.setblocking(False)
                probe.connect(address)
                credentials = probe.getsockopt(
                    socket.SOL_SOCKET, socket.SO_PEERCRED, _PEER_CREDENTIALS.size
                )
                peer_pid, _, _ = _PEER_CREDENTIALS.unpack(credentials)
                return peer_pid == pid
        except OSError:
            continue
    return False


def _terminate_process_with_wait(
    process: subprocess.Popen[bytes],
    timeout_sec: float,
) -> bool:
    try:
        process.terminate()
    except ProcessLookupError:
        return True
    except OSError:
        return process.poll() is not None

    try:
        process.wait(timeout=timeout_sec)
        return True
    except subprocess.TimeoutExpired:
        return False


def _kill_process_with_wait(
    process: subprocess.Popen[bytes],
    timeout_sec: float,
) -> bool:
    try:
        process.kill()
    except ProcessLookupError:
        return True
    except OSError:
        return process.poll() is not None

    try:
        process.wait(timeout=timeout_sec)
        return True
    except subprocess.TimeoutExpired:
        return False


def _close_log_handle(xvfb: XvfbProcess) -> None:
    handle = xvfb._log_handle
    xvfb._log_handle = None
    if handle is not None:
        _close_stream_safely(handle)


def _close_stream_safely(stream: IO[bytes]) -> None:
    try:
        stream.close()
    except OSError:
        pass


def _remove_own_lock_file(display_number: int, expected_pid: int) -> None:
    lock_path = _TMP_DIR / f".X{display_number}-lock"
    try:
        owner_pid = int(lock_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return
    if owner_pid != expected_pid:
        return
    try:
        lock_path.unlink()
    except OSError:
        pass


def _is_linux_zombie(pid: int) -> bool:
    status_path = _PROC_DIR / str(pid) / "status"
    try:
        status_text = status_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False

    for line in status_text.splitlines():
        if not line.startswith("State:"):
            continue
        tokens = line.split()
        if len(tokens) >= 2:
            return tokens[1] in _ZOMBIE_PROC_STATES
        return False
    return False


def _is_windows_pid_alive(pid: int) -> bool:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False
    kernel32 = windll.kernel32
    handle = kernel32.OpenProcess(_WINDOWS_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        exit_code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == _WINDOWS_STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _send_signal(pid: int, sig: int) -> bool:
    try:
        os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return False


def _wait_for_pid_exit(pid: int, timeout_sec: float) -> bool:
    deadline = time.monotonic() + timeout_sec
    while is_pid_alive(pid):
        remaining_sec = deadline - time.monotonic()
        if remaining_sec <= 0:
            return not is_pid_alive(pid)
        time.sleep(min(_POLL_INTERVAL_SEC, remaining_sec))
    return True
