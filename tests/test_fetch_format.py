import pytest

from stealthweb.fetch.format import (
    extract_title_from_markdown,
    format_camoufox_markdown,
    format_fetch_json,
)
from stealthweb.fetch.types import BackendName, FetchFallback, FetchResponse


def test_extract_title_from_markdown_returns_first_h1_trimmed() -> None:
    markdown = "#   Main Title   \n\n## 1. Numbered Item\n\n# Second Title"
    assert extract_title_from_markdown(markdown) == "Main Title"


def test_extract_title_from_markdown_skips_blank_h1_and_uses_next_h1() -> None:
    markdown = "#    \n\n# Actual Title\n"
    assert extract_title_from_markdown(markdown) == "Actual Title"


def test_extract_title_from_markdown_prefers_h1_over_earlier_numbered_subheading() -> None:
    markdown = "## 1. Early Item\n\n# Later H1 Title\n"
    assert extract_title_from_markdown(markdown) == "Later H1 Title"


def test_extract_title_from_markdown_falls_back_to_numbered_h2() -> None:
    markdown = "Intro text\n\n## 1.   First Result  \n\n### 2. Second Result"
    assert extract_title_from_markdown(markdown) == "First Result"


def test_extract_title_from_markdown_falls_back_to_numbered_h3() -> None:
    markdown = "## Regular Heading\n\n### 12.   Third-Level Entry  \n"
    assert extract_title_from_markdown(markdown) == "Third-Level Entry"


def test_extract_title_from_markdown_returns_none_when_no_matching_heading_exists() -> None:
    markdown = "## Plain Heading\n\n#### 1. Too Deep\n\n#NoSpace\n\nJust body text."
    assert extract_title_from_markdown(markdown) is None


def test_format_camoufox_markdown_includes_h1_when_title_is_present() -> None:
    formatted = format_camoufox_markdown(
        "https://example.com/guide",
        "  Paragraph one.\n\nParagraph two.  ",
        "  Field\nGuide  ",
    )
    assert (
        formatted
        == "# Field Guide\n\n- URL: https://example.com/guide\n\nParagraph one.\n\nParagraph two."
    )


def test_format_camoufox_markdown_omits_h1_when_title_is_missing_or_blank() -> None:
    without_title = format_camoufox_markdown("https://example.com/guide", "Body text", None)
    with_blank_title = format_camoufox_markdown("https://example.com/guide", "Body text", "   ")
    expected = "- URL: https://example.com/guide\n\nBody text"
    assert without_title == expected
    assert with_blank_title == expected


def test_format_camoufox_markdown_drops_leading_h1_that_repeats_the_title() -> None:
    formatted = format_camoufox_markdown(
        "https://example.com/guide",
        "# Field Guide\n\nParagraph one.\n\n## Section\n\nParagraph two.",
        "Field Guide",
    )
    assert formatted == (
        "# Field Guide\n\n- URL: https://example.com/guide\n\n"
        "Paragraph one.\n\n## Section\n\nParagraph two."
    )


@pytest.mark.parametrize(
    "body",
    [
        "# Other Title\n\nParagraph one.",
        "# Field Guide: Part 2\n\nParagraph one.",
    ],
)
def test_format_camoufox_markdown_keeps_leading_h1_whose_text_differs_from_the_title(
    body: str,
) -> None:
    formatted = format_camoufox_markdown("https://example.com/guide", body, "Field Guide")
    assert formatted == f"# Field Guide\n\n- URL: https://example.com/guide\n\n{body}"


def test_format_camoufox_markdown_keeps_leading_h1_when_title_is_missing() -> None:
    formatted = format_camoufox_markdown(
        "https://example.com/guide", "# Field Guide\n\nParagraph one.", None
    )
    assert formatted == "- URL: https://example.com/guide\n\n# Field Guide\n\nParagraph one."


def test_format_camoufox_markdown_ends_with_url_line_when_only_the_title_heading_is_dropped() -> (
    None
):
    formatted = format_camoufox_markdown(
        "https://example.com/guide", "# Field Guide", "Field Guide"
    )
    assert formatted == "# Field Guide\n\n- URL: https://example.com/guide"


@pytest.mark.parametrize(
    ("backend", "display_name"),
    [
        ("reddit", "Reddit"),
        ("stackoverflow", "StackOverflow"),
        ("stackexchange", "StackExchange"),
        ("youtube", "YouTube"),
        ("fxtwitter", "Twitter"),
        ("twifork", "Twitter"),
        ("github", "GitHub"),
        ("gitlab", "GitLab"),
        ("devto", "DEV Community"),
        ("hackernews", "HackerNews"),
        ("wikipedia", "Wikipedia"),
        ("arxiv", "arXiv"),
        ("rss", "RSS"),
        ("camoufox", "camoufox+trafilatura"),
    ],
)
def test_format_fetch_json_uses_display_names_for_success_and_fallbacks(
    backend: BackendName, display_name: str
) -> None:
    response = FetchResponse(
        url="https://example.com/",
        backend=backend,
        title=None,
        body="Article",
        took_ms=10,
        fallbacks=[FetchFallback(backend=backend, error="timeout")],
    )
    payload = format_fetch_json(response)
    assert payload["backend"] == display_name
    assert payload["fallbacks"] == [{"backend": display_name, "error": "timeout"}]


def test_format_fetch_json_includes_title_and_fallbacks() -> None:
    response = FetchResponse(
        url="https://example.com/final",
        backend="camoufox",
        title="Example Field Guide",
        body="# Example Field Guide\n\n- URL: https://example.com/final\n\nBody",
        took_ms=345,
        fallbacks=[
            FetchFallback(backend="rss", error="http 500"),
            FetchFallback(backend="camoufox", error="captcha"),
        ],
    )
    assert format_fetch_json(response) == {
        "url": "https://example.com/final",
        "backend": "camoufox+trafilatura",
        "title": "Example Field Guide",
        "body": "# Example Field Guide\n\n- URL: https://example.com/final\n\nBody",
        "tookMs": 345,
        "fallbacks": [
            {"backend": "RSS", "error": "http 500"},
            {"backend": "camoufox+trafilatura", "error": "captcha"},
        ],
    }


def test_format_fetch_json_omits_missing_title_and_empty_fallbacks() -> None:
    response = FetchResponse(
        url="https://example.com/plain",
        backend="camoufox",
        title=None,
        body="- URL: https://example.com/plain\n\nBody",
        took_ms=12,
        fallbacks=[],
    )
    payload = format_fetch_json(response)
    assert "title" not in payload
    assert payload == {
        "url": "https://example.com/plain",
        "backend": "camoufox+trafilatura",
        "body": "- URL: https://example.com/plain\n\nBody",
        "tookMs": 12,
    }
