import os
import signal
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TextIO

from stealthserp.args import DEFAULT_SERVE_PORT, ServeCommand
from stealthserp.browser.camoufox import is_camoufox_installed
from stealthserp.paths import get_serve_log_path, get_serve_state_path
from stealthserp.serve.server import (
    SERVE_LAUNCH_ID_ENV,
    SERVE_LOG_FILE_ENV,
    SERVE_STARTUP_ERROR_FILE_ENV,
    run_serve,
)
from stealthserp.serve.state import (
    CorruptState,
    MissingState,
    RecordedChildPids,
    ServeState,
    ServeStateError,
    ValidState,
    cleanup_recorded_processes,
    inspect_serve_state,
    is_same_process_alive,
    is_stealthserp_serve_process,
    remove_serve_state,
    windows_stop_path,
)
from stealthserp.signals import exit_code_for_signal, managed_signals
from stealthserp.startup_lock import open_startup_lock, try_lock

SERVE_START_READY_TIMEOUT_SEC = 90.0
SERVE_STOP_GRACEFUL_TIMEOUT_SEC = 10.0
SERVE_STOP_FORCE_TIMEOUT_SEC = 2.0
SERVE_POLL_INTERVAL_SEC = 0.05
BACKGROUND_EXITED_MESSAGE = "Background server exited before it was ready."

_SERVER_MODULE = "stealthserp.serve.server"
_CAMOUFOX_INSTALL_NOTICE = "Camoufox is not installed yet; downloading and setting up the browser may take several minutes."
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
                playwright_core=cmd.playwright_core,
                stdout=stdout,
                stderr=stderr,
            )
        case "start":
            return run_serve_start(
                port=cmd.port,
                playwright_core=cmd.playwright_core,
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
                playwright_core=cmd.playwright_core,
                stdout=stdout,
                stderr=stderr,
            )


def run_serve_start(
    *,
    port: int = DEFAULT_SERVE_PORT,
    playwright_core: str | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    ready_timeout_sec: float = SERVE_START_READY_TIMEOUT_SEC,
) -> int:
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr
    state_path = get_serve_state_path(port)
    log_path = get_serve_log_path(port)

    interrupted_signums: list[int] = []

    def handle_signal(signum: int) -> None:
        if not interrupted_signums:
            interrupted_signums.append(signum)

    with managed_signals(on_signal=handle_signal), ExitStack() as stack:
        try:
            lock = stack.enter_context(open_startup_lock(state_path))
            while not interrupted_signums and not try_lock(lock):
                time.sleep(SERVE_POLL_INTERVAL_SEC)
        except OSError as exc:
            _write_error(err_stream, f"Failed to lock serve startup for port {port}: {exc}")
            return 1
        if interrupted_signums:
            return exit_code_for_signal(interrupted_signums[0])

        existing_result = _prepare_existing_state_for_start(
            port=port,
            state_path=state_path,
            log_path=log_path,
            out_stream=out_stream,
            err_stream=err_stream,
        )
        if existing_result is not None:
            return existing_result

        if interrupted_signums:
            return exit_code_for_signal(interrupted_signums[0])

        camoufox_installed = is_camoufox_installed()
        startup_error_path = _build_startup_error_path(state_path)
        launch_id = uuid.uuid4().hex
        deadline = time.monotonic() + ready_timeout_sec if camoufox_installed else None

        try:
            child = _spawn_background_server(
                port=port,
                playwright_core=playwright_core,
                log_path=log_path,
                startup_error_path=startup_error_path,
                launch_id=launch_id,
            )
        except OSError as exc:
            _write_error(err_stream, f"Failed to start background server: {exc}")
            return 1

        if not camoufox_installed:
            print(f"Log: {log_path}", file=err_stream, flush=True)
            print(_CAMOUFOX_INSTALL_NOTICE, file=err_stream, flush=True)

        should_stop_child = True
        try:
            outcome = _wait_for_background_ready(
                child=child,
                port=port,
                state_path=state_path,
                deadline=deadline,
                interrupted_signums=interrupted_signums,
                launch_id=launch_id,
            )

            if outcome.kind == "ready":
                should_stop_child = False
                print(outcome.ws_endpoint, file=out_stream, flush=True)
                if camoufox_installed:
                    print(f"Log: {log_path}", file=err_stream, flush=True)
                return 0

            if outcome.kind == "interrupted":
                return exit_code_for_signal(interrupted_signums[0])

            if outcome.kind == "timeout":
                _write_error(
                    err_stream,
                    f"Timed out waiting for background server after {ready_timeout_sec:g}s.",
                )
                return 1

            error_message = _read_background_startup_error(startup_error_path)
            _write_error(err_stream, error_message)
            return 1
        except ServeStateError as exc:
            _write_error(err_stream, str(exc))
            return 1
        finally:
            if should_stop_child:
                _stop_background_child(
                    child, port=port, state_path=state_path, launch_id=launch_id, stderr=err_stream
                )
            with suppress(OSError):
                startup_error_path.unlink(missing_ok=True)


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
            if is_stealthserp_serve_process(state, port) and not _stop_serve_process(
                state=state,
                port=port,
                state_path=state_path,
                graceful_timeout_sec=graceful_timeout_sec,
                force_timeout_sec=force_timeout_sec,
            ):
                unstopped.append(f"serve (pid {state.pid})")
        except (ServeStateError, OSError) as exc:
            _write_error(err_stream, str(exc))
            return 1
        unstopped.extend(cleanup_recorded_processes(state))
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
    playwright_core: str | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    stop_code = run_serve_stop(port=port, stderr=stderr)
    if stop_code != 0:
        return stop_code
    return run_serve_start(
        port=port,
        playwright_core=playwright_core,
        stdout=stdout,
        stderr=stderr,
    )


