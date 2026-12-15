import contextlib
import os
import sys
import threading
from collections.abc import Generator
from pathlib import Path
from typing import Any, TextIO

from camoufox import pkgman, server

from stealthserp.browser.xvfb import is_xvfb_available

BROWSER_LAUNCH_TIMEOUT_SEC = 60.0
PAGE_OPEN_TIMEOUT_SEC = 30.0

_EXECUTABLE_PATH_ENV = "CAMOUFOX_EXECUTABLE_PATH"
_CAMOUFOX_PROBE_ERRORS = (
    pkgman.CamoufoxNotInstalled,
    pkgman.UnsupportedVersion,
    pkgman.UnsupportedOS,
    pkgman.UnsupportedArchitecture,
    OSError,
    ValueError,
    KeyError,
)

_stdout_redirect_lock = threading.Lock()
_stdout_redirect_depth = 0
_saved_stdout: TextIO | None = None


class CamoufoxError(Exception):
    pass


def resolve_executable_path() -> str | None:
    configured_path = _get_configured_executable_path()
    if configured_path is not None:
        if not configured_path.is_file():
            raise CamoufoxError(
                f"{_EXECUTABLE_PATH_ENV} does not point to an existing file: {configured_path}"
            )
        return str(configured_path)

    return _resolve_managed_executable(install_if_missing=False)


def is_camoufox_installed() -> bool:
    configured_path = _get_configured_executable_path()
    if configured_path is not None:
        return configured_path.is_file()

    return _resolve_managed_executable(install_if_missing=False) is not None


def ensure_camoufox_installed() -> str | None:
    configured_path = _get_configured_executable_path()
    if configured_path is not None:
        return resolve_executable_path()

    return _resolve_managed_executable(install_if_missing=True)


def _resolve_managed_executable(*, install_if_missing: bool) -> str | None:
    with _installation_lock():
        if install_if_missing and _installed_binary() is None:
            _install_camoufox()
        binary = _installed_binary()
        return os.path.realpath(binary) if binary is not None else None


@contextlib.contextmanager
def _installation_lock() -> Generator[None]:
    # Even a probe can remove the install directory. Keep the lock outside it.
    install_dir = pkgman.INSTALL_DIR.resolve()
    lock_path = install_dir.with_name(f"{install_dir.name}.lock")
    with contextlib.ExitStack() as stack:
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_file = stack.enter_context(lock_path.open("a+b"))
            if sys.platform == "win32":
                import msvcrt

                import pywintypes
                import win32con
                import win32file

                handle = msvcrt.get_osfhandle(lock_file.fileno())
                win32file.LockFileEx(
                    handle, win32con.LOCKFILE_EXCLUSIVE_LOCK, 0, 1, pywintypes.OVERLAPPED()
                )
            else:
                import fcntl

                fcntl.flock(lock_file, fcntl.LOCK_EX)
        except Exception as exc:
            raise CamoufoxError(
                f"Failed to lock Camoufox installation at {lock_path}: {exc}"
            ) from exc
        yield


def _install_camoufox() -> None:
    with _redirect_stdout_to_stderr():
        try:
            active_dir = pkgman.camoufox_path(download_if_missing=True)
            binary = Path(pkgman.launch_path(active_dir))
            if not binary.is_file():
                raise CamoufoxError(f"Camoufox executable missing after installation: {binary}")
        except CamoufoxError:
            raise
        except Exception as exc:
            raise CamoufoxError(f"Failed to install Camoufox: {exc}") from exc


def resolve_display_mode(*, force_headed: bool = False) -> tuple[bool, bool]:
    if sys.platform == "linux":
        if is_xvfb_available():
            return False, True
        if force_headed:
            raise CamoufoxError(
                "Xvfb is required for headed browser mode on Linux, but Xvfb was not found in PATH"
            )
        return True, False

    if force_headed:
        return False, False
    return True, False


def build_launch_options(
    *,
    headless: bool,
    virtual_display: str | None = None,
    executable_path: str | None = None,
    camel_case: bool = False,
) -> dict[str, Any]:
    resolved_executable = (
        executable_path if executable_path is not None else resolve_executable_path()
    )
    effective_headless = False if virtual_display is not None else headless

    env = dict(os.environ)
    if virtual_display is not None:
        env["DISPLAY"] = virtual_display
        env["GDK_BACKEND"] = "x11"
        env["MOZ_ENABLE_WAYLAND"] = "0"
        env.pop("WAYLAND_DISPLAY", None)

    options: dict[str, Any] = {"headless": effective_headless, "env": env}
    if resolved_executable is not None:
        options["executable_path"] = resolved_executable

    if camel_case:
        return server.to_camel_case_dict(options)
    return options


def _get_configured_executable_path() -> Path | None:
    raw_value = os.environ.get(_EXECUTABLE_PATH_ENV, "").strip()
    if not raw_value:
        return None
    return Path(os.path.abspath(os.path.expanduser(raw_value)))


def _installed_binary() -> Path | None:
    with _redirect_stdout_to_stderr():
        try:
            active_dir = pkgman.camoufox_path(download_if_missing=False)
            launch_binary = Path(pkgman.launch_path(active_dir))
            return launch_binary if launch_binary.is_file() else None
        except _CAMOUFOX_PROBE_ERRORS:
            return None


@contextlib.contextmanager
def _redirect_stdout_to_stderr() -> Generator[None]:
    global _stdout_redirect_depth, _saved_stdout
    with _stdout_redirect_lock:
        if _stdout_redirect_depth == 0:
            _saved_stdout = sys.stdout
            sys.stdout = sys.stderr
        _stdout_redirect_depth += 1
    try:
        yield
    finally:
        with _stdout_redirect_lock:
            _stdout_redirect_depth -= 1
            if _stdout_redirect_depth == 0 and _saved_stdout is not None:
                sys.stdout = _saved_stdout
                _saved_stdout = None
