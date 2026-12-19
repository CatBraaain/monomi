import os
from pathlib import Path


def get_state_dir() -> Path:
    state_home = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not state_home.is_absolute():
        state_home = Path.home() / ".local" / "state"
    return state_home / "stealthweb"


def get_serve_state_path(port: int) -> Path:
    return get_state_dir() / f"serve-{port}.json"


def get_serve_log_path(port: int) -> Path:
    return get_state_dir() / f"serve-{port}.log"
