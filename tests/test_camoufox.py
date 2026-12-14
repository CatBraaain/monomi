import os
import subprocess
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


def test_resolve_executable_path_returns_none_for_regular_versioned_install(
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

    assert resolve_executable_path() is None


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

    assert result is None
    assert observed_flags == [False, False]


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
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    monkeypatch.setattr(camoufox_module, "resolve_executable_path", lambda: "/opt/camoufox-bin")

    received_kwargs: dict[str, Any] = {}

    def fake_launch_options(**kwargs: Any) -> dict[str, Any]:
        received_kwargs.update(kwargs)
        print("Skipping unknown patch noisy:key : value")
        return {"executable_path": kwargs["executable_path"]}

    monkeypatch.setattr(utils, "launch_options", fake_launch_options)

    build_launch_options(headless=True, virtual_display=":99")

    assert received_kwargs == {
        "headless": False,
        "virtual_display": ":99",
        "executable_path": "/opt/camoufox-bin",
    }

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Skipping unknown patch" in captured.err


async def test_session_launch_passes_virtual_display_and_headed_mode_to_firefox(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fake_binary = _prepare_isolated_camoufox_bundle(monkeypatch, tmp_path)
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
    fake_binary = _prepare_isolated_camoufox_bundle(monkeypatch, tmp_path)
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
) -> None:
    monkeypatch.delenv("CAMOUFOX_EXECUTABLE_PATH", raising=False)
    monkeypatch.setattr(camoufox_module, "resolve_executable_path", lambda: None)

    def fake_launch_options(**kwargs: Any) -> dict[str, Any]:
        return {
            "executable_path": "/managed/camoufox-bin",
            "args": ["--flag"],
            "env": {"FOO": "bar"},
            "firefox_user_prefs": {"pref.one": True},
            "headless": kwargs["headless"],
        }

    monkeypatch.setattr(utils, "launch_options", fake_launch_options)

    options = build_launch_options(headless=True, camel_case=True)

    assert options == {
        "executablePath": "/managed/camoufox-bin",
        "args": ["--flag"],
        "env": {"FOO": "bar"},
        "firefoxUserPrefs": {"pref.one": True},
        "headless": True,
    }


def test_build_launch_options_respects_explicit_executable_path_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received_kwargs: dict[str, Any] = {}

    def fake_launch_options(**kwargs: Any) -> dict[str, Any]:
        received_kwargs.update(kwargs)
        return {"executable_path": kwargs["executable_path"], "headless": kwargs["headless"]}

    monkeypatch.setattr(utils, "launch_options", fake_launch_options)

    build_launch_options(headless=True, executable_path="/explicit/camoufox-bin")

    assert received_kwargs == {
        "headless": True,
        "executable_path": "/explicit/camoufox-bin",
    }


def test_build_launch_options_wraps_launcher_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(camoufox_module, "resolve_executable_path", lambda: None)

    def raise_error(**_kwargs: Any) -> dict[str, Any]:
        raise FileNotFoundError("fonts.conf missing")

    monkeypatch.setattr(utils, "launch_options", raise_error)

    with pytest.raises(CamoufoxError, match="fonts.conf missing"):
        build_launch_options(headless=True)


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


def _prepare_isolated_camoufox_bundle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Path:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    fake_binary = bundle / "camoufox-bin"
    fake_binary.write_bytes(b"binary")
    (bundle / "application.ini").write_text("[App]\nVersion=152.0.4\n", encoding="utf-8")
    (bundle / "properties.json").write_text("[]", encoding="utf-8")
    addon_dir = bundle / "addons" / "UBO"
    addon_dir.mkdir(parents=True)
    (addon_dir / "manifest.json").write_text("{}", encoding="utf-8")
    for os_dir in ("linux", "windows", "macos"):
        fc_dir = bundle / "fontconfig" / os_dir
        fc_dir.mkdir(parents=True)
        (fc_dir / "fonts.conf").write_text(
            '<fontconfig><dir prefix="cwd">fonts</dir></fontconfig>',
            encoding="utf-8",
        )

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CAMOUFOX_EXECUTABLE_PATH", str(fake_binary))
    monkeypatch.setattr(utils, "INSTALL_DIR", tmp_path / "cache")
    monkeypatch.setattr(utils, "warn_if_package_outdated", lambda: None)
    monkeypatch.setattr(utils, "get_screen_cons", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(utils, "host_gpu", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        utils,
        "generate_fingerprint",
        lambda **_kwargs: {
            "screen": {
                "availWidth": 1920,
                "availHeight": 1040,
                "width": 1920,
                "height": 1080,
                "colorDepth": 24,
                "pixelDepth": 24,
            },
            "navigator": {
                "userAgent": (
                    "Mozilla/5.0 (X11; Linux x86_64; rv:152.0) Gecko/20100101 Firefox/152.0"
                ),
                "language": "en-US",
                "languages": ["en-US"],
                "platform": "Linux x86_64",
                "hardwareConcurrency": 8,
                "maxTouchPoints": 0,
            },
            "videoCard": {"vendor": "Mozilla", "renderer": "Mozilla"},
            "headers": {},
        },
    )
    return fake_binary
