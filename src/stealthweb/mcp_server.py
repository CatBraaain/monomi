from __future__ import annotations

import asyncio
import contextvars
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self, TextIO

import anyio
from mcp import types
from mcp.extensions.skills.catalog import SkillCatalog
from mcp.extensions.skills.server import Skills
from mcp.server import apply_extensions
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError
from mcp.shared.message import SessionMessage

from stealthweb.browse_skill import SKILL_NAME, render_skill
from stealthweb.browser.session import (
    BrowserLaunchError,
    SharedBrowserSession,
    finish_before_cancelling,
    protect_cookie_values,
    redact_browser_secrets,
    without_playwright_debug,
)
from stealthweb.engines.registry import ENGINE_ORDER
from stealthweb.fetch.cookies import load_cookies_from_directory
from stealthweb.fetch.format import BACKEND_DISPLAY_NAMES, format_fetch_json
from stealthweb.fetch.router import validate_fetch_url
from stealthweb.fetch.runner import execute_fetch
from stealthweb.fetch.types import FetchFailedError, InvalidFetchUrlError
from stealthweb.paths import get_state_dir
from stealthweb.search import (
    SearchFailedError,
    execute_search,
    format_search_json,
    format_search_markdown,
)
from stealthweb.signals import (
    DeadlineExceededError,
    SignalInterrupted,
    check_deadline,
    now_monotonic,
    run_with_signal_handling,
)

MCP_SERVER_NAME = "stealthweb"
MCP_TOOL_TIMEOUT_SEC = 300.0

SEARCH_TOOL_NAME = "search"
FETCH_TOOL_NAME = "fetch"
BROWSE_TOOL_NAME = "browse"

_ENGINE_NAME_SCHEMA: dict[str, Any] = {"type": "string", "enum": list(ENGINE_ORDER)}
_ENGINES_SCHEMA: dict[str, Any] = {"type": "array", "items": _ENGINE_NAME_SCHEMA}
_BACKEND_NAME_SCHEMA: dict[str, Any] = {
    "type": "string",
    "enum": list(dict.fromkeys(BACKEND_DISPLAY_NAMES.values())),
}

SEARCH_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "lang": {"type": "string"},
    },
    "required": ["query"],
    "additionalProperties": False,
}

SEARCH_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string"},
        "engines": _ENGINES_SCHEMA,
        "tookMs": {"type": "integer"},
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rank": {"type": "integer"},
                    "title": {"type": "string"},
                    "url": {"type": "string"},
                    "display_url": {"type": "string"},
                    "type": {"type": "string", "enum": ["organic", "video"]},
                    "snippet": {"type": "string"},
                    "engines": _ENGINES_SCHEMA,
                },
                "required": ["rank", "url", "engines"],
                "additionalProperties": False,
            },
        },
        "errors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"engine": _ENGINE_NAME_SCHEMA, "reason": {"type": "string"}},
                "required": ["engine", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["query", "engines", "tookMs", "results"],
    "additionalProperties": False,
}

FETCH_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {"type": "string"},
        "noAdapters": {"type": "boolean", "default": False},
        "cookies": {"type": "string"},
    },
    "required": ["url"],
    "additionalProperties": False,
}

FETCH_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {"type": "string"},
        "backend": _BACKEND_NAME_SCHEMA,
        "title": {"type": "string"},
        "body": {"type": "string"},
        "tookMs": {"type": "integer"},
        "fallbacks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"backend": _BACKEND_NAME_SCHEMA, "error": {"type": "string"}},
                "required": ["backend", "error"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["url", "backend", "body", "tookMs"],
    "additionalProperties": False,
}

BROWSE_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"args": {"type": "array", "items": {"type": "string"}}},
    "required": ["args"],
    "additionalProperties": False,
}

BROWSE_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "stdout": {"type": "string"},
        "stderr": {"type": "string"},
        "exitCode": {"type": "integer"},
    },
    "required": ["stdout", "stderr", "exitCode"],
    "additionalProperties": False,
}


