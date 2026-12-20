import asyncio
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, ExitStack, suppress
from pathlib import Path
from typing import Literal, TextIO

from stealthweb.args import DEFAULT_SERVE_PORT, ServeCommand
from stealthweb.paths import get_serve_log_path, get_serve_state_path
from stealthweb.serve.playwright_node import PlaywrightLaunchInterruptedError
from stealthweb.serve.server import (
    SERVE_LAUNCH_ID_ENV,
    SERVE_LOG_FILE_ENV,
    SERVE_STARTUP_ERROR_FILE_ENV,
    STARTUP_TIMEOUT_PREFIX,
    ServeError,
    StartupFiles,
    run_serve,
)
from stealthweb.serve.slots import client_slot, idle_browser, is_closing
from stealthweb.serve.state import (
    CorruptState,
    MissingState,
    ServeState,
    ServeStateError,
    ValidState,
    cleanup_recorded_processes,
    inspect_serve_state,
    is_same_process_alive,
    is_stealthweb_serve_process,
    remove_serve_state,
    windows_stop_path,
)
from stealthweb.signals import SignalInterrupted, managed_signals
from stealthweb.startup_lock import open_startup_lock, try_lock

SERVE_START_READY_TIMEOUT_SEC = 90.0
_CRASH_CLEANUP_TIMEOUT_SEC = 5.0
SERVE_STOP_GRACEFUL_TIMEOUT_SEC = 10.0
SERVE_STOP_FORCE_TIMEOUT_SEC = 2.0
SERVE_POLL_INTERVAL_SEC = 0.05
BACKGROUND_EXITED_MESSAGE = "Background server exited before it was ready."

_SERVER_MODULE = "stealthweb.serve.server"
_CAMOUFOX_INSTALL_NOTICE = "Camoucat is not installed yet; downloading and setting up the browser may take several minutes."
_WINDOWS_DETACHED_PROCESS = 0x00000008
_WINDOWS_CREATE_NEW_PROCESS_GROUP = 0x00000200


