from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, TextIO

from stealthweb.args import (
    BrowseCommand,
    CrawlCommand,
    DisplayCommand,
    FetchCommand,
    HelpCommand,
    McpCommand,
    ParsedCommand,
    SearchCommand,
    ServeCommand,
    SetupCommand,
    SkillCommand,
    UsageError,
    parse_args,
)
from stealthweb.usage import FULL_USAGE

if TYPE_CHECKING:
    from playwright.async_api import StorageStateCookie

    from stealthweb.browser.session import SharedBrowserSession
    from stealthweb.fetch.types import FetchResponse
    from stealthweb.search import SearchResponse

_EXIT_OK = 0
_EXIT_FAILURE = 1


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    raw_args = sys.argv[1:] if argv is None else argv
    try:
        command = parse_args(raw_args)
    except UsageError as exc:
        print(exc.usage, file=sys.stderr)
        return _EXIT_FAILURE

    try:
        return _dispatch(command)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        _write_error(sys.stderr, f"error: {_single_line(exc)}")
        return _EXIT_FAILURE


def _dispatch(command: ParsedCommand) -> int:
    match command:
        case HelpCommand():
            print(FULL_USAGE)
            return _EXIT_OK
        case DisplayCommand(action=action):
            from stealthweb.display import run_display

            return run_display(action)
        case ServeCommand():
            from stealthweb.serve.commands import dispatch_serve

            return dispatch_serve(command)
        case BrowseCommand(args=args):
            from stealthweb.browse import run_browse

            return run_browse(args)
        case SkillCommand(directory=directory):
            return _write_skill(directory)
        case SetupCommand():
            from stealthweb.setup import run_setup

            return run_setup()

    import asyncio

    match command:
        case SearchCommand(json_output=json_output, query=query, lang=lang):
            return asyncio.run(_run_search(query, lang, json_output))
        case FetchCommand():
            return asyncio.run(_run_fetch(command))
        case CrawlCommand():
            return asyncio.run(_run_crawl(command))
        case McpCommand():
            from stealthweb.mcp_server import run_mcp_server

            return asyncio.run(run_mcp_server())


def _write_skill(directory: str) -> int:
    from pathlib import Path

    from stealthweb.browse_skill import SKILL_NAME, render_skill

    files = render_skill("cli")
    destination = Path(directory) / SKILL_NAME
    destination.mkdir(parents=True)
    for name, content in files.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8", newline="\n") as output:
                output.write(content)
        except OSError as exc:
            raise OSError(f"cannot write {path}: {exc}") from exc
    return _EXIT_OK


async def _run_search(query: str, lang: str | None, json_output: bool) -> int:
    from stealthweb.browser.session import BrowserLaunchError, SharedBrowserSession
    from stealthweb.search import SearchFailedError, format_search_json, format_search_markdown
    from stealthweb.signals import SignalInterrupted, run_with_signal_handling

    session = SharedBrowserSession()
    try:
        response = await run_with_signal_handling(_search_then_close(session, query, lang))
    except SignalInterrupted as interrupted:
        return interrupted.exit_code
    except (SearchFailedError, BrowserLaunchError) as exc:
        _write_error(sys.stderr, str(exc))
        return _EXIT_FAILURE

    if json_output:
        _write_output(json.dumps(format_search_json(response), ensure_ascii=False))
    else:
        _write_output(format_search_markdown(response))
    return _EXIT_OK


async def _run_crawl(command: CrawlCommand) -> int:
    from stealthweb.browser.session import BrowserLaunchError, SharedBrowserSession
    from stealthweb.crawl import CrawlError, CrawlProgress, execute_crawl, validate_options
    from stealthweb.signals import SignalInterrupted, run_with_signal_handling

    try:
        options = validate_options(command)
    except CrawlError as exc:
        _write_error(sys.stderr, str(exc))
        return _EXIT_FAILURE

    session = SharedBrowserSession()

    progress = CrawlProgress()

    async def crawl_then_close() -> list[str]:
        try:
            return await execute_crawl(session, options, progress=progress)
        finally:
            await _close_session(session)

    try:
        urls = await run_with_signal_handling(crawl_then_close())
    except SignalInterrupted as interrupted:
        return interrupted.exit_code
    except (CrawlError, BrowserLaunchError) as exc:
        _write_error(sys.stderr, str(exc))
        return _EXIT_FAILURE
    if command.json_output:
        _write_output(
            json.dumps({"urls": urls, "links": progress.link_records()}, ensure_ascii=False)
        )
    elif urls:
        _write_output("\n".join(urls))
    return _EXIT_OK