async def run_mcp_server(
    *, runtime: McpToolRuntime | None = None, stderr: TextIO | None = None
) -> int:
    active_runtime = runtime if runtime is not None else McpToolRuntime(stderr=stderr)
    try:
        await run_with_signal_handling(_serve_over_stdio(active_runtime))
    except SignalInterrupted as interrupted:
        return interrupted.exit_code
    return 0


async def _serve_over_stdio(
    runtime: McpToolRuntime,
    *,
    stdin: anyio.AsyncFile[str] | None = None,
    stdout: anyio.AsyncFile[str] | None = None,
) -> None:
    server = create_mcp_server(runtime)
    async with stdio_server(stdin=stdin, stdout=stdout) as (read_stream, write_stream):
        checked_stream = _RejectingInvalidMessagesStream(source=read_stream, sink=write_stream)
        with without_playwright_debug():
            await server.run(checked_stream, write_stream, server.create_initialization_options())


# `mcp` does not guarantee underscore-prefixed names like `_stream_protocols` across minor releases.
# https://github.com/modelcontextprotocol/python-sdk/blob/main/VERSIONING.md
class _MessageReadStream(Protocol):
    async def receive(self) -> SessionMessage | Exception: ...

    async def aclose(self) -> None: ...


class _MessageWriteStream(Protocol):
    async def send(self, item: SessionMessage, /) -> None: ...


class _RejectingInvalidMessagesStream:
    def __init__(
        self,
        *,
        source: _MessageReadStream,
        sink: _MessageWriteStream,
    ) -> None:
        self._source = source
        self._sink = sink

    @property
    def last_context(self) -> contextvars.Context | None:
        return getattr(self._source, "last_context", None)

    async def receive(self) -> SessionMessage:
        while True:
            item = await self._source.receive()
            if isinstance(item, SessionMessage):
                return item
            await self._sink.send(_invalid_message_error())

    async def aclose(self) -> None:
        await self._source.aclose()

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> SessionMessage:
        try:
            return await self.receive()
        except anyio.EndOfStream:
            raise StopAsyncIteration from None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.aclose()


def create_mcp_server(runtime: McpToolRuntime) -> Server:
    async def on_list_tools(
        ctx: ServerRequestContext[Any],
        params: types.PaginatedRequestParams | None,
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=runtime.handle_list_tools())

    async def on_call_tool(
        ctx: ServerRequestContext[Any],
        params: types.CallToolRequestParams,
    ) -> types.CallToolResult:
        return await runtime.handle_call_tool(params.name, params.arguments)

    catalog: SkillCatalog | None = None

    async def get_catalog(ctx: ServerRequestContext[Any]) -> SkillCatalog:
        nonlocal catalog
        if catalog is None:
            files = render_skill("mcp")
            catalog = SkillCatalog({f"{SKILL_NAME}/{name}": body for name, body in files.items()})
        return catalog

    server = Server(MCP_SERVER_NAME, on_list_tools=on_list_tools, on_call_tool=on_call_tool)
    apply_extensions(server, [Skills(get_catalog=get_catalog)])
    return server


