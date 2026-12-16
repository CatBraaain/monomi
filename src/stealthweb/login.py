import asyncio
import errno
import importlib
import ipaddress
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable, Generator, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import IO, Any, Literal, TextIO

from playwright.async_api import Browser, BrowserContext
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from stealthweb.browser.camoufox import (
    BROWSER_LAUNCH_TIMEOUT_SEC,
    PAGE_OPEN_TIMEOUT_SEC,
    add_setup_hint,
    prepare_camoufox_launch,
)
from stealthweb.browser.session import (
    BrowserRuntime,
    finish_before_cancelling,
    is_browser_disconnect_error,
)
from stealthweb.browser.xvfb import (
    XvfbError,
    XvfbProcess,
    is_pid_alive,
    start_xvfb,
    stop_xvfb,
)
from stealthweb.paths import (
    get_login_twitter_log_path,
    get_login_twitter_state_path,
    get_twitter_cookies_path,
)
from stealthweb.signals import SignalInterrupted, run_with_signal_handling
from stealthweb.startup_lock import open_startup_lock, try_lock

VNC_HOST = "127.0.0.1"
VNC_PORT = 5900
VNC_ENDPOINT = f"{VNC_HOST}:{VNC_PORT}"
X11VNC_STARTUP_TIMEOUT_SEC = 10.0
LOGIN_WAIT_TIMEOUT_SEC = 600.0
LOGIN_POLL_INTERVAL_SEC = 5.0
TWITTER_LOGIN_URL = "https://x.com/login"

