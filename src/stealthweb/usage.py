_USAGE_PREFIX = "usage: "
_CONTINUATION_INDENT = "       "

_SEARCH_LINES = ('stealthweb search "<query>" [--lang <code>] [--json]',)
_FETCH_LINES = ("stealthweb fetch <url> [--format <format>] [--no-adapters] [--cookies <file>]",)
_CRAWL_LINES = (
    "stealthweb crawl <url> [--format <format>] [--output-dir <dir>] [--depth <n>] [--external-depth <n>] [--internal-host-regex <pattern>] [--include-url-regex <pattern>] [--exclude-url-regex <pattern>] [--limit <n>] [--respect-robots] [--concurrency <n>] [--interval <sec>]",
)
_DISPLAY_LINES = (
    "stealthweb display show",
    "stealthweb display hide",
)
_SERVE_LINES = (
    "stealthweb server start [--port <port>]",
    "stealthweb server stop [--port <port>]",
    "stealthweb server restart [--port <port>]",
)
_BROWSE_LINES = ("stealthweb browse [<args>...]",)
_SKILL_LINES = ("stealthweb skill <dir>",)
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
CRAWL_USAGE = _format_usage(_CRAWL_LINES)
DISPLAY_USAGE = _format_usage(_DISPLAY_LINES)
SERVE_USAGE = _format_usage(_SERVE_LINES)
SKILL_USAGE = _format_usage(_SKILL_LINES)
MCP_USAGE = _format_usage(_MCP_LINES)
SETUP_USAGE = _format_usage(_SETUP_LINES)
FULL_USAGE = _format_usage(
    (
        *_SEARCH_LINES,
        *_FETCH_LINES,
        *_CRAWL_LINES,
        *_DISPLAY_LINES,
        *_SERVE_LINES,
        *_BROWSE_LINES,
        *_SKILL_LINES,
        *_MCP_LINES,
        *_SETUP_LINES,
    )
)
