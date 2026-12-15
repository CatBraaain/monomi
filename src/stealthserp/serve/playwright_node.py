import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import IO, Any, Literal, TextIO, cast

from stealthserp.browser.camoufox import CamoufoxError
from stealthserp.browser.xvfb import XvfbError

SERVE_HOST = "127.0.0.1"
SERVE_WS_PATH = "camoufox"
PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE = (
    "playwright-core not found. Install playwright-cli or pass --playwright-core <path>."
)
DEFAULT_CLOSE_TIMEOUT_SEC = 5.0
DEFAULT_KILL_TIMEOUT_SEC = 2.0

_PROTO_PREFIX = "__STEALTHSERP_SERVE__:"
_POLL_INTERVAL_SEC = 0.05
_CLOSE_GRACE_BUFFER_SEC = 1.0
_RESOURCE_CLEANUP_TIMEOUT_SEC = 8.0
_ConfigPhase = Literal["pending", "sending", "sent"]
_MIN_LAUNCH_TIMEOUT_MS = 1
_MS_PER_SEC = 1000.0
_PWDEBUG_ENV_KEYS_LOWER = frozenset({"pwdebug", "npm_config_pwdebug", "npm_package_config_pwdebug"})
_LAUNCH_STEP_ERRORS = (
    CamoufoxError,
    XvfbError,
    OSError,
    subprocess.SubprocessError,
    RuntimeError,
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    ArithmeticError,
    EOFError,
    ImportError,
    AssertionError,
    SyntaxError,
)

