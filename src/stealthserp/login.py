import asyncio
import errno
import importlib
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
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Literal, TextIO

from camoufox.utils import attach_context_defaults, spoofs_window_dimensions
from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from stealthserp.browser.camoufox import (
    BROWSER_LAUNCH_TIMEOUT_SEC,
    PAGE_OPEN_TIMEOUT_SEC,
    build_launch_options,
    ensure_camoufox_installed,
)
from stealthserp.browser.session import is_browser_disconnect_error
from stealthserp.browser.xvfb import (
    XvfbError,
    XvfbProcess,
    is_pid_alive,
    start_xvfb,
    stop_xvfb,
)
from stealthserp.paths import (
    get_login_twitter_log_path,
    get_login_twitter_state_path,
    get_twitter_cookies_path,
)
from stealthserp.signals import SignalInterrupted, run_with_signal_handling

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
_X11VNC_TERM_TIMEOUT_SEC = 5.0
_X11VNC_KILL_TIMEOUT_SEC = 2.0
_SOCKET_PROBE_TIMEOUT_SEC = 0.5
_CONTEXT_CLOSE_TIMEOUT_SEC = 5.0
_BROWSER_CLOSE_TIMEOUT_SEC = 35.0
_PLAYWRIGHT_STOP_TIMEOUT_SEC = 10.0
_MIN_LAUNCH_TIMEOUT_SEC = 0.001
_MS_PER_SEC = 1000.0
_PROC_ROOT = Path("/proc")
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
    browser: Browser | None = None
    playwright: Playwright | None = None
    x11vnc: _X11vncProcess | None = None
    xvfb: XvfbProcess | None = None
    state_path: Path | None = None
    state_written: bool = False


def read_login_state(state_path: Path | None = None) -> LoginTwitterState | None:
    target = state_path if state_path is not None else get_login_twitter_state_path()
    try:
        inspection = _inspect_login_state_file(target)
    except LoginTwitterError:
        return None
    return inspection.state if isinstance(inspection, _ValidState) else None


def write_login_state(state: LoginTwitterState, state_path: Path | None = None) -> None:
    target = state_path if state_path is not None else get_login_twitter_state_path()
    payload = state.to_dict()
    for name, pid in (("x11vnc", state.x11vnc_pid), ("Xvfb", state.xvfb_pid)):
        identity = _helper_identity(pid, name, state.display, parent_pid=state.pid)
        if identity is not None:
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
    login_runner = _run_linux_login if resolved_platform == "linux" else _run_desktop_login

    try:
        return await run_with_signal_handling(
            _execute_login_twitter(
                login_runner=login_runner,
                out_stream=out_stream,
                err_stream=err_stream,
            )
        )
    except SignalInterrupted as exc:
        return exc.exit_code


async def _execute_login_twitter(
    *,
    login_runner: Callable[[_LoginResources, TextIO], Awaitable[Path]],
    out_stream: TextIO,
    err_stream: TextIO,
) -> int:
    resources = _LoginResources()
    cookies_path: Path | None = None

    try:
        cookies_path = await login_runner(resources, err_stream)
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


async def _run_linux_login(resources: _LoginResources, err_stream: TextIO) -> Path:
    x11vnc_executable = _require_linux_dependencies()
    state_path = get_login_twitter_state_path()
    resources.state_path = state_path

    await _prepare_linux_state(state_path)

    if is_vnc_port_in_use(VNC_PORT, VNC_HOST):
        raise LoginTwitterError(f"VNC port {VNC_PORT} is already in use.")

    executable_path = await _install_camoufox()
    log_path = get_login_twitter_log_path()

    browser_started_at = time.monotonic()
    xvfb_timeout_sec = min(_XVFB_STARTUP_TIMEOUT_SEC, BROWSER_LAUNCH_TIMEOUT_SEC)
    xvfb = await _start_xvfb_async(log_path, xvfb_timeout_sec)
    resources.xvfb = xvfb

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
    if resources.browser is None:
        raise LoginTwitterError("Browser failed to start.")
    return resources.browser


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
    inspection = _inspect_login_state_file(state_path)
    if isinstance(inspection, _MissingState):
        return
    if isinstance(inspection, _CorruptState):
        raise LoginTwitterError(
            f"Cannot verify processes in corrupt login state file {state_path}."
        )

    state = inspection.state
    if is_pid_alive(state.pid):
        raise LoginTwitterError("login twitter is already running.")

    unstopped: list[str] = []
    helpers = (
        ("x11vnc", state.x11vnc_pid, inspection.x11vnc_identity),
        ("Xvfb", state.xvfb_pid, inspection.xvfb_identity),
    )
    for name, pid, identity in helpers:
        if not is_pid_alive(pid):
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


