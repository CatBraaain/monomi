from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import Coroutine, Generator
from contextlib import AsyncExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, Literal, Self

from stealthweb.browser.camoufox import (
    BROWSER_LAUNCH_TIMEOUT_SEC,
    add_setup_hint,
    build_launch_options,
    prepare_camoufox_launch,
    resolve_display_mode,
)
from stealthweb.browser.xvfb import XvfbProcess, start_xvfb, stop_xvfb

if TYPE_CHECKING:
    from playwright.async_api import (
        Browser,
        BrowserContext,
        Playwright,
        PlaywrightContextManager,
        StorageStateCookie,
    )

    PAGE_OPERATION_ERRORS: tuple[type[Exception], ...]

_XVFB_STARTUP_TIMEOUT_SEC = 10.0
_BROWSER_CONNECT_TIMEOUT_SEC = 60.0
_BROWSER_CLOSE_TIMEOUT_SEC = 35.0
_CONTEXT_CLOSE_TIMEOUT_SEC = 5.0
_PLAYWRIGHT_STOP_TIMEOUT_SEC = 10.0
_MIN_LAUNCH_TIMEOUT_SEC = 0.001
_MS_PER_SEC = 1000.0
_CLEANUP_ERRORS = (Exception, asyncio.CancelledError)
_browser_secrets: ContextVar[tuple[str, ...]] = ContextVar("browser_secrets", default=())

_DISCONNECT_ERROR_PHRASES = (
    "target page, context or browser has been closed",
    "browser has been closed",
    "browser closed",
    "browser disconnected",
    "browser crashed",
    "target closed",
    "target crashed",
    "page crashed",
    "connection closed",
    "pipe closed",
    "broken pipe",
    "epipe",
    "econnreset",
)


class BrowserLaunchError(Exception):
    pass


class BrowserConnectionError(Exception):
    pass


class BrowserDisconnectedError(Exception):
    pass


if not TYPE_CHECKING:

    def __getattr__(name: str) -> tuple[type[Exception], ...]:
        if name != "PAGE_OPERATION_ERRORS":
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        return _page_operation_errors()


def _page_operation_errors() -> tuple[type[Exception], ...]:
    from playwright._impl._errors import TargetClosedError
    from playwright.async_api import Error as PlaywrightError

    return (
        PlaywrightError,
        TargetClosedError,
        BrowserDisconnectedError,
        TimeoutError,
        OSError,
        EOFError,
        RuntimeError,
        ValueError,
        asyncio.InvalidStateError,
    )


@contextmanager
def without_playwright_debug() -> Generator[None, None, None]:
    saved = {}
    for key in ("DEBUGP", "DEBUG", "DEBUG_FILE"):
        if key in os.environ:
            saved[key] = os.environ.pop(key)
    try:
        yield
    finally:
        os.environ.update(saved)


def async_playwright() -> PlaywrightContextManager:
    from playwright.async_api import async_playwright as create_playwright

    return create_playwright()


def is_browser_disconnect_error(exc: BaseException) -> bool:
    visited: set[int] = set()
    current: BaseException | None = exc

    while current is not None and id(current) not in visited:
        visited.add(id(current))
        if _matches_disconnect_error(current):
            return True
        current = current.__cause__ if current.__cause__ is not None else current.__context__

    return False


