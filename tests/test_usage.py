from pathlib import Path

import pytest

from stealthserp import usage

SPEC_PATH = Path(__file__).resolve().parent.parent / "SPEC.md"

EXPECTED_FULL_USAGE = (
    'usage: stealthserp search "<query>" [--lang <code>] [--engine <name>] [--json]\n'
    "       stealthserp fetch <url> [--json]\n"
    "       stealthserp login twitter\n"
    "       stealthserp display show\n"
    "       stealthserp display hide\n"
    "       stealthserp serve [--port <port>] [--playwright-core <path>]\n"
    "       stealthserp serve start [--port <port>] [--playwright-core <path>]\n"
    "       stealthserp serve stop [--port <port>]\n"
    "       stealthserp serve restart [--port <port>] [--playwright-core <path>]\n"
    "       stealthserp mcp"
)


def test_full_usage_matches_expected_ten_lines() -> None:
    assert usage.FULL_USAGE == EXPECTED_FULL_USAGE
    assert len(usage.FULL_USAGE.splitlines()) == 10


def test_full_usage_matches_spec_markdown_block() -> None:
    spec_text = SPEC_PATH.read_text(encoding="utf-8")
    usage_marker = "usage:\n\n```\n"
    start = spec_text.index(usage_marker) + len(usage_marker)
    end = spec_text.index("\n```", start)
    spec_usage_block = spec_text[start:end]

    assert usage.FULL_USAGE == spec_usage_block


def test_search_usage_matches_spec() -> None:
    assert (
        usage.SEARCH_USAGE
        == 'usage: stealthserp search "<query>" [--lang <code>] [--engine <name>] [--json]'
    )


def test_fetch_usage_matches_spec() -> None:
    assert usage.FETCH_USAGE == "usage: stealthserp fetch <url> [--json]"


def test_login_usage_matches_spec() -> None:
    assert usage.LOGIN_USAGE == "usage: stealthserp login twitter"


def test_display_usage_matches_spec() -> None:
    assert usage.DISPLAY_USAGE == (
        "usage: stealthserp display show\n       stealthserp display hide"
    )


def test_serve_usage_matches_spec() -> None:
    expected = (
        "usage: stealthserp serve [--port <port>] [--playwright-core <path>]\n"
        "       stealthserp serve start [--port <port>] [--playwright-core <path>]\n"
        "       stealthserp serve stop [--port <port>]\n"
        "       stealthserp serve restart [--port <port>] [--playwright-core <path>]"
    )
    assert usage.SERVE_USAGE == expected


def test_mcp_usage_matches_spec() -> None:
    assert usage.MCP_USAGE == "usage: stealthserp mcp"


@pytest.mark.parametrize(
    "subcommand_usage",
    [
        usage.SEARCH_USAGE,
        usage.FETCH_USAGE,
        usage.LOGIN_USAGE,
        usage.DISPLAY_USAGE,
        usage.SERVE_USAGE,
        usage.MCP_USAGE,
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