_NODE_RUNNER_SCRIPT = """
const fs = require("node:fs");
const { pathToFileURL } = require("node:url");
const readline = require("node:readline");

const PROTO_PREFIX = "__STEALTHSERP_SERVE__:";
const writeProto = (payload) => {
  process.stdout.write(PROTO_PREFIX + JSON.stringify(payload) + "\\n");
};
console.log = (...args) => console.error(...args);
console.info = (...args) => console.error(...args);

let activeServer = null;
let shutdownRequested = false;
let closingPromise = null;
let started = false;

function hasLaunchServer(mod) {
  return (
    mod &&
    typeof mod === "object" &&
    mod.firefox &&
    typeof mod.firefox.launchServer === "function"
  );
}

async function loadFirefox(entryPath) {
  let mod;
  try {
    const resolved = fs.realpathSync(entryPath);
    try {
      mod = require(resolved);
    } catch (err) {
      if (err && err.code === "ERR_REQUIRE_ESM") {
        mod = await import(pathToFileURL(resolved).href);
      } else {
        throw err;
      }
    }
  } catch (err) {
    const error = new Error(err && err.message ? err.message : String(err));
    error.kind = "core_not_found";
    throw error;
  }
  if (hasLaunchServer(mod)) return mod.firefox;
  if (mod && typeof mod === "object" && hasLaunchServer(mod.default)) {
    return mod.default.firefox;
  }
  const error = new Error("playwright-core does not export firefox.launchServer");
  error.kind = "core_not_found";
  throw error;
}

function settleWithTimeout(action, timeoutMs, timeoutMessage) {
  return new Promise((resolve) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        resolve({ closed: false, error: timeoutMessage });
      }
    }, timeoutMs);
    Promise.resolve()
      .then(action)
      .then(
        () => {
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            resolve({ closed: true, error: null });
          }
        },
        (err) => {
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            resolve({
              closed: false,
              error: err && err.message ? String(err.message) : String(err),
            });
          }
        },
      );
  });
}

async function closeActiveServer(server, closeTimeoutMs, killTimeoutMs) {
  const first = await settleWithTimeout(
    () => server.close(),
    closeTimeoutMs,
    `Playwright server did not close within ${closeTimeoutMs}ms.`,
  );
  if (first.closed) return first;
  return settleWithTimeout(
    () => server.kill(),
    killTimeoutMs,
    `Playwright server did not exit after kill within ${killTimeoutMs}ms.`,
  );
}

function requestShutdown(closeTimeoutMs = 5000, killTimeoutMs = 2000) {
  shutdownRequested = true;
  if (!activeServer) return;
  if (closingPromise) return;
  const serverToClose = activeServer;
  closingPromise = closeActiveServer(serverToClose, closeTimeoutMs, killTimeoutMs).then((res) => {
    writeProto({
      type: "closed",
      reason: "requested",
      closed: res.closed,
      error: res.error,
    });
    process.exit(res.closed ? 0 : 1);
  });
}

process.on("SIGINT", () => {});
process.on("SIGHUP", () => {});
process.on("SIGTERM", () => requestShutdown(5000, 2000));

async function start(config) {
  let firefox;
  try {
    firefox = await loadFirefox(config.playwrightCoreEntry);
  } catch (err) {
    writeProto({
      type: "error",
      kind: "core_not_found",
      code: err && err.code ? String(err.code) : null,
      message: err && err.message ? String(err.message) : String(err),
    });
    process.exit(1);
  }

  let server;
  try {
    server = await firefox.launchServer({
      ...config.launchOptions,
      host: config.host,
      port: config.port,
      wsPath: config.wsPath,
      timeout: config.timeoutMs,
      handleSIGINT: false,
      handleSIGTERM: false,
      handleSIGHUP: false,
    });
  } catch (err) {
    const code = err && err.code ? String(err.code) : null;
    const message = err && err.message ? String(err.message) : String(err);
    const isPortInUse = code === "EADDRINUSE" || message.includes("EADDRINUSE");
    writeProto({
      type: "error",
      kind: isPortInUse ? "port_in_use" : "launch_failed",
      code,
      message,
    });
    process.exit(1);
  }

  activeServer = server;
  if (shutdownRequested) {
    requestShutdown(5000, 2000);
    return;
  }

  const browserProcess = typeof server.process === "function" ? server.process() : null;
  if (
    browserProcess &&
    (browserProcess.exitCode !== null || browserProcess.signalCode !== null)
  ) {
    await closeActiveServer(server, 2000, 1000);
    writeProto({
      type: "error",
      kind: "browser_exited",
      code: null,
      message: "Camoufox browser exited unexpectedly.",
    });
    process.exit(1);
  }

  const browserPid =
    browserProcess && Number.isInteger(browserProcess.pid) ? browserProcess.pid : null;
  const endpoint = server.wsEndpoint();

  server.once("close", () => {
    if (shutdownRequested) return;
    writeProto({
      type: "closed",
      reason: "unexpected",
      closed: true,
      error: "Camoufox browser exited unexpectedly.",
    });
    process.exit(1);
  });

  writeProto({
    type: "ready",
    wsEndpoint: endpoint,
    browserPid,
  });
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on("line", (line) => {
  if (!line.trim()) return;
  let message;
  try {
    message = JSON.parse(line);
  } catch (err) {
    if (!started) {
      writeProto({ type: "error", kind: "invalid_config", code: null, message: String(err) });
      process.exit(1);
    }
    return;
  }
  if (!started) {
    started = true;
    void start(message);
    return;
  }
  if (message && message.type === "close") {
    requestShutdown(
      typeof message.closeTimeoutMs === "number" ? message.closeTimeoutMs : 5000,
      typeof message.killTimeoutMs === "number" ? message.killTimeoutMs : 2000,
    );
  }
});
rl.on("close", () => {
  if (!started) {
    process.exit(1);
  }
  requestShutdown(5000, 2000);
});
""".strip()


class PlaywrightNodeError(Exception):
    pass


class PlaywrightCoreNotFoundError(PlaywrightNodeError):
    pass


class PortInUseError(PlaywrightNodeError):
    pass


class PlaywrightLaunchTimeoutError(PlaywrightNodeError):
    pass


class PlaywrightLaunchInterruptedError(PlaywrightNodeError):
    pass