def dispatch_serve(
    cmd: ServeCommand,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    match cmd.action:
        case "run":
            return run_serve(
                port=cmd.port,
                stdout=stdout,
                stderr=stderr,
            )
        case "start":
            return run_serve_start(
                port=cmd.port,
                stdout=stdout,
                stderr=stderr,
            )
        case "stop":
            return run_serve_stop(
                port=cmd.port,
                stderr=stderr,
            )
        case "restart":
            return run_serve_restart(
                port=cmd.port,
                stdout=stdout,
                stderr=stderr,
            )


def run_serve_start(
    *,
    port: int = DEFAULT_SERVE_PORT,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    ready_timeout_sec: float = SERVE_START_READY_TIMEOUT_SEC,
) -> int:
    err_stream = stderr if stderr is not None else sys.stderr
    try:
        _start_with_signals(
            port=port,
            stderr=err_stream,
            stdout=stdout if stdout is not None else sys.stdout,
            ready_timeout_sec=ready_timeout_sec,
        )
        return 0
    except SignalInterrupted as exc:
        return exc.exit_code
    except (ServeError, TimeoutError) as exc:
        _write_error(err_stream, str(exc))
        return 1


def browser_slot(*, port: int = DEFAULT_SERVE_PORT) -> AbstractAsyncContextManager[None]:
    return client_slot(get_serve_state_path(port))


def ensure_server(*, port: int = DEFAULT_SERVE_PORT, stderr: TextIO | None = None) -> str:
    return _start_with_signals(port=port, stderr=stderr if stderr is not None else sys.stderr)


async def ensure_server_async(
    *, port: int = DEFAULT_SERVE_PORT, stderr: TextIO | None = None
) -> str:
    cancelled = threading.Event()

    worker = asyncio.create_task(
        asyncio.to_thread(
            _ensure_server,
            port=port,
            stderr=stderr if stderr is not None else sys.stderr,
            cancelled=cancelled,
            verify_children=True,
        )
    )
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        cancelled.set()
        with suppress(PlaywrightLaunchInterruptedError, ServeError, TimeoutError):
            await worker
        raise


def _start_with_signals(
    *,
    port: int,
    stderr: TextIO,
    stdout: TextIO | None = None,
    ready_timeout_sec: float = SERVE_START_READY_TIMEOUT_SEC,
) -> str:
    cancelled = threading.Event()
    interrupted_signums: list[int] = []

    def handle_signal(signum: int) -> None:
        interrupted_signums.append(signum)
        cancelled.set()

    with managed_signals(on_signal=handle_signal):
        try:
            return _ensure_server(
                port=port,
                stderr=stderr,
                stdout=stdout,
                ready_timeout_sec=ready_timeout_sec,
                cancelled=cancelled,
            )
        except PlaywrightLaunchInterruptedError:
            raise SignalInterrupted(interrupted_signums[0]) from None


def _ensure_server(
    *,
    port: int,
    stderr: TextIO,
    cancelled: threading.Event,
    verify_children: bool = False,
    stdout: TextIO | None = None,
    ready_timeout_sec: float = SERVE_START_READY_TIMEOUT_SEC,
) -> str:
    def check_cancelled() -> None:
        if cancelled.is_set():
            raise PlaywrightLaunchInterruptedError("Server startup interrupted.")

    state_path = get_serve_state_path(port)
    log_path = get_serve_log_path(port)
    install_notified = False

    def report_install() -> None:
        nonlocal install_notified
        if stdout is not None:
            print(f"Log: {log_path}", file=stderr, flush=True)
        print(_CAMOUFOX_INSTALL_NOTICE, file=stderr, flush=True)
        install_notified = True

    with ExitStack() as stack:
        try:
            lock = stack.enter_context(open_startup_lock(state_path))
            while not try_lock(lock):
                check_cancelled()
                time.sleep(SERVE_POLL_INTERVAL_SEC)
            while is_closing(state_path):
                check_cancelled()
                time.sleep(SERVE_POLL_INTERVAL_SEC)
        except OSError as exc:
            raise ServeError(f"Failed to lock serve startup for port {port}: {exc}") from exc

        check_cancelled()
        try:
            endpoint = _prepare_existing_state_for_start(
                port=port,
                state_path=state_path,
                check_cleanup_wait=check_cancelled if verify_children else None,
            )
            check_cancelled()
            if endpoint is None:
                endpoint = _start_background_server(
                    port=port,
                    state_path=state_path,
                    log_path=log_path,
                    ready_timeout_sec=ready_timeout_sec,
                    on_install=report_install,
                    check_cancelled=check_cancelled,
                    stderr=stderr,
                )
        except ServeStateError as exc:
            raise ServeError(_single_line(str(exc))) from exc

        if stdout is not None:
            print(endpoint, file=stdout, flush=True)
            if not install_notified:
                print(f"Log: {log_path}", file=stderr, flush=True)
        return endpoint


def _start_background_server(
    *,
    port: int,
    state_path: Path,
    log_path: Path,
    ready_timeout_sec: float,
    on_install: Callable[[], None],
    check_cancelled: Callable[[], None],
    stderr: TextIO,
) -> str:
    files = StartupFiles(_build_startup_error_path(state_path))
    launch_id = uuid.uuid4().hex
    deadline = time.monotonic() + ready_timeout_sec
    try:
        child = _spawn_background_server(
            port=port,
            log_path=log_path,
            startup_error_path=files.error,
            launch_id=launch_id,
        )
    except OSError as exc:
        raise ServeError(f"Failed to start background server: {exc}") from exc

    try:
        return _wait_for_background_ready(
            child=child,
            port=port,
            state_path=state_path,
            deadline=deadline,
            ready_timeout_sec=ready_timeout_sec,
            check_cancelled=check_cancelled,
            launch_id=launch_id,
            files=files,
            on_install=on_install,
        )
    except BaseException:
        with suppress(OSError):
            files.error.touch()
        _stop_background_child(
            child, port=port, state_path=state_path, launch_id=launch_id, stderr=stderr
        )
        raise
    finally:
        for path in (files.error, files.checking, files.installing):
            with suppress(OSError):
                path.unlink(missing_ok=True)


def run_serve_stop(
    *,
    port: int = DEFAULT_SERVE_PORT,
    stderr: TextIO | None = None,
    graceful_timeout_sec: float = SERVE_STOP_GRACEFUL_TIMEOUT_SEC,
    force_timeout_sec: float = SERVE_STOP_FORCE_TIMEOUT_SEC,
) -> int:
    err_stream = stderr if stderr is not None else sys.stderr
    state_path = get_serve_state_path(port)

    try:
        inspection = inspect_serve_state(port, state_path)
    except ServeStateError as exc:
        _write_error(err_stream, str(exc))
        return 1

    if isinstance(inspection, MissingState):
        return 0

    unstopped: list[str] = []
    if isinstance(inspection, ValidState):
        state = inspection.state
        try:
            status = _serve_status(inspection, port)
            if status == "shared":
                raise ServeStateError(f"Could not confirm process exit: serve (pid {state.pid}).")
            with ExitStack() as client_guard:
                if status == "local" and not _stop_serve_process(
                    state=state,
                    port=port,
                    state_path=state_path,
                    graceful_timeout_sec=graceful_timeout_sec,
                    force_timeout_sec=force_timeout_sec,
                    client_guard=client_guard,
                ):
                    unstopped.append(f"serve (pid {state.pid})")
                if status != "abandoned":
                    unstopped.extend(cleanup_recorded_processes(state))
        except (ServeStateError, OSError) as exc:
            _write_error(err_stream, str(exc))
            return 1
    else:
        unstopped.extend(cleanup_recorded_processes(inspection.recorded_pids))

    if unstopped:
        _write_error(err_stream, f"Could not confirm process exit: {', '.join(unstopped)}.")
        return 1
    return _remove_state_or_error(
        port=port,
        state_path=state_path,
        expected_contents=inspection.raw_contents,
        err_stream=err_stream,
    )


def run_serve_restart(
    *,
    port: int = DEFAULT_SERVE_PORT,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    stop_code = run_serve_stop(port=port, stderr=stderr)
    if stop_code != 0:
        return stop_code
    return run_serve_start(
        port=port,
        stdout=stdout,
        stderr=stderr,
    )


def _serve_status(
    inspection: ValidState, port: int
) -> Literal["local", "shared", "stale", "abandoned"]:
    foreign_status = inspection.foreign_status(port)
    if foreign_status is not None:
        return foreign_status
    if is_stealthweb_serve_process(inspection.state, port):
        return "local"
    if not inspection.publisher_locked:
        return "stale"
    if is_same_process_alive(inspection.state.pid):
        raise ServeStateError(f"Could not verify process {inspection.state.pid}.")
    return "shared"


def _prepare_existing_state_for_start(
    *, port: int, state_path: Path, check_cleanup_wait: Callable[[], None] | None
) -> str | None:
    deadline = None
    while True:
        inspection = inspect_serve_state(port, state_path)
        if isinstance(inspection, MissingState):
            return None
        if isinstance(inspection, CorruptState):
            recorded = inspection.recorded_pids
            break

        status = _serve_status(inspection, port)
        if status == "shared":
            return inspection.verify_shared_endpoint(port)
        if status != "local":
            recorded = inspection.state if status == "stale" else None
            break
        if check_cleanup_wait is None or _server_children_alive(inspection.state):
            return inspection.state.ws_endpoint
        if deadline is None:
            deadline = time.monotonic() + _CRASH_CLEANUP_TIMEOUT_SEC
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for crashed server on port {port} to exit.")
        time.sleep(min(SERVE_POLL_INTERVAL_SEC, remaining))
        check_cleanup_wait()

    if recorded is not None:
        unstopped = cleanup_recorded_processes(recorded)
        if unstopped:
            raise ServeError(f"Could not stop stale serve process(es): {', '.join(unstopped)}.")
    try:
        remove_serve_state(port, state_path, expected_contents=inspection.raw_contents)
    except OSError as exc:
        raise ServeError(f"Failed to remove serve state file {state_path}: {exc}") from exc
    return None


def _server_children_alive(state: ServeState) -> bool:
    return (
        state.browser_pid is not None
        and is_same_process_alive(state.browser_pid, state.browser_started_at)
        and is_same_process_alive(state.playwright_server_pid, state.playwright_server_started_at)
    )


def _spawn_background_server(
    *,
    port: int,
    log_path: Path,
    startup_error_path: Path,
    launch_id: str | None = None,
) -> subprocess.Popen[bytes]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", _SERVER_MODULE, "--port", str(port)]
    env = dict(os.environ)
    env[SERVE_LOG_FILE_ENV] = str(log_path)
    env[SERVE_STARTUP_ERROR_FILE_ENV] = str(startup_error_path)
    if launch_id is not None:
        env[SERVE_LAUNCH_ID_ENV] = launch_id

    with log_path.open("ab") as log_handle:
        if sys.platform == "win32":
            return subprocess.Popen(
                command,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=log_handle,
                creationflags=_WINDOWS_DETACHED_PROCESS | _WINDOWS_CREATE_NEW_PROCESS_GROUP,
            )
        return subprocess.Popen(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log_handle,
            start_new_session=True,
        )


def _wait_for_background_ready(
    *,
    child: subprocess.Popen[bytes],
    port: int,
    state_path: Path,
    deadline: float | None,
    ready_timeout_sec: float,
    check_cancelled: Callable[[], None],
    launch_id: str,
    files: StartupFiles,
    on_install: Callable[[], None],
) -> str:
    checking_since: float | None = None

    def check_interruption() -> None:
        nonlocal deadline, checking_since
        check_cancelled()
        if deadline is None:
            return
        checking = files.checking.exists()
        if files.installing.exists():
            deadline = None
            on_install()
            return
        now = time.monotonic()
        if checking:
            if checking_since is None:
                checking_since = now
            return
        if checking_since is not None:
            deadline += now - checking_since
            checking_since = None
        if now >= deadline:
            raise TimeoutError(
                f"Timed out waiting for background server after {ready_timeout_sec:g}s."
            )

    while True:
        check_interruption()
        inspection = inspect_serve_state(port, state_path)
        exited = child.poll() is not None
        check_interruption()
        if exited:
            raise _read_background_startup_error(files.error)
        if isinstance(inspection, ValidState) and _state_matches_background_child(
            inspection.state, child, launch_id
        ):
            return inspection.state.ws_endpoint

        wait_sec = SERVE_POLL_INTERVAL_SEC
        if deadline is not None and checking_since is None:
            wait_sec = min(wait_sec, max(0.0, deadline - time.monotonic()))
        time.sleep(wait_sec)


def _state_matches_background_child(
    state: ServeState,
    child: subprocess.Popen[bytes],
    launch_id: str | None,
) -> bool:
    if state.launch_id is not None:
        return launch_id is not None and state.launch_id == launch_id
    return state.pid == child.pid


def _stop_background_child(
    child: subprocess.Popen[bytes],
    *,
    port: int,
    state_path: Path,
    launch_id: str | None = None,
    stderr: TextIO | None = None,
) -> None:
    err_stream = stderr if stderr is not None else sys.stderr
    termination = _terminate_background_child(child)
    launcher_stopped = child.poll() is not None
    if not launcher_stopped:
        _write_error(err_stream, f"Warning: Could not confirm launcher exit (pid {child.pid}).")

    try:
        inspection = inspect_serve_state(port, state_path)
    except ServeStateError as exc:
        _write_error(err_stream, f"Warning: Could not confirm background process exit: {exc}")
        return

    if isinstance(inspection, CorruptState):
        _write_error(
            err_stream,
            f"Warning: Could not confirm background process exit: invalid state file {state_path}.",
        )
        return
    if isinstance(inspection, MissingState) or not _state_matches_background_child(
        inspection.state, child, launch_id
    ):
        if termination == "forced":
            _write_error(
                err_stream,
                "Warning: Could not confirm exit of Playwright server, browser and Xvfb "
                "after forced shutdown without a matching state file.",
            )
        return

    state = inspection.state
    unstopped: list[str] = []
    if not _ensure_background_body_stopped(
        state=state,
        launcher_pid=child.pid,
        port=port,
        state_path=state_path,
    ):
        unstopped.append(f"serve (pid {state.pid})")
    unstopped.extend(cleanup_recorded_processes(state))
    if unstopped:
        _write_error(
            err_stream, f"Warning: Could not confirm process exit: {', '.join(unstopped)}."
        )
    elif launcher_stopped:
        with suppress(OSError):
            remove_serve_state(port, state_path, expected_contents=inspection.raw_contents)


def _terminate_background_child(child: subprocess.Popen[bytes]) -> Literal["exited", "forced"]:
    if child.poll() is not None:
        return "exited"

    force_tree = sys.platform == "win32" and isinstance(child, subprocess.Popen)
    if force_tree:
        _kill_windows_process_tree(child.pid)
        with suppress(subprocess.TimeoutExpired):
            child.wait(timeout=SERVE_STOP_FORCE_TIMEOUT_SEC)
        if child.poll() is not None:
            return "forced"

    with suppress(OSError):
        child.terminate()
    try:
        child.wait(timeout=SERVE_STOP_GRACEFUL_TIMEOUT_SEC)
        return "forced" if force_tree else "exited"
    except subprocess.TimeoutExpired:
        _force_kill_background_child(child)
        with suppress(subprocess.TimeoutExpired):
            child.wait(timeout=SERVE_STOP_FORCE_TIMEOUT_SEC)
        return "forced"


def _kill_windows_process_tree(pid: int) -> None:
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=SERVE_STOP_GRACEFUL_TIMEOUT_SEC,
            check=False,
        )


def _ensure_background_body_stopped(
    *,
    state: ServeState,
    launcher_pid: int,
    port: int,
    state_path: Path,
) -> bool:
    if state.pid == launcher_pid:
        return True
    try:
        if is_stealthweb_serve_process(state, port):
            return _stop_serve_process(
                state=state,
                port=port,
                state_path=state_path,
                graceful_timeout_sec=SERVE_STOP_GRACEFUL_TIMEOUT_SEC,
                force_timeout_sec=SERVE_STOP_FORCE_TIMEOUT_SEC,
                client_guard=None,
            )
        return not is_same_process_alive(state.pid, state.started_at)
    except (ServeStateError, OSError):
        return False


def _force_kill_background_child(child: subprocess.Popen[bytes]) -> None:
    if sys.platform != "win32" and isinstance(child, subprocess.Popen):
        sigkill = getattr(signal, "SIGKILL", None)
        if sigkill is not None:
            with suppress(OSError):
                os.killpg(child.pid, sigkill)
    with suppress(OSError):
        child.kill()


def _stop_serve_process(
    *,
    state: ServeState,
    port: int,
    state_path: Path,
    graceful_timeout_sec: float,
    force_timeout_sec: float,
    client_guard: ExitStack | None,
) -> bool:
    def still_running() -> bool:
        return is_stealthweb_serve_process(state, port)

    def acquire_idle_server() -> bool:
        if client_guard is not None:
            idle = client_guard.enter_context(idle_browser(state_path, still_running=still_running))
            if not idle:
                return False
        return still_running()

    if not acquire_idle_server():
        return not is_same_process_alive(state.pid, state.started_at)
    request = windows_stop_path(state, port, state_path) if sys.platform == "win32" else None
    if request is not None:
        request.touch()
    elif not _send_signal_to_pid(state.pid, signal.SIGTERM):
        return not is_same_process_alive(state.pid, state.started_at)

    if client_guard is not None:
        client_guard.close()
    try:
        if _wait_for_process_exit(state.pid, state.started_at, graceful_timeout_sec):
            return True
    finally:
        if request is not None:
            request.unlink(missing_ok=True)

    if not acquire_idle_server():
        return not is_same_process_alive(state.pid, state.started_at)

    sigkill = (
        signal.SIGTERM if sys.platform == "win32" else getattr(signal, "SIGKILL", signal.SIGTERM)
    )
    if not _send_signal_to_pid(state.pid, sigkill):
        return not is_same_process_alive(state.pid, state.started_at)
    return _wait_for_process_exit(state.pid, state.started_at, force_timeout_sec)


def _wait_for_process_exit(
    pid: int,
    expected_started_at: str | None,
    timeout_sec: float,
) -> bool:
    deadline = time.monotonic() + timeout_sec
    while is_same_process_alive(pid, expected_started_at):
        remaining_sec = deadline - time.monotonic()
        if remaining_sec <= 0:
            return not is_same_process_alive(pid, expected_started_at)
        time.sleep(min(SERVE_POLL_INTERVAL_SEC, remaining_sec))
    return True


def _send_signal_to_pid(pid: int, sig: int) -> bool:
    try:
        os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return False


def _read_background_startup_error(startup_error_path: Path) -> ServeError | TimeoutError:
    try:
        recorded_error = startup_error_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ServeError(BACKGROUND_EXITED_MESSAGE)
    if recorded_error.startswith(STARTUP_TIMEOUT_PREFIX):
        return TimeoutError(_single_line(recorded_error.removeprefix(STARTUP_TIMEOUT_PREFIX)))
    return ServeError(_single_line(recorded_error) if recorded_error else BACKGROUND_EXITED_MESSAGE)


def _build_startup_error_path(state_path: Path) -> Path:
    return state_path.parent / f".serve-startup-{uuid.uuid4().hex}.error"


def _remove_state_or_error(
    *,
    port: int,
    state_path: Path,
    expected_contents: str,
    err_stream: TextIO,
) -> int:
    try:
        remove_serve_state(port, state_path, expected_contents=expected_contents)
        return 0
    except OSError as exc:
        _write_error(err_stream, f"Failed to remove serve state file {state_path}: {exc}")
        return 1


def _write_error(err_stream: TextIO, message: str) -> None:
    print(_single_line(message), file=err_stream, flush=True)


def _single_line(message: str) -> str:
    return " ".join(message.split()) or "unknown error"
