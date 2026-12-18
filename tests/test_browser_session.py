import asyncio
import importlib
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any, cast

import pytest
from playwright._impl._errors import TargetClosedError
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from stealthweb import serve
from stealthweb.browser import camoufox as camoufox_module
from stealthweb.browser import session as session_module
from stealthweb.browser.camoufox import CamoufoxError
from stealthweb.browser.session import (
    BrowserDisconnectedError,
    BrowserLaunchError,
    BrowserSession,
    is_browser_disconnect_error,
)
from stealthweb.browser.xvfb import XvfbProcess


@pytest.fixture(autouse=True, scope="session")
def load_camoucat_utils() -> None:
    importlib.import_module("camoucat.utils")


class FakeProcess:
    def __init__(self, *, pid: int = 9001, returncode: int | None = None) -> None:
        self.pid = pid
        self.returncode = returncode

    def poll(self) -> int | None:
        return self.returncode


class FakeContext:
    def __init__(self, context_id: int) -> None:
        self.context_id = context_id


class FakeBrowser:
    def __init__(
        self,
        *,
        connected: bool = True,
        close_error: Exception | None = None,
    ) -> None:
        self.connected = connected
        self.close_error = close_error
        self.close_calls = 0
        self.context_calls: list[dict[str, Any]] = []
        self._next_context_id = 1

    def is_connected(self) -> bool:
        return self.connected

    async def new_context(self, **kwargs: Any) -> FakeContext:
        self.context_calls.append(kwargs)
        context = FakeContext(self._next_context_id)
        self._next_context_id += 1
        return context

    async def close(self) -> None:
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error
        self.connected = False


class FakeFirefox:
    def __init__(self, launch_impl: Any) -> None:
        self._launch_impl = launch_impl
        self.launch_calls: list[dict[str, Any]] = []

    async def launch(self, **kwargs: Any) -> FakeBrowser:
        self.launch_calls.append(kwargs)
        return await self._launch_impl(kwargs)


class FakePlaywright:
    def __init__(
        self,
        launch_impl: Any,
        *,
        stop_error: Exception | None = None,
    ) -> None:
        self.firefox = FakeFirefox(launch_impl)
        self.stop_error = stop_error
        self.stop_calls = 0

    async def stop(self) -> None:
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error


class FakePlaywrightStarter:
    def __init__(self, playwright_factory: Any) -> None:
        self._playwright_factory = playwright_factory

    async def start(self) -> FakePlaywright:
        return self._playwright_factory()


def _make_xvfb(display_number: int = 88, pid: int = 9001) -> XvfbProcess:
    return XvfbProcess(
        display=f":{display_number}",
        display_number=display_number,
        pid=pid,
        process=cast("subprocess.Popen[bytes]", FakeProcess(pid=pid)),
    )


def test_is_browser_disconnect_error_detects_disconnect_types_and_messages() -> None:
    disconnect_errors: list[BaseException] = [
        TargetClosedError(),
        BrowserDisconnectedError("browser lost"),
        BrokenPipeError("broken pipe"),
        ConnectionResetError("reset by peer"),
        EOFError("driver closed"),
        PlaywrightError("Target page, context or browser has been closed"),
        PlaywrightError("Browser has been closed"),
        PlaywrightError("Connection closed while reading from the driver"),
        RuntimeError("wrapper"),
    ]
    disconnect_errors[-1].__cause__ = TargetClosedError("closed")

    for error in disconnect_errors:
        assert is_browser_disconnect_error(error) is True, f"error: {error!r}"


def test_is_browser_disconnect_error_rejects_timeouts_and_unrelated_errors() -> None:
    non_disconnect_errors: list[BaseException] = [
        TimeoutError("timed out"),
        PlaywrightTimeoutError("Timeout 30000ms exceeded."),
        ValueError("invalid url"),
        RuntimeError("unexpected parser failure"),
    ]

    for error in non_disconnect_errors:
        assert is_browser_disconnect_error(error) is False, f"error: {error!r}"


