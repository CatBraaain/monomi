import pytest

from stealthweb import usage
from stealthweb.args import (
    DEFAULT_SERVE_PORT,
    BrowseCommand,
    DisplayCommand,
    FetchCommand,
    HelpCommand,
    McpCommand,
    ParsedCommand,
    SearchCommand,
    ServeCommand,
    SetupCommand,
    UsageError,
    parse_args,
)


def test_default_serve_port_matches_spec() -> None:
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
        (["search", "q", "--json"], SearchCommand(query="q", json_output=True)),
        (["search", "--json", "q"], SearchCommand(query="q", json_output=True)),
        (
            ["search", "--lang", "ja", "--json", "q"],
            SearchCommand(query="q", lang="ja", json_output=True),
        ),
        (
            ["search", "q", "--json", "--lang", "fr"],
            SearchCommand(query="q", lang="fr", json_output=True),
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
        (
            ["fetch", "--cookies", "--json", "https://example.com/"],
            FetchCommand(url="https://example.com/", cookie_file="--json"),
        ),
        (
            ["fetch", "--no-adapters", "https://example.com/", "--json", "--cookies", "state"],
            FetchCommand(
                url="https://example.com/", no_adapters=True, json_output=True, cookie_file="state"
            ),
        ),
        (["display", "show"], DisplayCommand(action="show")),
        (["display", "hide"], DisplayCommand(action="hide")),
        (["server", "start", "--port", "1"], ServeCommand(action="start", port=1)),
        (["server", "start", "--port", "65535"], ServeCommand(action="start", port=65535)),
        (["server", "start", "--port", "00080"], ServeCommand(action="start", port=80)),
        (["server", "start"], ServeCommand(action="start")),
        (["server", "start", "--port", "8080"], ServeCommand(action="start", port=8080)),
        (["server", "stop"], ServeCommand(action="stop")),
        (["server", "stop", "--port", "8080"], ServeCommand(action="stop", port=8080)),
        (["server", "restart"], ServeCommand(action="restart")),
        (["server", "restart", "--port", "8080"], ServeCommand(action="restart", port=8080)),
        (["browse"], BrowseCommand(())),
        (
            ["browse", "-s=test", "open", "--help"],
            BrowseCommand(("-s=test", "open", "--help")),
        ),
        (["mcp"], McpCommand()),
        (["setup"], SetupCommand()),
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
        (["search", "q", "--engine"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "google"], usage.SEARCH_USAGE),
        (["search", "--engine", "duckduckgo", "q"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "bing"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "duckduckgo", "--engine", "bing"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "duck"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "foo"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "Google"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", ""], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "--json"], usage.SEARCH_USAGE),
        (["search", "q", "--engine", "bad", "--engine", "bing"], usage.SEARCH_USAGE),
        (["fetch"], usage.FETCH_USAGE),
        (["fetch", "--json"], usage.FETCH_USAGE),
        (["fetch", "https://example.com", "--cookies"], usage.FETCH_USAGE),
        (["fetch", "https://example.com", "--cookies", "a", "--cookies", "b"], usage.FETCH_USAGE),
        (["fetch", "https://example.com", "--no-adapters", "--no-adapters"], usage.FETCH_USAGE),
        (["search", "q", "--no-adapters"], usage.SEARCH_USAGE),
        (["search", "q", "--cookies", "a"], usage.SEARCH_USAGE),
        (["fetch", "--json", "https://example.com", "--json"], usage.FETCH_USAGE),
        (["fetch", "a", "b"], usage.FETCH_USAGE),
        (["fetch", "https://example.com", "--foo"], usage.FETCH_USAGE),
        (["fetch", "https://example.com", "--help"], usage.FETCH_USAGE),
        (["fetch", "https://example.com", "--json=1"], usage.FETCH_USAGE),
        (["login", "twitter"], usage.FULL_USAGE),
        (["display"], usage.DISPLAY_USAGE),
        (["display", "toggle"], usage.DISPLAY_USAGE),
        (["display", "SHOW"], usage.DISPLAY_USAGE),
        (["display", "show", "extra"], usage.DISPLAY_USAGE),
        (["display", "hide", "--json"], usage.DISPLAY_USAGE),
        (["display", "--help"], usage.DISPLAY_USAGE),
        (["serve"], usage.FULL_USAGE),
        (["serve", "--port", "8080"], usage.FULL_USAGE),
        (["serve", "start"], usage.FULL_USAGE),
        (["serve", "stop"], usage.FULL_USAGE),
        (["serve", "restart"], usage.FULL_USAGE),
        (["server"], usage.SERVE_USAGE),
        (["server", "--port", "8080"], usage.SERVE_USAGE),
        (["server", "run"], usage.SERVE_USAGE),
        (["server", "status"], usage.SERVE_USAGE),
        (["server", "start", "stop"], usage.SERVE_USAGE),
        (["server", "restart", "extra"], usage.SERVE_USAGE),
        (["server", "--port", "8080", "start"], usage.SERVE_USAGE),
        (["server", "start", "--foo"], usage.SERVE_USAGE),
        (["server", "start", "--help"], usage.SERVE_USAGE),
        (["server", "start", "--port"], usage.SERVE_USAGE),
        (["server", "restart", "--playwright-core", "/p"], usage.SERVE_USAGE),
        (["server", "start", "--playwright-core", "/p"], usage.SERVE_USAGE),
        (["server", "start", "--port=8080"], usage.SERVE_USAGE),
        (["server", "start", "--port", "0"], usage.SERVE_USAGE),
        (["server", "start", "--port", "65536"], usage.SERVE_USAGE),
        (["server", "start", "--port", "9" * 5000], usage.SERVE_USAGE),
        (["server", "restart", "--port", "8080", "--port", "8081"], usage.SERVE_USAGE),
        (["server", "start", "--port", "8080", "--port", "8081"], usage.SERVE_USAGE),
        (["server", "stop", "--port", "8080", "--port", "8081"], usage.SERVE_USAGE),
        (["server", "start", "--port", "abc"], usage.SERVE_USAGE),
        (["server", "start", "--port", "1.5"], usage.SERVE_USAGE),
        (["server", "start", "--port", "-1"], usage.SERVE_USAGE),
        (["server", "start", "--port", "+8080"], usage.SERVE_USAGE),
        (["server", "start", "--port", "80_80"], usage.SERVE_USAGE),
        (["server", "start", "--port", "１２３"], usage.SERVE_USAGE),
        (["server", "start", "--port", ""], usage.SERVE_USAGE),
        (["server", "start", "--port", "--playwright-core"], usage.SERVE_USAGE),
        (["server", "restart", "--port", "0", "--port", "9379"], usage.SERVE_USAGE),
        (["server", "start", "--port", "x"], usage.SERVE_USAGE),
        (["server", "start", "--port", "65536", "--port", "9379"], usage.SERVE_USAGE),
        (["server", "stop", "--port", "1.5", "--port", "9379"], usage.SERVE_USAGE),
        (["server", "stop", "--playwright-core", "/p"], usage.SERVE_USAGE),
        (["mcp", "extra"], usage.MCP_USAGE),
        (["mcp", "--json"], usage.MCP_USAGE),
        (["mcp", "--help"], usage.MCP_USAGE),
        (["setup", "extra"], usage.SETUP_USAGE),
        (["setup", "--help"], usage.SETUP_USAGE),
    ],
)
def test_parse_args_raises_usage_error_with_matching_usage(
    argv: list[str],
    expected_usage: str,
) -> None:
    with pytest.raises(UsageError) as exc_info:
        parse_args(argv)

    assert exc_info.value.usage == expected_usage, f"argv={argv!r}"
