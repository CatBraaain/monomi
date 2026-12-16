from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import TextIO

from stealthweb.browser.camoufox import CamoufoxError, prepare_camoufox_launch
from stealthweb.signals import SignalInterrupted, managed_signals

_READY_MESSAGE = "Camoucat is ready at {executable_path}"
_SHARED_LIBRARY_FILE_NAMES = ("camoucat-bin", "libxul.so")
_LDD_MISSING_LIBRARY_MARKER = " => not found"
_INSTALL_SHARED_LIBRARIES_COMMAND = ("-m", "playwright", "install-deps", "firefox")


class SetupError(Exception):
    pass


def run_setup(
    *,
    platform: str | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    resolved_platform = sys.platform if platform is None else platform
    out_stream = sys.stdout if stdout is None else stdout
    err_stream = sys.stderr if stderr is None else stderr

    try:
        with managed_signals():
            executable_path = _prepare_executable()
            if resolved_platform == "linux":
                _install_missing_shared_libraries(executable_path, err_stream)
    except SignalInterrupted as interrupted:
        return interrupted.exit_code
    except (CamoufoxError, SetupError, OSError) as exc:
        _write_error(err_stream, str(exc))
        return 1
    print(_READY_MESSAGE.format(executable_path=executable_path), file=out_stream, flush=True)
    return 0


def _prepare_executable() -> str:
    executable_path = prepare_camoufox_launch()
    if executable_path is None:
        raise SetupError("Camoucat was not found after installation.")
    return executable_path


def _install_missing_shared_libraries(executable_path: str, err_stream: TextIO) -> None:
    missing_libraries = _missing_shared_libraries(executable_path)
    if not missing_libraries:
        return
    print(
        f"Installing the missing shared libraries: {', '.join(missing_libraries)}",
        file=err_stream,
        flush=True,
    )
    completed = subprocess.run(
        [sys.executable, *_INSTALL_SHARED_LIBRARIES_COMMAND], stdout=err_stream, check=False
    )
    if completed.returncode != 0:
        raise SetupError(
            "Failed to install the shared libraries "
            f"{', '.join(missing_libraries)}. Install them with your package manager."
        )


def _missing_shared_libraries(executable_path: str) -> list[str]:
    install_dir = Path(os.path.realpath(executable_path)).parent
    browser_files = [install_dir / name for name in _SHARED_LIBRARY_FILE_NAMES]
    targets = [path for path in browser_files if path.is_file()]
    if not targets:
        raise SetupError(
            "Could not check the shared libraries of Camoucat: "
            f"no browser binary found next to {executable_path}."
        )
    missing_libraries: set[str] = set()
    for target in targets:
        missing_libraries.update(_unresolved_libraries(target, install_dir))
    return sorted(missing_libraries)


def _unresolved_libraries(target: Path, install_dir: Path) -> list[str]:
    try:
        completed = subprocess.run(
            ["ldd", str(target)],
            env={**os.environ, "LD_LIBRARY_PATH": str(install_dir)},
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise SetupError(f"Could not check the shared libraries of Camoucat: {exc}") from exc
    if completed.returncode != 0:
        raise SetupError(
            "Could not check the shared libraries of Camoucat: "
            f"ldd exited with status {completed.returncode} for {target}."
        )
    return [
        line.split()[0]
        for line in completed.stdout.splitlines()
        if _LDD_MISSING_LIBRARY_MARKER in line
    ]


def _write_error(err_stream: TextIO, message: str) -> None:
    print(_single_line(message), file=err_stream, flush=True)


def _single_line(message: object) -> str:
    return " ".join(str(message).split())