@pytest.mark.parametrize("driver_fails", [False, True])
async def test_cancelled_shared_session_waits_for_both_startup_tasks(
    monkeypatch: pytest.MonkeyPatch, driver_fails: bool
) -> None:
    driver = FakePlaywright(None)
    server_cancelled = asyncio.Event()
    server_cleaned_up = asyncio.Event()

    async def ensure() -> str:
        try:
            await asyncio.Event().wait()
            return "ws://localhost/test"
        finally:
            server_cancelled.set()
            await asyncio.sleep(0.01)
            server_cleaned_up.set()

    class Starter:
        async def start(self) -> FakePlaywright:
            connecting.cancel()
            await server_cancelled.wait()
            if driver_fails:
                raise PlaywrightError("late failure")
            return driver

    monkeypatch.setattr(serve, "browser_slot", nullcontext)
    monkeypatch.setattr(serve, "ensure_server_async", ensure)
    monkeypatch.setattr(session_module, "async_playwright", Starter)
    client = session_module.SharedBrowserSession()
    connecting = asyncio.create_task(client.ensure_started())
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(connecting, 1)
    finally:
        await client.close()
    assert server_cleaned_up.is_set()
    assert driver.stop_calls == (0 if driver_fails else 1)


async def test_session_start_launches_xvfb_and_browser(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake_xvfb = _make_xvfb(display_number=91, pid=9100)
    fake_browser = FakeBrowser()
    fake_playwright = FakePlaywright(launch_impl=lambda _kw: _async_return(fake_browser))
    xvfb_calls: list[dict[str, Any]] = []
    build_calls: list[dict[str, Any]] = []
    log_path = tmp_path / "xvfb.log"

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: "/opt/camoufox-bin")
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (False, True)
    )

    def fake_start_xvfb(**kwargs: Any) -> XvfbProcess:
        xvfb_calls.append(kwargs)
        return fake_xvfb

    def fake_build_launch_options(**kwargs: Any) -> dict[str, Any]:
        build_calls.append(kwargs)
        return {
            "executable_path": kwargs["executable_path"],
            "headless": kwargs["headless"],
            "env": {"DISPLAY": kwargs["virtual_display"]},
        }

    monkeypatch.setattr(session_module, "start_xvfb", fake_start_xvfb)
    monkeypatch.setattr(session_module, "build_launch_options", fake_build_launch_options)
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(lambda: fake_playwright),
    )

    session = BrowserSession(force_headed=True, xvfb_log_file=log_path)
    await session.start()

    assert session.is_running is True
    assert session.xvfb is fake_xvfb
    assert session.browser is fake_browser
    assert xvfb_calls[0]["log_file"] == log_path
    assert xvfb_calls[0]["stderr_to_devnull"] is False
    assert build_calls == [
        {
            "headless": False,
            "virtual_display": ":91",
            "executable_path": "/opt/camoufox-bin",
        }
    ]
    assert fake_playwright.firefox.launch_calls[0]["headless"] is False
    assert fake_playwright.firefox.launch_calls[0]["env"]["DISPLAY"] == ":91"
    assert fake_playwright.firefox.launch_calls[0]["handle_sigint"] is False
    assert fake_playwright.firefox.launch_calls[0]["handle_sigterm"] is False
    assert fake_playwright.firefox.launch_calls[0]["handle_sighup"] is False


async def test_session_start_excludes_install_time_from_launch_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_browser = FakeBrowser()
    fake_playwright = FakePlaywright(launch_impl=lambda _kw: _async_return(fake_browser))

    def slow_install() -> str | None:
        time.sleep(0.12)
        return None

    monkeypatch.setattr(camoufox_module, "ensure_camoufox_installed", slow_install)
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (True, False)
    )
    monkeypatch.setattr(
        session_module,
        "build_launch_options",
        lambda **_kwargs: {"headless": True, "env": {}},
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(lambda: fake_playwright),
    )

    session = BrowserSession(launch_timeout_sec=0.08)
    await session.start()

    assert session.is_running is True
    assert session.xvfb is None
    assert fake_playwright.firefox.launch_calls[0]["headless"] is True
    assert "DISPLAY" not in fake_playwright.firefox.launch_calls[0]["env"]


