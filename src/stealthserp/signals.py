import asyncio
import signal
import time
from collections.abc import Callable, Coroutine, Generator, Iterable
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from types import FrameType
from typing import Any

_POSIX_SIGNAL_EXIT_OFFSET = 128


def _build_signal_exit_codes(
    *,
    sigint: int,
    sigterm: int,
    sighup: int | None,
) -> dict[int, int]:
    codes: dict[int, int] = {
        int(sigint): 130,
        int(sigterm): 143,
    }
    if sighup is not None:
        codes[int(sighup)] = 129
    return codes


SIGNAL_EXIT_CODES: dict[int, int] = _build_signal_exit_codes(
    sigint=signal.SIGINT,
    sigterm=signal.SIGTERM,
    sighup=getattr(signal, "SIGHUP", None),
)


def exit_code_for_signal(signum: int) -> int:
    normalized = int(signum)
    return SIGNAL_EXIT_CODES.get(normalized, _POSIX_SIGNAL_EXIT_OFFSET + normalized)


class SignalInterrupted(BaseException):
    def __init__(self, signum: int) -> None:
        self.signum = int(signum)
        self.exit_code = exit_code_for_signal(self.signum)
        super().__init__(f"Interrupted by signal {self.signum}")


_monotonic_clock: Callable[[], float] = time.monotonic
current_deadline: ContextVar[float | None] = ContextVar(
    "stealthserp_current_deadline", default=None
)


class DeadlineExceededError(Exception):
    pass


def now_monotonic() -> float:
    return _monotonic_clock()


def check_deadline(deadline: float | None) -> None:
    if deadline is not None and now_monotonic() >= deadline:
        raise DeadlineExceededError()


@dataclass
class AsyncSignalState:
    event: asyncio.Event
    signum: int | None = None

    @property
    def exit_code(self) -> int | None:
        if self.signum is None:
            return None
        return exit_code_for_signal(self.signum)


@contextmanager
def managed_signals(
    on_signal: Callable[[int], None] | None = None,
    *,
    signals: Iterable[int] | None = None,
) -> Generator[None, None, None]:
    target_signals = _resolve_target_signals(signals)
    is_triggered = False

    def handle_signal(signum: int, _frame: FrameType | None) -> None:
        nonlocal is_triggered
        if is_triggered:
            return
        is_triggered = True
        if on_signal is not None:
            on_signal(int(signum))
            return
        raise SignalInterrupted(signum)

    installed: list[tuple[int, Any]] = []
    try:
        for signum in target_signals:
            previous_handler = signal.getsignal(signum)
            signal.signal(signum, handle_signal)
            installed.append((signum, previous_handler))
        yield
    finally:
        _restore_sync_handlers(installed)


@contextmanager
def managed_async_signals(
    on_signal: Callable[[int], None] | None = None,
    *,
    loop: asyncio.AbstractEventLoop | None = None,
    signals: Iterable[int] | None = None,
) -> Generator[AsyncSignalState, None, None]:
    target_loop = loop if loop is not None else asyncio.get_running_loop()
    target_signals = _resolve_target_signals(signals)
    state = AsyncSignalState(event=asyncio.Event())

    def dispatch(signum: int) -> None:
        if state.signum is not None:
            return
        state.signum = int(signum)
        state.event.set()
        if on_signal is not None:
            on_signal(state.signum)

    def sync_fallback(signum: int, _frame: FrameType | None) -> None:
        target_loop.call_soon_threadsafe(dispatch, int(signum))

    installed: list[tuple[int, Any, bool]] = []
    try:
        for signum in target_signals:
            previous_handler = signal.getsignal(signum)
            used_loop_handler = _install_async_handler(
                target_loop,
                signum,
                dispatch,
                sync_fallback,
            )
            installed.append((signum, previous_handler, used_loop_handler))
        yield state
    finally:
        _restore_async_handlers(target_loop, installed)


async def run_with_signal_handling[T](
    coro: Coroutine[Any, Any, T],
    *,
    signals: Iterable[int] | None = None,
) -> T:
    task: asyncio.Task[T] | None = None
    interrupted_signum: int | None = None

    def cancel_on_signal(signum: int) -> None:
        nonlocal interrupted_signum
        if task is not None and not task.done():
            interrupted_signum = signum
            task.cancel()

    try:
        with managed_async_signals(on_signal=cancel_on_signal, signals=signals):
            task = asyncio.create_task(coro)
            try:
                result = await task
            except asyncio.CancelledError:
                if interrupted_signum is not None:
                    raise SignalInterrupted(interrupted_signum) from None
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                raise
    except BaseException:
        if task is None:
            coro.close()
        raise

    if interrupted_signum is not None:
        raise SignalInterrupted(interrupted_signum)
    return result


def _resolve_target_signals(signals: Iterable[int] | None) -> tuple[int, ...]:
    if signals is None:
        return tuple(SIGNAL_EXIT_CODES)
    return tuple(dict.fromkeys(int(signum) for signum in signals))


def _install_async_handler(
    loop: asyncio.AbstractEventLoop,
    signum: int,
    dispatch: Callable[[int], None],
    sync_fallback: Callable[[int, FrameType | None], None],
) -> bool:
    try:
        loop.add_signal_handler(signum, dispatch, signum)
        return True
    except NotImplementedError:
        signal.signal(signum, sync_fallback)
        return False


def _restore_sync_handlers(installed: list[tuple[int, Any]]) -> None:
    for signum, previous_handler in reversed(installed):
        if previous_handler is not None:
            signal.signal(signum, previous_handler)


def _restore_async_handlers(
    loop: asyncio.AbstractEventLoop,
    installed: list[tuple[int, Any, bool]],
) -> None:
    for signum, previous_handler, used_loop_handler in reversed(installed):
        if used_loop_handler:
            loop.remove_signal_handler(signum)
        if previous_handler is not None:
            signal.signal(signum, previous_handler)
