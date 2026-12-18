from __future__ import annotations

import contextlib
import os
import sys
import threading
from collections.abc import Callable, Generator
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from stealthweb.browser.xvfb import is_xvfb_available

if TYPE_CHECKING:
    from camoucat import browser_pin

BROWSER_LAUNCH_TIMEOUT_SEC = 60.0
PAGE_OPEN_TIMEOUT_SEC = 30.0

_EXECUTABLE_PATH_ENV = "CAMOUFOX_EXECUTABLE_PATH"
_MISSING_SHARED_LIBRARY_MARKER = "error while loading shared libraries"
_SETUP_HINT = " Run 'stealthweb setup' to install the missing shared libraries."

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


def ensure_camoufox_installed(*, on_install: Callable[[], None] | None = None) -> str | None:
    configured_path = _get_configured_executable_path()
    if configured_path is not None:
        return resolve_executable_path()

    return _resolve_managed_executable(install_if_missing=True, on_install=on_install)


def prepare_camoufox_launch() -> str | None:
    import_module("camoucat.utils")
    return ensure_camoufox_installed()


def add_setup_hint(message: str, *, platform: str | None = None) -> str:
    resolved_platform = sys.platform if platform is None else platform
    if resolved_platform == "linux" and _MISSING_SHARED_LIBRARY_MARKER in message:
        return f"{message}{_SETUP_HINT}"
    return message


def _resolve_managed_executable(
    *, install_if_missing: bool, on_install: Callable[[], None] | None = None
) -> str | None:
    from camoucat import pkgman

    with _installation_lock(), _redirect_stdout_to_stderr():
        try:
            pin = pkgman.PINS.load_pin()
        except (OSError, ValueError, KeyError) as exc:
            raise CamoufoxError(f"Failed to read the Camoucat browser pin: {exc}") from exc
        if pin is None:
            raise CamoufoxError("The Camoucat package has no browser pin.")

        specifier = f"{pin.repo_name}/{pin.spec}"
        binary = _installed_binary(specifier)
        if binary is None and install_if_missing:
            if on_install is not None:
                on_install()
            _install_camoucat(pin)
            binary = _installed_binary(specifier)
            if binary is None:
                raise CamoufoxError(f"Camoucat executable missing after installation: {specifier}")
        return binary


def _installed_binary(specifier: str) -> str | None:
    from camoucat import pkgman

    try:
        binary = Path(pkgman.selected_launch_path(specifier))
        return os.path.realpath(binary) if binary.is_file() else None
    except (
        pkgman.CamoucatNotInstalled,
        pkgman.UnsupportedVersion,
        pkgman.UnsupportedOS,
        pkgman.UnsupportedArchitecture,
        OSError,
        ValueError,
        KeyError,
    ):
        return None


def _install_camoucat(pin: browser_pin.BrowserPin) -> None:
    from camoucat import pkgman

    try:
        repo = pkgman.RepoConfig.find_by_name(pin.repo_name)
        if repo is None:
            raise CamoufoxError(f"Unknown Camoucat repository: {pin.repo_name}")
        versions = pkgman.tagged_versions(repo, pin.tag)
        selected = next((v for v in versions if v.version.full_string == pin.spec), None)
        if selected is None:
            raise CamoufoxError(f"No compatible Camoucat build found for {pin.tag}.")
        pkgman.CamoucatFetcher(repo, selected_version=selected).install()
    except CamoufoxError:
        raise
    except Exception as exc:
        raise CamoufoxError(f"Failed to install Camoucat {pin.spec}: {exc}") from exc


@contextlib.contextmanager
def _installation_lock() -> Generator[None]:
    from camoucat import pkgman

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
                f"Failed to lock Camoucat installation at {lock_path}: {exc}"
            ) from exc
        yield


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
        options["executablePath" if camel_case else "executable_path"] = resolved_executable
    return options


def _get_configured_executable_path() -> Path | None:
    raw_value = os.environ.get(_EXECUTABLE_PATH_ENV, "").strip()
    if not raw_value:
        return None
    return Path(os.path.abspath(os.path.expanduser(raw_value)))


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