class McpToolRuntime:
    def __init__(
        self,
        *,
        session_factory: Callable[[], SharedBrowserSession] = SharedBrowserSession,
        timeout_sec: float | None = None,
        stderr: TextIO | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._timeout_sec = MCP_TOOL_TIMEOUT_SEC if timeout_sec is None else timeout_sec
        self._stderr = stderr

    def handle_list_tools(self) -> list[types.Tool]:
        return [
            types.Tool(
                name=SEARCH_TOOL_NAME,
                input_schema=SEARCH_INPUT_SCHEMA,
                output_schema=SEARCH_OUTPUT_SCHEMA,
            ),
            types.Tool(
                name=FETCH_TOOL_NAME,
                input_schema=FETCH_INPUT_SCHEMA,
                output_schema=FETCH_OUTPUT_SCHEMA,
            ),
            types.Tool(
                name=BROWSE_TOOL_NAME,
                description=(
                    'Run stealthweb browse with Playwright CLI arguments (try {"args":["--help"]}). '
                    "Repeat the same -s=name on each call and use refs from the latest snapshot. "
                    "Stop if the session is lost. "
                    "Use only with clients trusted with the same permissions as the CLI. "
                    "It can run code, access host files, install software and stop other sessions."
                ),
                input_schema=BROWSE_INPUT_SCHEMA,
                output_schema=BROWSE_OUTPUT_SCHEMA,
            ),
        ]

    async def handle_call_tool(
        self, name: str, arguments: dict[str, Any] | None
    ) -> types.CallToolResult:
        validate_arguments = _ARGUMENT_VALIDATORS.get(name)
        if validate_arguments is None:
            raise MCPError(code=types.INVALID_PARAMS, message=f"Unknown tool: {name}")
        supplied_arguments = arguments if arguments is not None else {}
        invalid_reason = validate_arguments(supplied_arguments)
        if invalid_reason is not None:
            return _tool_error(f"Invalid arguments for {name}: {invalid_reason}")
        deadline = now_monotonic() + self._timeout_sec
        hard_deadline = time.monotonic() + self._timeout_sec
        work_task = asyncio.create_task(self._run_tool_call(name, supplied_arguments, deadline))
        try:
            async with asyncio.timeout_at(hard_deadline):
                result = await asyncio.shield(work_task)
        except DeadlineExceededError:
            return _tool_error(self._timeout_message())
        except asyncio.CancelledError:
            await _cancel_work_and_wait(work_task)
            raise
        except TimeoutError:
            if time.monotonic() < hard_deadline:
                raise
            await _cancel_work_and_wait(work_task)
            return _tool_error(self._timeout_message())
        if time.monotonic() >= hard_deadline or now_monotonic() >= deadline:
            return _tool_error(self._timeout_message())
        return result

    def _timeout_message(self) -> str:
        return f"timeout: the tool call did not finish within {self._timeout_sec:g}s"

    async def _run_tool_call(
        self, name: str, arguments: dict[str, Any], deadline: float
    ) -> types.CallToolResult:
        if name == BROWSE_TOOL_NAME:
            check_deadline(deadline)
            return await _run_browse(arguments["args"])

        cookies = None
        if "cookies" in arguments:
            configured = os.environ.get("STEALTHWEB_COOKIES_DIR")
            try:
                directory = Path(configured) if configured else get_state_dir() / "cookies"
                cookies = await asyncio.to_thread(
                    load_cookies_from_directory,
                    directory,
                    arguments["cookies"],
                    arguments["url"].strip(),
                )
            except (OSError, ValueError, RuntimeError):
                return _tool_error(
                    "Invalid arguments for fetch: cookies must name a readable Playwright storage "
                    "state or Netscape cookies.txt file in the cookies directory"
                )

        session = self._session_factory()
        with protect_cookie_values(cookies):
            try:
                if name == SEARCH_TOOL_NAME:
                    response = await execute_search(
                        session,
                        arguments["query"],
                        lang=arguments.get("lang"),
                        deadline=deadline,
                    )
                    return _text_result(
                        format_search_markdown(response), format_search_json(response)
                    )
                response = await execute_fetch(
                    arguments["url"].strip(),
                    session=session,
                    no_adapters=arguments.get("noAdapters", False),
                    cookies=cookies,
                    deadline=deadline,
                )
                return _text_result(response.body, format_fetch_json(response))
            except (SearchFailedError, FetchFailedError) as exc:
                return _tool_error(str(exc))
            except BrowserLaunchError as exc:
                return _tool_error(redact_browser_secrets(str(exc)))
            finally:
                warnings, cancelled = await finish_before_cancelling(session.close())
                err_stream = self._stderr if self._stderr is not None else sys.stderr
                for warning in warnings:
                    print(
                        f"Warning: {redact_browser_secrets(warning)}", file=err_stream, flush=True
                    )
                if cancelled is not None:
                    raise cancelled


async def _run_browse(args: list[str]) -> types.CallToolResult:
    try:
        process, cancelled = await finish_before_cancelling(
            asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "stealthweb",
                "browse",
                *args,
                env={**os.environ, "PYTHONSAFEPATH": "1"},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=sys.platform != "win32",
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
            )
        )
    except (OSError, ValueError) as exc:
        return _tool_error(f"Failed to start stealthweb browse: {exc}")

    try:
        if cancelled is not None:
            raise cancelled
        stdout_bytes, stderr_bytes = await process.communicate()
    except asyncio.CancelledError:
        with suppress(ProcessLookupError):
            if sys.platform == "win32":
                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(process.pid, signal.SIGKILL)
        await process.communicate()
        raise

    stdout = stdout_bytes.decode("utf-8", errors="replace")
    stderr = stderr_bytes.decode("utf-8", errors="replace")
    exit_code = process.returncode
    if exit_code != 0:
        return _tool_error(
            f"browse exited with code {exit_code}\nstdout:\n{stdout}\nstderr:\n{stderr}"
        )
    result = _text_result(stdout, {"stdout": stdout, "stderr": stderr, "exitCode": exit_code})
    if stderr:
        result.content.append(types.TextContent(type="text", text=stderr))
    return result