async def test_session_start_times_out_and_cleans_up_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_xvfb = _make_xvfb(display_number=92, pid=9200)
    stopped_xvfbs: list[XvfbProcess] = []

    async def hanging_launch(_kwargs: dict[str, Any]) -> FakeBrowser:
        await asyncio.sleep(10)
        return FakeBrowser()

    fake_playwright = FakePlaywright(launch_impl=hanging_launch)

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (False, True)
    )
    monkeypatch.setattr(session_module, "start_xvfb", lambda **_kwargs: fake_xvfb)
    monkeypatch.setattr(
        session_module,
        "stop_xvfb",
        lambda xvfb: (stopped_xvfbs.append(xvfb), True)[1],
    )
    monkeypatch.setattr(
        session_module,
        "build_launch_options",
        lambda **_kwargs: {"headless": False, "env": {}},
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(lambda: fake_playwright),
    )

    session = BrowserSession(launch_timeout_sec=0.05)

    with pytest.raises(BrowserLaunchError, match="timed out"):
        await session.start()

    assert session.is_running is False
    assert session.browser is None
    assert session.xvfb is None
    assert fake_playwright.stop_calls == 1
    assert stopped_xvfbs == [fake_xvfb]


async def test_session_start_cleans_up_on_browser_launch_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_xvfb = _make_xvfb(display_number=93, pid=9300)
    stopped_xvfbs: list[XvfbProcess] = []

    async def failing_launch(_kwargs: dict[str, Any]) -> FakeBrowser:
        raise RuntimeError("firefox crashed on launch")

    fake_playwright = FakePlaywright(
        launch_impl=failing_launch, stop_error=RuntimeError("driver stuck")
    )

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (False, True)
    )
    monkeypatch.setattr(session_module, "start_xvfb", lambda **_kwargs: fake_xvfb)
    monkeypatch.setattr(
        session_module,
        "stop_xvfb",
        lambda xvfb: (stopped_xvfbs.append(xvfb), True)[1],
    )
    monkeypatch.setattr(
        session_module,
        "build_launch_options",
        lambda **_kwargs: {"headless": False, "env": {}},
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(lambda: fake_playwright),
    )

    session = BrowserSession()

    with pytest.raises(BrowserLaunchError, match="firefox crashed on launch"):
        await session.start()

    assert session.is_running is False
    assert fake_playwright.stop_calls == 1
    assert stopped_xvfbs == [fake_xvfb]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Warning: Failed to stop Playwright: driver stuck" in captured.err


async def test_session_start_reraises_cancelled_error_after_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_xvfb = _make_xvfb(display_number=94, pid=9400)
    stopped_xvfbs: list[XvfbProcess] = []
    launch_started = asyncio.Event()

    async def waiting_launch(_kwargs: dict[str, Any]) -> FakeBrowser:
        launch_started.set()
        await asyncio.sleep(10)
        return FakeBrowser()

    fake_playwright = FakePlaywright(launch_impl=waiting_launch)

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (False, True)
    )
    monkeypatch.setattr(session_module, "start_xvfb", lambda **_kwargs: fake_xvfb)
    monkeypatch.setattr(
        session_module,
        "stop_xvfb",
        lambda xvfb: (stopped_xvfbs.append(xvfb), True)[1],
    )
    monkeypatch.setattr(
        session_module,
        "build_launch_options",
        lambda **_kwargs: {"headless": False, "env": {}},
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(lambda: fake_playwright),
    )

    session = BrowserSession()
    task = asyncio.create_task(session.start())
    await launch_started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert fake_playwright.stop_calls == 1
    assert stopped_xvfbs == [fake_xvfb]


async def test_session_start_raises_browser_launch_error_when_install_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_install() -> str | None:
        raise CamoufoxError("missing configured binary")

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", fail_install)

    session = BrowserSession()

    with pytest.raises(BrowserLaunchError, match="missing configured binary"):
        await session.start()

    assert session.is_running is False


