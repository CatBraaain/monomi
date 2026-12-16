import signal
import subprocess
import sys
from io import StringIO
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest

from stealthweb import setup as setup_command
from stealthweb.browser.camoufox import CamoufoxError
from stealthweb.setup import SetupError, run_setup
from stealthweb.signals import SignalInterrupted

EXECUTABLE_PATH = "/cache/camoucat/camoucat-bin"
READY_LINE = f"Camoucat is ready at {EXECUTABLE_PATH}\n"
INSTALL_COMMAND = [sys.executable, "-m", "playwright", "install-deps", "firefox"]


def _stub_installed_camoucat(
    monkeypatch: pytest.MonkeyPatch, missing_libraries: list[str]
) -> list[dict[str, Any]]:
    installer_calls: list[dict[str, Any]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> CompletedProcess[str]:
        installer_calls.append({"argv": argv, **kwargs})
        return CompletedProcess(argv, 0)

    monkeypatch.setattr(setup_command, "prepare_camoufox_launch", lambda: EXECUTABLE_PATH)
    monkeypatch.setattr(setup_command, "_missing_shared_libraries", lambda _path: missing_libraries)
    monkeypatch.setattr(subprocess, "run", fake_run)
    return installer_calls


def test_run_setup_on_non_linux_prints_ready_line_without_checking_libraries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout, stderr = StringIO(), StringIO()
    monkeypatch.setattr(setup_command, "prepare_camoufox_launch", lambda: EXECUTABLE_PATH)
    monkeypatch.setattr(
        setup_command,
        "_missing_shared_libraries",
        lambda _path: pytest.fail("Unexpected shared library check"),
    )

    exit_code = run_setup(platform="darwin", stdout=stdout, stderr=stderr)

    assert exit_code == 0
    assert stdout.getvalue() == READY_LINE
    assert stderr.getvalue() == ""


def test_run_setup_on_linux_skips_installer_when_all_libraries_resolve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout, stderr = StringIO(), StringIO()
    _stub_installed_camoucat(monkeypatch, [])
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **kwargs: pytest.fail("Unexpected installer call")
    )

    exit_code = run_setup(platform="linux", stdout=stdout, stderr=stderr)

    assert exit_code == 0
    assert stdout.getvalue() == READY_LINE
    assert stderr.getvalue() == ""


def test_run_setup_on_linux_installs_missing_libraries_before_ready_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout, stderr = StringIO(), StringIO()
    installer_calls = _stub_installed_camoucat(monkeypatch, ["libgtk-3.so.0", "libXcursor.so.1"])

    exit_code = run_setup(platform="linux", stdout=stdout, stderr=stderr)

    assert exit_code == 0
    assert stderr.getvalue() == (
        "Installing the missing shared libraries: libgtk-3.so.0, libXcursor.so.1\n"
    )
    assert stdout.getvalue() == READY_LINE
    assert [call["argv"] for call in installer_calls] == [INSTALL_COMMAND]
    assert installer_calls[0]["stdout"] is stderr


def test_run_setup_reports_installer_failure_with_library_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout, stderr = StringIO(), StringIO()
    _stub_installed_camoucat(monkeypatch, ["libgtk-3.so.0"])
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: CompletedProcess(argv, 100))

    exit_code = run_setup(platform="linux", stdout=stdout, stderr=stderr)

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == (
        "Installing the missing shared libraries: libgtk-3.so.0\n"
        "Failed to install the shared libraries libgtk-3.so.0. "
        "Install them with your package manager.\n"
    )


def test_run_setup_reports_camoucat_installation_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout, stderr = StringIO(), StringIO()

    def failing_prepare() -> str:
        raise CamoufoxError("Failed to install Camoucat 159.0: network down")

    monkeypatch.setattr(setup_command, "prepare_camoufox_launch", failing_prepare)

    exit_code = run_setup(platform="linux", stdout=stdout, stderr=stderr)

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "Failed to install Camoucat 159.0: network down\n"