async def _cancel_work_and_wait(work_task: asyncio.Task[types.CallToolResult]) -> None:
    work_task.cancel()
    while not work_task.done():
        with suppress(Exception, asyncio.CancelledError):
            await asyncio.shield(work_task)


def _invalid_message_error() -> SessionMessage:
    error = types.JSONRPCError(
        jsonrpc="2.0",
        id=None,
        error=types.ErrorData(code=types.INVALID_REQUEST, message="Invalid Request"),
    )
    return SessionMessage(message=error)


def _tool_error(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)],
        structured_content=None,
        is_error=True,
    )


def _text_result(text: str, structured_content: dict[str, Any]) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=structured_content,
    )


def _validate_search_arguments(arguments: dict[str, Any]) -> str | None:
    reason = _describe_unknown_properties(arguments, ("query", "lang"))
    if reason is not None:
        return reason
    query = arguments.get("query")
    if not isinstance(query, str):
        return "query is required and must be a string"
    if not query.strip():
        return "query must not be blank"
    if "lang" in arguments and not isinstance(arguments["lang"], str):
        return "lang must be a string"
    return None


def _validate_fetch_arguments(arguments: dict[str, Any]) -> str | None:
    reason = _describe_unknown_properties(arguments, tuple(FETCH_INPUT_SCHEMA["properties"]))
    if reason is not None:
        return reason
    url = arguments.get("url")
    if not isinstance(url, str):
        return "url is required and must be a string"
    try:
        validate_fetch_url(url.strip())
    except InvalidFetchUrlError:
        return "url must be an absolute http or https URL"
    if "noAdapters" in arguments and not isinstance(arguments["noAdapters"], bool):
        return "noAdapters must be a boolean"
    if "cookies" in arguments and not isinstance(arguments["cookies"], str):
        return "cookies must be a string"
    return None


def _validate_browse_arguments(arguments: dict[str, Any]) -> str | None:
    reason = _describe_unknown_properties(arguments, ("args",))
    if reason is not None:
        return reason
    args = arguments.get("args")
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        return "args is required and must be an array of strings"
    if any("\0" in arg for arg in args):
        return "args must not contain NUL characters"
    return None


def _describe_unknown_properties(arguments: dict[str, Any], allowed: tuple[str, ...]) -> str | None:
    unknown = sorted(set(arguments) - set(allowed))
    if not unknown:
        return None
    return f"unknown properties {', '.join(unknown)}; accepted properties are {', '.join(allowed)}"


_ARGUMENT_VALIDATORS: dict[str, Callable[[dict[str, Any]], str | None]] = {
    SEARCH_TOOL_NAME: _validate_search_arguments,
    FETCH_TOOL_NAME: _validate_fetch_arguments,
    BROWSE_TOOL_NAME: _validate_browse_arguments,
}
