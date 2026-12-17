from dataclasses import replace
from typing import Any, cast

import pytest

from stealthweb.engines import (
    ENGINE_ORDER,
    SearchResult,
    deduplicate_and_limit,
    get_engine,
    normalize_lang,
    normalize_whitespace,
)
from stealthweb.engines.common import (
    ResultUrlResolution,
    decode_url_path,
    display_url_for_href,
    format_display_url,
    is_absolute_http_url,
    is_display_destination,
    join_url,
    split_url,
)

OPAQUE_GOTO = "https://www.google.com/goto?url=CAESopaque"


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


def test_split_url_resolves_absolute_and_relative_urls() -> None:
    absolute = split_url("https://example.test/a")
    relative = split_url("/path?x=1")

    assert absolute is not None
    assert absolute.geturl() == "https://example.test/a"
    assert relative is not None
    assert relative.geturl() == "/path?x=1"


def test_split_url_returns_none_for_invalid_urls() -> None:
    assert split_url("http://[invalid") is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.test/a", True),
        ("http://example.test", True),
        ("//example.test/a", False),
        ("/relative/path", False),
        ("https:///missing-host", False),
        ("https://example.test:bad/", False),
        ("https://example.test:99999/", False),
        ("https://target test/", False),
        ("javascript:void(0)", False),
        ("ftp://files.test/a", False),
    ],
)
def test_is_absolute_http_url_requires_scheme_host_and_valid_port(url: str, expected: bool) -> None:
    assert is_absolute_http_url(url) is expected, f"url={url!r}"


def test_split_url_returns_none_for_invalid_port() -> None:
    assert split_url("https://example.test:bad/") is None
    assert split_url("https://example.test:99999/") is None
    assert split_url("https://example.test:8443/") is not None


def test_join_url_returns_none_for_invalid_urls() -> None:
    assert join_url("https://www.google.com/search", "https://[invalid") is None
    assert join_url("https://[invalid", "/url") is None
    assert join_url("https://www.google.com/search", "/url?q=1") == "https://www.google.com/url?q=1"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://WWW.Example.com:8080/?q=x#top", "example.com"),
        ("https://www.example.com//docs/%E2%9C%93%2Fpage//?q=1", "example.com › docs › ✓ › page"),
        ("https://example.com/goto?url=x", "example.com › goto"),
        ("https://bücher.de/docs", "xn--bcher-kva.de › docs"),
        ("https://example.com/" + "a" * 44, "example.com › " + "a" * 44),
        ("https://example.com/" + "a" * 45, "example.com › " + "a" * 43 + "…"),
        ("https://example.com/" + "✓" * 15, "example.com › " + "✓" * 14 + "…"),
        ("https://example.org./p", "example.org › p"),
        ("https://[2001:db8::1]/docs", "2001:db8::1 › docs"),
        ("https://bad.example /", ""),
        ("https://bad.example%20/", ""),
        ("https://user@example.com/docs", ""),
        ("/relative", ""),
        ("https://bad_host.example/", ""),
        ("", ""),
    ],
)
def test_format_display_url_uses_decoded_path_and_truncates_on_utf8_boundaries(
    url: str, expected: str
) -> None:
    assert format_display_url(url) == expected, f"url={url!r}"


def test_search_result_derives_display_url_from_url_unless_given() -> None:
    derived = SearchResult(rank=1, title="Title", url="https://www.example.com/docs")
    omitted = SearchResult(rank=1, title="Title", url="https://example.com/x", display_url="")
    fixed = SearchResult(rank=1, title="Title", url=OPAQUE_GOTO, display_url="example.org")

    assert derived.display_url == "example.com › docs"
    assert omitted.display_url == ""
    assert fixed.display_url == "example.org"


def test_search_result_keeps_display_url_when_url_is_replaced_and_reranked() -> None:
    fixed = SearchResult(
        rank=7, title="Fixed", url=OPAQUE_GOTO, display_url="example.org › preview"
    )
    omitted = SearchResult(
        rank=8, title="Omitted", url="https://www.google.com/goto?url=CAESb", display_url=""
    )

    resolved = deduplicate_and_limit(
        [replace(fixed, url="https://target.test/a"), replace(omitted, url="https://target.test/b")]
    )

    assert resolved == [
        SearchResult(
            rank=1, title="Fixed", url="https://target.test/a", display_url="example.org › preview"
        ),
        SearchResult(rank=2, title="Omitted", url="https://target.test/b", display_url=""),
    ]


