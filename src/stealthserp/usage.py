_USAGE_PREFIX = "usage: "
_CONTINUATION_INDENT = "       "

_SEARCH_LINES = ('stealthserp search "<query>" [--lang <code>] [--engine <name>] [--json]',)
_FETCH_LINES = ("stealthserp fetch <url> [--json]",)
_LOGIN_LINES = ("stealthserp login twitter",)
_DISPLAY_LINES = (
    "stealthserp display show",
    "stealthserp display hide",
)
_SERVE_LINES = (
    "stealthserp serve [--port <port>]",
    "stealthserp serve start [--port <port>]",
    "stealthserp serve stop [--port <port>]",
    "stealthserp serve restart [--port <port>]",
)
_PLAYWRIGHT_CLI_LINES = ("stealthserp playwright-cli [<args>...]",)
_MCP_LINES = ("stealthserp mcp",)


def _format_usage(lines: tuple[str, ...]) -> str:
    first_line, *rest_lines = lines
    formatted = [
        f"{_USAGE_PREFIX}{first_line}",
        *(f"{_CONTINUATION_INDENT}{line}" for line in rest_lines),
    ]
    return "\n".join(formatted)


SEARCH_USAGE = _format_usage(_SEARCH_LINES)
FETCH_USAGE = _format_usage(_FETCH_LINES)
LOGIN_USAGE = _format_usage(_LOGIN_LINES)
DISPLAY_USAGE = _format_usage(_DISPLAY_LINES)
SERVE_USAGE = _format_usage(_SERVE_LINES)
MCP_USAGE = _format_usage(_MCP_LINES)
FULL_USAGE = _format_usage(
    (
        *_SEARCH_LINES,
        *_FETCH_LINES,
        *_LOGIN_LINES,
        *_DISPLAY_LINES,
        *_SERVE_LINES,
        *_PLAYWRIGHT_CLI_LINES,
        *_MCP_LINES,
    )
)
