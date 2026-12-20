import errno
import importlib
import ipaddress
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import IO, Any

from stealthweb.browser.xvfb import XvfbProcess, is_pid_alive

VNC_HOST = "127.0.0.1"
VNC_PORT = 5900
VNC_ENDPOINT = f"{VNC_HOST}:{VNC_PORT}"
X11VNC_STARTUP_TIMEOUT_SEC = 10.0

_X11VNC_POLL_INTERVAL_SEC = 0.05
_X11VNC_QUERY_TIMEOUT_SEC = 0.5
_X11VNC_COMMAND_TIMEOUT_SEC = 5.0
_X11VNC_REMOTE_INFO_PREFIX = ">>> sending remote command:"
_TCP_LISTEN = 0x0A
_X11VNC_TERM_TIMEOUT_SEC = 5.0
_X11VNC_KILL_TIMEOUT_SEC = 2.0
_SOCKET_PROBE_TIMEOUT_SEC = 0.5
_MS_PER_SEC = 1000.0
_PROC_ROOT = Path("/proc")
_BOOT_ID_PATTERN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_STAT_PPID_INDEX = 1
_STAT_START_TIME_INDEX = 19
_MAX_PID = 2**31 - 1
_ADDR_IN_USE_ERRNOS = frozenset(
    {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", errno.EADDRINUSE)}
)


class X11vncError(Exception):
    pass


@dataclass
class _X11vncProcess:
    pid: int
    process: subprocess.Popen[bytes]
    _log_handle: IO[bytes] | None = None


def is_vnc_port_in_use(port: int = VNC_PORT, host: str = VNC_HOST) -> bool:
    if not _can_bind_tcp(host, port):
        return True
    return _can_connect_tcp(host, port)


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
    log_path: Path | None = None,
    parent_pid: int | None = None,
    serve_xvfb: bool = False,
) -> str | None:
    proc = _PROC_ROOT / str(pid)
    try:
        uid = proc.stat().st_uid
        if not hasattr(os, "geteuid") or uid != os.geteuid():
            return None
        exe = (proc / "exe").stat()
        args = (proc / "cmdline").read_bytes().split(b"\x00")
        display_arg = display.encode("ascii")
        if serve_xvfb:
            executable = proc / "cwd" / os.fsdecode(args[0])
            if executable.name != name or not os.path.samestat(exe, executable.stat()):
                return None
        else:
            if log_path is None or (proc / "exe").readlink().name != name:
                return None
            if not (proc / "fd/2").samefile(log_path):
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
        raise X11vncError(f"Cannot verify Xvfb (pid {pid}) of server (pid {parent_pid}).")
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
        raise X11vncError(f"Invalid x11vnc state file {path}.") from exc
    if isinstance(payload, dict):
        pid = _parse_positive_int(payload.get("pid"))
        xvfb_identity = payload.get("xvfb_identity")
        if pid and isinstance(xvfb_identity, str):
            identity = _parse_identity(payload.get("identity"), pid)
            if identity:
                return X11vncShare(pid, identity, xvfb_identity)
    raise X11vncError(f"Invalid x11vnc state file {path}.")


def read_x11vnc_share(display: str, log_path: Path, xvfb_identity: str) -> X11vncShare | None:
    share = _read_share_record(log_path)
    if share is None or share.xvfb_identity != xvfb_identity:
        return None
    if not is_pid_alive(share.pid) or _pid_reused(share.pid, share.identity):
        return None
    if _process_identity(share.pid, "x11vnc", display, log_path=log_path) != share.identity:
        raise X11vncError(f"Cannot verify x11vnc (pid {share.pid}) on display {display}.")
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
    except (X11vncError, OSError):
        return False


@contextmanager
def start_x11vnc(
    x11vnc_executable: str, display: str, log_file: Path, xvfb_identity: str
) -> Generator[tuple[X11vncShare, float]]:
    deadline = time.monotonic() + X11VNC_STARTUP_TIMEOUT_SEC
    x11vnc = _start_x11vnc_guarded(x11vnc_executable, display, log_file, X11VNC_STARTUP_TIMEOUT_SEC)
    share = None
    try:
        identity = _process_identity(
            x11vnc.pid, "x11vnc", display, parent_pid=os.getpid(), log_path=log_file
        )
        if not identity:
            raise X11vncError(f"Cannot verify new x11vnc (pid {x11vnc.pid}).")
        _verify_pidfd_signaling(x11vnc.pid)
        share = X11vncShare(x11vnc.pid, identity, xvfb_identity)
        _atomic_write_json(log_file.with_suffix(".vnc.json"), asdict(share))
        yield share, deadline
    except BaseException as exc:
        if not _stop_x11vnc(x11vnc):
            raise X11vncError(f"{exc} Could not confirm x11vnc (pid {x11vnc.pid}) exit.") from exc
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
        raise X11vncError(f"Cannot safely stop x11vnc with pidfd: {exc}") from exc


