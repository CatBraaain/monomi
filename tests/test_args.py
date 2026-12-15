import pytest

from stealthserp import usage
from stealthserp.args import (
    DEFAULT_SERVE_PORT,
    VALID_ENGINES,
    DisplayCommand,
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


def test_constants_match_spec() -> None:
    assert VALID_ENGINES == ("google", "duckduckgo", "bing")
    assert DEFAULT_SERVE_PORT == 9379


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["--help"], HelpCommand()),
        (["search", "rust"], SearchCommand(query="rust")),
        (["search", "   "], SearchCommand(query="   ")),
        (["search", "-site:example.com rust"], SearchCommand(query="-site:example.com rust")),
        (["search", "q", "--lang", "ja"], SearchCommand(query="q", lang="ja")),
        (["search", "q", "--lang", "JA"], SearchCommand(query="q", lang="JA")),
        (["search", "q", "--lang", ""], SearchCommand(query="q", lang="")),
        (["search", "q", "--lang", "--json"], SearchCommand(query="q", lang="--json")),
        (
            ["search", "--json", "q", "--lang", "--json"],
            SearchCommand(query="q", lang="--json", json_output=True),
        ),
        (["search", "q", "--engine", "google"], SearchCommand(query="q", engine="google")),
        (["search", "q", "--engine", "duckduckgo"], SearchCommand(query="q", engine="duckduckgo")),
        (["search", "q", "--engine", "bing"], SearchCommand(query="q", engine="bing")),
        (["search", "q", "--json"], SearchCommand(query="q", json_output=True)),
        (["search", "--json", "q"], SearchCommand(query="q", json_output=True)),
        (["search", "--engine", "google", "q"], SearchCommand(query="q", engine="google")),
        (
            ["search", "--lang", "ja", "--engine", "bing", "--json", "q"],
            SearchCommand(query="q", lang="ja", engine="bing", json_output=True),
        ),
        (
            ["search", "q", "--json", "--lang", "fr", "--engine", "duckduckgo"],
            SearchCommand(query="q", lang="fr", engine="duckduckgo", json_output=True),
        ),
        (["fetch", "https://example.com/"], FetchCommand(url="https://example.com/")),
        (["fetch", ""], FetchCommand(url="")),
        (
            ["fetch", "https://example.com/", "--json"],
            FetchCommand(url="https://example.com/", json_output=True),
        ),
        (
            ["fetch", "--json", "https://example.com/"],
            FetchCommand(url="https://example.com/", json_output=True),
        ),
        (["login", "twitter"], LoginTwitterCommand()),
        (["display", "show"], DisplayCommand(action="show")),
        (["display", "hide"], DisplayCommand(action="hide")),
        (["serve"], ServeCommand(action="run")),
        (["serve", "--port", "8080"], ServeCommand(action="run", port=8080)),
        (["serve", "--port", "1"], ServeCommand(action="run", port=1)),
        (["serve", "--port", "65535"], ServeCommand(action="run", port=65535)),
        (["serve", "--port", "00080"], ServeCommand(action="run", port=80)),
        (
            ["serve", "--playwright-core", "/path/to/playwright-core"],
            ServeCommand(action="run", playwright_core="/path/to/playwright-core"),
        ),
        (
            ["serve", "--playwright-core", "--port"],
            ServeCommand(action="run", playwright_core="--port"),
        ),
        (
            ["serve", "--playwright-core", "/p", "--port", "8080"],
            ServeCommand(action="run", port=8080, playwright_core="/p"),
        ),
        (["serve", "start"], ServeCommand(action="start")),
        (["serve", "start", "--port", "8080"], ServeCommand(action="start", port=8080)),
        (
            ["serve", "start", "--port", "8080", "--playwright-core", "/p"],
            ServeCommand(action="start", port=8080, playwright_core="/p"),
        ),
        (["serve", "stop"], ServeCommand(action="stop")),
        (["serve", "stop", "--port", "8080"], ServeCommand(action="stop", port=8080)),
        (["serve", "restart"], ServeCommand(action="restart")),
        (["serve", "restart", "--port", "8080"], ServeCommand(action="restart", port=8080)),
        (
            ["serve", "restart", "--port", "8080", "--playwright-core", "/p"],
            ServeCommand(action="restart", port=8080, playwright_core="/p"),
        ),
        (["mcp"], McpCommand()),
    ],
)
def test_parse_args_accepts_valid_commands(argv: list[str], expected: ParsedCommand) -> None:
    parsed = parse_args(argv)

    assert parsed == expected, f"argv={argv!r}"


