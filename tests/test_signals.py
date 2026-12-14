import asyncio
import os
import signal
from typing import Any

import pytest

from stealthserp import signals
from stealthserp.signals import (
    SIGNAL_EXIT_CODES,
    SignalInterrupted,
    exit_code_for_signal,
    managed_async_signals,
    managed_signals,
    run_with_signal_handling,
)

POSIX_SIGNALS: list[tuple[int, int]] = [
    (int(signal.SIGINT), 130),
    (int(signal.SIGTERM), 143),
]
if hasattr(signal, "SIGHUP"):
    POSIX_SIGNALS.append((int(signal.SIGHUP), 129))


def test_signal_exit_codes_contains_expected_platform_signals() -> None:
    expected = dict(POSIX_SIGNALS)

    assert SIGNAL_EXIT_CODES == expected


def test_build_signal_exit_codes_omits_sighup_when_unavailable() -> None:
    codes = signals._build_signal_exit_codes(sigint=2, sigterm=15, sighup=None)

    assert codes == {2: 130, 15: 143}


@pytest.mark.parametrize(("signum", "expected_exit_code"), POSIX_SIGNALS)
def test_exit_code_for_known_signal_returns_spec_code(
    signum: int,
    expected_exit_code: int,
) -> None:
    assert exit_code_for_signal(signum) == expected_exit_code, f"signum={signum}"


def test_exit_code_for_unknown_signal_uses_posix_offset() -> None:
    assert exit_code_for_signal(9) == 137


def test_signal_interrupted_inherits_from_base_exception_only() -> None:
    error = SignalInterrupted(signal.SIGTERM)

    assert isinstance(error, BaseException)
    assert not isinstance(error, Exception)
    assert error.signum == int(signal.SIGTERM)
    assert error.exit_code == 143


@pytest.mark.parametrize(("signum", "expected_exit_code"), POSIX_SIGNALS)
def test_managed_signals_raises_signal_interrupted_and_restores_handler(
    signum: int,
    expected_exit_code: int,
) -> None:
    original_handler = signal.getsignal(signum)
    cleanup_ran = False

    with pytest.raises(SignalInterrupted) as exc_info, managed_signals(signals=(signum,)):
        try:
            os.kill(os.getpid(), signum)
        finally:
            cleanup_ran = True

    assert exc_info.value.signum == signum
    assert exc_info.value.exit_code == expected_exit_code
    assert cleanup_ran
    assert signal.getsignal(signum) == original_handler


def test_managed_signals_ignores_second_signal_during_finally_cleanup() -> None:
    original_int = signal.getsignal(signal.SIGINT)
    original_term = signal.getsignal(signal.SIGTERM)
    cleanup_completed = False

    with (
        pytest.raises(SignalInterrupted) as exc_info,
        managed_signals(signals=(signal.SIGINT, signal.SIGTERM)),
    ):
        try:
            os.kill(os.getpid(), signal.SIGINT)
        finally:
            os.kill(os.getpid(), signal.SIGTERM)
            cleanup_completed = True

    assert exc_info.value.signum == int(signal.SIGINT)
    assert exc_info.value.exit_code == 130
    assert cleanup_completed
    assert signal.getsignal(signal.SIGINT) == original_int
    assert signal.getsignal(signal.SIGTERM) == original_term


def test_managed_signals_invokes_custom_callback_once_and_restores_handlers() -> None:
    original_term = signal.getsignal(signal.SIGTERM)
    received: list[int] = []

    with managed_signals(on_signal=received.append, signals=(signal.SIGTERM,)):
        os.kill(os.getpid(), signal.SIGTERM)
        os.kill(os.getpid(), signal.SIGTERM)

    assert received == [int(signal.SIGTERM)]
    assert signal.getsignal(signal.SIGTERM) == original_term


def test_managed_signals_restores_earlier_handlers_when_registration_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_int = signal.getsignal(signal.SIGINT)
    real_signal = signal.signal

    def fail_on_sigterm(signum: int, handler: Any) -> Any:
        if signum == int(signal.SIGTERM):
            raise ValueError("cannot install SIGTERM")
        return real_signal(signum, handler)

    monkeypatch.setattr(signal, "signal", fail_on_sigterm)

    with (
        pytest.raises(ValueError, match="cannot install SIGTERM"),
        managed_signals(signals=(signal.SIGINT, signal.SIGTERM)),
    ):
        pass

    assert signal.getsignal(signal.SIGINT) == original_int


async def test_managed_async_signals_sets_state_and_restores_previous_handlers() -> None:
    original_int = signal.getsignal(signal.SIGINT)
    original_term = signal.getsignal(signal.SIGTERM)
    received: list[int] = []

    with managed_async_signals(
        on_signal=received.append,
        signals=(signal.SIGINT, signal.SIGTERM),
    ) as state:
        assert state.signum is None
        assert state.exit_code is None

        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(state.event.wait(), timeout=2.0)
        os.kill(os.getpid(), signal.SIGINT)
        await asyncio.sleep(0)

        assert state.signum == int(signal.SIGTERM)
        assert state.exit_code == 143
        assert received == [int(signal.SIGTERM)]

    assert signal.getsignal(signal.SIGINT) == original_int
    assert signal.getsignal(signal.SIGTERM) == original_term


