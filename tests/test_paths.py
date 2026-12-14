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
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_STATE_HOME", "/var/lib/custom-state")

    assert paths.get_state_dir() == Path("/var/lib/custom-state/stealthserp")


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
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CACHE_HOME", "/tmp/custom-cache")

    assert paths.get_cache_dir() == Path("/tmp/custom-cache/stealthserp")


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


@pytest.mark.parametrize("local_appdata", [r"C:\Users\tester\AppData\Local", "/mnt/appdata"])
def test_windows_state_dir_uses_localappdata_when_absolute(
    monkeypatch: pytest.MonkeyPatch,
    local_appdata: str,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", local_appdata)

    assert paths.get_state_dir() == Path(local_appdata) / "stealthserp", (
        f"LOCALAPPDATA={local_appdata!r}"
    )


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


def test_twitter_cookies_path_is_under_cache_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CACHE_HOME", "/tmp/cache-root")

    assert paths.get_twitter_cookies_path() == Path(
        "/tmp/cache-root/stealthserp/twitter-cookies.json"
    )


def test_login_twitter_paths_are_under_state_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_STATE_HOME", "/tmp/state-root")

    assert paths.get_login_twitter_state_path() == Path(
        "/tmp/state-root/stealthserp/login-twitter.json"
    )
    assert paths.get_login_twitter_log_path() == Path(
        "/tmp/state-root/stealthserp/login-twitter.log"
    )


def test_serve_paths_include_port_under_state_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_STATE_HOME", "/tmp/state-root")

    assert paths.get_serve_state_path(9379) == Path("/tmp/state-root/stealthserp/serve-9379.json")
    assert paths.get_serve_log_path(8080) == Path("/tmp/state-root/stealthserp/serve-8080.log")
