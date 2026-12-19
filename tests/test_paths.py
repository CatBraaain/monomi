import sys
from pathlib import Path

import pytest

from stealthweb import paths


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_state_dir_uses_xdg_state_home_when_absolute(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: str,
) -> None:
    custom_state = tmp_path / "custom-state"
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("XDG_STATE_HOME", str(custom_state))

    assert paths.get_state_dir() == custom_state / "stealthweb"


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
@pytest.mark.parametrize("raw_value", [None, "", "relative/state", "./state"])
def test_state_dir_defaults_to_home_when_xdg_state_home_is_unset_or_not_absolute(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: str,
    raw_value: str | None,
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    if raw_value is None:
        monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_STATE_HOME", raw_value)

    assert paths.get_state_dir() == tmp_path / ".local" / "state" / "stealthweb"


def test_serve_paths_include_port_under_state_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state-root"
    monkeypatch.setenv("XDG_STATE_HOME", str(state_root))

    assert paths.get_serve_state_path(9379) == state_root / "stealthweb" / "serve-9379.json"
    assert paths.get_serve_log_path(8080) == state_root / "stealthweb" / "serve-8080.log"
