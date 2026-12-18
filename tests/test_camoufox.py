import multiprocessing
import os
import subprocess
import warnings
from collections.abc import Callable
from multiprocessing.synchronize import Event
from pathlib import Path
from typing import Any, cast

import pytest
from camoucat import pkgman, utils

from stealthweb.browser import camoufox as camoufox_module
from stealthweb.browser import session as session_module
from stealthweb.browser.camoufox import (
    BROWSER_LAUNCH_TIMEOUT_SEC,
    PAGE_OPEN_TIMEOUT_SEC,
    CamoufoxError,
    add_setup_hint,
    build_launch_options,
    ensure_camoufox_installed,
    is_camoufox_installed,
    prepare_camoufox_launch,
    resolve_display_mode,
    resolve_executable_path,
)
from stealthweb.browser.session import BrowserSession
from stealthweb.browser.xvfb import XvfbProcess


@pytest.fixture(autouse=True)
def isolated_install_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    install_dir = tmp_path / "camoucat"
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    monkeypatch.setattr(pkgman, "INSTALL_DIR", install_dir)
    monkeypatch.setattr(
        pkgman, "selected_launch_path", lambda spec: str(install_dir / "camoucat-bin")
    )
    monkeypatch.setattr(pkgman, "tagged_versions", lambda *_: pytest.fail("Unexpected download"))
    return install_dir


def _mock_download(monkeypatch: pytest.MonkeyPatch, install: Callable[[], None]) -> None:
    def versions(repo: Any, tag: str) -> list[Any]:
        assert repo.name == "Official"
        assert tag == "v159.0-beta.48"
        return [
            pkgman.AvailableVersion(pkgman.Version("beta.41", "158.0.1"), "old", False),
            pkgman.AvailableVersion(pkgman.Version("beta.48", "159.0"), "paired", True),
        ]

    def install_selected(fetcher: Any) -> None:
        assert fetcher.url == "paired"
        install()

    monkeypatch.setattr(pkgman, "tagged_versions", versions)
    monkeypatch.setattr(pkgman.CamoucatFetcher, "install", install_selected)


def test_timeout_constants_match_spec() -> None:
    assert BROWSER_LAUNCH_TIMEOUT_SEC == 60.0
    assert PAGE_OPEN_TIMEOUT_SEC == 30.0