class PlaywrightServerHandle:
    def __init__(
        self,
        *,
        process: subprocess.Popen[bytes],
        ws_endpoint: str,
        browser_pid: int | None,
        events: queue.Queue[dict[str, Any] | None],
        closed_event: threading.Event,
        log_handle: IO[bytes] | None,
    ) -> None:
        self.process = process
        self.pid = process.pid
        self.ws_endpoint = ws_endpoint
        self.browser_pid = browser_pid
        self._events = events
        self._closed_event = closed_event
        self._log_handle = log_handle
        self._is_closed = False

    def is_running(self) -> bool:
        return self.process.poll() is None and not self._closed_event.is_set()

    def wait_for_close_or_stop(
        self,
        stop_event: threading.Event,
        *,
        poll_interval_sec: float = _POLL_INTERVAL_SEC,
    ) -> Literal["stopped", "closed"]:
        while True:
            if stop_event.is_set():
                return "stopped"
            if not self.is_running():
                return "closed"
            stop_event.wait(timeout=poll_interval_sec)

    def close(
        self,
        *,
        close_timeout_sec: float = DEFAULT_CLOSE_TIMEOUT_SEC,
        kill_timeout_sec: float = DEFAULT_KILL_TIMEOUT_SEC,
    ) -> tuple[bool, str | None]:
        try:
            if self._is_closed and self.process.poll() is not None:
                return True, None
            self._is_closed = True

            if self.process.poll() is not None:
                self._close_stdin_safely()
                return True, None

            self._send_close_command(close_timeout_sec, kill_timeout_sec)

            grace_wait_sec = close_timeout_sec + kill_timeout_sec + _CLOSE_GRACE_BUFFER_SEC
            exited = _wait_process_exit(self.process, grace_wait_sec)
            if exited:
                close_error = self._drain_close_error()
                return (close_error is None), close_error

            terminated = _terminate_process(self.process, kill_timeout_sec)
            if terminated:
                return True, None

            killed = _kill_process(self.process, kill_timeout_sec)
            if killed:
                return True, None

            return False, f"Playwright server process {self.pid} did not exit."
        finally:
            self._close_stdin_safely()
            self._close_log_handle()

    def _send_close_command(self, close_timeout_sec: float, kill_timeout_sec: float) -> None:
        stdin = self.process.stdin
        if stdin is None:
            return
        payload = {
            "type": "close",
            "closeTimeoutMs": max(1, int(close_timeout_sec * _MS_PER_SEC)),
            "killTimeoutMs": max(1, int(kill_timeout_sec * _MS_PER_SEC)),
        }
        try:
            stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
            stdin.flush()
        except OSError:
            pass
        self._close_stdin_safely()

    def _drain_close_error(self) -> str | None:
        last_error: str | None = None
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                break
            if event is None:
                continue
            if event.get("type") == "closed" and event.get("closed") is False:
                raw_error = event.get("error")
                last_error = str(raw_error) if raw_error else "Playwright server close failed."
        return last_error

    def _close_stdin_safely(self) -> None:
        stdin = self.process.stdin
        if stdin is not None:
            with suppress(OSError):
                stdin.close()

    def _close_log_handle(self) -> None:
        handle = self._log_handle
        self._log_handle = None
        if handle is not None:
            with suppress(OSError):
                handle.close()


def build_ws_endpoint(port: int) -> str:
    return f"ws://{SERVE_HOST}:{port}/{SERVE_WS_PATH}"


def resolve_node_executable() -> str:
    node_executable = shutil.which("node")
    if node_executable is None:
        raise PlaywrightNodeError("Node.js ('node') was not found in PATH.")
    return node_executable


def resolve_playwright_core(
    explicit_path: str | None = None,
    *,
    path_env: str | None = None,
    platform: str | None = None,
) -> Path:
    if explicit_path is not None:
        if not explicit_path.strip():
            raise PlaywrightCoreNotFoundError(PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE)
        return _resolve_explicit_playwright_core(Path(explicit_path).expanduser().resolve())

    resolved_platform = platform if platform is not None else sys.platform
    resolved_path_env = path_env if path_env is not None else os.environ.get("PATH", "")
    return _locate_playwright_core_from_path(resolved_path_env, resolved_platform)