@pytest.mark.parametrize(
    ("argv", "expected_usage"),
    [
        ([], usage.FULL_USAGE),
        (["foo"], usage.FULL_USAGE),
        (["--unknown"], usage.FULL_USAGE),
        (["--help", "search"], usage.FULL_USAGE),
        (["--help", "--help"], usage.FULL_USAGE),
        (["search"], usage.SEARCH_USAGE),
        (["search", "--json"], usage.SEARCH_USAGE),
        (["search", ""], usage.SEARCH_USAGE),
        (["search", "a", "b"], usage.SEARCH_USAGE),
        (["search", "a", "b", "c"], usage.SEARCH_USAGE),
        (["search", "q", "--foo"], usage.SEARCH_USAGE),
        (["search", "q", "--help"], usage.SEARCH_USAGE),
        (["search", "q", "--engine=google"], usage.SEARCH_USAGE),
        (["search", "q", "--lang=ja"], usage.SEARCH_USAGE),
        (["search", "q", "--json=1"], usage.SEARCH_USAGE),
        (["search", "q", "--lang"], usage.SEARCH_USAGE),
        (["search", "--json", "q", "--json"], usage.SEARCH_USAGE),
        (["search", "q", "--lang", "en", "--lang", "ja"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "duckduckgo", "--engine", "bing"], usage.SEARCH_USAGE),
        (["search", "q", "--engine"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "duck"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "foo"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "Google"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", ""], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "--json"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "bad", "--engine", "bing"], usage.SEARCH_USAGE),
        (["fetch"], usage.FETCH_USAGE),
        (["fetch", "--json"], usage.FETCH_USAGE),
        (["fetch", "--json", "https://example.com", "--json"], usage.FETCH_USAGE),
        (["fetch", "a", "b"], usage.FETCH_USAGE),
        (["fetch", "https://example.com", "--foo"], usage.FETCH_USAGE),
        (["fetch", "https://example.com", "--help"], usage.FETCH_USAGE),
        (["fetch", "https://example.com", "--json=1"], usage.FETCH_USAGE),
        (["login"], usage.LOGIN_USAGE),
        (["login", "github"], usage.LOGIN_USAGE),
        (["login", "Twitter"], usage.LOGIN_USAGE),
        (["login", "twitter", "extra"], usage.LOGIN_USAGE),
        (["login", "twitter", "--json"], usage.LOGIN_USAGE),
        (["login", "--help"], usage.LOGIN_USAGE),
        (["display"], usage.DISPLAY_USAGE),
        (["display", "toggle"], usage.DISPLAY_USAGE),
        (["display", "SHOW"], usage.DISPLAY_USAGE),
        (["display", "show", "extra"], usage.DISPLAY_USAGE),
        (["display", "hide", "--json"], usage.DISPLAY_USAGE),
        (["display", "--help"], usage.DISPLAY_USAGE),
        (["serve", "status"], usage.SERVE_USAGE),
        (["serve", "start", "stop"], usage.SERVE_USAGE),
        (["serve", "restart", "extra"], usage.SERVE_USAGE),
        (["serve", "--port", "8080", "start"], usage.SERVE_USAGE),
        (["serve", "--foo"], usage.SERVE_USAGE),
        (["serve", "--help"], usage.SERVE_USAGE),
        (["serve", "--port"], usage.SERVE_USAGE),
        (["serve", "--playwright-core"], usage.SERVE_USAGE),
        (["serve", "--port=8080"], usage.SERVE_USAGE),
        (["serve", "--port", "0"], usage.SERVE_USAGE),
        (["serve", "--port", "65536"], usage.SERVE_USAGE),
        (["serve", "--port", "9" * 5000], usage.SERVE_USAGE),
        (["serve", "--port", "8080", "--port", "8081"], usage.SERVE_USAGE),
        (["serve", "start", "--port", "8080", "--port", "8081"], usage.SERVE_USAGE),
        (["serve", "stop", "--port", "8080", "--port", "8081"], usage.SERVE_USAGE),
        (
            ["serve", "restart", "--playwright-core", "/p", "--playwright-core", "/q"],
            usage.SERVE_USAGE,
        ),
        (["serve", "--port", "abc"], usage.SERVE_USAGE),
        (["serve", "--port", "1.5"], usage.SERVE_USAGE),
        (["serve", "--port", "-1"], usage.SERVE_USAGE),
        (["serve", "--port", "+8080"], usage.SERVE_USAGE),
        (["serve", "--port", "80_80"], usage.SERVE_USAGE),
        (["serve", "--port", "１２３"], usage.SERVE_USAGE),
        (["serve", "--port", ""], usage.SERVE_USAGE),
        (["serve", "--port", "--playwright-core"], usage.SERVE_USAGE),
        (["serve", "--port", "0", "--port", "9379"], usage.SERVE_USAGE),
        (["serve", "start", "--port", "x"], usage.SERVE_USAGE),
        (["serve", "start", "--port", "65536", "--port", "9379"], usage.SERVE_USAGE),
        (["serve", "stop", "--port", "1.5", "--port", "9379"], usage.SERVE_USAGE),
        (["serve", "stop", "--playwright-core", "/p"], usage.SERVE_USAGE),
        (["serve", "restart", "--port", "0", "--port", "9379"], usage.SERVE_USAGE),
        (["mcp", "extra"], usage.MCP_USAGE),
        (["mcp", "--json"], usage.MCP_USAGE),
        (["mcp", "--help"], usage.MCP_USAGE),
    ],
)
def test_parse_args_raises_usage_error_with_matching_usage(
    argv: list[str],
    expected_usage: str,
) -> None:
    with pytest.raises(UsageError) as exc_info:
        parse_args(argv)

    assert exc_info.value.usage == expected_usage, f"argv={argv!r}"
