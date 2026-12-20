import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from stealthweb.args import DEFAULT_SERVE_PORT, ServeCommand, UsageError, parse_args
from stealthweb.browser.xvfb import is_pid_alive
from stealthweb.paths import get_serve_state_path
from stealthweb.serve.playwright_node import SERVE_HOST, build_ws_endpoint
from stealthweb.startup_lock import try_lock

CHILD_STOP_TERM_TIMEOUT_SEC = 2.0
CHILD_STOP_KILL_TIMEOUT_SEC = 2.0

_PROC_DIR = Path("/proc")
_LINUX_BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
_ZOMBIE_STATES = frozenset({"Z", "X"})
_LINUX_STAT_START_TICKS_INDEX = 18
_PS_INSPECT_TIMEOUT_SEC = 3.0
_POLL_INTERVAL_SEC = 0.05
_MAX_PID = 0x7FFFFFFF
_PYTHON_EXE = re.compile(r"python(?:w)?(?:\d+(?:\.\d+)?)?(?:\.exe)?", re.IGNORECASE)
_PS_LINE_RE = re.compile(
    r"^\s*(\S+)\s+(\S+\s+\S+\s+\d+\s+\S+\s+\d+)(?:[ \t]+(.*))?$",
    re.MULTILINE,
)
_STEALTHWEB_BASENAMES = frozenset({"stealthweb", "stealthweb.exe", "stealthweb.py"})


class ServeStateError(Exception):
    pass


@dataclass(frozen=True)
class ProcessSnapshot:
    command_line: str
    argv: tuple[str, ...] | None = None
    started_at: str | None = None


@dataclass(frozen=True)
class RecordedChildPids:
    playwright_server_pid: int | None = None
    browser_pid: int | None = None
    xvfb_pid: int | None = None
    playwright_server_started_at: str | None = None
    browser_started_at: str | None = None
    xvfb_started_at: str | None = None


@dataclass(frozen=True)
class ServeState:
    pid: int
    ws_endpoint: str
    playwright_server_pid: int
    browser_pid: int | None = None
    xvfb_pid: int | None = None
    port: int | None = None
    started_at: str | None = None
    command_line: str | None = None
    playwright_server_started_at: str | None = None
    browser_started_at: str | None = None
    xvfb_started_at: str | None = None
    launch_id: str | None = None
    pid_namespace: str | None = None
    listener_inode: str | None = None

    def to_dict(self) -> dict[str, Any]:
        if _parse_positive_int(self.browser_pid) is None or self.browser_pid in (
            self.pid,
            self.playwright_server_pid,
        ):
            raise ServeStateError("Could not determine the Camoucat process ID.")
        payload: dict[str, Any] = {
            "pid": self.pid,
            "browserPid": self.browser_pid,
            "playwrightServerPid": self.playwright_server_pid,
            "wsEndpoint": self.ws_endpoint,
        }
        if self.xvfb_pid is not None:
            payload["xvfbPid"] = self.xvfb_pid
        if self.port is not None:
            payload["port"] = self.port
        if self.started_at is not None:
            payload["startedAt"] = self.started_at
        if self.command_line is not None:
            payload["commandLine"] = self.command_line
        if self.playwright_server_started_at is not None:
            payload["playwrightServerStartedAt"] = self.playwright_server_started_at
        if self.browser_started_at is not None:
            payload["browserStartedAt"] = self.browser_started_at
        if self.xvfb_started_at is not None:
            payload["xvfbStartedAt"] = self.xvfb_started_at
        if self.launch_id is not None:
            payload["launchId"] = self.launch_id
        if self.pid_namespace is not None:
            payload["pidNamespace"] = self.pid_namespace
        if self.listener_inode is not None:
            payload["listenerInode"] = self.listener_inode
        return payload

    def child_pids(self) -> RecordedChildPids:
        return RecordedChildPids(
            playwright_server_pid=self.playwright_server_pid,
            browser_pid=self.browser_pid,
            xvfb_pid=self.xvfb_pid,
            playwright_server_started_at=self.playwright_server_started_at,
            browser_started_at=self.browser_started_at,
            xvfb_started_at=self.xvfb_started_at,
        )