async def _run_fetch(command: FetchCommand) -> int:
    from stealthweb.fetch.format import format_fetch_json
    from stealthweb.fetch.types import FetchFailedError, InvalidFetchUrlError
    from stealthweb.signals import SignalInterrupted, run_with_signal_handling

    try:
        response = await run_with_signal_handling(_fetch_with_cookies(command))
    except SignalInterrupted as interrupted:
        return interrupted.exit_code
    except (FetchFailedError, InvalidFetchUrlError) as exc:
        _write_error(sys.stderr, str(exc))
        return _EXIT_FAILURE
    if response is None:
        return _EXIT_FAILURE

    for fallback in response.fallbacks:
        if fallback.warn_on_success:
            _write_error(sys.stderr, f"Warning: {fallback.error}")
    if command.json_output:
        _write_output(json.dumps(format_fetch_json(response), ensure_ascii=False))
    else:
        _write_output(response.body)
    return _EXIT_OK


async def _search_then_close(
    session: SharedBrowserSession,
    query: str,
    lang: str | None,
) -> SearchResponse:
    from stealthweb.search import execute_search

    try:
        return await execute_search(session, query, lang=lang)
    finally:
        await _close_session(session)


async def _fetch_with_cookies(command: FetchCommand) -> FetchResponse | None:
    from contextlib import nullcontext

    from stealthweb.browser.session import (
        BrowserLaunchError,
        SharedBrowserSession,
        protect_cookie_values,
        redact_browser_secrets,
        without_playwright_debug,
    )
    from stealthweb.fetch.router import validate_fetch_url
    from stealthweb.fetch.types import FetchFailedError, InvalidFetchUrlError

    cookies = None
    if command.cookie_file is not None:
        from stealthweb.fetch.cookies import load_cookies

        cookies = load_cookies(command.cookie_file, validate_fetch_url(command.url))

    with protect_cookie_values(cookies):
        try:
            with without_playwright_debug() if cookies is not None else nullcontext():
                return await _fetch_then_close(SharedBrowserSession(), command, cookies)
        except (FetchFailedError, InvalidFetchUrlError):
            raise
        except BrowserLaunchError as exc:
            _write_error(sys.stderr, redact_browser_secrets(str(exc)))
        except Exception as exc:
            message = redact_browser_secrets(str(exc))
            if message == str(exc):
                raise
            _write_error(sys.stderr, f"error: {message}")
    return None


async def _fetch_then_close(
    session: SharedBrowserSession, command: FetchCommand, cookies: list[StorageStateCookie] | None
) -> FetchResponse:
    from stealthweb.fetch.runner import execute_fetch

    try:
        return await execute_fetch(
            command.url,
            session=session,
            no_adapters=command.no_adapters,
            cookies=cookies,
        )
    finally:
        await _close_session(session)


async def _close_session(session: SharedBrowserSession) -> None:
    import asyncio

    close_task = asyncio.create_task(_close_and_report(session))
    try:
        await asyncio.shield(close_task)
    except asyncio.CancelledError:
        await close_task
        raise


async def _close_and_report(session: SharedBrowserSession) -> None:
    from stealthweb.browser.session import redact_browser_secrets

    warnings = await session.close()
    for warning in warnings:
        _write_error(sys.stderr, f"Warning: {redact_browser_secrets(warning)}")


def _configure_stdio_utf8() -> None:
    _reconfigure_stream(sys.stdout, encoding="utf-8")
    _reconfigure_stream(sys.stderr, encoding="utf-8", errors="backslashreplace")


def _reconfigure_stream(
    stream: object,
    *,
    encoding: str,
    errors: str | None = None,
) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if not callable(reconfigure):
        return
    if errors is None:
        reconfigure(encoding=encoding)
        return
    reconfigure(encoding=encoding, errors=errors)


def _write_output(text: str) -> None:
    sys.stdout.write(text if text.endswith("\n") else f"{text}\n")


def _write_error(err_stream: TextIO, message: str) -> None:
    print(_single_line(message), file=err_stream)


def _single_line(message: object) -> str:
    return " ".join(str(message).split())


if __name__ == "__main__":
    raise SystemExit(main())