def _start_x11vnc_guarded(
    x11vnc_executable: str,
    display: str,
    log_file: Path,
    startup_timeout_sec: float,
) -> _X11vncProcess:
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
            start_new_session=True,
        )
    except OSError as exc:
        _close_stream_safely(log_handle)
        raise X11vncError(f"Failed to launch x11vnc on display {display}: {exc}") from exc

    x11vnc = _X11vncProcess(pid=process.pid, process=process, _log_handle=log_handle)

    try:
        while time.monotonic() < deadline:
            return_code = process.poll()
            if return_code is not None:
                raise X11vncError(f"x11vnc exited with code {return_code} before becoming ready.")

            is_ready = not _can_bind_tcp(VNC_HOST, VNC_PORT) and x11vnc_pid_matches(
                x11vnc_executable, display, process.pid, deadline=deadline
            )
            remaining_sec = deadline - time.monotonic()
            if remaining_sec <= 0:
                break
            if is_ready and process.poll() is None:
                return x11vnc
            time.sleep(min(_X11VNC_POLL_INTERVAL_SEC, remaining_sec))
        raise X11vncError(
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
        raise X11vncError(f"Cannot verify VNC listeners for x11vnc (pid {pid}): {exc}") from exc

    found_endpoint = False
    for host, inode in read_vnc_listeners():
        if f"socket:[{inode}]" not in sockets:
            raise X11vncError(
                f"x11vnc (pid {pid}) does not own the VNC listener on {host} port {VNC_PORT}."
            )
        if str(host) == VNC_HOST:
            found_endpoint = True
    if not found_endpoint:
        raise X11vncError(f"x11vnc (pid {pid}) is not listening on {VNC_ENDPOINT}.")


def read_vnc_listeners() -> list[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, str]]:
    listeners: list[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, str]] = []
    try:
        for host, inode in _vnc_listeners():
            if not host.is_loopback:
                raise X11vncError(
                    f"VNC port {VNC_PORT} is listening on non-loopback address {host}."
                )
            listeners.append((host, inode))
    except (OSError, ValueError, IndexError) as exc:
        raise X11vncError(f"Cannot verify VNC listeners: {exc}") from exc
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
    verify_target: Callable[[], None] | None = None,
) -> None:
    verify_vnc_listeners(expected_pid)
    if verify_target is not None:
        verify_target()
    timeout_sec = _X11VNC_COMMAND_TIMEOUT_SEC
    if deadline is not None:
        timeout_sec = min(timeout_sec, deadline - time.monotonic())
        if timeout_sec <= 0:
            raise X11vncError("x11vnc startup timed out.")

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
        raise X11vncError(
            f"x11vnc remote command '{remote_command}' on display {display} "
            f"timed out after {timeout_sec:g}s."
        ) from exc
    except (OSError, UnicodeError) as exc:
        raise X11vncError(
            f"Failed to run x11vnc remote command '{remote_command}' on display {display}: {exc}"
        ) from exc

    if completed.returncode != 0:
        detail = _extract_command_error(completed.stderr, completed.stdout, completed.returncode)
        raise X11vncError(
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


def _parse_identity(raw: Any, pid: int) -> str | None:
    pattern = rf"{_BOOT_ID_PATTERN}:{pid}:(?:0|[1-9][0-9]*):[0-9]+:[0-9]+:[0-9]+"
    if isinstance(raw, str) and re.fullmatch(pattern, raw):
        return raw
    return None


def _parse_positive_int(raw_value: Any) -> int | None:
    if isinstance(raw_value, bool) or not isinstance(raw_value, int):
        return None
    if not 0 < raw_value <= _MAX_PID:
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
        raise X11vncError(f"Failed to open log file {log_file}: {exc}") from exc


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


def _single_line(message: str) -> str:
    return " ".join(message.split()) or "unknown error"