async def test_session_new_context_starts_lazily_and_restarts_after_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_browser = FakeBrowser()
    second_browser = FakeBrowser()
    browsers = iter([first_browser, second_browser])
    playwrights: list[FakePlaywright] = []

    def make_playwright() -> FakePlaywright:
        pw = FakePlaywright(launch_impl=lambda _kw: _async_return(next(browsers)))
        playwrights.append(pw)
        return pw

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (True, False)
    )
    monkeypatch.setattr(
        session_module,
        "build_launch_options",
        lambda **_kwargs: {"headless": True, "env": {}},
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(make_playwright),
    )

    session = BrowserSession()
    assert session.is_running is False

    first_context = await session.new_context()
    assert isinstance(first_context, FakeContext)
    assert session.browser is first_browser
    assert len(playwrights) == 1

    first_browser.connected = False
    assert session.is_running is False

    second_context = await session.new_context()
    assert isinstance(second_context, FakeContext)
    assert session.browser is second_browser
    assert first_browser.close_calls == 1
    assert playwrights[0].stop_calls == 1
    assert len(playwrights) == 2


async def test_session_close_collects_warnings_from_all_cleanup_steps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_xvfb = _make_xvfb(display_number=95, pid=9500)
    fake_browser = FakeBrowser(close_error=RuntimeError("browser close failed"))
    fake_playwright = FakePlaywright(
        launch_impl=lambda _kw: _async_return(fake_browser),
        stop_error=RuntimeError("playwright stop failed"),
    )

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (False, True)
    )
    monkeypatch.setattr(session_module, "start_xvfb", lambda **_kwargs: fake_xvfb)
    monkeypatch.setattr(session_module, "stop_xvfb", lambda _xvfb: False)
    monkeypatch.setattr(
        session_module,
        "build_launch_options",
        lambda **_kwargs: {"headless": False, "env": {}},
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(lambda: fake_playwright),
    )

    session = BrowserSession()
    await session.start()

    warnings = await session.close()

    assert len(warnings) == 3
    assert "browser close failed" in warnings[0]
    assert "playwright stop failed" in warnings[1]
    assert ":95" in warnings[2]
    assert session.browser is None
    assert session.xvfb is None
    assert await session.close() == []


async def test_session_context_manager_writes_close_warnings_to_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_xvfb = _make_xvfb(display_number=96, pid=9600)
    fake_browser = FakeBrowser()
    fake_playwright = FakePlaywright(launch_impl=lambda _kw: _async_return(fake_browser))

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (False, True)
    )
    monkeypatch.setattr(session_module, "start_xvfb", lambda **_kwargs: fake_xvfb)
    monkeypatch.setattr(session_module, "stop_xvfb", lambda _xvfb: False)
    monkeypatch.setattr(
        session_module,
        "build_launch_options",
        lambda **_kwargs: {"headless": False, "env": {}},
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(lambda: fake_playwright),
    )

    async with BrowserSession() as session:
        assert session.is_running is False
        await session.start()
        assert session.is_running is True

    captured = capsys.readouterr()
    assert captured.out == ""
    assert ":96" in captured.err
    assert session.is_running is False


async def test_session_start_cleans_up_xvfb_when_build_launch_options_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_xvfb = _make_xvfb(display_number=97, pid=9700)
    stopped_xvfbs: list[XvfbProcess] = []

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (False, True)
    )
    monkeypatch.setattr(session_module, "start_xvfb", lambda **_kwargs: fake_xvfb)
    monkeypatch.setattr(
        session_module,
        "stop_xvfb",
        lambda xvfb: (stopped_xvfbs.append(xvfb), True)[1],
    )

    def fail_build(**_kwargs: Any) -> dict[str, Any]:
        raise CamoufoxError("bad launch options")

    monkeypatch.setattr(session_module, "build_launch_options", fail_build)

    session = BrowserSession()

    with pytest.raises(BrowserLaunchError, match="bad launch options"):
        await session.start()

    assert session.xvfb is None
    assert stopped_xvfbs == [fake_xvfb]


