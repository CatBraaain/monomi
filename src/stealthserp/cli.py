import asyncio
import json
import sys
from typing import TextIO

from stealthserp.args import (
    DisplayCommand,
    EngineName,
    FetchCommand,
    HelpCommand,
    LoginTwitterCommand,
    McpCommand,
    ParsedCommand,
    SearchCommand,
    ServeCommand,
    UsageError,
    parse_args,
)
from stealthserp.browser.session import BrowserLaunchError, BrowserSession
from stealthserp.display import run_display
from stealthserp.fetch.format import format_fetch_json
from stealthserp.fetch.runner import execute_fetch
from stealthserp.fetch.types import (
    FetchFailedError,
    FetchResponse,
    InvalidFetchUrlError,
)
from stealthserp.login import run_login_twitter
from stealthserp.mcp_server import run_mcp_server
from stealthserp.search import (
    SearchFailedError,
    SearchResponse,
    execute_search,
    format_search_json,
    format_search_markdown,
)
from stealthserp.serve.commands import dispatch_serve
from stealthserp.signals import SignalInterrupted, run_with_signal_handling
from stealthserp.usage import FULL_USAGE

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
        case SearchCommand(json_output=json_output, query=query, lang=lang, engine=engine):
            return asyncio.run(_run_search(query, lang, engine, json_output))
        case FetchCommand(json_output=json_output, url=url):
            return asyncio.run(_run_fetch(url, json_output))
        case LoginTwitterCommand():
            return asyncio.run(run_login_twitter())
        case DisplayCommand(action=action):
            return run_display(action)
        case ServeCommand():
            return dispatch_serve(command)
        case McpCommand():
            return asyncio.run(run_mcp_server())


async def _run_search(
    query: str,
    lang: str | None,
    engine: EngineName | None,
    json_output: bool,
) -> int:
    session = BrowserSession()
    try:
        response = await run_with_signal_handling(_search_then_close(session, query, lang, engine))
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


async def _run_fetch(url: str, json_output: bool) -> int:
    session = BrowserSession()
    try:
        response = await run_with_signal_handling(_fetch_then_close(session, url))
    except SignalInterrupted as interrupted:
        return interrupted.exit_code
    except (FetchFailedError, InvalidFetchUrlError, BrowserLaunchError) as exc:
        _write_error(sys.stderr, str(exc))
        return _EXIT_FAILURE

    if json_output:
        _write_output(json.dumps(format_fetch_json(response), ensure_ascii=False))
    else:
        _write_output(response.body)
    return _EXIT_OK


async def _search_then_close(
    session: BrowserSession,
    query: str,
    lang: str | None,
    engine: EngineName | None,
) -> SearchResponse:
    try:
        return await execute_search(session, query, lang=lang, engine=engine)
    finally:
        await _close_session(session)


async def _fetch_then_close(session: BrowserSession, url: str) -> FetchResponse:
    try:
        return await execute_fetch(url, session=session)
    finally:
        await _close_session(session)


async def _close_session(session: BrowserSession) -> None:
    close_task = asyncio.create_task(_close_and_report(session))
    try:
        await asyncio.shield(close_task)
    except asyncio.CancelledError:
        await close_task
        raise


async def _close_and_report(session: BrowserSession) -> None:
    warnings = await session.close()
    for warning in warnings:
        _write_error(sys.stderr, f"Warning: {warning}")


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