_TWITTER_AUTH_COOKIE_NAME = "auth_token"
_XVFB_STARTUP_TIMEOUT_SEC = 10.0
_X11VNC_POLL_INTERVAL_SEC = 0.05
_X11VNC_QUERY_TIMEOUT_SEC = 0.5
_X11VNC_COMMAND_TIMEOUT_SEC = 5.0
_X11VNC_REMOTE_INFO_PREFIX = ">>> sending remote command:"
_TCP_LISTEN = 0x0A
_X11VNC_TERM_TIMEOUT_SEC = 5.0
_X11VNC_KILL_TIMEOUT_SEC = 2.0
_SOCKET_PROBE_TIMEOUT_SEC = 0.5
_CONTEXT_CLOSE_TIMEOUT_SEC = 5.0
_MS_PER_SEC = 1000.0
_PROC_ROOT = Path("/proc")
_BOOT_ID_PATTERN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_STAT_PPID_INDEX = 1
_STAT_START_TIME_INDEX = 19
_MAX_PID = 2**31 - 1
_DISPLAY_RE = re.compile(r":[0-9]+(?:\.[0-9]+)?")
_ADDR_IN_USE_ERRNOS = frozenset(
    {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", errno.EADDRINUSE)}
)

_CLEANUP_ERRORS = (
    PlaywrightError,
    XvfbError,
    OSError,
    RuntimeError,
    ValueError,
    EOFError,
    asyncio.InvalidStateError,
)


class LoginTwitterError(Exception):
    pass


@dataclass(frozen=True)
class LoginTwitterState:
    pid: int
    x11vnc_pid: int
    xvfb_pid: int
    display: str

    def to_dict(self) -> dict[str, int | str]:
        return {
            "pid": self.pid,
            "x11vnc_pid": self.x11vnc_pid,
            "xvfb_pid": self.xvfb_pid,
            "display": self.display,
        }


@dataclass(frozen=True)
class _MissingState:
    kind: Literal["missing"] = "missing"


@dataclass(frozen=True)
class _CorruptState:
    kind: Literal["corrupt"] = "corrupt"


@dataclass(frozen=True)
class _ValidState:
    state: LoginTwitterState
    login_identity: str | None
    x11vnc_identity: str | None
    xvfb_identity: str | None
    kind: Literal["valid"] = "valid"


_StateInspection = _MissingState | _CorruptState | _ValidState


@dataclass
class _X11vncProcess:
    pid: int
    process: subprocess.Popen[bytes]
    _log_handle: IO[bytes] | None = None


@dataclass
class _LoginResources:
    context: BrowserContext | None = None
    runtime: BrowserRuntime = field(default_factory=BrowserRuntime)
    x11vnc: _X11vncProcess | None = None
    xvfb: XvfbProcess | None = None
    state_path: Path | None = None
    state_written: bool = False


def read_login_state(state_path: Path | None = None) -> LoginTwitterState | None:
    inspection = _read_valid_state(state_path)
    return inspection.state if inspection else None


def read_running_login_state() -> LoginTwitterState | None:
    inspection = _read_verifiable_state()
    if inspection is None:
        return None

    state = inspection.state
    if not is_pid_alive(state.pid) or not is_pid_alive(state.x11vnc_pid):
        return None
    for name, pid, identity, parent in (
        ("login", state.pid, inspection.login_identity, None),
        ("x11vnc", state.x11vnc_pid, inspection.x11vnc_identity, state.pid),
    ):
        if identity and _process_identity(pid, name, state.display, parent_pid=parent) == identity:
            continue
        if _pid_reused(pid, identity):
            return None
        raise LoginTwitterError("Cannot verify the running login twitter screen.")
    return state


def _read_valid_state(state_path: Path | None = None) -> _ValidState | None:
    target = state_path if state_path is not None else get_login_twitter_state_path()
    try:
        inspection = _inspect_login_state_file(target)
    except LoginTwitterError:
        return None
    return inspection if isinstance(inspection, _ValidState) else None


def _read_verifiable_state(state_path: Path | None = None) -> _ValidState | None:
    target = state_path if state_path is not None else get_login_twitter_state_path()
    inspection = _inspect_login_state_file(target)
    if isinstance(inspection, _CorruptState):
        raise LoginTwitterError(f"Cannot verify processes in corrupt login state file {target}.")
    return inspection if isinstance(inspection, _ValidState) else None


def write_login_state(state: LoginTwitterState, state_path: Path | None = None) -> None:
    target = state_path if state_path is not None else get_login_twitter_state_path()
    payload = state.to_dict()
    for name, pid, parent in (
        ("login", state.pid, None),
        ("x11vnc", state.x11vnc_pid, state.pid),
        ("Xvfb", state.xvfb_pid, state.pid),
    ):
        identity = _process_identity(pid, name, state.display, parent_pid=parent)
        if identity is None:
            raise LoginTwitterError(f"Cannot verify {name} process (pid {pid}).")
        payload[f"{name.lower()}_identity"] = identity
    _atomic_write_json(target, payload)


def remove_login_state(state_path: Path | None = None) -> None:
    target = state_path if state_path is not None else get_login_twitter_state_path()
    target.unlink(missing_ok=True)


def is_vnc_port_in_use(port: int = VNC_PORT, host: str = VNC_HOST) -> bool:
    if not _can_bind_tcp(host, port):
        return True
    return _can_connect_tcp(host, port)


async def run_login_twitter(
    *,
    platform: str | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    resolved_platform = platform if platform is not None else sys.platform
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr
    state_path = get_login_twitter_state_path() if resolved_platform == "linux" else None

    try:
        return await run_with_signal_handling(
            _execute_login_twitter(
                state_path=state_path,
                out_stream=out_stream,
                err_stream=err_stream,
            )
        )
    except SignalInterrupted as exc:
        return exc.exit_code


async def _execute_login_twitter(
    *,
    state_path: Path | None,
    out_stream: TextIO,
    err_stream: TextIO,
) -> int:
    resources = _LoginResources(state_path=state_path)
    with ExitStack() as stack:
        try:
            if state_path is None:
                cookies_path = await _run_desktop_login(resources, err_stream)
            else:
                _lock_linux_login(stack, state_path)
                cookies_path = await _run_linux_login(resources, err_stream, state_path)
        except LoginTwitterError as exc:
            _write_error(err_stream, str(exc))
            return 1
        finally:
            cleanup = asyncio.create_task(_cleanup_resources(resources))
            try:
                await asyncio.shield(cleanup)
            finally:
                for warning in await cleanup:
                    _write_warning(err_stream, warning)

    print(f"Logged in. Cookies saved to {cookies_path}", file=out_stream, flush=True)
    return 0


def _lock_linux_login(stack: ExitStack, state_path: Path) -> None:
    try:
        lock = stack.enter_context(open_startup_lock(state_path))
        if not try_lock(lock):
            raise LoginTwitterError("login twitter is already running.")
    except OSError as exc:
        raise LoginTwitterError(f"Failed to lock login twitter: {exc}") from exc


async def _run_linux_login(
    resources: _LoginResources, err_stream: TextIO, state_path: Path
) -> Path:
    x11vnc_executable = _require_linux_dependencies()

    await _prepare_linux_state(state_path)

    if is_vnc_port_in_use(VNC_PORT, VNC_HOST):
        raise LoginTwitterError(f"VNC port {VNC_PORT} is already in use.")

    executable_path = await _install_camoufox()
    log_path = get_login_twitter_log_path()

    browser_started_at = time.monotonic()
    xvfb_timeout_sec = min(_XVFB_STARTUP_TIMEOUT_SEC, BROWSER_LAUNCH_TIMEOUT_SEC)
    starting = _start_xvfb_async(log_path, xvfb_timeout_sec)
    xvfb, cancelled = await finish_before_cancelling(starting)
    resources.xvfb = xvfb
    if cancelled is not None:
        raise cancelled

    xvfb_elapsed_sec = time.monotonic() - browser_started_at
    x11vnc = await _start_x11vnc_async(
        x11vnc_executable=x11vnc_executable,
        display=xvfb.display,
        log_file=log_path,
        startup_timeout_sec=X11VNC_STARTUP_TIMEOUT_SEC,
    )
    resources.x11vnc = x11vnc

    remaining_launch_sec = BROWSER_LAUNCH_TIMEOUT_SEC - xvfb_elapsed_sec
    if remaining_launch_sec <= 0:
        raise LoginTwitterError(f"Browser launch timed out after {BROWSER_LAUNCH_TIMEOUT_SEC:g}s.")

    await _launch_browser_into_resources(
        resources=resources,
        executable_path=executable_path,
        virtual_display=xvfb.display,
        timeout_sec=remaining_launch_sec,
    )

    state = LoginTwitterState(
        pid=os.getpid(),
        x11vnc_pid=x11vnc.pid,
        xvfb_pid=xvfb.pid,
        display=xvfb.display,
    )
    try:
        write_login_state(state, state_path)
    except OSError as exc:
        raise LoginTwitterError(f"Failed to write login state file {state_path}: {exc}") from exc
    resources.state_written = True

    context = await _open_login_page(_require_browser(resources))
    resources.context = context
    _write_linux_login_instructions(err_stream)
    return await _wait_for_and_save_cookies(resources, context)


async def _run_desktop_login(resources: _LoginResources, err_stream: TextIO) -> Path:
    executable_path = await _install_camoufox()
    await _launch_browser_into_resources(
        resources=resources,
        executable_path=executable_path,
        virtual_display=None,
        timeout_sec=BROWSER_LAUNCH_TIMEOUT_SEC,
    )
    context = await _open_login_page(_require_browser(resources))
    resources.context = context
    _write_desktop_login_instructions(err_stream)
    return await _wait_for_and_save_cookies(resources, context)


def _require_browser(resources: _LoginResources) -> Browser:
    if resources.runtime.browser is None:
        raise LoginTwitterError("Browser failed to start.")
    return resources.runtime.browser


async def _wait_for_and_save_cookies(
    resources: _LoginResources,
    context: BrowserContext,
) -> Path:
    cookies = await _wait_for_auth_cookies(
        context=context,
        browser=_require_browser(resources),
        x11vnc=resources.x11vnc,
        xvfb=resources.xvfb,
    )

    cookies_path = get_twitter_cookies_path()
    try:
        _atomic_write_json(cookies_path, cookies)
    except OSError as exc:
        raise LoginTwitterError(f"Failed to save Twitter cookies to {cookies_path}: {exc}") from exc

    return cookies_path


def _require_linux_dependencies() -> str:
    xvfb_executable = shutil.which("Xvfb")
    x11vnc_executable = shutil.which("x11vnc")

    if xvfb_executable is None and x11vnc_executable is None:
        raise LoginTwitterError(
            "login twitter on Linux is not supported without Xvfb and x11vnc in PATH."
        )
    if xvfb_executable is None:
        raise LoginTwitterError("login twitter on Linux is not supported without Xvfb in PATH.")
    if x11vnc_executable is None:
        raise LoginTwitterError("login twitter on Linux is not supported without x11vnc in PATH.")
    return x11vnc_executable


async def _prepare_linux_state(state_path: Path) -> None:
    inspection = _read_verifiable_state(state_path)
    if inspection is None:
        return

    state = inspection.state
    identity = inspection.login_identity
    if is_pid_alive(state.pid) and not _pid_reused(state.pid, identity):
        if not identity or _process_identity(state.pid, "login", state.display) != identity:
            raise LoginTwitterError(f"Cannot verify login twitter process (pid {state.pid}).")
        raise LoginTwitterError("login twitter is already running.")

    unstopped: list[str] = []
    helpers = (
        ("x11vnc", state.x11vnc_pid, inspection.x11vnc_identity),
        ("Xvfb", state.xvfb_pid, inspection.xvfb_identity),
    )
    for name, pid, identity in helpers:
        if not is_pid_alive(pid) or _pid_reused(pid, identity):
            continue
        stopped = await asyncio.to_thread(_stop_stale_helper, pid, name, state.display, identity)
        if not stopped:
            unstopped.append(f"{name} (pid {pid})")

    if unstopped:
        processes = ", ".join(unstopped)
        raise LoginTwitterError(f"Could not stop stale login twitter process(es): {processes}.")

    try:
        remove_login_state(state_path)
    except OSError as exc:
        raise LoginTwitterError(
            f"Failed to remove stale login state file {state_path}: {exc}"
        ) from exc


def _process_start(pid: int, parent_pid: int | None = None) -> str | None:
    try:
        stat = (_PROC_ROOT / str(pid) / "stat").read_bytes()
        fields = stat.rpartition(b") ")[2].split()
        if parent_pid is not None and int(fields[_STAT_PPID_INDEX]) != parent_pid:
            return None
        start_ticks = int(fields[_STAT_START_TIME_INDEX])
        boot_id = (_PROC_ROOT / "sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        if start_ticks < 0 or not re.fullmatch(_BOOT_ID_PATTERN, boot_id):
            return None
        return f"{boot_id}:{pid}:{start_ticks}"
    except (OSError, ValueError, IndexError):
        return None


def _pid_reused(pid: int, identity: str | None) -> bool:
    if not identity:
        return False
    start = _process_start(pid)
    return start is not None and start != identity.rsplit(":", 3)[0]


def _process_identity(
    pid: int,
    name: str,
    display: str,
    *,
    parent_pid: int | None = None,
    log_path: Path | None = None,
    serve_xvfb: bool = False,
) -> str | None:
    proc = _PROC_ROOT / str(pid)
    try:
        uid = proc.stat().st_uid
        if not hasattr(os, "geteuid") or uid != os.geteuid():
            return None
        exe = (proc / "exe").stat()
        if name != "login":
            args = (proc / "cmdline").read_bytes().split(b"\x00")
            display_arg = display.encode("ascii")
            if serve_xvfb:
                executable = proc / "cwd" / os.fsdecode(args[0])
                if executable.name != name or not os.path.samestat(exe, executable.stat()):
                    return None
            else:
                if log_path is None:
                    executable = shutil.which(name)
                    if not executable or not os.path.samestat(exe, os.stat(executable)):
                        return None
                elif (proc / "exe").readlink().name != name:
                    return None
                log_target = log_path if log_path is not None else get_login_twitter_log_path()
                if not (proc / "fd/2").samefile(log_target):
                    return None
            if name == "Xvfb" and args[1:2] != [display_arg]:
                return None
            if name == "x11vnc" and args[1:3] != [b"-display", display_arg]:
                return None

        start = _process_start(pid, parent_pid)
        return f"{start}:{uid}:{exe.st_dev}:{exe.st_ino}" if start else None
    except (OSError, ValueError):
        return None


def _stop_stale_helper(
    pid: int, name: str, display: str, identity: str | None, *, log_path: Path | None = None
) -> bool:
    if sys.platform != "linux":
        return False
    if not identity or not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        return False
    try:
        pidfd = os.pidfd_open(pid)
        try:
            if _process_identity(pid, name, display, log_path=log_path) != identity:
                return _pid_reused(pid, identity)
            poller = select.poll()
            poller.register(pidfd, select.POLLIN)
            for sig, timeout_sec in (
                (signal.SIGTERM, _X11VNC_TERM_TIMEOUT_SEC),
                (signal.SIGKILL, _X11VNC_KILL_TIMEOUT_SEC),
            ):
                signal.pidfd_send_signal(pidfd, sig)
                events = poller.poll(int(timeout_sec * _MS_PER_SEC))
                if events:
                    return bool(events[0][1] & select.POLLIN)
            return False
        finally:
            os.close(pidfd)
    except ProcessLookupError:
        return not is_pid_alive(pid) or _pid_reused(pid, identity)
    except OSError:
        return False


def serve_xvfb_identity(pid: int, display: str, parent_pid: int, started_at: str) -> str:
    identity = _process_identity(pid, "Xvfb", display, parent_pid=parent_pid, serve_xvfb=True)
    boot_id, _, ticks = started_at.partition(":")
    if not identity or not identity.startswith(f"{boot_id}:{pid}:{ticks}:"):
        raise LoginTwitterError(f"Cannot verify Xvfb (pid {pid}) of serve (pid {parent_pid}).")
    return identity


@dataclass(frozen=True)
class X11vncShare:
    pid: int
    identity: str
    xvfb_identity: str

    def remove_record(self, log_path: Path) -> None:
        if _read_share_record(log_path) == self:
            log_path.with_suffix(".vnc.json").unlink(missing_ok=True)


def _read_share_record(log_path: Path) -> X11vncShare | None:
    path = log_path.with_suffix(".vnc.json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (ValueError, RecursionError) as exc:
        raise LoginTwitterError(f"Invalid x11vnc state file {path}.") from exc
    if isinstance(payload, dict):
        pid = _parse_positive_int(payload.get("pid"))
        xvfb_identity = payload.get("xvfb_identity")
        if pid and isinstance(xvfb_identity, str):
            identity = _parse_identity(payload.get("identity"), pid)
            if identity:
                return X11vncShare(pid, identity, xvfb_identity)
    raise LoginTwitterError(f"Invalid x11vnc state file {path}.")


def read_x11vnc_share(display: str, log_path: Path, xvfb_identity: str) -> X11vncShare | None:
    share = _read_share_record(log_path)
    if share is None or share.xvfb_identity != xvfb_identity:
        return None
    if not is_pid_alive(share.pid) or _pid_reused(share.pid, share.identity):
        return None
    if _process_identity(share.pid, "x11vnc", display, log_path=log_path) != share.identity:
        raise LoginTwitterError(f"Cannot verify x11vnc (pid {share.pid}) on display {display}.")
    return share


def stop_x11vnc_process(share: X11vncShare, display: str, *, log_path: Path) -> bool:
    if not _stop_stale_helper(share.pid, "x11vnc", display, share.identity, log_path=log_path):
        return False
    share.remove_record(log_path)
    return True


def stop_x11vnc_sharing(xvfb: XvfbProcess, started_at: str, *, log_path: Path) -> bool:
    try:
        identity = serve_xvfb_identity(xvfb.pid, xvfb.display, os.getpid(), started_at)
        share = read_x11vnc_share(xvfb.display, log_path, identity)
        return share is None or stop_x11vnc_process(share, xvfb.display, log_path=log_path)
    except (LoginTwitterError, OSError):
        return False


async def _install_camoufox() -> str | None:
    try:
        return await asyncio.to_thread(prepare_camoufox_launch)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise LoginTwitterError(f"Failed to prepare Camoucat installation: {exc}") from exc


async def _start_xvfb_async(log_path: Path, startup_timeout_sec: float) -> XvfbProcess:
    try:
        return await asyncio.to_thread(
            start_xvfb,
            log_file=log_path,
            stderr_to_devnull=False,
            startup_timeout_sec=startup_timeout_sec,
        )
    except Exception as exc:
        raise LoginTwitterError(f"Failed to start Xvfb: {exc}") from exc


async def _start_x11vnc_async(
    *,
    x11vnc_executable: str,
    display: str,
    log_file: Path,
    startup_timeout_sec: float,
) -> _X11vncProcess:
    aborted = threading.Event()
    worker = asyncio.create_task(
        asyncio.to_thread(
            _start_x11vnc_guarded,
            aborted,
            x11vnc_executable,
            display,
            log_file,
            startup_timeout_sec,
        )
    )
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError as cancelled:
        aborted.set()
        try:
            started = await worker
        except Exception as exc:
            raise cancelled from exc
        await asyncio.to_thread(_stop_x11vnc, started)
        raise
    except LoginTwitterError:
        raise
    except Exception as exc:
        raise LoginTwitterError(f"Failed to start x11vnc: {exc}") from exc


@contextmanager
def start_x11vnc(
    x11vnc_executable: str, display: str, log_file: Path, xvfb_identity: str
) -> Generator[tuple[X11vncShare, float]]:
    deadline = time.monotonic() + X11VNC_STARTUP_TIMEOUT_SEC
    x11vnc = _start_x11vnc_guarded(
        threading.Event(),
        x11vnc_executable,
        display,
        log_file,
        X11VNC_STARTUP_TIMEOUT_SEC,
        defer_open=True,
    )
    share = None
    try:
        identity = _process_identity(
            x11vnc.pid, "x11vnc", display, parent_pid=os.getpid(), log_path=log_file
        )
        if not identity:
            raise LoginTwitterError(f"Cannot verify new x11vnc (pid {x11vnc.pid}).")
        _verify_pidfd_signaling(x11vnc.pid)
        share = X11vncShare(x11vnc.pid, identity, xvfb_identity)
        _atomic_write_json(log_file.with_suffix(".vnc.json"), asdict(share))
        yield share, deadline
    except BaseException as exc:
        if not _stop_x11vnc(x11vnc):
            raise LoginTwitterError(
                f"{exc} Could not confirm x11vnc (pid {x11vnc.pid}) exit."
            ) from exc
        if share is not None:
            share.remove_record(log_file)
        raise
    if x11vnc._log_handle is not None:
        _close_stream_safely(x11vnc._log_handle)


def _verify_pidfd_signaling(pid: int) -> None:
    try:
        pidfd = os.pidfd_open(pid)
        try:
            signal.pidfd_send_signal(pidfd, 0)
        finally:
            os.close(pidfd)
    except (AttributeError, OSError) as exc:
        raise LoginTwitterError(f"Cannot safely stop x11vnc with pidfd: {exc}") from exc


def _start_x11vnc_guarded(
    aborted: threading.Event,
    x11vnc_executable: str,
    display: str,
    log_file: Path,
    startup_timeout_sec: float,
    *,
    defer_open: bool = False,
) -> _X11vncProcess:
    if aborted.is_set():
        raise LoginTwitterError("x11vnc startup aborted.")

    deadline = time.monotonic() + startup_timeout_sec
    log_handle = _open_append_log_file(log_file)
    command = [
        x11vnc_executable,
        "-display",
        display,
        "-localhost",
        "-deny_all",
        "-rfbport",
        str(VNC_PORT),
        "-forever",
        "-shared",
        "-nopw",
    ]
    try:
        process = subprocess.Popen(
            command,
            env=_build_x11vnc_env(),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=log_handle,
            start_new_session=defer_open,
        )
    except OSError as exc:
        _close_stream_safely(log_handle)
        raise LoginTwitterError(f"Failed to launch x11vnc on display {display}: {exc}") from exc

    x11vnc = _X11vncProcess(pid=process.pid, process=process, _log_handle=log_handle)

    try:
        while time.monotonic() < deadline:
            if aborted.is_set():
                raise LoginTwitterError("x11vnc startup aborted.")

            return_code = process.poll()
            if return_code is not None:
                raise LoginTwitterError(
                    f"x11vnc exited with code {return_code} before becoming ready."
                )

            is_ready = not _can_bind_tcp(VNC_HOST, VNC_PORT) and x11vnc_pid_matches(
                x11vnc_executable, display, process.pid, deadline=deadline
            )
            remaining_sec = deadline - time.monotonic()
            if remaining_sec <= 0:
                break
            if is_ready and process.poll() is None:
                if defer_open:
                    return x11vnc
                send_x11vnc_command(
                    x11vnc_executable,
                    display,
                    "nodeny",
                    process.pid,
                    deadline=deadline,
                    aborted=aborted,
                )
                if time.monotonic() >= deadline:
                    break
                if process.poll() is None and not aborted.is_set():
                    return x11vnc
                continue
            time.sleep(min(_X11VNC_POLL_INTERVAL_SEC, remaining_sec))
        raise LoginTwitterError(
            f"x11vnc did not become ready on {VNC_ENDPOINT} within {startup_timeout_sec:g}s."
        )
    except BaseException:
        _stop_x11vnc(x11vnc)
        raise


def x11vnc_pid_matches(
    x11vnc_executable: str,
    display: str,
    expected_pid: int,
    *,
    deadline: float | None = None,
) -> bool:
    timeout_sec = _X11VNC_COMMAND_TIMEOUT_SEC
    if deadline is not None:
        timeout_sec = min(_X11VNC_QUERY_TIMEOUT_SEC, deadline - time.monotonic())
        if timeout_sec <= 0:
            return False

    try:
        completed = subprocess.run(
            [x11vnc_executable, "-display", display, "-Q", "pid"],
            env=_build_x11vnc_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return False

    if completed.returncode != 0:
        return False

    return completed.stdout.strip() == f"aro=pid:{expected_pid}"


def verify_vnc_listeners(pid: int) -> None:
    try:
        sockets = {os.readlink(fd) for fd in (_PROC_ROOT / str(pid) / "fd").iterdir()}
    except OSError as exc:
        raise LoginTwitterError(
            f"Cannot verify VNC listeners for x11vnc (pid {pid}): {exc}"
        ) from exc

    found_endpoint = False
    for host, inode in read_vnc_listeners():
        if f"socket:[{inode}]" not in sockets:
            raise LoginTwitterError(
                f"x11vnc (pid {pid}) does not own the VNC listener on {host} port {VNC_PORT}."
            )
        if str(host) == VNC_HOST:
            found_endpoint = True
    if not found_endpoint:
        raise LoginTwitterError(f"x11vnc (pid {pid}) is not listening on {VNC_ENDPOINT}.")


def read_vnc_listeners() -> list[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, str]]:
    listeners: list[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, str]] = []
    try:
        for host, inode in _vnc_listeners():
            if not host.is_loopback:
                raise LoginTwitterError(
                    f"VNC port {VNC_PORT} is listening on non-loopback address {host}."
                )
            listeners.append((host, inode))
    except (OSError, ValueError, IndexError) as exc:
        raise LoginTwitterError(f"Cannot verify VNC listeners: {exc}") from exc
    return listeners


def _vnc_listeners() -> Iterator[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, str]]:
    for table, address_length in (("tcp", 8), ("tcp6", 32)):
        with (_PROC_ROOT / "net" / table).open(encoding="ascii") as rows:
            header = rows.readline().split()
            if header[1] != "local_address" or header[3] != "st" or header[11] != "inode":
                raise ValueError(f"Invalid {table} header")
            for row in rows:
                fields = row.split()
                address, port = fields[1].split(":")
                if int(port, 16) != VNC_PORT or int(fields[3], 16) != _TCP_LISTEN:
                    continue
                if len(address) != address_length or not re.fullmatch("[0-9A-Fa-f]+", address):
                    raise ValueError(f"Invalid {table} address")
                words = (address[i : i + 8] for i in range(0, len(address), 8))
                packed = b"".join(int(word, 16).to_bytes(4, sys.byteorder) for word in words)
                yield ipaddress.ip_address(packed), fields[9]


def send_x11vnc_command(
    x11vnc_executable: str,
    display: str,
    remote_command: str,
    expected_pid: int,
    *,
    deadline: float | None = None,
    aborted: threading.Event | None = None,
    verify_target: Callable[[], None] | None = None,
) -> None:
    verify_vnc_listeners(expected_pid)
    if verify_target is not None:
        verify_target()
    if aborted is not None and aborted.is_set():
        raise LoginTwitterError("x11vnc startup aborted.")
    timeout_sec = _X11VNC_COMMAND_TIMEOUT_SEC
    if deadline is not None:
        timeout_sec = min(timeout_sec, deadline - time.monotonic())
        if timeout_sec <= 0:
            raise LoginTwitterError("x11vnc startup timed out.")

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
            env=_build_x11vnc_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise LoginTwitterError(
            f"x11vnc remote command '{remote_command}' on display {display} "
            f"timed out after {timeout_sec:g}s."
        ) from exc
    except (OSError, UnicodeError) as exc:
        raise LoginTwitterError(
            f"Failed to run x11vnc remote command '{remote_command}' on display {display}: {exc}"
        ) from exc

    if completed.returncode != 0:
        detail = _extract_command_error(completed.stderr, completed.stdout, completed.returncode)
        raise LoginTwitterError(
            f"x11vnc remote command '{remote_command}' on display {display} failed: {detail}"
        )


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


def _stop_x11vnc(
    x11vnc: _X11vncProcess,
    *,
    term_timeout_sec: float = _X11VNC_TERM_TIMEOUT_SEC,
    kill_timeout_sec: float = _X11VNC_KILL_TIMEOUT_SEC,
) -> bool:
    try:
        if x11vnc.process.poll() is not None:
            return True

        if _terminate_process_with_wait(x11vnc.process, term_timeout_sec):
            return True

        return _kill_process_with_wait(x11vnc.process, kill_timeout_sec)
    finally:
        handle = x11vnc._log_handle
        x11vnc._log_handle = None
        if handle is not None:
            _close_stream_safely(handle)


async def _launch_browser_into_resources(
    *,
    resources: _LoginResources,
    executable_path: str | None,
    virtual_display: str | None,
    timeout_sec: float,
) -> None:
    try:
        await asyncio.wait_for(
            resources.runtime.launch(
                headless=False,
                executable_path=executable_path,
                virtual_display=virtual_display,
                deadline=time.monotonic() + timeout_sec,
                register_browser="after_defaults",
            ),
            timeout=timeout_sec,
        )
    except asyncio.CancelledError:
        raise
    except TimeoutError as exc:
        raise LoginTwitterError(
            f"Browser launch timed out after {BROWSER_LAUNCH_TIMEOUT_SEC:g}s."
        ) from exc
    except LoginTwitterError:
        raise
    except Exception as exc:
        raise LoginTwitterError(add_setup_hint(f"Failed to launch browser: {exc}")) from exc


async def _open_login_page(browser: Browser) -> BrowserContext:
    timeout_sec = PAGE_OPEN_TIMEOUT_SEC
    deadline = time.monotonic() + timeout_sec
    context: BrowserContext | None = None

    try:
        context = await _await_within_deadline(browser.new_context(), deadline)
        page = await _await_within_deadline(context.new_page(), deadline)
        await _await_within_deadline(
            page.goto(
                TWITTER_LOGIN_URL,
                wait_until="domcontentloaded",
                timeout=timeout_sec * _MS_PER_SEC,
            ),
            deadline,
        )
        return context
    except asyncio.CancelledError:
        if context is not None:
            await _close_context_safely(context)
        raise
    except (TimeoutError, PlaywrightTimeoutError) as exc:
        if context is not None:
            await _close_context_safely(context)
        raise LoginTwitterError(
            f"Timed out opening {TWITTER_LOGIN_URL} after {timeout_sec:g}s."
        ) from exc
    except Exception as exc:
        if context is not None:
            await _close_context_safely(context)
        raise LoginTwitterError(f"Failed to open {TWITTER_LOGIN_URL}: {exc}") from exc


async def _wait_for_auth_cookies(
    *,
    context: BrowserContext,
    browser: Browser,
    x11vnc: _X11vncProcess | None,
    xvfb: XvfbProcess | None,
) -> dict[str, str]:
    deadline = time.monotonic() + LOGIN_WAIT_TIMEOUT_SEC
    timeout_message = (
        f"Timed out waiting for X login after {_format_duration(LOGIN_WAIT_TIMEOUT_SEC)}."
    )
    while time.monotonic() < deadline:
        _assert_login_processes_alive(browser=browser, x11vnc=x11vnc, xvfb=xvfb)
        started_at = time.monotonic()
        remaining_sec = deadline - started_at
        if remaining_sec <= 0:
            break
        try:
            async with asyncio.timeout(remaining_sec):
                raw_cookies = await context.cookies()
        except TimeoutError as exc:
            raise LoginTwitterError(timeout_message) from exc
        except Exception as exc:
            if is_browser_disconnect_error(exc):
                raise LoginTwitterError("Browser closed before login completed.") from exc
            raise LoginTwitterError(f"Failed to read browser cookies: {exc}") from exc

        extracted = _extract_twitter_cookies(raw_cookies)
        now = time.monotonic()
        if now >= deadline:
            break
        if _has_auth_token(extracted):
            return extracted

        next_poll = min(started_at + LOGIN_POLL_INTERVAL_SEC, deadline)
        await asyncio.sleep(max(0.0, next_poll - now))

    raise LoginTwitterError(timeout_message)


def _assert_login_processes_alive(
    *,
    browser: Browser,
    x11vnc: _X11vncProcess | None,
    xvfb: XvfbProcess | None,
) -> None:
    if not browser.is_connected():
        raise LoginTwitterError("Browser closed before login completed.")
    if xvfb is not None and xvfb.process.poll() is not None:
        raise LoginTwitterError(
            f"Xvfb exited unexpectedly (code {xvfb.process.returncode}) while waiting for login."
        )
    if x11vnc is not None and x11vnc.process.poll() is not None:
        raise LoginTwitterError(
            f"x11vnc exited unexpectedly (code {x11vnc.process.returncode}) "
            "while waiting for login."
        )


def _extract_twitter_cookies(raw_cookies: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    twitter_domain_cookies: list[tuple[str, str]] = []
    primary_cookies: list[tuple[str, str]] = []

    for cookie in raw_cookies:
        name = cookie.get("name")
        value = cookie.get("value")
        if not isinstance(name, str) or not name or not isinstance(value, str):
            continue

        if name == _TWITTER_AUTH_COOKIE_NAME and not value.strip():
            continue
        domain_match = _classify_twitter_cookie_domain(cookie.get("domain"))
        if domain_match == "other":
            continue
        if domain_match == "twitter":
            twitter_domain_cookies.append((name, value))
        else:
            primary_cookies.append((name, value))

    merged: dict[str, str] = {}
    for name, value in twitter_domain_cookies:
        merged[name] = value
    for name, value in primary_cookies:
        if value or name not in merged:
            merged[name] = value

    return merged


def _classify_twitter_cookie_domain(raw_domain: Any) -> Literal["x", "twitter", "other"]:
    if not isinstance(raw_domain, str):
        return "other"

    normalized = raw_domain.lower().removeprefix(".")
    if normalized == "x.com":
        return "x"
    if normalized == "twitter.com":
        return "twitter"
    return "other"


def _has_auth_token(cookies: Mapping[str, str]) -> bool:
    auth_token = cookies.get(_TWITTER_AUTH_COOKIE_NAME)
    return isinstance(auth_token, str) and bool(auth_token.strip())


async def _cleanup_resources(resources: _LoginResources) -> list[str]:
    context = resources.context
    runtime = resources.runtime
    x11vnc = resources.x11vnc
    xvfb = resources.xvfb
    state_path = resources.state_path
    state_written = resources.state_written

    resources.context = None
    resources.runtime = BrowserRuntime()
    resources.x11vnc = None
    resources.xvfb = None
    resources.state_written = False

    warnings: list[str] = []
    if context is not None:
        context_warning = await _close_context_safely(context)
        if context_warning is not None:
            warnings.append(context_warning)

    browser_warnings = await runtime.close(
        cleanup_errors=_CLEANUP_ERRORS, disconnect_warnings="suppress"
    )
    all_stopped = not browser_warnings
    warnings.extend(browser_warnings)

    if x11vnc is not None:
        x11vnc_warning = await _stop_x11vnc_async(x11vnc)
        if x11vnc_warning is not None:
            all_stopped = False
            warnings.append(x11vnc_warning)

    if xvfb is not None:
        xvfb_warning = await _stop_xvfb_async(xvfb)
        if xvfb_warning is not None:
            all_stopped = False
            warnings.append(xvfb_warning)

    if state_written and state_path is not None:
        if all_stopped:
            try:
                remove_login_state(state_path)
            except OSError as exc:
                warnings.append(f"Failed to remove login state file {state_path}: {exc}")
        else:
            warnings.append(
                f"Preserved login state file {state_path} because not all processes "
                "could be confirmed stopped."
            )

    return warnings


async def _close_context_safely(context: BrowserContext) -> str | None:
    try:
        await asyncio.wait_for(context.close(), timeout=_CONTEXT_CLOSE_TIMEOUT_SEC)
        return None
    except TimeoutError:
        return f"Failed to close browser context: timed out after {_CONTEXT_CLOSE_TIMEOUT_SEC:g}s"
    except _CLEANUP_ERRORS as exc:
        if is_browser_disconnect_error(exc):
            return None
        return f"Failed to close browser context: {_single_line(str(exc))}"


async def _stop_x11vnc_async(x11vnc: _X11vncProcess) -> str | None:
    try:
        stopped = await asyncio.to_thread(_stop_x11vnc, x11vnc)
    except _CLEANUP_ERRORS as exc:
        return f"Failed to stop x11vnc (pid {x11vnc.pid}): {_single_line(str(exc))}"
    if not stopped:
        return f"Failed to stop x11vnc (pid {x11vnc.pid}): process did not exit"
    return None


async def _stop_xvfb_async(xvfb: XvfbProcess) -> str | None:
    try:
        stopped = await asyncio.to_thread(stop_xvfb, xvfb)
    except _CLEANUP_ERRORS as exc:
        return (
            f"Failed to stop Xvfb on display {xvfb.display} (pid {xvfb.pid}): "
            f"{_single_line(str(exc))}"
        )
    if not stopped:
        return (
            f"Failed to stop Xvfb on display {xvfb.display} (pid {xvfb.pid}): process did not exit"
        )
    return None


def _inspect_login_state_file(state_path: Path) -> _StateInspection:
    try:
        parsed = json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _MissingState()
    except OSError as exc:
        raise LoginTwitterError(f"Failed to read login state file {state_path}: {exc}") from exc
    except (ValueError, RecursionError):
        return _CorruptState()

    state = _parse_login_state(parsed)
    if state is None:
        return _CorruptState()
    return _ValidState(
        state,
        _parse_identity(parsed.get("login_identity"), state.pid),
        _parse_identity(parsed.get("x11vnc_identity"), state.x11vnc_pid),
        _parse_identity(parsed.get("xvfb_identity"), state.xvfb_pid),
    )


def _parse_identity(raw: Any, pid: int) -> str | None:
    pattern = rf"{_BOOT_ID_PATTERN}:{pid}:(?:0|[1-9][0-9]*):[0-9]+:[0-9]+:[0-9]+"
    if isinstance(raw, str) and re.fullmatch(pattern, raw):
        return raw
    return None


def _parse_login_state(raw_payload: Any) -> LoginTwitterState | None:
    if not isinstance(raw_payload, dict):
        return None

    pid = _parse_positive_int(raw_payload.get("pid"))
    x11vnc_pid = _parse_positive_int(raw_payload.get("x11vnc_pid"))
    xvfb_pid = _parse_positive_int(raw_payload.get("xvfb_pid"))
    display = _parse_display(raw_payload.get("display"))

    if pid is None or x11vnc_pid is None or xvfb_pid is None or display is None:
        return None

    return LoginTwitterState(
        pid=pid,
        x11vnc_pid=x11vnc_pid,
        xvfb_pid=xvfb_pid,
        display=display,
    )


def _parse_positive_int(raw_value: Any) -> int | None:
    if isinstance(raw_value, bool) or not isinstance(raw_value, int):
        return None
    if not 0 < raw_value <= _MAX_PID:
        return None
    return raw_value


def _parse_display(raw_value: Any) -> str | None:
    if not isinstance(raw_value, str):
        return None
    if not _DISPLAY_RE.fullmatch(raw_value):
        return None
    return raw_value


def _restrict_windows_file_to_owner(path: Path) -> None:
    if sys.platform != "win32":
        return

    try:
        ntsecuritycon = importlib.import_module("ntsecuritycon")
        win32security = importlib.import_module("win32security")

        security = win32security.GetNamedSecurityInfo(
            str(path), win32security.SE_FILE_OBJECT, win32security.OWNER_SECURITY_INFORMATION
        )
        owner = security.GetSecurityDescriptorOwner()
        acl = win32security.ACL()
        acl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, owner)
        win32security.SetNamedSecurityInfo(
            str(path),
            win32security.SE_FILE_OBJECT,
            win32security.DACL_SECURITY_INFORMATION
            | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
            None,
            None,
            acl,
            None,
        )
    except Exception as exc:
        raise OSError(f"Cannot restrict access to {path}: {exc}") from exc


def _atomic_write_json(target: Path, payload: Mapping[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            _restrict_windows_file_to_owner(tmp_path)
            json.dump(payload, handle)
            handle.write("\n")
        os.replace(tmp_path, target)
    except BaseException:
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def _can_connect_tcp(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=_SOCKET_PROBE_TIMEOUT_SEC):
            return True
    except OSError:
        return False


def _can_bind_tcp(host: str, port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
            return True
    except OSError as exc:
        return exc.errno not in _ADDR_IN_USE_ERRNOS


def _open_append_log_file(log_file: Path) -> IO[bytes]:
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        return log_file.open("ab")
    except OSError as exc:
        raise LoginTwitterError(f"Failed to open log file {log_file}: {exc}") from exc


def _build_x11vnc_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("WAYLAND_DISPLAY", None)
    return env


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


def _close_stream_safely(stream: IO[bytes]) -> None:
    with suppress(OSError):
        stream.close()


async def _await_within_deadline[T](awaitable: Awaitable[T], deadline: float) -> T:
    remaining_sec = deadline - time.monotonic()
    if remaining_sec <= 0:
        raise TimeoutError("Operation exceeded its deadline")
    return await asyncio.wait_for(awaitable, timeout=remaining_sec)


def _write_linux_login_instructions(err_stream: TextIO) -> None:
    timeout_label = _format_duration(LOGIN_WAIT_TIMEOUT_SEC)
    print(
        f"Waiting for X login in the browser (timeout: {timeout_label}).",
        file=err_stream,
        flush=True,
    )
    print(
        f"Connect a VNC client to {VNC_ENDPOINT} to access the browser.",
        file=err_stream,
        flush=True,
    )
    print(
        "Use 'stealthweb display show' or 'stealthweb display hide' "
        "to open or close screen sharing.",
        file=err_stream,
        flush=True,
    )


def _write_desktop_login_instructions(err_stream: TextIO) -> None:
    timeout_label = _format_duration(LOGIN_WAIT_TIMEOUT_SEC)
    print(
        f"Waiting for X login in the browser window (timeout: {timeout_label}).",
        file=err_stream,
        flush=True,
    )


def _format_duration(seconds: float) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        minutes = int(seconds // 60)
        unit = "minute" if minutes == 1 else "minutes"
        return f"{minutes} {unit}"
    return f"{seconds:g} seconds"


def _write_error(err_stream: TextIO, message: str) -> None:
    print(_single_line(message), file=err_stream, flush=True)


def _write_warning(err_stream: TextIO, message: str) -> None:
    print(f"Warning: {_single_line(message)}", file=err_stream, flush=True)


def _single_line(message: str) -> str:
    return " ".join(message.split()) or "unknown error"
