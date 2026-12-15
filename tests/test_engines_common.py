from typing import Any, cast

import pytest

from stealthserp.engines import (
    ENGINE_ORDER,
    SearchResult,
    deduplicate_and_limit,
    get_engine,
    normalize_lang,
    normalize_whitespace,
)
from stealthserp.engines.common import decode_url_path, parse_url


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a  b", "a b"),
        ("  a\n\tb \n", "a b"),
        ("a\u0085b", "a b"),
        ("\u0085a\u0085", "a"),
        ("a\u00a0b", "a b"),
        ("a\ufeffb", "a\ufeffb"),
        ("\ufeffa\ufeff", "\ufeffa\ufeff"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_normalize_whitespace_handles_unicode_spaces_and_preserves_bom(
    text: str,
    expected: str,
) -> None:
    assert normalize_whitespace(text) == expected, f"text={text!r}"


@pytest.mark.parametrize(
    ("raw_lang", "expected"),
    [
        (None, None),
        ("", ""),
        ("   ", "   "),
        ("JA", "ja"),
        (" En ", " en "),
        ("fr", "fr"),
        ("XX", "xx"),
    ],
)
def test_normalize_lang_only_lowercases(raw_lang: str | None, expected: str | None) -> None:
    assert normalize_lang(raw_lang) == expected, f"raw_lang={raw_lang!r}"


def test_deduplicate_and_limit_keeps_first_url_reranks_and_caps_at_ten() -> None:
    raw_results = [
        SearchResult(rank=50, title="First", url="https://example.test/0", snippet="s0"),
        SearchResult(rank=51, title="Duplicate", url="https://example.test/0", snippet="dup"),
        *[
            SearchResult(
                rank=100 + index,
                title=f"Title {index}",
                url=f"https://example.test/{index}",
                snippet=f"Snippet {index}",
            )
            for index in range(1, 14)
        ],
    ]

    actual = deduplicate_and_limit(raw_results)

    assert len(actual) == 10
    assert [item.rank for item in actual] == list(range(1, 11))
    assert actual[0] == SearchResult(
        rank=1, title="First", url="https://example.test/0", snippet="s0"
    )
    assert actual[9].url == "https://example.test/9"


def test_deduplicate_and_limit_respects_custom_and_non_positive_limits() -> None:
    items = [
        SearchResult(rank=3, title="One", url="https://example.test/1", snippet=""),
        SearchResult(rank=4, title="Two", url="https://example.test/2", snippet=""),
        SearchResult(rank=5, title="Three", url="https://example.test/3", snippet=""),
    ]

    assert deduplicate_and_limit(items, limit=2) == [
        SearchResult(rank=1, title="One", url="https://example.test/1", snippet=""),
        SearchResult(rank=2, title="Two", url="https://example.test/2", snippet=""),
    ]
    assert deduplicate_and_limit(items, limit=0) == []
    assert deduplicate_and_limit(items, limit=-1) == []


@pytest.mark.parametrize(
    ("pathname", "expected"),
    [
        ("/ck/a", "/ck/a"),
        ("/%63k/a", "/ck/a"),
        ("/%63%6B%2F%61", "/ck/a"),
        ("/ck/%ZZ", None),
        ("/ck/%2", None),
        ("/ck/%FF", None),
    ],
)
def test_decode_url_path_decodes_valid_sequences_and_rejects_malformed_ones(
    pathname: str,
    expected: str | None,
) -> None:
    assert decode_url_path(pathname) == expected, f"pathname={pathname!r}"


def test_parse_url_resolves_absolute_and_relative_urls() -> None:
    absolute = parse_url("https://example.test/a")
    relative = parse_url("/path?x=1", "https://example.test/dir")

    assert absolute is not None
    assert absolute.geturl() == "https://example.test/a"
    assert relative is not None
    assert relative.geturl() == "https://example.test/path?x=1"


@pytest.mark.parametrize("bad_url", ["not a url", "http://[invalid", "http://example.test:bad/"])
def test_parse_url_returns_none_for_invalid_urls(bad_url: str) -> None:
    assert parse_url(bad_url) is None, f"bad_url={bad_url!r}"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://WWW.Example.com:8080/?q=x#top", "example.com"),
        ("https://www.example.com//docs/%E2%9C%93%2Fpage//?q=1", "example.com › docs › ✓ › page"),
        ("https://example.com/goto?url=x", "example.com › goto"),
        ("https://example.com/" + "a" * 44, "example.com › " + "a" * 44),
        ("https://example.com/" + "a" * 45, "example.com › " + "a" * 43 + "…"),
        ("https://example.com/" + "✓" * 15, "example.com › " + "✓" * 14 + "…"),
        ("/relative", ""),
    ],
)
def test_display_url_uses_decoded_path_and_truncates_on_utf8_boundaries(
    url: str, expected: str
) -> None:
    result = SearchResult(rank=1, title="Title", url=url)
    assert result.display_url == expected


@pytest.mark.parametrize(
    ("cite", "source", "expected"),
    [
        ("https://www.Acme.org ›  docs › › install", "Reddit", "acme.org › docs › install"),
        ("//www.acme.org/docs/install", "", "acme.org › docs › install"),
        ("bücher.de › docs", "", "xn--bcher-kva.de › docs"),
        ("161.1K views", "YouTube · Channel", "youtube.com"),
        ("", "www.acme.org:443", "acme.org"),
        ("https://acme.org@other.org › docs", "", ""),
        ("unknown.invalid", "Unknown brand", ""),
        ("bad_name.org", "", ""),
    ],
)
def test_display_url_uses_valid_attribution_for_wrappers(
    cite: str, source: str, expected: str
) -> None:
    result = SearchResult(
        rank=1,
        title="Title",
        url="https://www.google.com/goto?url=opaque",
        cite=cite,
        source_name=source,
    )
    assert result.display_url == expected


def test_registry_exposes_engines_in_spec_order() -> None:
    assert ENGINE_ORDER == ("google", "duckduckgo", "bing")

    for name in ENGINE_ORDER:
        spec = get_engine(name)
        assert spec.name == name
        assert len(spec.ready_selectors) > 0
        assert callable(spec.build_url)
        assert callable(spec.parse_html)


def test_registry_raises_value_error_for_unknown_engine() -> None:
    with pytest.raises(ValueError, match="Unknown search engine"):
        get_engine(cast(Any, "yahoo"))