def run_launch_step[T](
    action: Callable[[], T],
    deadline: float,
    stop_event: threading.Event | None,
    discard: Callable[[T], object] | None = None,
    *,
    on_unconfirmed: Callable[[], None] | None = None,
) -> T:
    lock = threading.Lock()
    finished = threading.Event()
    aborted = False
    has_value = False
    outcome_value: T | None = None
    outcome_error: BaseException | None = None

    def discard_safely(value: T) -> bool:
        if discard is None:
            return True
        try:
            return discard(value) is not False
        except (*_LAUNCH_STEP_ERRORS, PlaywrightNodeError):
            return False

    def execute() -> None:
        nonlocal has_value, outcome_value, outcome_error
        late_value: tuple[T] | None = None
        try:
            value = action()
        except (*_LAUNCH_STEP_ERRORS, PlaywrightNodeError) as exc:
            with lock:
                if not aborted:
                    outcome_error = exc
        else:
            with lock:
                if aborted:
                    late_value = (value,)
                else:
                    outcome_value = value
                    has_value = True
        finally:
            finished.set()
        if late_value is not None:
            discard_safely(late_value[0])

    _remaining_launch_time(deadline, stop_event)
    threading.Thread(target=execute, daemon=True).start()
    try:
        while not finished.is_set():
            remaining = _remaining_launch_time(deadline, stop_event)
            finished.wait(timeout=min(remaining, _POLL_INTERVAL_SEC))
        _remaining_launch_time(deadline, stop_event)
    except BaseException:
        if on_unconfirmed is not None:
            finished.wait(_RESOURCE_CLEANUP_TIMEOUT_SEC)
        completed_value: tuple[T] | None = None
        with lock:
            aborted = True
            confirmed = finished.is_set()
            if has_value:
                completed_value = (cast("T", outcome_value),)
                outcome_value = None
                has_value = False
        if completed_value is not None:
            confirmed = discard_safely(completed_value[0])
        if not confirmed and on_unconfirmed is not None:
            on_unconfirmed()
        raise

    with lock:
        if outcome_error is not None:
            raise outcome_error
        if not has_value:
            raise PlaywrightNodeError("Launch step did not produce a result.")
        return cast("T", outcome_value)


def _remaining_launch_time(deadline: float, stop_event: threading.Event | None) -> float:
    if stop_event is not None and stop_event.is_set():
        raise PlaywrightLaunchInterruptedError("Browser launch interrupted by signal.")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise PlaywrightLaunchTimeoutError("Browser launch timed out.")
    return remaining


def launch_playwright_server(
    *,
    node_executable: str,
    playwright_core_entry: Path,
    port: int,
    launch_options: Mapping[str, Any],
    timeout_sec: float,
    log_file: Path | None = None,
    stop_event: threading.Event | None = None,
    stderr: TextIO | None = None,
) -> PlaywrightServerHandle:
    deadline = time.monotonic() + timeout_sec
    _remaining_launch_time(deadline, stop_event)

    log_handle = _open_append_log_file(log_file) if log_file is not None else None
    stderr_target: int | IO[bytes] | None = log_handle if log_handle is not None else None

    def spawn_node() -> "subprocess.Popen[bytes]":
        return subprocess.Popen(
            [node_executable, "-e", _NODE_RUNNER_SCRIPT],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_target,
            env=_build_node_env(),
        )

    err_stream = stderr if stderr is not None else sys.stderr

    def warn_node_exit() -> None:
        print("Warning: Could not confirm Playwright server exit.", file=err_stream)

    try:
        process = run_launch_step(
            spawn_node,
            deadline,
            stop_event,
            lambda proc: _abort_launch_process(proc, None),
            on_unconfirmed=warn_node_exit,
        )
    except OSError as exc:
        if log_handle is not None:
            with suppress(OSError):
                log_handle.close()
        raise PlaywrightNodeError(f"Failed to launch Node.js Playwright server: {exc}") from exc
    except BaseException:
        if log_handle is not None:
            with suppress(OSError):
                log_handle.close()
        raise

    events: queue.Queue[dict[str, Any] | None] = queue.Queue()
    closed_event = threading.Event()
    config_phase: _ConfigPhase = "pending"

    def send_config() -> None:
        nonlocal config_phase
        remaining = _remaining_launch_time(deadline, stop_event)
        config_phase = "sending"
        _write_startup_config(
            process=process,
            playwright_core_entry=playwright_core_entry,
            port=port,
            launch_options=launch_options,
            timeout_sec=remaining,
        )
        config_phase = "sent"

    ready_event = None
    try:
        _start_stdout_reader(process, events, closed_event)
        run_launch_step(send_config, deadline, stop_event)
        ready_event = _await_ready_event(
            process=process,
            events=events,
            port=port,
            deadline=deadline,
            stop_event=stop_event,
        )
        endpoint = ready_event.get("wsEndpoint")
        expected_endpoint = build_ws_endpoint(port)
        if not isinstance(endpoint, str) or endpoint != expected_endpoint:
            raise PlaywrightNodeError(f"Unexpected WebSocket endpoint: {endpoint}")

        raw_browser_pid = ready_event.get("browserPid")
        if (
            type(raw_browser_pid) is not int
            or not 1 < raw_browser_pid <= 0x7FFFFFFF
            or raw_browser_pid in (os.getpid(), process.pid)
        ):
            raise PlaywrightNodeError("Could not determine the Camoufox process ID.")
    except BaseException as exc:
        if not _abort_launch_process(process, log_handle, config_phase):
            warn_node_exit()
        interrupted = isinstance(
            exc, (PlaywrightLaunchInterruptedError, PlaywrightLaunchTimeoutError)
        )
        if (
            config_phase != "pending"
            and (interrupted or ready_event is not None)
            and not _browser_close_confirmed(events, closed_event)
        ):
            print("Warning: Could not confirm browser exit.", file=err_stream)
        raise

    return PlaywrightServerHandle(
        process=process,
        ws_endpoint=endpoint,
        browser_pid=raw_browser_pid,
        events=events,
        closed_event=closed_event,
        log_handle=log_handle,
    )