class BrowserSession:
    def __init__(
        self,
        *,
        force_headed: bool = False,
        xvfb_log_file: Path | None = None,
        launch_timeout_sec: float = BROWSER_LAUNCH_TIMEOUT_SEC,
    ) -> None:
        self._force_headed = force_headed
        self._xvfb_log_file = xvfb_log_file
        self._launch_timeout_sec = launch_timeout_sec
        self._xvfb: XvfbProcess | None = None
        self._runtime = BrowserRuntime()

    @property
    def is_running(self) -> bool:
        if self.browser is None or not self.browser.is_connected():
            return False
        return self._xvfb is None or self._xvfb.process.poll() is None

    @property
    def xvfb(self) -> XvfbProcess | None:
        return self._xvfb

    @property
    def browser(self) -> Browser | None:
        return self._runtime.browser

    async def start(self) -> None:
        if self.is_running:
            return
        if self._has_resources():
            _warn_cleanup(await self.close())

        try:
            executable_path = await asyncio.to_thread(prepare_camoufox_launch)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise BrowserLaunchError(f"Failed to prepare Camoucat installation: {exc}") from exc

        try:
            await asyncio.wait_for(
                self._launch_browser(executable_path),
                timeout=self._launch_timeout_sec,
            )
        except (asyncio.CancelledError, Exception) as exc:
            _warn_cleanup(await self.close())
            if isinstance(exc, (asyncio.CancelledError, BrowserLaunchError)):
                raise
            if isinstance(exc, TimeoutError):
                raise BrowserLaunchError(
                    f"Browser launch timed out after {self._launch_timeout_sec:g}s"
                ) from exc
            raise BrowserLaunchError(add_setup_hint(f"Failed to launch browser: {exc}")) from exc

    async def ensure_started(self) -> None:
        if self.is_running:
            return
        if self._has_resources():
            await self.restart()
            return
        await self.start()

    async def restart(self) -> None:
        _warn_cleanup(await self.close())
        await self.start()

    async def new_context(self) -> BrowserContext:
        await self.ensure_started()
        if self.browser is None:
            raise BrowserLaunchError("Browser session failed to start")
        return await self.browser.new_context()

    async def close(self) -> list[str]:
        warnings, cancelled = await finish_before_cancelling(self._close_resources())
        if cancelled is not None:
            _warn_cleanup(warnings)
            raise cancelled
        return warnings

    async def _close_resources(self) -> list[str]:
        runtime = self._runtime
        xvfb = self._xvfb
        self._runtime = BrowserRuntime()
        self._xvfb = None

        warnings = await runtime.close()

        if xvfb is not None:
            xvfb_warning = await _stop_xvfb_async(xvfb)
            if xvfb_warning is not None:
                warnings.append(xvfb_warning)

        return warnings

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        _warn_cleanup(await self.close())

    def _has_resources(self) -> bool:
        return (
            self.browser is not None
            or self._runtime.playwright is not None
            or self._xvfb is not None
        )

    async def _launch_browser(self, executable_path: str | None) -> None:
        deadline = time.monotonic() + self._launch_timeout_sec
        headless, use_xvfb = resolve_display_mode(force_headed=self._force_headed)

        virtual_display: str | None = None
        if use_xvfb:
            xvfb_timeout_sec = min(_XVFB_STARTUP_TIMEOUT_SEC, self._launch_timeout_sec)
            starting = asyncio.to_thread(
                start_xvfb,
                log_file=self._xvfb_log_file,
                stderr_to_devnull=self._xvfb_log_file is None,
                startup_timeout_sec=xvfb_timeout_sec,
            )
            self._xvfb, cancelled = await finish_before_cancelling(starting)
            if cancelled is not None:
                raise cancelled
            virtual_display = self._xvfb.display

        await self._runtime.launch(
            headless=headless,
            virtual_display=virtual_display,
            executable_path=executable_path,
            deadline=deadline,
            register_browser="before_defaults",
        )


