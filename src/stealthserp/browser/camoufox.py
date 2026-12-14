import contextlib
import os
import sys
import threading
from collections.abc import Generator
from pathlib import Path
from typing import Any, TextIO

from camoufox import pkgman, server, utils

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

    launch_binary = _installed_binary()
    if launch_binary is not None and launch_binary.is_symlink():
        return os.path.realpath(launch_binary)
    return None


def is_camoufox_installed() -> bool:
    configured_path = _get_configured_executable_path()
    if configured_path is not None:
        return configured_path.is_file()

    return _installed_binary() is not None


def ensure_camoufox_installed() -> str | None:
    configured_path = _get_configured_executable_path()
    if configured_path is not None:
        return resolve_executable_path()

    if is_camoufox_installed():
        return resolve_executable_path()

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

    return resolve_executable_path()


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

    launch_kwargs: dict[str, Any] = {"headless": effective_headless}
    if virtual_display is not None:
        launch_kwargs["virtual_display"] = virtual_display
    if resolved_executable is not None:
        launch_kwargs["executable_path"] = resolved_executable

    with _redirect_stdout_to_stderr():
        try:
            options = utils.launch_options(**launch_kwargs)
        except CamoufoxError:
            raise
        except Exception as exc:
            raise CamoufoxError(f"Failed to build Camoufox launch options: {exc}") from exc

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