async def test_managed_async_signals_falls_back_when_add_signal_handler_not_implemented(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    original_term = signal.getsignal(signal.SIGTERM)

    def raise_not_implemented(*_args: object, **_kwargs: object) -> None:
        raise NotImplementedError

    monkeypatch.setattr(loop, "add_signal_handler", raise_not_implemented)

    with managed_async_signals(signals=(signal.SIGTERM,)) as state:
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(state.event.wait(), timeout=2.0)

        assert state.signum == int(signal.SIGTERM)
        assert state.exit_code == 143

    assert signal.getsignal(signal.SIGTERM) == original_term


async def test_run_with_signal_handling_returns_value_on_normal_completion() -> None:
    original_term = signal.getsignal(signal.SIGTERM)

    async def compute() -> str:
        await asyncio.sleep(0)
        return "done"

    result = await run_with_signal_handling(compute(), signals=(signal.SIGTERM,))

    assert result == "done"
    assert signal.getsignal(signal.SIGTERM) == original_term


@pytest.mark.parametrize(("signum", "expected_exit_code"), POSIX_SIGNALS)
async def test_run_with_signal_handling_runs_async_cleanup_before_raising(
    signum: int,
    expected_exit_code: int,
) -> None:
    original_handler = signal.getsignal(signum)
    events: list[str] = []
    started = asyncio.Event()

    async def work() -> None:
        started.set()
        try:
            await asyncio.Future()
        finally:
            events.append("cleanup_start")
            await asyncio.sleep(0)
            events.append("cleanup_done")

    async def send_signal() -> None:
        await started.wait()
        os.kill(os.getpid(), signum)

    sender = asyncio.create_task(send_signal())
    with pytest.raises(SignalInterrupted) as exc_info:
        await run_with_signal_handling(work(), signals=(signum,))
    await sender

    assert exc_info.value.signum == signum
    assert exc_info.value.exit_code == expected_exit_code
    assert events == ["cleanup_start", "cleanup_done"]
    assert signal.getsignal(signum) == original_handler


async def test_run_with_signal_handling_keeps_first_signal_when_second_arrives_during_cleanup() -> (
    None
):
    original_int = signal.getsignal(signal.SIGINT)
    original_term = signal.getsignal(signal.SIGTERM)
    started = asyncio.Event()
    cleanup_finished = False

    async def work() -> None:
        nonlocal cleanup_finished
        started.set()
        try:
            await asyncio.Future()
        finally:
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(0)
            cleanup_finished = True

    async def send_first_signal() -> None:
        await started.wait()
        os.kill(os.getpid(), signal.SIGINT)

    sender = asyncio.create_task(send_first_signal())
    with pytest.raises(SignalInterrupted) as exc_info:
        await run_with_signal_handling(work(), signals=(signal.SIGINT, signal.SIGTERM))
    await sender

    assert exc_info.value.signum == int(signal.SIGINT)
    assert exc_info.value.exit_code == 130
    assert cleanup_finished
    assert signal.getsignal(signal.SIGINT) == original_int
    assert signal.getsignal(signal.SIGTERM) == original_term


async def test_run_with_signal_handling_raises_even_if_coroutine_suppresses_cancellation() -> None:
    started = asyncio.Event()

    async def swallow_cancel() -> str:
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            return "swallowed"
        return "unreachable"

    async def send_signal() -> None:
        await started.wait()
        os.kill(os.getpid(), signal.SIGTERM)

    sender = asyncio.create_task(send_signal())
    with pytest.raises(SignalInterrupted) as exc_info:
        await run_with_signal_handling(swallow_cancel(), signals=(signal.SIGTERM,))
    await sender

    assert exc_info.value.exit_code == 143


async def test_run_with_signal_handling_propagates_regular_exception_and_restores_handlers() -> (
    None
):
    original_term = signal.getsignal(signal.SIGTERM)

    async def fail() -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await run_with_signal_handling(fail(), signals=(signal.SIGTERM,))

    assert signal.getsignal(signal.SIGTERM) == original_term


async def test_run_with_signal_handling_propagates_external_cancellation_after_cleanup() -> None:
    started = asyncio.Event()
    cleanup_ran = False

    async def work() -> None:
        nonlocal cleanup_ran
        started.set()
        try:
            await asyncio.Future()
        finally:
            cleanup_ran = True

    runner = asyncio.create_task(run_with_signal_handling(work(), signals=(signal.SIGTERM,)))
    await started.wait()
    runner.cancel()

    with pytest.raises(asyncio.CancelledError):
        await runner

    assert cleanup_ran


def test_check_deadline_does_nothing_without_a_deadline() -> None:
    signals.check_deadline(None)


@pytest.mark.parametrize(("now", "deadline"), [(99.9, 100.0), (100.0, 100.0), (100.1, 100.0)])
def test_check_deadline_raises_only_when_the_deadline_has_been_reached(
    monkeypatch: pytest.MonkeyPatch, now: float, deadline: float
) -> None:
    monkeypatch.setattr(signals, "_monotonic_clock", lambda: now)

    if now < deadline:
        signals.check_deadline(deadline)
    else:
        with pytest.raises(signals.DeadlineExceededError):
            signals.check_deadline(deadline)


def test_current_deadline_defaults_to_none() -> None:
    assert signals.current_deadline.get() is None