class SharedBrowserSession:
    def __init__(self) -> None:
        self._slot = AsyncExitStack()
        self._runtime: BrowserRuntime | None = None

    @property
    def browser(self) -> Browser | None:
        return self._runtime.browser if self._runtime is not None else None

    async def ensure_started(self) -> None:
        if self._runtime is not None:
            browser = self.browser
            if browser is None or not browser.is_connected():
                await self.restart()
            return

        from stealthweb.serve import browser_slot

        try:
            await self._slot.enter_async_context(browser_slot())
            await self._connect()
        except (OSError, BrowserConnectionError) as exc:
            raise BrowserLaunchError(f"Failed to access shared browser: {exc}") from exc

    async def restart(self) -> None:
        warnings, cancelled = await finish_before_cancelling(self._disconnect())
        _warn_cleanup(warnings)
        if cancelled is not None:
            raise cancelled
        await self._connect()

    async def new_context(self) -> BrowserContext:
        await self.ensure_started()
        if self._runtime is None or self._runtime.browser is None:
            raise BrowserDisconnectedError("Shared browser disconnected")
        return await self._runtime.browser.new_context()

    async def close(self) -> list[str]:
        try:
            return await self._disconnect()
        finally:
            await self._slot.aclose()

    async def _disconnect(self) -> list[str]:
        runtime, self._runtime = self._runtime, None
        if runtime is None:
            return []
        return await runtime.close(disconnect_warnings="suppress")

    async def _connect(self) -> None:
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError

        from stealthweb.serve import ensure_server_async

        async def prepare_server() -> tuple[str, float]:
            endpoint = await ensure_server_async()
            deadline = asyncio.get_running_loop().time() + _BROWSER_CONNECT_TIMEOUT_SEC
            return endpoint, deadline

        self._runtime = BrowserRuntime()
        endpoint = None
        try:
            async with asyncio.TaskGroup() as group:
                server = group.create_task(prepare_server())
                driver = group.create_task(self._runtime.start_client_driver())

            endpoint, deadline = server.result()
            async with asyncio.timeout_at(deadline):
                self._runtime.browser = await driver.result().firefox.connect(endpoint)
            if not self._runtime.browser.is_connected():
                raise BrowserDisconnectedError("Shared browser disconnected during connection")
        except Exception as exc:
            if isinstance(exc, ExceptionGroup):
                exc = exc.exceptions[0]
            if isinstance(exc, (TimeoutError, PlaywrightTimeoutError)):
                raise BrowserConnectionError("timeout") from exc
            message = _single_line(str(exc))
            if endpoint:
                message = message.replace(endpoint, "<server>")
            raise BrowserConnectionError(f"error: {message}") from exc


type BrowserClient = BrowserSession | SharedBrowserSession


@dataclass
class BrowserRuntime:
    browser: Browser | None = None
    playwright: Playwright | None = None

    async def start_client_driver(self) -> Playwright:
        starting = asyncio.wait_for(async_playwright().start(), _BROWSER_CONNECT_TIMEOUT_SEC)
        playwright, cancelled = await finish_before_cancelling(starting)
        self.playwright = playwright
        if cancelled is not None:
            raise cancelled
        return playwright

    async def launch(
        self,
        *,
        headless: bool,
        virtual_display: str | None,
        executable_path: str | None,
        deadline: float,
        register_browser: Literal["before_defaults", "after_defaults"],
    ) -> None:
        from camoucat import utils as camoucat_utils

        launch_opts = await asyncio.to_thread(
            build_launch_options,
            headless=headless,
            virtual_display=virtual_display,
            executable_path=executable_path,
        )

        self.playwright = await async_playwright().start()

        remaining_sec = max(_MIN_LAUNCH_TIMEOUT_SEC, deadline - time.monotonic())
        launch_kwargs: dict[str, Any] = {
            **launch_opts,
            "handle_sigint": False,
            "handle_sigterm": False,
            "handle_sighup": False,
            "timeout": remaining_sec * _MS_PER_SEC,
        }
        browser = await self.playwright.firefox.launch(**launch_kwargs)
        if register_browser == "before_defaults":
            self.browser = browser
        # Avoid Juggler viewport deadlock on 2nd page (https://github.com/daijro/camoufox/issues/666).
        camoucat_utils.attach_context_defaults(
            browser, camoucat_utils.spoofs_window_dimensions(launch_opts), launch_proxy=False
        )
        if register_browser == "after_defaults":
            self.browser = browser

    async def close(
        self,
        *,
        cleanup_errors: tuple[type[BaseException], ...] = _CLEANUP_ERRORS,
        disconnect_warnings: Literal["report", "suppress"] = "report",
    ) -> list[str]:
        warnings: list[str] = []
        if self.browser is not None:
            suppress_disconnects = disconnect_warnings == "suppress"
            was_disconnected = suppress_disconnects and not self.browser.is_connected()
            try:
                await asyncio.wait_for(self.browser.close(), timeout=_BROWSER_CLOSE_TIMEOUT_SEC)
            except TimeoutError:
                warnings.append(
                    f"Failed to close browser: timed out after {_BROWSER_CLOSE_TIMEOUT_SEC:g}s"
                )
            except cleanup_errors as exc:
                ignore_disconnect = suppress_disconnects and (
                    was_disconnected or is_browser_disconnect_error(exc)
                )
                if not ignore_disconnect:
                    warnings.append(f"Failed to close browser: {_single_line(str(exc))}")

        if self.playwright is not None:
            try:
                await asyncio.wait_for(self.playwright.stop(), timeout=_PLAYWRIGHT_STOP_TIMEOUT_SEC)
            except TimeoutError:
                warnings.append(
                    f"Failed to stop Playwright: timed out after {_PLAYWRIGHT_STOP_TIMEOUT_SEC:g}s"
                )
            except cleanup_errors as exc:
                warnings.append(f"Failed to stop Playwright: {_single_line(str(exc))}")

        return warnings