@dataclass(frozen=True)
class MissingState:
    kind: Literal["missing"] = "missing"


@dataclass(frozen=True)
class ValidState:
    state: ServeState
    raw_contents: str
    kind: Literal["valid"] = "valid"
    publisher_locked: bool = False

    def foreign_status(self, port: int) -> Literal["shared", "abandoned"] | None:
        namespace = self.state.pid_namespace
        if sys.platform != "linux" or namespace is None:
            return None
        current = pid_namespace()
        if namespace == current:
            return None
        if current is not None and not self.publisher_locked and _listener_inode(port) is None:
            return "abandoned"
        return "shared"

    def verify_shared_endpoint(self, port: int) -> str:
        state = self.state
        if (
            not self.publisher_locked
            or not state.command_line
            or not is_serve_command_argv(_split_command_line(state.command_line), port)
            or not state.listener_inode
            or state.listener_inode != _listener_inode(port)
        ):
            raise ServeStateError(f"Could not verify process {state.pid}.")
        return state.ws_endpoint


@dataclass(frozen=True)
class CorruptState:
    raw_contents: str
    recorded_pids: RecordedChildPids = RecordedChildPids()
    kind: Literal["corrupt"] = "corrupt"


StateInspection = MissingState | ValidState | CorruptState


def inspect_serve_state(
    port: int = DEFAULT_SERVE_PORT,
    state_path: Path | None = None,
) -> StateInspection:
    target = state_path if state_path is not None else get_serve_state_path(port)
    try:
        with target.open(encoding="utf-8", errors="surrogateescape") as handle:
            raw_contents = handle.read()
            publisher_locked = _publisher_holds_lock(handle.fileno())
    except FileNotFoundError:
        return MissingState()
    except OSError as exc:
        raise ServeStateError(f"Failed to read serve state file {target}: {exc}") from exc

    try:
        parsed = json.loads(raw_contents)
    except ValueError:
        parsed = None

    state = _parse_serve_state(parsed, port)
    if state is not None:
        return ValidState(state=state, raw_contents=raw_contents, publisher_locked=publisher_locked)

    if publisher_locked:
        raise ServeStateError(f"Could not verify locked serve state file {target}.")
    return CorruptState(
        raw_contents=raw_contents,
        recorded_pids=_extract_partial_child_pids(parsed),
    )


def _publisher_holds_lock(fd: int) -> bool:
    if sys.platform != "linux":
        return False
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    return False


def read_serve_state(
    port: int = DEFAULT_SERVE_PORT,
    state_path: Path | None = None,
) -> ServeState | None:
    try:
        inspection = inspect_serve_state(port, state_path)
    except ServeStateError:
        return None
    if isinstance(inspection, ValidState):
        return inspection.state
    return None


def write_serve_state(
    state: ServeState,
    port: int = DEFAULT_SERVE_PORT,
    state_path: Path | None = None,
    *,
    lifetime: ExitStack | None = None,
) -> str:
    target = state_path if state_path is not None else get_serve_state_path(port)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(state.to_dict()) + "\n"

    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
        if lifetime is not None and sys.platform == "linux":
            lock = lifetime.enter_context(tmp_path.open("r+b"))
            if not try_lock(lock):
                raise ServeStateError(f"Failed to lock serve state file {target}.")
        os.replace(tmp_path, target)
    except BaseException:
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise

    return serialized


def remove_serve_state(
    port: int = DEFAULT_SERVE_PORT,
    state_path: Path | None = None,
    *,
    expected_contents: str | None = None,
) -> None:
    target = state_path if state_path is not None else get_serve_state_path(port)
    if expected_contents is not None:
        try:
            current_contents = target.read_text(encoding="utf-8", errors="surrogateescape")
        except FileNotFoundError:
            return
        if current_contents != expected_contents:
            return
    target.unlink(missing_ok=True)


def windows_stop_path(
    state: ServeState,
    port: int,
    state_path: Path | None = None,
) -> Path:
    if not state.started_at or not state.started_at.isdecimal():
        raise ServeStateError(f"Could not verify process {state.pid}.")
    base_path = state_path if state_path is not None else get_serve_state_path(port)
    return base_path.with_suffix(f".{state.pid}.{state.started_at}.stop")