@pytest.mark.parametrize(
    ("cite", "site_name", "expected"),
    [
        ("https://www.Acme.org ›  docs › › install", "Reddit", "acme.org › docs › install"),
        ("//www.acme.org/docs/install", "", "acme.org › docs › install"),
        ("bücher.de › docs", "", "xn--bcher-kva.de › docs"),
        ("161.1K views", "YouTube · Channel", "youtube.com"),
        ("", "www.acme.org:443", "acme.org"),
        ("https://acme.org@other.org › docs", "", ""),
        ("unknown.invalid", "Unknown brand", "unknown.invalid"),
        ("bad_name.org", "", ""),
        ("2 年前", "Medium · Nijil N M", "medium.com"),
        ("2 years ago › help › post", "Reddit", "reddit.com › help › post"),
        ("2 years ago › help › post", "", ""),
        ("HTTPS://EXAMPLE.COM/docs", "", "example.com › docs"),
        ("www.example.org/docs", "Reddit", "example.org › docs"),
        ("www.example.org?lang=en", "Reddit", "example.org"),
        ("example.org#ref", "Reddit", "example.org"),
        ("[2001:db8::1]/docs", "", "2001:db8::1 › docs"),
        ("example.org › docs", "Reddit", "example.org › docs"),
        ("//WWW.Example.org./docs/", "", "example.org › docs"),
        (" ", " ", ""),
        ("", "Unknown brand", ""),
        ("", "X (formerly Twitter) · Channel", "x.com"),
        ("", "Stack Overflow", "stackoverflow.com"),
    ],
)
def test_display_url_for_opaque_redirect_uses_first_cite_then_first_site_name(
    cite: str, site_name: str, expected: str
) -> None:
    assert (
        display_url_for_href(OPAQUE_GOTO, "https://www.google.com/", cite=cite, site_name=site_name)
        == expected
    )


@pytest.mark.parametrize(
    ("site_name", "expected"),
    [
        ("Reddit", "reddit.com"),
        ("YouTube · Channel", "youtube.com"),
        ("LinkedIn", "linkedin.com"),
        ("Facebook", "facebook.com"),
        ("Instagram", "instagram.com"),
        ("X (formerly Twitter)", "x.com"),
        ("Quora", "quora.com"),
        ("Medium · Author", "medium.com"),
        ("GitHub", "github.com"),
        ("Wikipedia", "wikipedia.org"),
        ("TikTok", "tiktok.com"),
        ("Pinterest", "pinterest.com"),
        ("Amazon", "amazon.com"),
        ("Stack Overflow", "stackoverflow.com"),
        ("Unknown brand", ""),
    ],
)
def test_site_names_map_to_known_domains(site_name: str, expected: str) -> None:
    assert (
        display_url_for_href(OPAQUE_GOTO, "https://www.google.com/", site_name=site_name)
        == expected
    )


@pytest.mark.parametrize(
    ("cite", "expected"),
    [
        ("", ""),
        ("https://www.example.org › guides", "example.org › guides"),
        ("example.org › docs › install", "example.org › docs › install"),
    ],
)
def test_display_url_for_plain_relative_reference_requires_a_cite(cite: str, expected: str) -> None:
    display = display_url_for_href(
        "relative/path?from=serp", "https://www.google.com/search", cite=cite, site_name="Reddit"
    )

    assert display == expected, f"cite={cite!r}"


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("https://example.test/page?q=1", "example.test › page"),
        ("/url?url=https%3A%2F%2Ftarget.test%2Ffrom-url", "target.test › from-url"),
        ("https://www.google.com/url?q=https%3A%2F%2Ftarget.test%2Fq", "target.test › q"),
        (
            "https://www.bing.com/ck/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl",
            "publisher.test › page",
        ),
        ("https://duckduckgo.com/l/?uddg=https%3A%2F%2Ftarget.test%2Fuddg", "target.test › uddg"),
        (
            "/url?url=https://www.bing.com/ck/a&q=https://example.org/docs",
            "example.org › docs",
        ),
        ("https://m.google.com/url?q=https://target.test/mobile", "m.google.com › url"),
        ("https://www.bing.com/videos/riverview/relatedvideo?mid=1", ""),
        ("//external.test/url?q=https://target.test/", ""),
    ],
)
def test_display_url_for_href_prefers_the_usable_redirect_target(href: str, expected: str) -> None:
    assert display_url_for_href(href, "https://www.google.com/") == expected, f"href={href!r}"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://ok.org/docs", True),
        ("https://bad host.example/", False),
        ("https://bad.example%20/", False),
        ("https://[2001:db8::1]/docs", True),
        ("https://bad_host.example/", False),
        ("https://user@example.org/", False),
        ("https://www.google.com/url?q=https://example.org/", False),
        ("https://www.bing.com/videos/riverview/relatedvideo?mid=1", False),
    ],
)
def test_is_display_destination_requires_a_displayable_host(url: str, expected: bool) -> None:
    assert is_display_destination(url) is expected, f"url={url!r}"


def test_result_url_resolution_defaults_to_no_warning() -> None:
    resolution = ResultUrlResolution(results=[])

    assert resolution.warning is None
    assert resolution.results == []


def test_registry_exposes_engines_in_spec_order() -> None:
    assert ENGINE_ORDER == ("google", "startpage", "duckduckgo", "bing", "brave")

    for name in ENGINE_ORDER:
        spec = get_engine(name)
        assert spec.name == name
        assert len(spec.ready_selectors) > 0
        assert callable(spec.build_url)
        assert callable(spec.parse_html)


def test_registry_raises_value_error_for_unknown_engine() -> None:
    with pytest.raises(ValueError, match="Unknown search engine"):
        get_engine(cast(Any, "yahoo"))
