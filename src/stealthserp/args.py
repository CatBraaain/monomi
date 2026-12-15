from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from stealthserp import usage

EngineName = Literal["google", "duckduckgo", "bing"]
VALID_ENGINES: tuple[EngineName, ...] = ("google", "duckduckgo", "bing")
DEFAULT_SERVE_PORT = 9379

_MIN_PORT = 1
_MAX_PORT = 65535
_HELP_FLAG = "--help"
_FLAG_PREFIX = "--"


@dataclass(frozen=True)
class HelpCommand:
    kind: Literal["help"] = "help"


@dataclass(frozen=True)
class SearchCommand:
    query: str
    lang: str | None = None
    engine: EngineName | None = None
    json_output: bool = False
    kind: Literal["search"] = "search"


@dataclass(frozen=True)
class FetchCommand:
    url: str
    json_output: bool = False
    kind: Literal["fetch"] = "fetch"


@dataclass(frozen=True)
class LoginTwitterCommand:
    kind: Literal["login_twitter"] = "login_twitter"


@dataclass(frozen=True)
class DisplayCommand:
    action: Literal["show", "hide"]
    kind: Literal["display"] = "display"


@dataclass(frozen=True)
class ServeCommand:
    action: Literal["run", "start", "stop", "restart"]
    port: int = DEFAULT_SERVE_PORT
    playwright_core: str | None = None
    kind: Literal["serve"] = "serve"


@dataclass(frozen=True)
class McpCommand:
    kind: Literal["mcp"] = "mcp"


ParsedCommand = (
    HelpCommand
    | SearchCommand
    | FetchCommand
    | LoginTwitterCommand
    | DisplayCommand
    | ServeCommand
    | McpCommand
)


class UsageError(Exception):
    def __init__(self, usage_text: str) -> None:
        super().__init__(usage_text)
        self.usage = usage_text


def parse_args(argv: Sequence[str]) -> ParsedCommand:
    if not argv:
        raise UsageError(usage.FULL_USAGE)
    subcommand, *rest = argv
    if subcommand == _HELP_FLAG:
        return _parse_help(rest)
    match subcommand:
        case "search":
            return _parse_search(rest)
        case "fetch":
            return _parse_fetch(rest)
        case "login":
            return _parse_login(rest)
        case "display":
            return _parse_display(rest)
        case "serve":
            return _parse_serve(rest)
        case "mcp":
            return _parse_mcp(rest)
        case _:
            raise UsageError(usage.FULL_USAGE)


def _parse_help(rest: Sequence[str]) -> HelpCommand:
    if rest:
        raise UsageError(usage.FULL_USAGE)
    return HelpCommand()


def _parse_search(rest: Sequence[str]) -> SearchCommand:
    tokens = _tokenize(rest, value_flags=("--lang", "--engine"), boolean_flags=("--json",))
    if tokens is None:
        raise UsageError(usage.SEARCH_USAGE)

    has_single_query = len(tokens.positionals) == 1 and tokens.positionals[0] != ""
    if not has_single_query:
        raise UsageError(usage.SEARCH_USAGE)

    engine_value = tokens.values.get("--engine")
    engine = _to_engine_name(engine_value) if engine_value is not None else None
    if engine_value is not None and engine is None:
        raise UsageError(usage.SEARCH_USAGE)

    return SearchCommand(
        query=tokens.positionals[0],
        lang=tokens.values.get("--lang"),
        engine=engine,
        json_output="--json" in tokens.booleans,
    )


def _parse_fetch(rest: Sequence[str]) -> FetchCommand:
    tokens = _tokenize(rest, value_flags=(), boolean_flags=("--json",))
    if tokens is None or len(tokens.positionals) != 1:
        raise UsageError(usage.FETCH_USAGE)
    return FetchCommand(
        url=tokens.positionals[0],
        json_output="--json" in tokens.booleans,
    )


def _parse_login(rest: Sequence[str]) -> LoginTwitterCommand:
    if list(rest) != ["twitter"]:
        raise UsageError(usage.LOGIN_USAGE)
    return LoginTwitterCommand()


def _parse_display(rest: Sequence[str]) -> DisplayCommand:
    if len(rest) == 1:
        match rest[0]:
            case "show" | "hide" as action:
                return DisplayCommand(action=action)
    raise UsageError(usage.DISPLAY_USAGE)


def _parse_serve(rest: Sequence[str]) -> ServeCommand:
    if not rest or rest[0].startswith(_FLAG_PREFIX):
        return _parse_serve_run("run", rest)
    action, *rest_after_action = rest
    match action:
        case "start" | "restart":
            return _parse_serve_run(action, rest_after_action)
        case "stop":
            return _parse_serve_stop(rest_after_action)
        case _:
            raise UsageError(usage.SERVE_USAGE)


def _parse_serve_run(
    action: Literal["run", "start", "restart"],
    rest: Sequence[str],
) -> ServeCommand:
    tokens = _tokenize(rest, value_flags=("--port", "--playwright-core"), boolean_flags=())
    if tokens is None or tokens.positionals:
        raise UsageError(usage.SERVE_USAGE)
    port = _resolve_port(tokens)
    if port is None:
        raise UsageError(usage.SERVE_USAGE)
    return ServeCommand(
        action=action,
        port=port,
        playwright_core=tokens.values.get("--playwright-core"),
    )


def _parse_serve_stop(rest: Sequence[str]) -> ServeCommand:
    tokens = _tokenize(rest, value_flags=("--port",), boolean_flags=())
    if tokens is None or tokens.positionals:
        raise UsageError(usage.SERVE_USAGE)
    port = _resolve_port(tokens)
    if port is None:
        raise UsageError(usage.SERVE_USAGE)
    return ServeCommand(action="stop", port=port)


def _parse_mcp(rest: Sequence[str]) -> McpCommand:
    if rest:
        raise UsageError(usage.MCP_USAGE)
    return McpCommand()


@dataclass(frozen=True)
class _Tokens:
    positionals: tuple[str, ...]
    values: dict[str, str]
    booleans: set[str]


def _tokenize(
    argv: Sequence[str],
    *,
    value_flags: tuple[str, ...],
    boolean_flags: tuple[str, ...],
) -> _Tokens | None:
    positionals: list[str] = []
    values: dict[str, str] = {}
    booleans: set[str] = set()

    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in values or arg in booleans:
            return None
        if arg in value_flags:
            if index + 1 >= len(argv):
                return None
            values[arg] = argv[index + 1]
            index += 2
        elif arg in boolean_flags:
            booleans.add(arg)
            index += 1
        elif arg.startswith(_FLAG_PREFIX):
            return None
        else:
            positionals.append(arg)
            index += 1

    return _Tokens(positionals=tuple(positionals), values=values, booleans=booleans)


def _resolve_port(tokens: _Tokens) -> int | None:
    port_value = tokens.values.get("--port")
    if port_value is None:
        return DEFAULT_SERVE_PORT
    return _parse_port(port_value)


def _parse_port(port_value: str) -> int | None:
    if not (port_value.isascii() and port_value.isdigit()):
        return None
    digits = port_value.lstrip("0")
    if not digits or len(digits) > len(str(_MAX_PORT)):
        return None
    port = int(digits)
    if not _MIN_PORT <= port <= _MAX_PORT:
        return None
    return port


def _to_engine_name(value: str) -> EngineName | None:
    for candidate in VALID_ENGINES:
        if candidate == value:
            return candidate
    return None