@dataclass(frozen=True)
class _WaitOutcome:
    kind: Literal["ready", "interrupted", "timeout", "exited"]
    ws_endpoint: str = ""


def _prepare_existing_state_for_start(
    *,
    port: int,
    state_path: Path,
    log_path: Path,
    out_stream: TextIO,
    err_stream: TextIO,
) -> int | None:
    try:
        inspection = inspect_serve_state(port, state_path)
    except ServeStateError as exc:
        _write_error(err_stream, str(exc))
        return 1

    match inspection:
        case MissingState():
            return None
        case ValidState(state=state, raw_contents=raw_contents):
            try:
                running = is_stealthserp_serve_process(state, port)
            except ServeStateError as exc:
                _write_error(err_stream, str(exc))
                return 1
            if running:
                print(state.ws_endpoint, file=out_stream, flush=True)
                print(f"Log: {log_path}", file=err_stream, flush=True)
                return 0
            return _cleanup_stale_state_for_start(
                recorded=state,
                port=port,
                state_path=state_path,
                expected_contents=raw_contents,
                err_stream=err_stream,
            )
        case CorruptState(raw_contents=raw_contents, recorded_pids=recorded_pids):
            return _cleanup_stale_state_for_start(
                recorded=recorded_pids,
                port=port,
                state_path=state_path,
                expected_contents=raw_contents,
                err_stream=err_stream,
            )


def _cleanup_stale_state_for_start(
    *,
    recorded: ServeState | RecordedChildPids,
    port: int,
    state_path: Path,
    expected_contents: str,
    err_stream: TextIO,
) -> int | None:
    unstopped = cleanup_recorded_processes(recorded)
    if unstopped:
        _write_error(
            err_stream,
            f"Could not stop stale serve process(es): {', '.join(unstopped)}.",
        )
        return 1
    remove_code = _remove_state_or_error(
        port=port,
        state_path=state_path,
        expected_contents=expected_contents,
        err_stream=err_stream,
    )
    return None if remove_code == 0 else remove_code


def _build_background_command(port: int, playwright_core: str | None) -> list[str]:
    command = [sys.executable, "-m", _SERVER_MODULE, "--port", str(port)]
    if playwright_core is not None:
        command.extend(["--playwright-core", playwright_core])
    return command


def _spawn_background_server(
    *,
    port: int,
    playwright_core: str | None,
    log_path: Path,
    startup_error_path: Path,
    launch_id: str | None = None,
) -> subprocess.Popen[bytes]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    command = _build_background_command(port, playwright_core)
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
    interrupted_signums: list[int],
    launch_id: str | None = None,
) -> _WaitOutcome:
    while True:
        if interrupted_signums:
            return _WaitOutcome("interrupted")

        if deadline is not None and time.monotonic() >= deadline:
            return _WaitOutcome("timeout")
        inspection = inspect_serve_state(port, state_path)
        exited = child.poll() is not None
        if interrupted_signums:
            return _WaitOutcome("interrupted")
        if deadline is not None and time.monotonic() >= deadline:
            return _WaitOutcome("timeout")
        if exited:
            return _WaitOutcome("exited")
        if isinstance(inspection, ValidState) and _state_matches_background_child(
            inspection.state, child, launch_id
        ):
            return _WaitOutcome("ready", inspection.state.ws_endpoint)

        if deadline is not None:
            remaining_sec = deadline - time.monotonic()
            if remaining_sec <= 0:
                return _WaitOutcome("timeout")
            wait_sec = min(SERVE_POLL_INTERVAL_SEC, remaining_sec)
        else:
            wait_sec = SERVE_POLL_INTERVAL_SEC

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
        if is_stealthserp_serve_process(state, port):
            return _stop_serve_process(
                state=state,
                port=port,
                state_path=state_path,
                graceful_timeout_sec=SERVE_STOP_GRACEFUL_TIMEOUT_SEC,
                force_timeout_sec=SERVE_STOP_FORCE_TIMEOUT_SEC,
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
) -> bool:
    request = windows_stop_path(state, port, state_path) if sys.platform == "win32" else None
    if request is not None:
        request.touch()
    elif not _send_signal_to_pid(state.pid, signal.SIGTERM):
        return not is_same_process_alive(state.pid, state.started_at)

    try:
        if _wait_for_process_exit(state.pid, state.started_at, graceful_timeout_sec):
            return True
    finally:
        if request is not None:
            request.unlink(missing_ok=True)

    if not is_stealthserp_serve_process(state, port):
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


def _read_background_startup_error(startup_error_path: Path) -> str:
    try:
        recorded_error = startup_error_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return BACKGROUND_EXITED_MESSAGE
    return _single_line(recorded_error) if recorded_error else BACKGROUND_EXITED_MESSAGE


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