def inspect_process(pid: int) -> ProcessSnapshot | None:
    if pid <= 0:
        return None
    if sys.platform == "linux":
        return _inspect_linux_process(pid)
    if sys.platform == "win32":
        return _inspect_windows_process(pid)
    return _inspect_ps_process(pid)


def process_start_time(pid: int) -> str | None:
    if pid <= 0:
        return None
    if sys.platform == "linux":
        return _read_linux_start_time(pid)
    snapshot = inspect_process(pid)
    return snapshot.started_at if snapshot is not None else None


def is_same_process_alive(pid: int, expected_started_at: str | None = None) -> bool:
    if pid <= 0:
        return False
    if sys.platform in ("win32", "darwin"):
        snapshot = inspect_process(pid)
        return snapshot is not None and (
            expected_started_at is None or snapshot.started_at == expected_started_at
        )
    if not _is_process_alive(pid):
        return False
    if expected_started_at is None:
        return True
    actual_started_at = process_start_time(pid)
    if actual_started_at is None:
        if not _is_process_alive(pid):
            return False
        raise ServeStateError(f"Could not verify process {pid}.")
    return actual_started_at == expected_started_at


def _is_process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if _is_linux_zombie(pid):
        return False
    return is_pid_alive(pid)


def _live_snapshot(pid: int) -> ProcessSnapshot | None:
    if sys.platform in ("win32", "darwin"):
        return inspect_process(pid)
    if not _is_process_alive(pid):
        return None
    snapshot = inspect_process(pid)
    if snapshot is None or not snapshot.command_line or not snapshot.started_at:
        if not _is_process_alive(pid):
            return None
        raise ServeStateError(f"Could not verify process {pid}.")
    return snapshot


def is_stealthweb_serve_process(state: ServeState, port: int) -> bool:
    if state.ws_endpoint != build_ws_endpoint(port):
        return False
    if state.port is not None and state.port != port:
        return False
    snapshot = _live_snapshot(state.pid)
    if snapshot is None:
        return False
    if state.started_at is not None and snapshot.started_at != state.started_at:
        return False
    if not snapshot.command_line:
        raise ServeStateError(f"Could not verify process {state.pid}.")
    if state.command_line is not None and snapshot.command_line != state.command_line:
        return False

    argv = (
        snapshot.argv if snapshot.argv is not None else _split_command_line(snapshot.command_line)
    )
    return is_serve_command_argv(argv, port)


def is_serve_command_argv(argv: Sequence[str], port: int) -> bool:
    if not argv:
        return False

    if _is_stealthweb_executable_token(argv[0]):
        return _matches_serve_run_args(argv[1:], port)
    if not _PYTHON_EXE.fullmatch(Path(argv[0].replace("\\", "/")).name):
        return False
    match argv[1:]:
        case ["-m", "stealthweb.serve.server", *args]:
            return _matches_serve_run_args(["serve", *args], port)
        case ["-m", "stealthweb", *args]:
            return _matches_serve_run_args(args, port)
        case [script, *args] if _is_stealthweb_executable_token(script):
            return _matches_serve_run_args(args, port)
        case _:
            return False


def _matches_child(label: str, snapshot: ProcessSnapshot) -> bool:
    argv = snapshot.argv or _split_command_line(snapshot.command_line)
    if not argv:
        raise ServeStateError("Missing child command line.")
    executable = Path(argv[0]).name.lower().removesuffix(".exe")
    if label == "Xvfb":
        return executable == "xvfb" and len(argv) > 1 and argv[1].startswith(":")
    if label == "browser":
        return "-juggler-pipe" in argv and "-profile" in argv
    return (
        executable == "node"
        and argv[1:2] == ("-e",)
        and "__STEALTHWEB_SERVE__:" in snapshot.command_line
    )


