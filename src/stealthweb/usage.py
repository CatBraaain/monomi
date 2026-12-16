_USAGE_PREFIX = "usage: "
_CONTINUATION_INDENT = "       "

_SEARCH_LINES = ('stealthweb search "<query>" [--lang <code>] [--engine <name>] [--json]',)
_FETCH_LINES = ("stealthweb fetch <url> [--json]",)
_LOGIN_LINES = ("stealthweb login twitter",)
_DISPLAY_LINES = (
    "stealthweb display show",
    "stealthweb display hide",
)
_SERVE_LINES = (
    "stealthweb serve [--port <port>]",
    "stealthweb serve start [--port <port>]",
    "stealthweb serve stop [--port <port>]",
    "stealthweb serve restart [--port <port>]",
)
_BROWSE_LINES = ("stealthweb browse [<args>...]",)
_MCP_LINES = ("stealthweb mcp",)
_SETUP_LINES = ("stealthweb setup",)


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
SETUP_USAGE = _format_usage(_SETUP_LINES)
FULL_USAGE = _format_usage(
    (
        *_SEARCH_LINES,
        *_FETCH_LINES,
        *_LOGIN_LINES,
        *_DISPLAY_LINES,
        *_SERVE_LINES,
        *_BROWSE_LINES,
        *_MCP_LINES,
        *_SETUP_LINES,
    )
)