async def close_context_safely(context: BrowserContext) -> None:
    try:
        _, cancelled = await finish_before_cancelling(
            asyncio.wait_for(context.close(), timeout=_CONTEXT_CLOSE_TIMEOUT_SEC)
        )
        if cancelled is not None:
            raise cancelled
    except _page_operation_errors() as exc:
        if not is_browser_disconnect_error(exc):
            _warn_cleanup([f"failed to close browser context: {_single_line(str(exc))}"])


async def finish_before_cancelling[T](
    work: Coroutine[Any, Any, T],
) -> tuple[T, asyncio.CancelledError | None]:
    task = asyncio.create_task(work)
    cancelled = None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None and not task.cancelled() and task.exception() is not None:
        raise cancelled from task.exception()
    return task.result(), cancelled


def _warn_cleanup(warnings: list[str]) -> None:
    for warning in warnings:
        print(f"Warning: {warning}", file=sys.stderr)


def _matches_disconnect_error(exc: BaseException) -> bool:
    from playwright._impl._errors import TargetClosedError
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    if isinstance(exc, BrowserDisconnectedError):
        return True
    if isinstance(exc, TargetClosedError) or type(exc).__name__ == "TargetClosedError":
        return True
    if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, EOFError)):
        return True
    if isinstance(exc, (TimeoutError, PlaywrightTimeoutError)):
        return False

    lowered_message = str(exc).lower()
    return any(phrase in lowered_message for phrase in _DISCONNECT_ERROR_PHRASES)


async def _stop_xvfb_async(xvfb: XvfbProcess) -> str | None:
    try:
        stopped = await asyncio.to_thread(stop_xvfb, xvfb)
    except _CLEANUP_ERRORS as exc:
        return (
            f"Failed to stop Xvfb on display {xvfb.display} (pid {xvfb.pid}): "
            f"{_single_line(str(exc))}"
        )
    if not stopped:
        return (
            f"Failed to stop Xvfb on display {xvfb.display} (pid {xvfb.pid}): process did not exit"
        )
    return None


@contextmanager
def protect_cookie_values(cookies: list[StorageStateCookie] | None) -> Generator[None, None, None]:
    values = {cookie["value"] for cookie in cookies or () if cookie["value"]}
    token = _browser_secrets.set(tuple(sorted(values, key=len, reverse=True)))
    try:
        yield
    finally:
        _browser_secrets.reset(token)


def redact_browser_secrets(message: str) -> str:
    for secret in _browser_secrets.get():
        message = message.replace(secret, "*")
    return message


def _single_line(message: str) -> str:
    return " ".join(redact_browser_secrets(message).split()) or "unknown error"
