from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from stealthweb import usage

DEFAULT_SERVE_PORT = 9379
FETCH_FORMATS = ("markdown", "md", "html")
CRAWL_FORMATS = (*FETCH_FORMATS, "links")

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
    json_output: bool = False
    kind: Literal["search"] = "search"


@dataclass(frozen=True)
class FetchCommand:
    url: str
    no_adapters: bool = False
    cookie_file: str | None = None
    format: str = "markdown"
    kind: Literal["fetch"] = "fetch"


@dataclass(frozen=True)
class CrawlCommand:
    url: str
    depth: str | None = None
    external_depth: str | None = None
    internal_host_regex: str | None = None
    include_url_regex: str | None = None
    exclude_url_regex: str | None = None
    limit: str | None = None
    respect_robots: bool = False
    concurrency: str | None = None
    interval: str | None = None
    format: str = "markdown"
    output_dir: str | None = None
    kind: Literal["crawl"] = "crawl"


@dataclass(frozen=True)
class DisplayCommand:
    action: Literal["show", "hide"]
    kind: Literal["display"] = "display"


@dataclass(frozen=True)
class ServeCommand:
    action: Literal["start", "stop", "restart"]
    port: int = DEFAULT_SERVE_PORT
    kind: Literal["server"] = "server"


@dataclass(frozen=True)
class BrowseCommand:
    args: tuple[str, ...]
    kind: Literal["browse"] = "browse"


@dataclass(frozen=True)
class SkillCommand:
    directory: str
    kind: Literal["skill"] = "skill"


@dataclass(frozen=True)
class McpCommand:
    kind: Literal["mcp"] = "mcp"


@dataclass(frozen=True)
class SetupCommand:
    kind: Literal["setup"] = "setup"


ParsedCommand = (
    HelpCommand
    | SearchCommand
    | FetchCommand
    | CrawlCommand
    | DisplayCommand
    | ServeCommand
    | BrowseCommand
    | SkillCommand
    | McpCommand
    | SetupCommand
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
        case "crawl":
            return _parse_crawl(rest)
        case "display":
            return _parse_display(rest)
        case "server":
            return _parse_serve(rest)
        case "browse":
            return BrowseCommand(tuple(rest))
        case "skill":
            if len(rest) != 1 or not rest[0] or rest[0].startswith(_FLAG_PREFIX):
                raise UsageError(usage.SKILL_USAGE)
            return SkillCommand(rest[0])
        case "mcp":
            return _parse_mcp(rest)
        case "setup":
            return _parse_setup(rest)
        case _:
            raise UsageError(usage.FULL_USAGE)


def _parse_help(rest: Sequence[str]) -> HelpCommand:
    if rest:
        raise UsageError(usage.FULL_USAGE)
    return HelpCommand()


def _parse_search(rest: Sequence[str]) -> SearchCommand:
    tokens = _tokenize(rest, value_flags=("--lang",), boolean_flags=("--json",))
    if tokens is None:
        raise UsageError(usage.SEARCH_USAGE)

    has_single_query = len(tokens.positionals) == 1 and tokens.positionals[0] != ""
    if not has_single_query:
        raise UsageError(usage.SEARCH_USAGE)

    return SearchCommand(
        query=tokens.positionals[0],
        lang=tokens.values.get("--lang"),
        json_output="--json" in tokens.booleans,
    )


def _parse_fetch(rest: Sequence[str]) -> FetchCommand:
    tokens = _tokenize(
        rest, value_flags=("--cookies", "--format"), boolean_flags=("--no-adapters",)
    )
    if tokens is None or len(tokens.positionals) != 1:
        raise UsageError(usage.FETCH_USAGE)
    return FetchCommand(
        url=tokens.positionals[0],
        no_adapters="--no-adapters" in tokens.booleans,
        cookie_file=tokens.values.get("--cookies"),
        format=_parse_format(tokens, FETCH_FORMATS),
    )


def _parse_crawl(rest: Sequence[str]) -> CrawlCommand:
    tokens = _tokenize(
        rest,
        value_flags=(
            "--depth",
            "--external-depth",
            "--internal-host-regex",
            "--include-url-regex",
            "--exclude-url-regex",
            "--limit",
            "--concurrency",
            "--interval",
            "--format",
            "--output-dir",
        ),
        boolean_flags=("--respect-robots",),
    )
    if tokens is None or len(tokens.positionals) != 1:
        raise UsageError(usage.CRAWL_USAGE)

    return CrawlCommand(
        url=tokens.positionals[0],
        depth=tokens.values.get("--depth"),
        external_depth=tokens.values.get("--external-depth"),
        internal_host_regex=tokens.values.get("--internal-host-regex"),
        include_url_regex=tokens.values.get("--include-url-regex"),
        exclude_url_regex=tokens.values.get("--exclude-url-regex"),
        limit=tokens.values.get("--limit"),
        respect_robots="--respect-robots" in tokens.booleans,
        concurrency=tokens.values.get("--concurrency"),
        interval=tokens.values.get("--interval"),
        format=_parse_format(tokens, CRAWL_FORMATS),
        output_dir=tokens.values.get("--output-dir"),
    )


def _parse_display(rest: Sequence[str]) -> DisplayCommand:
    if len(rest) == 1:
        match rest[0]:
            case "show" | "hide" as action:
                return DisplayCommand(action=action)
    raise UsageError(usage.DISPLAY_USAGE)


def _parse_serve(rest: Sequence[str]) -> ServeCommand:
    match rest:
        case ["start" | "stop" | "restart" as action, *options]:
            port = parse_server_port(options)
            if port is not None:
                return ServeCommand(action=action, port=port)
    raise UsageError(usage.SERVE_USAGE)


def _parse_mcp(rest: Sequence[str]) -> McpCommand:
    if rest:
        raise UsageError(usage.MCP_USAGE)
    return McpCommand()


def _parse_setup(rest: Sequence[str]) -> SetupCommand:
    if rest:
        raise UsageError(usage.SETUP_USAGE)
    return SetupCommand()


@dataclass(frozen=True)
class _Tokens:
    positionals: tuple[str, ...]
    values: dict[str, str]
    booleans: set[str]


def _parse_format(tokens: _Tokens, choices: tuple[str, ...]) -> str:
    value = tokens.values.get("--format", "markdown")
    if value not in choices:
        raise UsageError(f"Invalid --format: expected one of {', '.join(choices)}")
    return value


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


def parse_server_port(options: Sequence[str]) -> int | None:
    match options:
        case []:
            return DEFAULT_SERVE_PORT
        case ["--port", port_value]:
            return _parse_port(port_value)
        case _:
            return None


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