def test_resolve_executable_path_prefers_env_var(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    custom_binary = tmp_path / "camoucat-bin"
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
    assert resolve_executable_path() is None


def test_resolve_executable_path_resolves_paired_binary_symlink(
    isolated_install_dir: Path, tmp_path: Path
) -> None:
    binary = tmp_path / "camoucat-bin"
    binary.touch()
    isolated_install_dir.mkdir()
    (isolated_install_dir / "camoucat-bin").symlink_to(binary)
    assert resolve_executable_path() == os.path.realpath(binary)


def test_paired_binary_takes_precedence_over_an_old_active_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    active = tmp_path / "158.0.1-beta.41" / "camoufox-bin"
    paired = tmp_path / "159.0-beta.48" / "camoucat-bin"
    for binary in (active, paired):
        binary.parent.mkdir()
        binary.touch()

    monkeypatch.setattr(pkgman, "camoucat_path", lambda download_if_missing: active.parent)
    monkeypatch.setattr(pkgman, "launch_path", lambda root: str(active))

    def select(specifier: str) -> str:
        assert specifier == "official/159.0-beta.48"
        return str(paired)

    monkeypatch.setattr(pkgman, "selected_launch_path", select)
    assert resolve_executable_path() == str(paired)
    assert ensure_camoufox_installed() == str(paired)


def test_is_camoufox_installed_uses_env_var_without_touching_pkgman(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    existing_binary = tmp_path / "camoucat-bin"
    existing_binary.write_bytes(b"binary")
    monkeypatch.setenv("CAMOUFOX_EXECUTABLE_PATH", str(existing_binary))

    def fail_if_called(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("An explicit path must not use the package pin or start an install")

    monkeypatch.setattr(pkgman.PINS, "load_pin", fail_if_called)

    assert is_camoufox_installed() is True
    assert ensure_camoufox_installed(on_install=fail_if_called) == str(existing_binary)


def test_is_camoufox_installed_returns_false_for_missing_env_var_target(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("CAMOUFOX_EXECUTABLE_PATH", str(tmp_path / "missing"))

    assert is_camoufox_installed() is False
    with pytest.raises(CamoufoxError, match="CAMOUFOX_EXECUTABLE_PATH"):
        ensure_camoufox_installed(on_install=lambda: pytest.fail("Unexpected install notice"))


def test_installed_paired_binary_needs_no_download(isolated_install_dir: Path) -> None:
    isolated_install_dir.mkdir()
    binary = isolated_install_dir / "camoucat-bin"
    binary.touch()
    assert is_camoufox_installed() is True
    resolved = ensure_camoufox_installed(
        on_install=lambda: pytest.fail("Unexpected install notice")
    )
    assert resolved == os.path.realpath(binary)


def test_incomplete_managed_install_is_not_reported_as_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert is_camoufox_installed() is False
    _mock_download(monkeypatch, lambda: None)
    with pytest.raises(CamoufoxError, match="missing after installation"):
        ensure_camoufox_installed()


def test_missing_package_pin_does_not_use_the_active_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pkgman.PINS, "load_pin", lambda: None)
    with pytest.raises(CamoufoxError, match="no browser pin"):
        ensure_camoufox_installed()


def test_unavailable_paired_release_does_not_install_another_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = pkgman.AvailableVersion(pkgman.Version("beta.41", "158.0.1"), "old", False)
    monkeypatch.setattr(pkgman, "tagged_versions", lambda *_: [old])
    monkeypatch.setattr(pkgman.CamoucatFetcher, "install", lambda _: pytest.fail("Wrong build"))
    with pytest.raises(CamoufoxError, match="v159.0-beta.48"):
        ensure_camoufox_installed()


def test_uninstalled_paired_binary_is_not_downloaded_during_probes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(specifier: str) -> str:
        assert specifier == "official/159.0-beta.48"
        raise ValueError("not installed")

    monkeypatch.setattr(pkgman, "selected_launch_path", missing)
    assert is_camoufox_installed() is False
    assert resolve_executable_path() is None


def test_prepare_camoufox_launch_loads_utils_and_ensures_installation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = "/opt/camoufox-bin"
    imported: list[str] = []
    monkeypatch.setattr(camoufox_module, "import_module", imported.append)
    monkeypatch.setattr(camoufox_module, "ensure_camoufox_installed", lambda: binary)

    assert prepare_camoufox_launch() == binary
    assert imported == ["camoucat.utils"]


def _check_in_second_process(
    install_dir: Path, check: Callable[[], object], ready: Event, probed: Event
) -> None:
    binary = install_dir / "camoucat-bin"

    def probe(specifier: str) -> str:
        probed.set()
        assert specifier == "official/159.0-beta.48"
        return str(binary)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pkgman, "INSTALL_DIR", install_dir)
        patch.setattr(pkgman, "selected_launch_path", probe)
        patch.setattr(pkgman, "tagged_versions", lambda *_: pytest.fail("Unexpected download"))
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
    install_dir = isolated_install_dir
    second_dir = install_dir
    if via_symlink:
        second_dir = install_dir.with_name("alias")
        second_dir.symlink_to(install_dir, target_is_directory=True)
    binary = install_dir / "camoucat-bin"
    ctx = multiprocessing.get_context("spawn")
    ready, probed = ctx.Event(), ctx.Event()
    second = ctx.Process(target=_check_in_second_process, args=(second_dir, check, ready, probed))

    def on_install() -> None:
        second.start()
        assert ready.wait(15)
        assert not probed.wait(0.3), "The second process probed before the download"

    def install() -> None:
        assert ready.is_set()
        install_dir.mkdir()
        assert not probed.wait(0.3), "The second process probed a partial installation"
        binary.touch()

    def probe(specifier: str) -> str:
        assert specifier == "official/159.0-beta.48"
        if binary.exists():
            assert not probed.wait(0.3), "The second process probed during the final check"
        return str(binary)

    monkeypatch.setattr(pkgman, "selected_launch_path", probe)
    _mock_download(monkeypatch, install)
    try:
        assert ensure_camoufox_installed(on_install=on_install) == os.path.realpath(binary)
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
    isolated_install_dir: Path,
) -> None:
    binary = isolated_install_dir / "camoucat-bin"

    def install() -> None:
        print("Downloading Camoucat via print...")
        pkgman.rprint("Extracting Camoucat via rprint...")
        isolated_install_dir.mkdir()
        binary.touch()

    _mock_download(monkeypatch, install)
    assert ensure_camoufox_installed() == os.path.realpath(binary)

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Downloading Camoucat via print..." in captured.err
    assert "Extracting Camoucat via rprint..." in captured.err


def test_ensure_camoufox_installed_wraps_download_error_and_restores_stdout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def install() -> None:
        print("starting download")
        raise RuntimeError("network failed")

    _mock_download(monkeypatch, install)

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
    monkeypatch.setenv("STEALTHWEB_TEST_INHERITED", "kept")

    options = build_launch_options(headless=True, virtual_display=":99")

    assert options["headless"] is False
    assert options["executable_path"] == str(fake_binary)
    assert options["env"]["DISPLAY"] == ":99"
    assert options["env"]["GDK_BACKEND"] == "x11"
    assert options["env"]["MOZ_ENABLE_WAYLAND"] == "0"
    assert options["env"]["STEALTHWEB_TEST_INHERITED"] == "kept"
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

    options = build_launch_options(headless=True, executable_path="/explicit/camoucat-bin")

    assert options["executable_path"] == "/explicit/camoucat-bin"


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
    fake_binary = tmp_path / "camoucat-bin"
    fake_binary.write_bytes(b"binary")
    monkeypatch.setenv("CAMOUFOX_EXECUTABLE_PATH", str(fake_binary))
    return fake_binary


def test_add_setup_hint_appends_hint_on_linux_for_missing_shared_libraries() -> None:
    message = "Failed to launch browser: error while loading shared libraries: libgtk-3.so.0"

    hinted = add_setup_hint(message, platform="linux")

    assert hinted == (message + " Run 'stealthweb setup' to install the missing shared libraries.")


@pytest.mark.parametrize(
    ("platform", "message"),
    [
        ("linux", "Failed to launch browser: firefox crashed on launch"),
        (
            "darwin",
            "Failed to launch browser: error while loading shared libraries: libgtk-3.so.0",
        ),
        (
            "win32",
            "Failed to launch browser: error while loading shared libraries: libgtk-3.so.0",
        ),
    ],
)
def test_add_setup_hint_keeps_message_when_not_linux_or_not_missing_libraries(
    platform: str, message: str
) -> None:
    assert add_setup_hint(message, platform=platform) == message
