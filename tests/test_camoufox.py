import multiprocessing
import os
import subprocess
import warnings
from collections.abc import Callable
from multiprocessing.synchronize import Event
from pathlib import Path
from typing import Any, cast

import pytest
from camoufox import pkgman, utils

from stealthserp.browser import camoufox as camoufox_module
from stealthserp.browser import session as session_module
from stealthserp.browser.camoufox import (
    BROWSER_LAUNCH_TIMEOUT_SEC,
    PAGE_OPEN_TIMEOUT_SEC,
    CamoufoxError,
    build_launch_options,
    ensure_camoufox_installed,
    is_camoufox_installed,
    resolve_display_mode,
    resolve_executable_path,
)
from stealthserp.browser.session import BrowserSession
from stealthserp.browser.xvfb import XvfbProcess


@pytest.fixture(autouse=True)
def isolated_install_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    install_dir = tmp_path / "camoufox"
    monkeypatch.setattr(pkgman, "INSTALL_DIR", install_dir)
    return install_dir


def test_timeout_constants_match_spec() -> None:
    assert BROWSER_LAUNCH_TIMEOUT_SEC == 60.0
    assert PAGE_OPEN_TIMEOUT_SEC == 30.0


def test_resolve_executable_path_prefers_env_var(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    custom_binary = tmp_path / "camoufox-bin"
    custom_binary.write_bytes(b"binary")
    monkeypatch.setenv("CAMOUFOX_EXECUTABLE_PATH", f"  {custom_binary}  ")

    resolved = resolve_executable_path()

    assert resolved == str(custom_binary)


def test_resolve_executable_path_raises_when_env_var_missing_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    missing_binary = tmp_path / "does-not-exist"
    monkeypatch.setenv("CAMOUFOX_EXECUTABLE_PATH", str(missing_binary))

    with pytest.raises(CamoufoxError, match="CAMOUFOX_EXECUTABLE_PATH"):
        resolve_executable_path()


@pytest.mark.parametrize("raw_env", ["", "   "])
def test_resolve_executable_path_ignores_blank_env_var(
    monkeypatch: pytest.MonkeyPatch,
    raw_env: str,
) -> None:
    monkeypatch.setenv("CAMOUFOX_EXECUTABLE_PATH", raw_env)
    monkeypatch.setattr(
        pkgman,
        "camoufox_path",
        lambda download_if_missing=True: (_ for _ in ()).throw(pkgman.CamoufoxNotInstalled()),
    )

    assert resolve_executable_path() is None


def test_resolve_executable_path_resolves_legacy_cache_symlink(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    real_dir = tmp_path / "browsers" / "official" / "152.0.4-beta.30"
    real_dir.mkdir(parents=True)
    real_binary = real_dir / "camoufox-bin"
    real_binary.write_bytes(b"binary")

    legacy_link = tmp_path / "camoufox-bin"
    legacy_link.symlink_to(real_binary)

    monkeypatch.setattr(pkgman, "camoufox_path", lambda download_if_missing=True: tmp_path)
    monkeypatch.setattr(pkgman, "launch_path", lambda browser_path=None: str(legacy_link))

    resolved = resolve_executable_path()

    assert resolved == os.path.realpath(real_binary)


def test_resolve_executable_path_returns_regular_versioned_install_binary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    version_dir = tmp_path / "browsers" / "official" / "158.0.1-beta.41"
    version_dir.mkdir(parents=True)
    regular_binary = version_dir / "camoufox-bin"
    regular_binary.write_bytes(b"binary")

    monkeypatch.setattr(pkgman, "camoufox_path", lambda download_if_missing=True: version_dir)
    monkeypatch.setattr(pkgman, "launch_path", lambda browser_path=None: str(regular_binary))

    assert resolve_executable_path() == os.path.realpath(regular_binary)


def test_is_camoufox_installed_uses_env_var_without_touching_pkgman(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    existing_binary = tmp_path / "camoufox-bin"
    existing_binary.write_bytes(b"binary")
    monkeypatch.setenv("CAMOUFOX_EXECUTABLE_PATH", str(existing_binary))

    def fail_if_called(*_args: Any, **_kwargs: Any) -> Path:
        raise AssertionError("camoufox_path should not be called")

    monkeypatch.setattr(pkgman, "camoufox_path", fail_if_called)

    assert is_camoufox_installed() is True


def test_is_camoufox_installed_returns_false_for_missing_env_var_target(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("CAMOUFOX_EXECUTABLE_PATH", str(tmp_path / "missing"))

    assert is_camoufox_installed() is False


def test_is_camoufox_installed_checks_pkgman_without_downloading(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    observed_flags: list[bool] = []

    def fake_camoufox_path(*, download_if_missing: bool = True) -> Path:
        observed_flags.append(download_if_missing)
        return tmp_path

    monkeypatch.setattr(pkgman, "camoufox_path", fake_camoufox_path)
    binary = tmp_path / "browser"
    binary.touch()
    monkeypatch.setattr(pkgman, "launch_path", lambda active: str(active / "browser"))

    assert is_camoufox_installed() is True
    assert observed_flags == [False]


def test_incomplete_managed_install_is_not_reported_as_ready(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    probes: list[bool] = []

    def resolve(*, download_if_missing: bool) -> Path:
        probes.append(download_if_missing)
        return tmp_path

    monkeypatch.setattr(pkgman, "camoufox_path", resolve)
    monkeypatch.setattr(pkgman, "launch_path", lambda active: str(active / "missing"))
    assert is_camoufox_installed() is False
    assert probes == [False]
    with pytest.raises(CamoufoxError, match="missing"):
        ensure_camoufox_installed()
    assert probes[-1] is True


def test_is_camoufox_installed_returns_false_when_not_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    observed_flags: list[bool] = []

    def fake_camoufox_path(*, download_if_missing: bool = True) -> Path:
        observed_flags.append(download_if_missing)
        raise pkgman.CamoufoxNotInstalled("not installed")

    monkeypatch.setattr(pkgman, "camoufox_path", fake_camoufox_path)

    assert is_camoufox_installed() is False
    assert observed_flags == [False]


def test_ensure_camoufox_installed_skips_download_when_already_installed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    regular_binary = tmp_path / "camoufox-bin"
    regular_binary.write_bytes(b"binary")

    observed_flags: list[bool] = []

    def fake_camoufox_path(*, download_if_missing: bool = True) -> Path:
        observed_flags.append(download_if_missing)
        return tmp_path

    monkeypatch.setattr(pkgman, "camoufox_path", fake_camoufox_path)
    monkeypatch.setattr(pkgman, "launch_path", lambda browser_path=None: str(regular_binary))

    result = ensure_camoufox_installed()

    assert result == os.path.realpath(regular_binary)
    assert observed_flags == [False, False]


def _check_in_second_process(
    install_dir: Path, check: Callable[[], object], ready: Event, probed: Event
) -> None:
    binary = install_dir / "camoufox-bin"

    def probe(*, download_if_missing: bool) -> Path:
        probed.set()
        assert not download_if_missing, "The second process must reuse the installation"
        return install_dir

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pkgman, "INSTALL_DIR", install_dir)
        patch.setattr(pkgman, "camoufox_path", probe)
        patch.setattr(pkgman, "launch_path", lambda active: str(binary))
        ready.set()
        result = check()
        if check is is_camoufox_installed:
            assert result is True
        else:
            assert result == os.path.realpath(binary)


@pytest.mark.parametrize(
    ("check", "via_symlink"),
    [
        (ensure_camoufox_installed, False),
        (is_camoufox_installed, False),
        (resolve_executable_path, False),
        (is_camoufox_installed, True),
    ],
)
def test_second_process_waits_for_camoufox_installation(
    monkeypatch: pytest.MonkeyPatch,
    isolated_install_dir: Path,
    check: Callable[[], object],
    via_symlink: bool,
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    install_dir = isolated_install_dir
    second_dir = install_dir
    if via_symlink:
        second_dir = install_dir.with_name("alias")
        second_dir.symlink_to(install_dir, target_is_directory=True)
    binary = install_dir / "camoufox-bin"
    ctx = multiprocessing.get_context("spawn")
    ready, probed = ctx.Event(), ctx.Event()
    second = ctx.Process(target=_check_in_second_process, args=(second_dir, check, ready, probed))

    def install(*, download_if_missing: bool) -> Path:
        if download_if_missing:
            install_dir.mkdir()
            second.start()
            assert ready.wait(15)
            assert not probed.wait(0.3), "The second process probed a partial installation"
            binary.touch()
        elif binary.exists():
            assert not probed.wait(0.3), "The second process probed during the final check"
        return install_dir

    monkeypatch.setattr(pkgman, "camoufox_path", install)
    monkeypatch.setattr(pkgman, "launch_path", lambda active: str(binary))
    try:
        assert ensure_camoufox_installed() == os.path.realpath(binary)
        second.join(15)
        assert second.exitcode == 0
        assert probed.is_set()
    finally:
        if second.is_alive():
            second.kill()
            second.join()


def test_ensure_camoufox_installed_downloads_and_redirects_stdout_to_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    installed = False
    installed_binary = tmp_path / "camoufox-bin"
    installed_binary.write_bytes(b"binary")

    def fake_camoufox_path(*, download_if_missing: bool = True) -> Path:
        nonlocal installed
        if not installed:
            if not download_if_missing:
                raise pkgman.CamoufoxNotInstalled("missing")
            print("Downloading Camoufox via print...")
            pkgman.rprint("Extracting Camoufox via rprint...")
            installed = True
        return tmp_path

    monkeypatch.setattr(pkgman, "camoufox_path", fake_camoufox_path)
    monkeypatch.setattr(pkgman, "launch_path", lambda browser_path=None: str(installed_binary))

    ensure_camoufox_installed()

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Downloading Camoufox via print..." in captured.err
    assert "Extracting Camoufox via rprint..." in captured.err


def test_ensure_camoufox_installed_wraps_download_error_and_restores_stdout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)

    def fake_camoufox_path(*, download_if_missing: bool = True) -> Path:
        if not download_if_missing:
            raise pkgman.CamoufoxNotInstalled("missing")
        print("starting download")
        raise RuntimeError("network failed")

    monkeypatch.setattr(pkgman, "camoufox_path", fake_camoufox_path)

    with pytest.raises(CamoufoxError, match="network failed"):
        ensure_camoufox_installed()

    print("back-on-stdout")
    captured = capsys.readouterr()
    assert captured.out == "back-on-stdout\n"
    assert "starting download" in captured.err


@pytest.mark.parametrize(
    ("platform_name", "xvfb_available", "force_headed", "expected_mode"),
    [
        ("linux", True, False, (False, True)),
        ("linux", True, True, (False, True)),
        ("linux", False, False, (True, False)),
        ("darwin", False, False, (True, False)),
        ("darwin", False, True, (False, False)),
        ("win32", False, False, (True, False)),
        ("win32", False, True, (False, False)),
    ],
)
def test_resolve_display_mode_matrix(
    monkeypatch: pytest.MonkeyPatch,
    platform_name: str,
    xvfb_available: bool,
    force_headed: bool,
    expected_mode: tuple[bool, bool],
) -> None:
    monkeypatch.setattr(camoufox_module.sys, "platform", platform_name)
    monkeypatch.setattr(camoufox_module, "is_xvfb_available", lambda: xvfb_available)

    actual_mode = resolve_display_mode(force_headed=force_headed)

    assert actual_mode == expected_mode


def test_resolve_display_mode_raises_for_force_headed_on_linux_without_xvfb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(camoufox_module.sys, "platform", "linux")
    monkeypatch.setattr(camoufox_module, "is_xvfb_available", lambda: False)

    with pytest.raises(CamoufoxError, match="Xvfb is required"):
        resolve_display_mode(force_headed=True)


def test_build_launch_options_uses_explicit_virtual_display_with_headless_false(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_binary = _set_fake_camoufox_executable(monkeypatch, tmp_path)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("STEALTHSERP_TEST_INHERITED", "kept")

    options = build_launch_options(headless=True, virtual_display=":99")

    assert options["headless"] is False
    assert options["executable_path"] == str(fake_binary)
    assert options["env"]["DISPLAY"] == ":99"
    assert options["env"]["GDK_BACKEND"] == "x11"
    assert options["env"]["MOZ_ENABLE_WAYLAND"] == "0"
    assert options["env"]["STEALTHSERP_TEST_INHERITED"] == "kept"
    assert "WAYLAND_DISPLAY" not in options["env"]


async def test_session_launch_passes_virtual_display_and_headed_mode_to_firefox(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fake_binary = _set_fake_camoufox_executable(monkeypatch, tmp_path)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(camoufox_module.sys, "platform", "linux")
    monkeypatch.setattr(camoufox_module, "is_xvfb_available", lambda: True)

    fake_xvfb = XvfbProcess(
        display=":99",
        display_number=99,
        pid=9900,
        process=cast("subprocess.Popen[bytes]", _AliveProcess()),
    )
    monkeypatch.setattr(session_module, "start_xvfb", lambda **_kwargs: fake_xvfb)

    launch_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: _CapturingPlaywrightStarter(launch_calls),
    )

    session = BrowserSession()
    await session.start()

    assert len(launch_calls) == 1
    launch_kwargs = launch_calls[0]
    assert launch_kwargs["headless"] is False
    assert launch_kwargs["executable_path"] == str(fake_binary)
    assert launch_kwargs["env"]["DISPLAY"] == ":99"
    assert launch_kwargs["env"]["GDK_BACKEND"] == "x11"
    assert launch_kwargs["env"]["MOZ_ENABLE_WAYLAND"] == "0"
    assert "WAYLAND_DISPLAY" not in launch_kwargs["env"]

    captured = capsys.readouterr()
    assert captured.out == ""


async def test_session_launch_passes_headless_without_virtual_display_to_firefox(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fake_binary = _set_fake_camoufox_executable(monkeypatch, tmp_path)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr(camoufox_module.sys, "platform", "linux")
    monkeypatch.setattr(camoufox_module, "is_xvfb_available", lambda: False)
    monkeypatch.setattr(
        session_module,
        "start_xvfb",
        lambda **_kwargs: pytest.fail("start_xvfb must not be called in headless mode"),
    )

    launch_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: _CapturingPlaywrightStarter(launch_calls),
    )

    session = BrowserSession()
    await session.start()

    assert session.xvfb is None
    assert len(launch_calls) == 1
    launch_kwargs = launch_calls[0]
    assert launch_kwargs["headless"] is True
    assert launch_kwargs["executable_path"] == str(fake_binary)
    assert "DISPLAY" not in launch_kwargs["env"]

    captured = capsys.readouterr()
    assert captured.out == ""


def test_build_launch_options_converts_keys_to_camel_case(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_binary = _set_fake_camoufox_executable(monkeypatch, tmp_path)

    options = build_launch_options(headless=True, camel_case=True)

    assert options == {
        "headless": True,
        "executablePath": str(fake_binary),
        "env": dict(os.environ),
    }


def test_build_launch_options_respects_explicit_executable_path_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        camoufox_module,
        "resolve_executable_path",
        lambda: pytest.fail("resolve_executable_path must not be called"),
    )

    options = build_launch_options(headless=True, executable_path="/explicit/camoufox-bin")

    assert options["executable_path"] == "/explicit/camoufox-bin"


def test_build_launch_options_does_not_call_official_launcher(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _set_fake_camoufox_executable(monkeypatch, tmp_path)
    monkeypatch.setattr(
        utils,
        "launch_options",
        lambda **_kwargs: pytest.fail("launch_options must not be called"),
    )

    build_launch_options(headless=True)


def test_build_launch_options_emits_no_leak_warning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _set_fake_camoufox_executable(monkeypatch, tmp_path)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        build_launch_options(headless=True)

    assert [w for w in caught if issubclass(w.category, utils.LeakWarning)] == []


class _AliveProcess:
    def poll(self) -> int | None:
        return None


class _CapturingBrowser:
    def is_connected(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class _CapturingFirefox:
    def __init__(self, launch_calls: list[dict[str, Any]]) -> None:
        self._launch_calls = launch_calls

    async def launch(self, **kwargs: Any) -> _CapturingBrowser:
        self._launch_calls.append(kwargs)
        return _CapturingBrowser()


class _CapturingPlaywright:
    def __init__(self, launch_calls: list[dict[str, Any]]) -> None:
        self.firefox = _CapturingFirefox(launch_calls)

    async def stop(self) -> None:
        return None


class _CapturingPlaywrightStarter:
    def __init__(self, launch_calls: list[dict[str, Any]]) -> None:
        self._launch_calls = launch_calls

    async def start(self) -> _CapturingPlaywright:
        return _CapturingPlaywright(self._launch_calls)


def _set_fake_camoufox_executable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    fake_binary = tmp_path / "camoufox-bin"
    fake_binary.write_bytes(b"binary")
    monkeypatch.setenv("CAMOUFOX_EXECUTABLE_PATH", str(fake_binary))
    return fake_binary