def _stop_recorded_child(
    label: str, pid: int, started_at: str | None, term_sec: float, kill_sec: float
) -> bool:
    force_signal = getattr(signal, "SIGKILL", signal.SIGTERM)
    for sig, timeout_sec in ((signal.SIGTERM, term_sec), (force_signal, kill_sec)):
        snapshot = _live_snapshot(pid)
        if snapshot is None:
            return True
        if started_at and snapshot.started_at != started_at:
            return True
        if not _matches_child(label, snapshot):
            return True
        if started_at is None:
            return False
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return True
        deadline = time.monotonic() + timeout_sec
        while is_same_process_alive(pid, started_at):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(remaining, _POLL_INTERVAL_SEC))
        else:
            return True
    return not is_same_process_alive(pid, started_at)


def cleanup_recorded_processes(
    recorded: ServeState | RecordedChildPids,
    *,
    term_timeout_sec: float = CHILD_STOP_TERM_TIMEOUT_SEC,
    kill_timeout_sec: float = CHILD_STOP_KILL_TIMEOUT_SEC,
) -> list[str]:
    child_pids = recorded.child_pids() if isinstance(recorded, ServeState) else recorded
    targets: tuple[tuple[str, int | None, str | None], ...] = (
        (
            "playwright-server",
            child_pids.playwright_server_pid,
            child_pids.playwright_server_started_at,
        ),
        ("browser", child_pids.browser_pid, child_pids.browser_started_at),
        ("Xvfb", child_pids.xvfb_pid, child_pids.xvfb_started_at),
    )

    unstopped: list[str] = []
    seen_pids: set[int] = set()
    current_pid = os.getpid()

    for label, pid, expected_started_at in targets:
        if pid is None or pid <= 0 or pid == current_pid or pid in seen_pids:
            continue
        seen_pids.add(pid)
        try:
            stopped = _stop_recorded_child(
                label, pid, expected_started_at, term_timeout_sec, kill_timeout_sec
            )
        except (ServeStateError, OSError):
            stopped = False
        if not stopped:
            unstopped.append(f"{label} (pid {pid})")

    return unstopped


def _parse_serve_state(raw_payload: Any, port: int) -> ServeState | None:
    if not isinstance(raw_payload, dict):
        return None

    pid = _parse_positive_int(raw_payload.get("pid"))
    playwright_server_pid = _parse_positive_int(raw_payload.get("playwrightServerPid"))
    ws_endpoint = raw_payload.get("wsEndpoint")
    if (
        pid is None
        or playwright_server_pid is None
        or playwright_server_pid == pid
        or ws_endpoint != build_ws_endpoint(port)
    ):
        return None

    browser_pid = _parse_positive_int(raw_payload.get("browserPid"))
    if browser_pid is None or browser_pid in {pid, playwright_server_pid}:
        return None

    raw_xvfb_pid = raw_payload.get("xvfbPid")
    if raw_xvfb_pid is None:
        xvfb_pid: int | None = None
    else:
        xvfb_pid = _parse_positive_int(raw_xvfb_pid)
        if xvfb_pid is None or xvfb_pid in {pid, playwright_server_pid, browser_pid}:
            return None

    raw_port = raw_payload.get("port")
    if raw_port is None:
        parsed_port: int | None = None
    else:
        parsed_port = _parse_positive_int(raw_port)
        if parsed_port != port:
            return None

    started_at = _parse_optional_nonempty_str(raw_payload, "startedAt")
    command_line = _parse_optional_nonempty_str(raw_payload, "commandLine")
    playwright_server_started_at = _parse_optional_nonempty_str(
        raw_payload, "playwrightServerStartedAt"
    )
    browser_started_at = _parse_optional_nonempty_str(raw_payload, "browserStartedAt")
    xvfb_started_at = _parse_optional_nonempty_str(raw_payload, "xvfbStartedAt")
    launch_id = _parse_optional_nonempty_str(raw_payload, "launchId")
    if _has_invalid_optional_string(
        raw_payload,
        (
            "startedAt",
            "commandLine",
            "playwrightServerStartedAt",
            "browserStartedAt",
            "xvfbStartedAt",
            "launchId",
            "pidNamespace",
            "listenerInode",
        ),
    ):
        return None

    return ServeState(
        pid=pid,
        ws_endpoint=ws_endpoint,
        playwright_server_pid=playwright_server_pid,
        browser_pid=browser_pid,
        xvfb_pid=xvfb_pid,
        port=parsed_port,
        started_at=started_at,
        command_line=command_line,
        playwright_server_started_at=playwright_server_started_at,
        browser_started_at=browser_started_at,
        xvfb_started_at=xvfb_started_at,
        launch_id=launch_id,
        pid_namespace=_parse_optional_nonempty_str(raw_payload, "pidNamespace"),
        listener_inode=_parse_optional_nonempty_str(raw_payload, "listenerInode"),
    )