def _resolve_explicit_playwright_core(package_root: Path) -> Path:
    entry = _validate_playwright_core_root(package_root)
    if entry is None:
        raise PlaywrightCoreNotFoundError(PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE)
    return entry


def _locate_playwright_core_from_path(path_env: str, platform: str) -> Path:
    cli_names = (
        ("playwright-cli", "playwright-cli.cmd") if platform == "win32" else ("playwright-cli",)
    )

    for raw_directory in path_env.split(os.pathsep):
        if not raw_directory:
            continue
        directory = Path(raw_directory)
        for cli_name in cli_names:
            candidate = directory / cli_name
            if not _is_executable_file(candidate, platform):
                continue
            real_cli = Path(os.path.realpath(candidate))
            entry = _search_playwright_core_ancestors(real_cli.parent)
            if entry is not None:
                return entry
            raise PlaywrightCoreNotFoundError(PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE)

    raise PlaywrightCoreNotFoundError(PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE)


def _search_playwright_core_ancestors(start_dir: Path) -> Path | None:
    current = start_dir
    while True:
        candidates = _playwright_core_candidates_in_dir(current)
        for candidate_root in candidates:
            entry = _validate_playwright_core_root(candidate_root)
            if entry is not None:
                return entry
        if current.parent == current:
            return None
        current = current.parent


def _playwright_core_candidates_in_dir(directory: Path) -> tuple[Path, ...]:
    if directory.name == "node_modules":
        return (directory / "playwright-core",)
    return (
        directory / "node_modules" / "@playwright" / "cli" / "node_modules" / "playwright-core",
        directory / "node_modules" / "playwright-core",
    )


def _validate_playwright_core_root(package_root: Path) -> Path | None:
    manifest_path = package_root / "package.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or manifest.get("name") != "playwright-core":
        return None

    index_entry = package_root / "index.js"
    if index_entry.is_file():
        return index_entry

    main_field = manifest.get("main")
    if isinstance(main_field, str) and main_field:
        main_entry = package_root / main_field
        if main_entry.is_file():
            return main_entry

    return None


def _is_executable_file(candidate: Path, platform: str) -> bool:
    try:
        if not candidate.is_file():
            return False
    except OSError:
        return False
    if platform == "win32":
        return True
    return os.access(candidate, os.X_OK)


def _build_node_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if key.lower() not in _PWDEBUG_ENV_KEYS_LOWER
    }


def _open_append_log_file(log_file: Path) -> IO[bytes]:
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        return log_file.open("ab")
    except OSError as exc:
        raise PlaywrightNodeError(f"Failed to open log file {log_file}: {exc}") from exc


def _start_stdout_reader(
    process: subprocess.Popen[bytes],
    events: queue.Queue[dict[str, Any] | None],
    closed_event: threading.Event,
) -> threading.Thread:
    def read_stdout() -> None:
        stdout = process.stdout
        if stdout is None:
            closed_event.set()
            events.put(None)
            return
        try:
            for raw_line in stdout:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith(_PROTO_PREFIX):
                    continue
                payload_text = line[len(_PROTO_PREFIX) :]
                try:
                    parsed = json.loads(payload_text)
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    events.put(parsed)
                    if parsed.get("type") == "closed":
                        closed_event.set()
        except OSError:
            pass
        finally:
            with suppress(OSError):
                stdout.close()
            closed_event.set()
            events.put(None)

    thread = threading.Thread(target=read_stdout, daemon=True)
    thread.start()
    return thread