async def test_session_ensure_started_is_noop_when_running_and_restart_replaces_browser(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first_browser = FakeBrowser(close_error=RuntimeError("browser stuck"))
    second_browser = FakeBrowser()
    browsers = iter([first_browser, second_browser])
    launch_count = 0

    def make_playwright() -> FakePlaywright:
        nonlocal launch_count
        launch_count += 1
        return FakePlaywright(launch_impl=lambda _kw: _async_return(next(browsers)))

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (True, False)
    )
    monkeypatch.setattr(
        session_module,
        "build_launch_options",
        lambda **_kwargs: {"headless": True, "env": {}},
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(make_playwright),
    )

    session = BrowserSession()
    await session.start()
    await session.ensure_started()
    assert launch_count == 1
    assert session.browser is first_browser

    await session.restart()
    assert launch_count == 2
    assert first_browser.close_calls == 1
    assert session.browser is second_browser
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Warning: Failed to close browser: browser stuck" in captured.err


async def test_cancelled_close_finishes_all_steps_before_propagating_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    closing = asyncio.Event()
    release = asyncio.Event()
    stopped: list[XvfbProcess] = []
    xvfb = _make_xvfb()
    browser = FakeBrowser()
    playwright = FakePlaywright(lambda _: _async_return(browser))

    async def close_browser() -> None:
        closing.set()
        await release.wait()
        browser.connected = False

    def stop_display(display: XvfbProcess) -> bool:
        stopped.append(display)
        return False

    monkeypatch.setattr(browser, "close", close_browser)
    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(session_module, "resolve_display_mode", lambda **kw: (False, True))
    monkeypatch.setattr(session_module, "start_xvfb", lambda **kw: xvfb)
    monkeypatch.setattr(session_module, "stop_xvfb", stop_display)
    monkeypatch.setattr(session_module, "build_launch_options", lambda **kw: {})
    monkeypatch.setattr(
        session_module, "async_playwright", lambda: FakePlaywrightStarter(lambda: playwright)
    )

    session = BrowserSession()
    await session.start()
    task = asyncio.create_task(session.close())
    await closing.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    task.cancel()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert not browser.connected
    assert playwright.stop_calls == 1
    assert stopped == [xvfb]
    assert await session.close() == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Warning: Failed to stop Xvfb" in captured.err


async def test_cancelling_while_xvfb_starts_stops_late_process_and_warns(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    xvfb = _make_xvfb()

    def start_display(**kwargs: Any) -> XvfbProcess:
        loop.call_soon_threadsafe(started.set)
        assert release.wait(timeout=3)
        return xvfb

    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(session_module, "resolve_display_mode", lambda **kw: (False, True))
    monkeypatch.setattr(session_module, "start_xvfb", start_display)
    monkeypatch.setattr(session_module, "stop_xvfb", lambda display: False)
    monkeypatch.setattr(
        session_module, "build_launch_options", lambda **kw: pytest.fail("cancelled")
    )
    session = BrowserSession()
    task = asyncio.create_task(session.start())
    await started.wait()
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Warning: Failed to stop Xvfb" in captured.err
    assert session.xvfb is None


async def _async_return(value: Any) -> Any:
    return value


async def test_session_start_adds_setup_hint_when_shared_libraries_are_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_launch(_kwargs: dict[str, Any]) -> FakeBrowser:
        raise PlaywrightError(
            "Failed to launch: error while loading shared libraries: libgtk-3.so.0:"
            " cannot open shared object file"
        )

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(session_module, "prepare_camoufox_launch", lambda: None)
    monkeypatch.setattr(
        session_module, "resolve_display_mode", lambda *, force_headed: (True, False)
    )
    monkeypatch.setattr(
        session_module, "build_launch_options", lambda **_kwargs: {"headless": True, "env": {}}
    )
    monkeypatch.setattr(
        session_module,
        "async_playwright",
        lambda: FakePlaywrightStarter(lambda: FakePlaywright(launch_impl=failing_launch)),
    )

    with pytest.raises(BrowserLaunchError, match=r"libgtk-3\.so\.0") as exc_info:
        await BrowserSession().start()

    assert str(exc_info.value).endswith(
        " Run 'stealthweb setup' to install the missing shared libraries."
    )