def _extract_partial_child_pids(raw_payload: Any) -> RecordedChildPids:
    if not isinstance(raw_payload, dict):
        return RecordedChildPids()
    return RecordedChildPids(
        playwright_server_pid=_parse_positive_int(raw_payload.get("playwrightServerPid")),
        browser_pid=_parse_positive_int(raw_payload.get("browserPid")),
        xvfb_pid=_parse_positive_int(raw_payload.get("xvfbPid")),
        playwright_server_started_at=_parse_optional_nonempty_str(
            raw_payload, "playwrightServerStartedAt"
        ),
        browser_started_at=_parse_optional_nonempty_str(raw_payload, "browserStartedAt"),
        xvfb_started_at=_parse_optional_nonempty_str(raw_payload, "xvfbStartedAt"),
    )


def _parse_positive_int(raw_value: Any) -> int | None:
    if isinstance(raw_value, bool) or not isinstance(raw_value, int):
        return None
    if not 1 < raw_value <= _MAX_PID:
        return None
    return raw_value


def _parse_optional_nonempty_str(payload: Mapping[str, Any], key: str) -> str | None:
    raw_value = payload.get(key)
    if isinstance(raw_value, str) and raw_value:
        return raw_value
    return None


def _has_invalid_optional_string(payload: Mapping[str, Any], keys: Sequence[str]) -> bool:
    for key in keys:
        if key not in payload or payload[key] is None:
            continue
        raw_value = payload[key]
        if not isinstance(raw_value, str) or not raw_value:
            return True
    return False


def _is_stealthweb_executable_token(token: str) -> bool:
    if not token:
        return False
    basename = os.path.basename(token.replace("\\", "/")).lower().removesuffix("-script.pyw")
    return basename in _STEALTHWEB_BASENAMES


def _matches_serve_run_args(cli_args: Sequence[str], port: int) -> bool:
    try:
        parsed = parse_args(cli_args)
    except UsageError:
        return False
    return isinstance(parsed, ServeCommand) and parsed.action == "run" and parsed.port == port


def pid_namespace() -> str | None:
    if sys.platform == "linux":
        with suppress(OSError):
            return str((_PROC_DIR / "self/ns/pid").stat().st_ino)
    return None


def playwright_listener_inode(pid: int, port: int) -> str | None:
    if sys.platform != "linux":
        return None
    with suppress(ServeStateError, OSError):
        inode = _listener_inode(port)
        if inode is None:
            return None
        for fd in (_PROC_DIR / str(pid) / "fd").iterdir():
            with suppress(FileNotFoundError):
                if os.readlink(fd) == f"socket:[{inode}]":
                    return inode
    return None


def _listener_inode(port: int) -> str | None:
    host = int.from_bytes(socket.inet_aton(SERVE_HOST), sys.byteorder)
    address = f"{host:08X}:{port:04X}"
    table = _PROC_DIR / "net/tcp"
    try:
        with table.open(encoding="ascii") as sockets:
            if "local_address" not in sockets.readline():
                raise ServeStateError(f"Invalid TCP listener table: {table}.")
            for line in sockets:
                fields = line.split()
                if len(fields) < 10:
                    raise ServeStateError(f"Invalid TCP listener table: {table}.")
                if fields[1] == address and fields[3] == "0A":
                    return fields[9]
    except (OSError, UnicodeError) as exc:
        raise ServeStateError(f"Failed to read TCP listener table {table}: {exc}") from exc
    return None


def _inspect_linux_process(pid: int) -> ProcessSnapshot | None:
    started_at = _read_linux_start_time(pid)
    if started_at is None:
        return None
    cmdline_path = _PROC_DIR / str(pid) / "cmdline"
    try:
        raw_bytes = cmdline_path.read_bytes()
    except OSError:
        return None
    if not raw_bytes:
        return None

    parts = [part.decode("utf-8", errors="replace") for part in raw_bytes.split(b"\x00")]
    if parts and parts[-1] == "":
        parts.pop()
    if not parts:
        return None

    return ProcessSnapshot(
        command_line="\x00".join(parts),
        argv=tuple(parts),
        started_at=started_at,
    )


