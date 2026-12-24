from pathlib import Path

import pytest

from stealthweb import usage

SPEC_PATH = Path(__file__).resolve().parent.parent / "SPEC.md"

EXPECTED_FULL_USAGE = (
    'usage: stealthweb search "<query>" [--lang <code>] [--json]\n'
    "       stealthweb fetch <url> [--format <format>] [--no-adapters] [--cookies <file>]\n"
    "       stealthweb crawl <url> [--format <format>] [--output-dir <dir>] [--depth <n>] [--external-depth <n>] [--internal-host-regex <pattern>] [--include-url-regex <pattern>] [--exclude-url-regex <pattern>] [--limit <n>] [--respect-robots] [--concurrency <n>] [--interval <sec>]\n"
    "       stealthweb display show\n"
    "       stealthweb display hide\n"
    "       stealthweb server start [--port <port>]\n"
    "       stealthweb server stop [--port <port>]\n"
    "       stealthweb server restart [--port <port>]\n"
    "       stealthweb browse [<args>...]\n"
    "       stealthweb skill <dir>\n"
    "       stealthweb mcp\n"
    "       stealthweb setup"
)


def test_full_usage_matches_expected_twelve_lines() -> None:
    assert usage.FULL_USAGE == EXPECTED_FULL_USAGE
    assert len(usage.FULL_USAGE.splitlines()) == 12


def test_full_usage_matches_spec_markdown_block() -> None:
    spec_text = SPEC_PATH.read_text(encoding="utf-8")
    usage_marker = "usage:\n\n```\n"
    start = spec_text.index(usage_marker) + len(usage_marker)
    end = spec_text.index("\n```", start)
    spec_usage_block = spec_text[start:end]

    assert usage.FULL_USAGE == spec_usage_block


def test_search_usage_matches_spec() -> None:
    assert usage.SEARCH_USAGE == 'usage: stealthweb search "<query>" [--lang <code>] [--json]'


def test_fetch_usage_matches_spec() -> None:
    assert usage.FETCH_USAGE == (
        "usage: stealthweb fetch <url> [--format <format>] [--no-adapters] [--cookies <file>]"
    )


def test_crawl_usage_matches_spec() -> None:
    assert usage.CRAWL_USAGE == (
        "usage: stealthweb crawl <url> [--format <format>] [--output-dir <dir>] [--depth <n>] [--external-depth <n>] "
        "[--internal-host-regex <pattern>] [--include-url-regex <pattern>] [--exclude-url-regex <pattern>] "
        "[--limit <n>] [--respect-robots] [--concurrency <n>] [--interval <sec>]"
    )


def test_display_usage_matches_spec() -> None:
    assert usage.DISPLAY_USAGE == ("usage: stealthweb display show\n       stealthweb display hide")


def test_server_usage_matches_spec() -> None:
    expected = (
        "usage: stealthweb server start [--port <port>]\n"
        "       stealthweb server stop [--port <port>]\n"
        "       stealthweb server restart [--port <port>]"
    )
    assert usage.SERVE_USAGE == expected


def test_skill_usage_matches_spec() -> None:
    assert usage.SKILL_USAGE == "usage: stealthweb skill <dir>"


def test_mcp_usage_matches_spec() -> None:
    assert usage.MCP_USAGE == "usage: stealthweb mcp"


def test_setup_usage_matches_spec() -> None:
    assert usage.SETUP_USAGE == "usage: stealthweb setup"


@pytest.mark.parametrize(
    "subcommand_usage",
    [
        usage.SEARCH_USAGE,
        usage.FETCH_USAGE,
        usage.CRAWL_USAGE,
        usage.DISPLAY_USAGE,
        usage.SERVE_USAGE,
        usage.SKILL_USAGE,
        usage.MCP_USAGE,
        usage.SETUP_USAGE,
    ],
)
def test_subcommand_usage_lines_come_from_full_usage(subcommand_usage: str) -> None:
    full_body_lines = [_strip_usage_prefix(line) for line in usage.FULL_USAGE.splitlines()]
    sub_body_lines = [_strip_usage_prefix(line) for line in subcommand_usage.splitlines()]

    for body_line in sub_body_lines:
        assert body_line in full_body_lines, f"missing line: {body_line!r}"


def _strip_usage_prefix(line: str) -> str:
    if line.startswith("usage: "):
        return line.removeprefix("usage: ")
    if line.startswith("       "):
        return line.removeprefix("       ")
    raise AssertionError(f"unexpected usage line prefix: {line!r}")