def _helper_identity(
    pid: int, name: str, display: str, *, parent_pid: int | None = None
) -> str | None:
    proc = _PROC_ROOT / str(pid)
    try:
        if not hasattr(os, "geteuid") or proc.stat().st_uid != os.geteuid():
            return None
        executable = shutil.which(name)
        if not executable or not (proc / "exe").samefile(executable):
            return None
        if not (proc / "fd/2").samefile(get_login_twitter_log_path()):
            return None
        args = (proc / "cmdline").read_bytes().split(b"\x00")
        display_arg = display.encode("ascii")
        if name == "Xvfb" and args[1:2] != [display_arg]:
            return None
        if name == "x11vnc" and args[1:3] != [b"-display", display_arg]:
            return None

        fields = (proc / "stat").read_bytes().rpartition(b") ")[2].split()
        if parent_pid is not None and int(fields[_STAT_PPID_INDEX]) != parent_pid:
            return None
        start_ticks = int(fields[_STAT_START_TIME_INDEX])
        boot_id = (_PROC_ROOT / "sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        return f"{boot_id}:{pid}:{start_ticks}" if boot_id else None
    except (OSError, ValueError, IndexError):
        return None


def _stop_stale_helper(pid: int, name: str, display: str, identity: str | None) -> bool:
    if sys.platform != "linux":
        return False
    if not identity or not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        return False
    try:
        pidfd = os.pidfd_open(pid)
        try:
            if _helper_identity(pid, name, display) != identity:
                return False
            poller = select.poll()
            poller.register(pidfd, select.POLLIN)
            for sig, timeout_sec in (
                (signal.SIGTERM, _X11VNC_TERM_TIMEOUT_SEC),
                (signal.SIGKILL, _X11VNC_KILL_TIMEOUT_SEC),
            ):
                signal.pidfd_send_signal(pidfd, sig)
                if poller.poll(int(timeout_sec * _MS_PER_SEC)):
                    return not is_pid_alive(pid)
            return False
        finally:
            os.close(pidfd)
    except ProcessLookupError:
        return not is_pid_alive(pid)
    except OSError:
        return False


async def _install_camoufox() -> str | None:
    try:
        return await asyncio.to_thread(ensure_camoufox_installed)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise LoginTwitterError(f"Failed to prepare Camoufox installation: {exc}") from exc


async def _start_xvfb_async(log_path: Path, startup_timeout_sec: float) -> XvfbProcess:
    aborted = threading.Event()
    try:
        return await asyncio.to_thread(
            _start_xvfb_guarded,
            aborted,
            log_path,
            startup_timeout_sec,
        )
    except asyncio.CancelledError:
        aborted.set()
        raise
    except XvfbError as exc:
        aborted.set()
        raise LoginTwitterError(f"Failed to start Xvfb: {exc}") from exc
    except Exception as exc:
        aborted.set()
        raise LoginTwitterError(f"Failed to start Xvfb: {exc}") from exc


def _start_xvfb_guarded(
    aborted: threading.Event,
    log_path: Path,
    startup_timeout_sec: float,
) -> XvfbProcess:
    if aborted.is_set():
        raise XvfbError("Xvfb startup aborted")
    xvfb = start_xvfb(
        log_file=log_path,
        stderr_to_devnull=False,
        startup_timeout_sec=startup_timeout_sec,
    )
    if aborted.is_set():
        stop_xvfb(xvfb)
        raise XvfbError("Xvfb startup aborted")
    return xvfb


async def _start_x11vnc_async(
    *,
    x11vnc_executable: str,
    display: str,
    log_file: Path,
    startup_timeout_sec: float,
) -> _X11vncProcess:
    aborted = threading.Event()
    try:
        return await asyncio.to_thread(
            _start_x11vnc_guarded,
            aborted,
            x11vnc_executable,
            display,
            log_file,
            startup_timeout_sec,
        )
    except asyncio.CancelledError:
        aborted.set()
        raise
    except LoginTwitterError:
        aborted.set()
        raise
    except Exception as exc:
        aborted.set()
        raise LoginTwitterError(f"Failed to start x11vnc: {exc}") from exc


def _start_x11vnc_guarded(
    aborted: threading.Event,
    x11vnc_executable: str,
    display: str,
    log_file: Path,
    startup_timeout_sec: float,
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

            is_ready = _is_x11vnc_ready(
                x11vnc_executable=x11vnc_executable,
                display=display,
                expected_pid=process.pid,
                deadline=deadline,
            )
            ready_and_alive = is_ready and process.poll() is None and not aborted.is_set()
            remaining_sec = deadline - time.monotonic()
            if remaining_sec <= 0:
                break
            if ready_and_alive:
                return x11vnc
            time.sleep(min(_X11VNC_POLL_INTERVAL_SEC, remaining_sec))
        raise LoginTwitterError(
            f"x11vnc did not become ready on {VNC_ENDPOINT} within {startup_timeout_sec:g}s."
        )
    except BaseException:
        _stop_x11vnc(x11vnc)
        raise


def _is_x11vnc_ready(
    *,
    x11vnc_executable: str,
    display: str,
    expected_pid: int,
    deadline: float,
) -> bool:
    if _can_bind_tcp(VNC_HOST, VNC_PORT):
        return False
    remaining_sec = deadline - time.monotonic()
    if remaining_sec <= 0:
        return False

    try:
        completed = subprocess.run(
            [x11vnc_executable, "-display", display, "-Q", "pid"],
            env=_build_x11vnc_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=min(_X11VNC_QUERY_TIMEOUT_SEC, remaining_sec),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False

    if completed.returncode != 0:
        return False

    return completed.stdout.strip() == f"aro=pid:{expected_pid}"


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
            _launch_camoufox_browser(
                resources=resources,
                executable_path=executable_path,
                virtual_display=virtual_display,
                timeout_sec=timeout_sec,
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
        raise LoginTwitterError(f"Failed to launch browser: {exc}") from exc


async def _launch_camoufox_browser(
    *,
    resources: _LoginResources,
    executable_path: str | None,
    virtual_display: str | None,
    timeout_sec: float,
) -> None:
    deadline = time.monotonic() + timeout_sec
    launch_opts = await asyncio.to_thread(
        build_launch_options,
        headless=False,
        virtual_display=virtual_display,
        executable_path=executable_path,
    )

    playwright = await async_playwright().start()
    resources.playwright = playwright

    remaining_sec = max(_MIN_LAUNCH_TIMEOUT_SEC, deadline - time.monotonic())
    launch_kwargs: dict[str, Any] = {
        **launch_opts,
        "handle_sigint": False,
        "handle_sigterm": False,
        "handle_sighup": False,
        "timeout": remaining_sec * _MS_PER_SEC,
    }
    browser = await playwright.firefox.launch(**launch_kwargs)
    # Avoid Juggler viewport deadlock on 2nd page (https://github.com/daijro/camoufox/issues/666).
    attach_context_defaults(browser, spoofs_window_dimensions(launch_opts))
    resources.browser = browser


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
    browser = resources.browser
    playwright = resources.playwright
    x11vnc = resources.x11vnc
    xvfb = resources.xvfb
    state_path = resources.state_path
    state_written = resources.state_written

    resources.context = None
    resources.browser = None
    resources.playwright = None
    resources.x11vnc = None
    resources.xvfb = None
    resources.state_written = False

    warnings: list[str] = []
    all_stopped = True

    if context is not None:
        context_warning = await _close_context_safely(context)
        if context_warning is not None:
            warnings.append(context_warning)

    if browser is not None:
        browser_warning = await _close_browser(browser)
        if browser_warning is not None:
            all_stopped = False
            warnings.append(browser_warning)

    if playwright is not None:
        playwright_warning = await _stop_playwright(playwright)
        if playwright_warning is not None:
            all_stopped = False
            warnings.append(playwright_warning)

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


async def _close_browser(browser: Browser) -> str | None:
    was_connected = browser.is_connected()
    try:
        await asyncio.wait_for(browser.close(), timeout=_BROWSER_CLOSE_TIMEOUT_SEC)
        return None
    except TimeoutError:
        return f"Failed to close browser: timed out after {_BROWSER_CLOSE_TIMEOUT_SEC:g}s"
    except _CLEANUP_ERRORS as exc:
        if not was_connected or is_browser_disconnect_error(exc):
            return None
        return f"Failed to close browser: {_single_line(str(exc))}"


async def _stop_playwright(playwright: Playwright) -> str | None:
    try:
        await asyncio.wait_for(playwright.stop(), timeout=_PLAYWRIGHT_STOP_TIMEOUT_SEC)
        return None
    except TimeoutError:
        return f"Failed to stop Playwright: timed out after {_PLAYWRIGHT_STOP_TIMEOUT_SEC:g}s"
    except _CLEANUP_ERRORS as exc:
        return f"Failed to stop Playwright: {_single_line(str(exc))}"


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
    return _ValidState(state, parsed.get("x11vnc_identity"), parsed.get("xvfb_identity"))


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
        "Use 'stealthserp display show' or 'stealthserp display hide' "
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