def test_run_setup_reports_missing_executable_after_installation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout, stderr = StringIO(), StringIO()
    monkeypatch.setattr(setup_command, "prepare_camoufox_launch", lambda: None)

    exit_code = run_setup(platform="linux", stdout=stdout, stderr=stderr)

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "Camoucat was not found after installation.\n"


def test_run_setup_reports_undeterminable_shared_libraries_without_installing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout, stderr = StringIO(), StringIO()

    def cannot_check(_executable_path: str) -> list[str]:
        raise SetupError(
            "Could not check the shared libraries of Camoucat: ldd exited with status 1"
        )

    monkeypatch.setattr(setup_command, "prepare_camoufox_launch", lambda: EXECUTABLE_PATH)
    monkeypatch.setattr(setup_command, "_missing_shared_libraries", cannot_check)
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **kwargs: pytest.fail("Unexpected installer call")
    )

    exit_code = run_setup(platform="linux", stdout=stdout, stderr=stderr)

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == (
        "Could not check the shared libraries of Camoucat: ldd exited with status 1\n"
    )


def test_run_setup_returns_signal_exit_code_without_output(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout, stderr = StringIO(), StringIO()

    def interrupted_prepare() -> str:
        raise SignalInterrupted(signal.SIGINT)

    monkeypatch.setattr(setup_command, "prepare_camoufox_launch", interrupted_prepare)

    exit_code = run_setup(platform="linux", stdout=stdout, stderr=stderr)

    assert exit_code == 130
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == ""


def test_missing_shared_libraries_collects_not_found_libraries_of_browser_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    install_dir = tmp_path / "camoucat"
    install_dir.mkdir()
    for name in ("camoucat-bin", "libxul.so"):
        (install_dir / name).touch()
    ldd_outputs = {
        "camoucat-bin": (
            "\tlibgtk-3.so.0 => not found\n"
            "\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x00007f0000000000)\n"
        ),
        "libxul.so": "\tlibgtk-3.so.0 => not found\n\tlibasound.so.2 => not found\n",
    }
    ldd_calls: list[dict[str, Any]] = []

    def fake_ldd(argv: list[str], **kwargs: Any) -> CompletedProcess[str]:
        ldd_calls.append({"argv": argv, **kwargs})
        return CompletedProcess(argv, 0, stdout=ldd_outputs[Path(argv[1]).name], stderr="")

    monkeypatch.setattr(subprocess, "run", fake_ldd)

    missing = setup_command._missing_shared_libraries(str(install_dir / "camoucat-bin"))

    assert missing == ["libasound.so.2", "libgtk-3.so.0"]
    assert [call["argv"] for call in ldd_calls] == [
        ["ldd", str(install_dir / "camoucat-bin")],
        ["ldd", str(install_dir / "libxul.so")],
    ]
    assert {call["env"]["LD_LIBRARY_PATH"] for call in ldd_calls} == {str(install_dir)}


def test_missing_shared_libraries_raises_when_no_browser_file_exists_next_to_executable(
    tmp_path: Path,
) -> None:
    executable_path = tmp_path / "custom" / "camoufox-bin"

    with pytest.raises(SetupError, match="no browser binary found next to"):
        setup_command._missing_shared_libraries(str(executable_path))


def test_missing_shared_libraries_raises_when_ldd_cannot_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "libxul.so").touch()

    def missing_ldd(argv: list[str], **kwargs: Any) -> CompletedProcess[str]:
        raise FileNotFoundError(2, "No such file or directory", "ldd")

    monkeypatch.setattr(subprocess, "run", missing_ldd)

    with pytest.raises(
        SetupError, match=r"Could not check the shared libraries of Camoucat: .*ldd"
    ):
        setup_command._missing_shared_libraries(str(tmp_path / "camoucat-bin"))


def test_missing_shared_libraries_raises_when_ldd_rejects_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "libxul.so").touch()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **kwargs: CompletedProcess(
            argv, 1, stdout="", stderr="not a dynamic executable"
        ),
    )

    with pytest.raises(SetupError, match="ldd exited with status 1"):
        setup_command._missing_shared_libraries(str(tmp_path / "camoucat-bin"))
