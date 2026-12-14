import sys
from pathlib import Path

import pytest

from stealthserp import paths


def test_linux_state_dir_uses_default_when_xdg_state_home_is_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = Path("/home/tester")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    assert paths.get_state_dir() == fake_home / ".local" / "state" / "stealthserp"


def test_linux_state_dir_uses_xdg_state_home_when_absolute(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    custom_state = tmp_path / "custom-state"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_STATE_HOME", str(custom_state))

    assert paths.get_state_dir() == custom_state / "stealthserp"


@pytest.mark.parametrize("raw_value", ["", "relative/state", "./state"])
def test_linux_state_dir_ignores_non_absolute_xdg_state_home(
    monkeypatch: pytest.MonkeyPatch,
    raw_value: str,
) -> None:
    fake_home = Path("/home/tester")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_STATE_HOME", raw_value)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    assert paths.get_state_dir() == fake_home / ".local" / "state" / "stealthserp", (
        f"XDG_STATE_HOME={raw_value!r}"
    )


def test_linux_cache_dir_uses_default_when_xdg_cache_home_is_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = Path("/home/tester")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    assert paths.get_cache_dir() == fake_home / ".cache" / "stealthserp"


def test_linux_cache_dir_uses_xdg_cache_home_when_absolute(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    custom_cache = tmp_path / "custom-cache"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CACHE_HOME", str(custom_cache))

    assert paths.get_cache_dir() == custom_cache / "stealthserp"


@pytest.mark.parametrize("raw_value", ["", "relative/cache", "./cache"])
def test_linux_cache_dir_ignores_non_absolute_xdg_cache_home(
    monkeypatch: pytest.MonkeyPatch,
    raw_value: str,
) -> None:
    fake_home = Path("/home/tester")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CACHE_HOME", raw_value)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    assert paths.get_cache_dir() == fake_home / ".cache" / "stealthserp", (
        f"XDG_CACHE_HOME={raw_value!r}"
    )


def test_macos_state_dir_uses_application_support_and_ignores_xdg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = Path("/Users/tester")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("XDG_STATE_HOME", "/tmp/ignored-xdg")
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    assert paths.get_state_dir() == fake_home / "Library" / "Application Support" / "stealthserp"


def test_macos_cache_dir_uses_library_caches_and_ignores_xdg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = Path("/Users/tester")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("XDG_CACHE_HOME", "/tmp/ignored-xdg")
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    assert paths.get_cache_dir() == fake_home / "Library" / "Caches" / "stealthserp"


@pytest.mark.parametrize(
    "local_appdata",
    [r"C:\Users\tester\AppData\Local", r"\\server\share\AppData\Local"],
)
def test_windows_state_dir_uses_localappdata_when_absolute(
    monkeypatch: pytest.MonkeyPatch,
    local_appdata: str,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", local_appdata)

    assert paths.get_state_dir() == Path(local_appdata) / "stealthserp", (
        f"LOCALAPPDATA={local_appdata!r}"
    )


def test_windows_state_dir_uses_localappdata_for_host_absolute_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    local_appdata = tmp_path / "appdata"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(local_appdata))

    assert paths.get_state_dir() == local_appdata / "stealthserp"


@pytest.mark.parametrize("local_appdata", [None, "", r"relative\local", r"\no-drive"])
def test_windows_state_dir_falls_back_to_home_appdata_local(
    monkeypatch: pytest.MonkeyPatch,
    local_appdata: str | None,
) -> None:
    fake_home = Path("/Users/tester")
    monkeypatch.setattr(sys, "platform", "win32")
    if local_appdata is None:
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
    else:
        monkeypatch.setenv("LOCALAPPDATA", local_appdata)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    assert paths.get_state_dir() == fake_home / "AppData" / "Local" / "stealthserp", (
        f"LOCALAPPDATA={local_appdata!r}"
    )


def test_windows_cache_dir_uses_localappdata_cache_subdir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_appdata = r"C:\Users\tester\AppData\Local"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", local_appdata)

    assert paths.get_cache_dir() == Path(local_appdata) / "stealthserp" / "Cache"


def test_windows_cache_dir_falls_back_to_home_appdata_local_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = Path("/Users/tester")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    assert paths.get_cache_dir() == fake_home / "AppData" / "Local" / "stealthserp" / "Cache"


def test_twitter_cookies_path_is_under_cache_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cache_root = tmp_path / "cache-root"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_root))

    assert paths.get_twitter_cookies_path() == cache_root / "stealthserp" / "twitter-cookies.json"


def test_login_twitter_paths_are_under_state_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state-root"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))

    assert paths.get_login_twitter_state_path() == (
        state_root / "stealthserp" / "login-twitter.json"
    )
    assert paths.get_login_twitter_log_path() == state_root / "stealthserp" / "login-twitter.log"


def test_serve_paths_include_port_under_state_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state-root"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))

    assert paths.get_serve_state_path(9379) == state_root / "stealthserp" / "serve-9379.json"
    assert paths.get_serve_log_path(8080) == state_root / "stealthserp" / "serve-8080.log"
