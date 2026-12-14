import os
import sys
from pathlib import Path, PureWindowsPath

_APP_DIR_NAME = "stealthserp"


def get_state_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / _APP_DIR_NAME
    if sys.platform == "win32":
        return _get_local_appdata_dir() / _APP_DIR_NAME
    xdg_state_home = _get_absolute_env_path("XDG_STATE_HOME")
    if xdg_state_home is not None:
        return xdg_state_home / _APP_DIR_NAME
    return Path.home() / ".local" / "state" / _APP_DIR_NAME


def get_cache_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / _APP_DIR_NAME
    if sys.platform == "win32":
        return _get_local_appdata_dir() / _APP_DIR_NAME / "Cache"
    xdg_cache_home = _get_absolute_env_path("XDG_CACHE_HOME")
    if xdg_cache_home is not None:
        return xdg_cache_home / _APP_DIR_NAME
    return Path.home() / ".cache" / _APP_DIR_NAME


def get_twitter_cookies_path() -> Path:
    return get_cache_dir() / "twitter-cookies.json"


def get_login_twitter_state_path() -> Path:
    return get_state_dir() / "login-twitter.json"


def get_login_twitter_log_path() -> Path:
    return get_state_dir() / "login-twitter.log"


def get_serve_state_path(port: int) -> Path:
    return get_state_dir() / f"serve-{port}.json"


def get_serve_log_path(port: int) -> Path:
    return get_state_dir() / f"serve-{port}.log"


def _get_local_appdata_dir() -> Path:
    raw_value = os.environ.get("LOCALAPPDATA")
    if raw_value and _is_absolute_windows_path(raw_value):
        return Path(raw_value)
    return Path.home() / "AppData" / "Local"


def _is_absolute_windows_path(raw_path: str) -> bool:
    return PureWindowsPath(raw_path).is_absolute() or Path(raw_path).is_absolute()


def _get_absolute_env_path(env_name: str) -> Path | None:
    raw_value = os.environ.get(env_name)
    if not raw_value:
        return None
    candidate = Path(raw_value)
    if not candidate.is_absolute():
        return None
    return candidate
