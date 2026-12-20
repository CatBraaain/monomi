import errno
import math
import os
import socket
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from stealthweb.args import DEFAULT_SERVE_PORT, ServeCommand, UsageError, parse_args
from stealthweb.browser.camoufox import (
    BROWSER_LAUNCH_TIMEOUT_SEC,
    CamoufoxError,
    add_setup_hint,
    build_launch_options,
    ensure_camoufox_installed,
    resolve_display_mode,
)
from stealthweb.browser.xvfb import XvfbError, XvfbProcess, start_xvfb, stop_xvfb
from stealthweb.paths import get_serve_log_path, get_serve_state_path
from stealthweb.serve.playwright_node import (
    SERVE_HOST,
    PlaywrightLaunchInterruptedError,
    PlaywrightLaunchTimeoutError,
    PlaywrightNodeError,
    PlaywrightServerHandle,
    PortInUseError,
    launch_playwright_server,
    resolve_node_executable,
    resolve_playwright_core,
    run_launch_step,
)
from stealthweb.serve.slots import closing_browser
from stealthweb.serve.state import (
    RecordedChildPids,
    ServeState,
    ServeStateError,
    cleanup_recorded_processes,
    inspect_process,
    pid_namespace,
    playwright_listener_inode,
    process_start_time,
    remove_serve_state,
    windows_stop_path,
    write_serve_state,
)
from stealthweb.signals import managed_signals

SERVE_LOG_FILE_ENV = "STEALTHWEB_SERVE_LOG_FILE"
SERVE_STARTUP_ERROR_FILE_ENV = "STEALTHWEB_SERVE_STARTUP_ERROR_FILE"
SERVE_LAUNCH_ID_ENV = "STEALTHWEB_SERVE_LAUNCH_ID"
STARTUP_TIMEOUT_PREFIX = "timeout\n"