def _is_linux_zombie(pid: int) -> bool:
    if sys.platform != "linux":
        return False
    fields = _read_linux_stat_fields(pid)
    return bool(fields) and fields[0] in _ZOMBIE_STATES


def _read_linux_stat_fields(pid: int) -> list[str] | None:
    stat_path = _PROC_DIR / str(pid) / "stat"
    try:
        stat_text = stat_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    closing_paren = stat_text.rfind(") ")
    if closing_paren == -1:
        return None
    return stat_text[closing_paren + 2 :].strip().split(" ")


def _read_linux_start_time(pid: int) -> str | None:
    fields = _read_linux_stat_fields(pid)
    if fields is None or len(fields) <= _LINUX_STAT_START_TICKS_INDEX + 1:
        return None

    proc_state = fields[0]
    if proc_state in _ZOMBIE_STATES:
        return None
    start_ticks = fields[1 + _LINUX_STAT_START_TICKS_INDEX]
    if not start_ticks.isdecimal():
        return None

    boot_id = _read_linux_boot_id()
    return f"{boot_id}:{start_ticks}" if boot_id else None


def _read_linux_boot_id() -> str | None:
    try:
        boot_id = _LINUX_BOOT_ID_PATH.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return boot_id or None


def _inspect_ps_process(pid: int) -> ProcessSnapshot | None:
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    try:
        completed = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "state=", "-o", "lstart=", "-o", "command="],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_PS_INSPECT_TIMEOUT_SEC,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise ServeStateError(f"Could not inspect process {pid}.") from exc

    if completed.returncode == 1 and not completed.stdout.strip() and not is_pid_alive(pid):
        return None
    match = _PS_LINE_RE.search(completed.stdout)
    if completed.returncode != 0 or match is None:
        raise ServeStateError(f"Could not inspect process {pid}.")
    proc_state, started_at, command_line = match.group(1), match.group(2), match.group(3) or ""
    if proc_state.startswith("Z"):
        return None
    if not command_line.strip():
        raise ServeStateError(f"Missing command line for process {pid}.")

    return ProcessSnapshot(
        command_line=command_line.strip(),
        argv=_split_command_line(command_line),
        started_at=started_at.strip(),
    )


def _inspect_windows_process(pid: int) -> ProcessSnapshot | None:
    script = (
        "$ErrorActionPreference = 'Stop'; "
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); "
        f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}'; "
        "if ($p) { @{ startedAt = $p.CreationDate.ToUniversalTime().Ticks.ToString(); "
        "commandLine = $p.CommandLine } | ConvertTo-Json -Compress }"
    )
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            timeout=_PS_INSPECT_TIMEOUT_SEC,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise ServeStateError(f"Could not inspect process {pid}.") from exc

    output = completed.stdout.strip()
    if completed.returncode != 0:
        raise ServeStateError(f"Could not inspect process {pid}.")
    if not output:
        return None
    try:
        parsed = json.loads(output)
        started_at = parsed["startedAt"]
        command_line = parsed["commandLine"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ServeStateError(f"Invalid process snapshot for {pid}.") from exc
    if not isinstance(started_at, str) or not started_at.isdecimal():
        raise ServeStateError(f"Incomplete process snapshot for {pid}.")
    readable_command_line = command_line if isinstance(command_line, str) else ""

    return ProcessSnapshot(
        command_line=readable_command_line,
        argv=_split_command_line(readable_command_line),
        started_at=started_at,
    )


def _split_command_line(command_line: str) -> tuple[str, ...]:
    if not command_line:
        return ()
    if "\x00" in command_line:
        return tuple(part for part in command_line.split("\x00") if part)
    try:
        if sys.platform == "win32":
            return tuple(arg.strip('"') for arg in shlex.split(command_line, posix=False))
        return tuple(shlex.split(command_line))
    except ValueError:
        return tuple(command_line.split())