def _write_startup_config(
    *,
    process: subprocess.Popen[bytes],
    playwright_core_entry: Path,
    port: int,
    launch_options: Mapping[str, Any],
    timeout_sec: float,
) -> None:
    stdin = process.stdin
    if stdin is None:
        raise PlaywrightNodeError("Playwright server stdin pipe was not opened.")

    config_payload = {
        "playwrightCoreEntry": str(playwright_core_entry),
        "launchOptions": dict(launch_options),
        "host": SERVE_HOST,
        "port": port,
        "wsPath": SERVE_WS_PATH,
        "timeoutMs": max(_MIN_LAUNCH_TIMEOUT_MS, int(timeout_sec * _MS_PER_SEC)),
    }
    try:
        stdin.write((json.dumps(config_payload) + "\n").encode("utf-8"))
        stdin.flush()
    except OSError as exc:
        raise PlaywrightNodeError(
            f"Failed to send launch options to Playwright server: {exc}"
        ) from exc


def _await_ready_event(
    *,
    process: subprocess.Popen[bytes],
    events: queue.Queue[dict[str, Any] | None],
    port: int,
    deadline: float,
    stop_event: threading.Event | None,
) -> dict[str, Any]:
    while True:
        remaining_sec = _remaining_launch_time(deadline, stop_event)
        wait_slice_sec = min(_POLL_INTERVAL_SEC, remaining_sec)
        try:
            event = events.get(timeout=wait_slice_sec)
        except queue.Empty:
            continue

        _remaining_launch_time(deadline, stop_event)
        if event is None:
            return_code = _wait_for_returncode(process)
            raise PlaywrightNodeError(
                f"Playwright server exited before becoming ready (exit code {return_code})."
            )

        event_type = event.get("type")
        if event_type == "ready":
            return event
        if event_type == "error":
            raise _build_error_from_event(event, port)
        if event_type == "closed":
            raise PlaywrightNodeError("Camoufox browser exited unexpectedly.")


def _build_error_from_event(event: Mapping[str, Any], port: int) -> PlaywrightNodeError:
    kind = event.get("kind")
    raw_message = event.get("message")
    message = str(raw_message) if raw_message else "Failed to start Playwright server."
    if kind == "core_not_found":
        return PlaywrightCoreNotFoundError(PLAYWRIGHT_CORE_NOT_FOUND_MESSAGE)
    if kind == "port_in_use" or event.get("code") == "EADDRINUSE":
        return PortInUseError(f"Port {port} is already in use. Use --port to choose another port.")
    return PlaywrightNodeError(message)


def _browser_close_confirmed(
    events: queue.Queue[dict[str, Any] | None], closed_event: threading.Event
) -> bool:
    if not closed_event.wait(timeout=_CLOSE_GRACE_BUFFER_SEC):
        return False
    while True:
        try:
            event = events.get_nowait()
        except queue.Empty:
            return False
        if event is None:
            return False
        if event.get("type") == "closed":
            return event.get("closed") is True


def _abort_launch_process(
    process: subprocess.Popen[bytes],
    log_handle: IO[bytes] | None,
    config_phase: _ConfigPhase = "pending",
) -> bool:
    try:
        if config_phase != "sending" and process.stdin is not None:
            with suppress(OSError):
                process.stdin.close()
        if config_phase == "sent" and _wait_process_exit(process, DEFAULT_CLOSE_TIMEOUT_SEC):
            return True
        if process.poll() is not None or _terminate_process(process, DEFAULT_KILL_TIMEOUT_SEC):
            return True
        return _kill_process(process, DEFAULT_KILL_TIMEOUT_SEC)
    finally:
        if log_handle is not None:
            with suppress(OSError):
                log_handle.close()


def _wait_for_returncode(process: subprocess.Popen[bytes]) -> int | None:
    if process.poll() is not None:
        return process.returncode
    try:
        return process.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        return process.poll()


def _wait_process_exit(process: subprocess.Popen[bytes], timeout_sec: float) -> bool:
    try:
        process.wait(timeout=timeout_sec)
        return True
    except subprocess.TimeoutExpired:
        return process.poll() is not None


def _terminate_process(process: subprocess.Popen[bytes], timeout_sec: float) -> bool:
    try:
        process.terminate()
    except ProcessLookupError:
        return True
    except OSError:
        return process.poll() is not None
    return _wait_process_exit(process, timeout_sec)


def _kill_process(process: subprocess.Popen[bytes], timeout_sec: float) -> bool:
    try:
        process.kill()
    except ProcessLookupError:
        return True
    except OSError:
        return process.poll() is not None
    return _wait_process_exit(process, timeout_sec)