_STOP_POLL_INTERVAL_SEC = 0.05
_STOP_WATCHER_JOIN_TIMEOUT_SEC = 1.0
_SOCKET_PROBE_TIMEOUT_SEC = 0.5
_BROWSER_EXITED_MESSAGE = "Camoucat browser exited unexpectedly."
_ADDR_IN_USE_ERRNOS = frozenset(
    {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", errno.EADDRINUSE)}
)


class ServeError(Exception):
    pass


class StartupFiles:
    def __init__(self, error: Path) -> None:
        self.error = error
        self.checking = Path(f"{error}.checking")
        self.installing = Path(f"{error}.installing")


@dataclass
class _ServeResources:
    lifetime: ExitStack
    startup_files: StartupFiles | None = None
    xvfb: XvfbProcess | None = None
    xvfb_started_at: str | None = None
    server_handle: PlaywrightServerHandle | None = None
    playwright_server_started_at: str | None = None
    browser_started_at: str | None = None
    state_path: Path | None = None
    published_contents: str | None = None
    launch_id: str | None = None


def check_port_available(port: int, host: str = SERVE_HOST) -> None:
    if not _can_bind_tcp(host, port) or _can_connect_tcp(host, port):
        raise PortInUseError(f"Port {port} is already in use. Use --port to choose another port.")


def run_serve(
    *,
    port: int = DEFAULT_SERVE_PORT,
    log_file: Path | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    launch_timeout_sec: float = BROWSER_LAUNCH_TIMEOUT_SEC,
) -> int:
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr
    startup_error_file = _resolve_env_path(SERVE_STARTUP_ERROR_FILE_ENV) if log_file else None
    launch_id = _resolve_env_str(SERVE_LAUNCH_ID_ENV) if log_file else None
    state_path = get_serve_state_path(port)

    stop_event = threading.Event()
    stop_requested: list[int] = []

    def handle_signal(signum: int) -> None:
        if not stop_requested:
            stop_requested.append(signum)

    with managed_signals(on_signal=handle_signal), ExitStack() as shutdown:
        resources = _ServeResources(
            lifetime=shutdown,
            state_path=state_path,
            launch_id=launch_id,
            startup_files=StartupFiles(startup_error_file) if startup_error_file else None,
        )
        try:
            with _watch_stop_trigger(lambda: bool(stop_requested), stop_event):
                exit_code = _execute_serve_lifecycle(
                    port=port,
                    log_file=log_file,
                    state_path=state_path,
                    launch_timeout_sec=launch_timeout_sec,
                    stop_event=stop_event,
                    resources=resources,
                    out_stream=out_stream,
                    err_stream=err_stream,
                )
            handle = resources.server_handle
            if resources.published_contents is not None and handle is not None:

                def still_running() -> bool:
                    startup_aborted = startup_error_file is not None and startup_error_file.exists()
                    return not startup_aborted and handle.is_running()

                shutdown.enter_context(closing_browser(state_path, still_running=still_running))
                if not handle.is_running():
                    raise ServeError(_BROWSER_EXITED_MESSAGE)
            return exit_code
        except PlaywrightLaunchInterruptedError:
            return 0
        except (
            PlaywrightNodeError,
            CamoufoxError,
            XvfbError,
            ServeStateError,
            ServeError,
            OSError,
        ) as exc:
            if resources.published_contents is None and (stop_event.is_set() or stop_requested):
                return 0
            message = _single_line(add_setup_hint(str(exc)))
            if resources.published_contents is None and startup_error_file is not None:
                timed_out = isinstance(exc, (PlaywrightLaunchTimeoutError, TimeoutError))
                prefix = STARTUP_TIMEOUT_PREFIX if timed_out else ""
                _write_startup_error_file(startup_error_file, prefix + message)
            _write_error(err_stream, message)
            return 1
        finally:
            warnings = _cleanup_serve_resources(port=port, resources=resources)
            for warning in warnings:
                _write_warning(err_stream, warning)


def _execute_serve_lifecycle(
    *,
    port: int,
    log_file: Path | None,
    state_path: Path,
    launch_timeout_sec: float,
    stop_event: threading.Event,
    resources: _ServeResources,
    out_stream: TextIO,
    err_stream: TextIO,
) -> int:
    try:
        return _run_serve_lifecycle(
            port=port,
            log_file=log_file,
            state_path=state_path,
            launch_timeout_sec=launch_timeout_sec,
            stop_event=stop_event,
            resources=resources,
            out_stream=out_stream,
            err_stream=err_stream,
        )
    except (
        PlaywrightLaunchInterruptedError,
        PlaywrightNodeError,
        CamoufoxError,
        XvfbError,
        ServeStateError,
        ServeError,
        OSError,
    ):
        raise
    except KeyboardInterrupt as exc:
        if stop_event.is_set():
            return 0
        raise ServeError("Interrupted before the signal handler was installed") from exc
    except Exception as exc:
        raise ServeError(str(exc)) from exc


def _run_serve_lifecycle(
    *,
    port: int,
    log_file: Path | None,
    state_path: Path,
    launch_timeout_sec: float,
    stop_event: threading.Event,
    resources: _ServeResources,
    out_stream: TextIO,
    err_stream: TextIO,
) -> int:
    playwright_core_entry = resolve_playwright_core()
    if stop_event.is_set():
        return 0

    node_executable = resolve_node_executable()
    if stop_event.is_set():
        return 0

    check_port_available(port)
    if stop_event.is_set():
        return 0

    executable_path = _ensure_serve_browser(resources.startup_files, stop_event)
    if stop_event.is_set():
        return 0

    launch_deadline = time.monotonic() + launch_timeout_sec
    foreground = log_file is None
    headless, use_xvfb = resolve_display_mode(force_headed=False)
    virtual_display: str | None = None

    if use_xvfb:
        remaining_for_xvfb = launch_deadline - time.monotonic()
        if remaining_for_xvfb <= 0:
            raise PlaywrightLaunchTimeoutError(
                f"Browser launch timed out after {launch_timeout_sec:g}s."
            )
        xvfb = run_launch_step(
            lambda: start_xvfb(
                log_file=log_file,
                stderr_to_devnull=False,
                start_new_session=foreground,
                startup_timeout_sec=remaining_for_xvfb,
                stop_event=stop_event,
                stderr=err_stream,
            ),
            launch_deadline,
            stop_event,
            stop_xvfb,
            on_unconfirmed=lambda: _write_warning(err_stream, "Could not confirm Xvfb exit."),
        )
        resources.xvfb = xvfb
        resources.xvfb_started_at = process_start_time(xvfb.pid)
        virtual_display = xvfb.display

    if stop_event.is_set():
        return 0

    launch_options = run_launch_step(
        lambda: build_launch_options(
            headless=headless,
            virtual_display=virtual_display,
            executable_path=executable_path,
            camel_case=True,
        ),
        launch_deadline,
        stop_event,
        discard=_discard_launch_options,
    )
    if not isinstance(launch_options, Mapping):
        raise ServeError("Failed to build Camoucat launch options.")
    remaining_launch_sec = launch_deadline - time.monotonic()
    if remaining_launch_sec <= 0:
        raise PlaywrightLaunchTimeoutError(
            f"Browser launch timed out after {launch_timeout_sec:g}s."
        )

    server_handle = launch_playwright_server(
        node_executable=node_executable,
        playwright_core_entry=playwright_core_entry,
        port=port,
        launch_options=launch_options,
        timeout_sec=remaining_launch_sec,
        log_file=log_file,
        start_new_session=foreground,
        stop_event=stop_event,
        stderr=err_stream,
    )
    resources.server_handle = server_handle
    if time.monotonic() >= launch_deadline:
        raise PlaywrightLaunchTimeoutError(
            f"Browser launch timed out after {launch_timeout_sec:g}s."
        )
    if server_handle.browser_pid is None:
        raise ServeError("Could not determine the Camoucat process ID.")
    resources.playwright_server_started_at = process_start_time(server_handle.pid)
    resources.browser_started_at = process_start_time(server_handle.browser_pid)

    if stop_event.is_set():
        return 0

    state = _build_serve_state(port=port, resources=resources)
    try:
        published_contents = write_serve_state(state, port, state_path, lifetime=resources.lifetime)
    except OSError as exc:
        raise ServeError(f"Failed to write serve state file {state_path}: {exc}") from exc
    resources.published_contents = published_contents

    print(server_handle.ws_endpoint, file=out_stream, flush=True)

    request = windows_stop_path(state, port, state_path) if sys.platform == "win32" else None
    stop_watch = (
        _watch_stop_trigger(request.exists, stop_event, lambda: request.unlink(missing_ok=True))
        if request is not None
        else nullcontext()
    )
    with stop_watch:
        wait_outcome = server_handle.wait_for_close_or_stop(stop_event)
    if wait_outcome == "stopped" or stop_event.is_set():
        return 0
    raise ServeError(_BROWSER_EXITED_MESSAGE)


def _ensure_serve_browser(files: StartupFiles | None, stop_event: threading.Event) -> str | None:
    if files is None:
        return ensure_camoufox_installed()

    def notify_install() -> None:
        if stop_event.is_set() or files.error.exists():
            raise PlaywrightLaunchInterruptedError("Server startup interrupted.")
        files.installing.touch()

    files.checking.touch()
    try:
        return run_launch_step(
            lambda: ensure_camoufox_installed(on_install=notify_install), math.inf, stop_event
        )
    finally:
        files.checking.unlink(missing_ok=True)


@contextmanager
def _watch_stop_trigger(
    is_triggered: Callable[[], bool],
    stop_event: threading.Event,
    on_exit: Callable[[], None] | None = None,
) -> Generator[None, None, None]:
    done_event = threading.Event()

    def watch() -> None:
        while not done_event.is_set() and not stop_event.is_set():
            if is_triggered():
                stop_event.set()
                return
            done_event.wait(timeout=_STOP_POLL_INTERVAL_SEC)

    watcher: threading.Thread | None = None
    if is_triggered():
        stop_event.set()
    elif not stop_event.is_set():
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()

    try:
        yield
    finally:
        done_event.set()
        if watcher is not None:
            watcher.join(timeout=_STOP_WATCHER_JOIN_TIMEOUT_SEC)
        if on_exit is not None:
            on_exit()


def _build_serve_state(*, port: int, resources: _ServeResources) -> ServeState:
    server_handle = resources.server_handle
    if server_handle is None:
        raise ServeError("Playwright server handle is unavailable.")

    self_pid = os.getpid()
    self_snapshot = inspect_process(self_pid)
    xvfb = resources.xvfb
    if self_snapshot is None or not self_snapshot.started_at:
        raise ServeError("Could not identify the serve process.")
    if not resources.playwright_server_started_at or not resources.browser_started_at:
        raise ServeError("Could not identify the browser or Playwright server process.")
    if xvfb is not None and not resources.xvfb_started_at:
        raise ServeError("Could not identify the Xvfb process.")

    return ServeState(
        pid=self_pid,
        ws_endpoint=server_handle.ws_endpoint,
        playwright_server_pid=server_handle.pid,
        browser_pid=server_handle.browser_pid,
        xvfb_pid=xvfb.pid if xvfb is not None else None,
        port=port,
        started_at=self_snapshot.started_at,
        command_line=self_snapshot.command_line,
        playwright_server_started_at=resources.playwright_server_started_at,
        browser_started_at=resources.browser_started_at,
        xvfb_started_at=resources.xvfb_started_at,
        launch_id=resources.launch_id,
        pid_namespace=pid_namespace(),
        listener_inode=playwright_listener_inode(server_handle.pid, port),
    )


def _cleanup_serve_resources(*, port: int, resources: _ServeResources) -> list[str]:
    server_handle = resources.server_handle
    xvfb = resources.xvfb
    state_path = resources.state_path
    published_contents = resources.published_contents

    resources.server_handle = None
    resources.xvfb = None
    resources.published_contents = None

    warnings: list[str] = []
    all_stopped = True

    if server_handle is not None:
        try:
            server_handle.close()
        except OSError as exc:
            warnings.append(f"Playwright server close failed: {exc}")
        remaining = cleanup_recorded_processes(
            RecordedChildPids(
                playwright_server_pid=server_handle.pid,
                playwright_server_started_at=resources.playwright_server_started_at,
                browser_pid=server_handle.browser_pid,
                browser_started_at=resources.browser_started_at,
            )
        )
        if remaining:
            all_stopped = False
            warnings.append(f"Could not confirm process exit: {', '.join(remaining)}.")

    if xvfb is not None:
        from stealthweb import x11vnc

        if (
            published_contents is not None
            and resources.xvfb_started_at
            and not x11vnc.stop_x11vnc_sharing(
                xvfb, resources.xvfb_started_at, log_path=get_serve_log_path(port)
            )
        ):
            warnings.append(f"Could not confirm x11vnc exit on display {xvfb.display}.")
        xvfb_stopped = stop_xvfb(xvfb)
        if not xvfb_stopped:
            all_stopped = False
            warnings.append(f"Failed to confirm Xvfb (pid {xvfb.pid}) exited.")

    if published_contents is not None and state_path is not None:
        if all_stopped:
            try:
                remove_serve_state(port, state_path, expected_contents=published_contents)
            except OSError as exc:
                warnings.append(f"Failed to remove serve state file {state_path}: {exc}")
        else:
            warnings.append(
                f"Preserved serve state file {state_path} because not all processes "
                "could be confirmed stopped."
            )

    return warnings


def _discard_launch_options(options: object) -> None:
    if isinstance(options, dict):
        options.clear()


def _resolve_env_str(env_name: str) -> str | None:
    raw_value = os.environ.get(env_name, "").strip()
    return raw_value or None


def _resolve_env_path(env_name: str) -> Path | None:
    raw_value = _resolve_env_str(env_name)
    if raw_value is None:
        return None
    return Path(raw_value)


def _write_startup_error_file(error_file: Path, message: str) -> None:
    with suppress(OSError):
        error_file.parent.mkdir(parents=True, exist_ok=True)
        error_file.write_text(message + "\n", encoding="utf-8")


def _can_bind_tcp(host: str, port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
            return True
    except OSError as exc:
        return exc.errno not in _ADDR_IN_USE_ERRNOS


def _can_connect_tcp(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=_SOCKET_PROBE_TIMEOUT_SEC):
            return True
    except OSError:
        return False


def _write_error(err_stream: TextIO, message: str) -> None:
    print(_single_line(message), file=err_stream, flush=True)


def _write_warning(err_stream: TextIO, message: str) -> None:
    print(f"Warning: {_single_line(message)}", file=err_stream, flush=True)


def _single_line(message: str) -> str:
    return " ".join(message.split()) or "unknown error"


def _main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        cmd = parse_args(["serve", *raw_argv])
    except UsageError as exc:
        print(exc.usage, file=sys.stderr, end="")
        return 1
    if not isinstance(cmd, ServeCommand) or cmd.action != "run":
        return 1
    return run_serve(
        port=cmd.port,
        log_file=_resolve_env_path(SERVE_LOG_FILE_ENV),
    )


if __name__ == "__main__":
    raise SystemExit(_main())
