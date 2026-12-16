import asyncio
import time
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import ExitStack, asynccontextmanager, contextmanager
from pathlib import Path
from typing import IO

from stealthserp.startup_lock import open_startup_lock, try_lock

_SLOT_COUNT = 4
_POLL_INTERVAL_SEC = 0.05


@asynccontextmanager
async def client_slot(state_path: Path) -> AsyncGenerator[None]:
    while True:
        for index in range(_SLOT_COUNT):
            with _open_slot(state_path, index) as slot:
                if not try_lock(slot):
                    continue
                if is_closing(state_path):
                    break
                yield
                return
        await asyncio.sleep(_POLL_INTERVAL_SEC)


@contextmanager
def idle_browser(state_path: Path, *, still_running: Callable[[], bool]) -> Generator[bool]:
    while True:
        with ExitStack() as slots:
            for index in range(_SLOT_COUNT):
                slot = slots.enter_context(_open_slot(state_path, index))
                if not try_lock(slot):
                    break
            else:
                yield True
                return
        if not still_running():
            yield False
            return
        time.sleep(_POLL_INTERVAL_SEC)


@contextmanager
def closing_browser(state_path: Path, *, still_running: Callable[[], bool]) -> Generator[None]:
    with _open_closing_lock(state_path) as closing:
        with idle_browser(state_path, still_running=still_running) as idle:
            while idle and not try_lock(closing):
                time.sleep(_POLL_INTERVAL_SEC)
        yield


def is_closing(state_path: Path) -> bool:
    with _open_closing_lock(state_path) as closing:
        return not try_lock(closing)


def _open_closing_lock(state_path: Path) -> IO[bytes]:
    return open_startup_lock(state_path.with_stem(f"{state_path.stem}-closing"))


def _open_slot(state_path: Path, index: int) -> IO[bytes]:
    return open_startup_lock(state_path.with_stem(f"{state_path.stem}-slot-{index}"))
