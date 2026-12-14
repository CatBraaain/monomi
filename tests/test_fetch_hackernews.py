import httpx
import pytest

from stealthserp.fetch.format import extract_title_from_markdown
from stealthserp.fetch.hackernews import fetch_hackernews
from stealthserp.fetch.router import route_url
from stealthserp.fetch.types import BackendFailedError


async def test_fetch_hackernews_renders_link_story_and_nested_comment_tree() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "id": 12345,
                "title": "Show HN: Fast Parser",
                "author": "alice",
                "url": "https://example.com/fast-parser",
                "points": 210,
                "text": None,
                "children": [
                    {
                        "id": 20001,
                        "author": "bob",
                        "text": "<p>Top comment</p>",
                        "children": [
                            {
                                "id": 20002,
                                "author": "carol",
                                "text": "Level 1 reply<p>Second paragraph",
                                "children": [
                                    {
                                        "id": 20003,
                                        "author": "dave",
                                        "text": "Level 2 reply",
                                        "children": [
                                            {
                                                "id": 20004,
                                                "author": "erin",
                                                "text": "Level 3 reply",
                                                "children": [],
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
        )

    route = route_url("https://news.ycombinator.com/item?id=12345&p=2")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_hackernews(route, client=client)

    assert seen_urls == ["https://hn.algolia.com/api/v1/items/12345"]
    assert outcome.url == "https://news.ycombinator.com/item?id=12345"
    assert extract_title_from_markdown(outcome.body) == "Show HN: Fast Parser"
    expected_body = (
        "# Show HN: Fast Parser\n\n"
        "- Author: alice\n"
        "- URL: https://news.ycombinator.com/item?id=12345\n"
        "- Link: https://example.com/fast-parser\n"
        "- Points: 210\n"
        "- Comments: 4\n\n"
        "## Comments (4 retrieved)\n\n"
        "### 1. bob\n\n"
        "Top comment\n\n"
        "### 2. carol\n\n"
        "> Level 1 reply\n"
        ">\n"
        "> Second paragraph\n\n"
        "### 3. dave\n\n"
        "> > Level 2 reply\n\n"
        "### 4. erin\n\n"
        "> > > Level 3 reply"
    )
    assert outcome.body == expected_body


async def test_fetch_hackernews_renders_ask_hn_post_and_decodes_html_safely() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": 99999,
                "title": "Ask HN: Best HTML parser?",
                "author": "asker",
                "url": None,
                "points": 55,
                "text": (
                    "Compare &lt;div&gt; &amp; &#x27;quotes&#x27; with "
                    '<a href="https://example.com/docs" rel="nofollow">docs</a>'
                    "<p>Also check <i>italic</i> and <code>inline()</code>"
                    "<p><pre><code>x = 1\ny = 2\n</code></pre>"
                ),
                "children": [],
            },
        )

    route = route_url("https://news.ycombinator.com/item?id=99999")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_hackernews(route, client=client)

    assert "- Link:" not in outcome.body
    expected_body = (
        "# Ask HN: Best HTML parser?\n\n"
        "- Author: asker\n"
        "- URL: https://news.ycombinator.com/item?id=99999\n"
        "- Points: 55\n"
        "- Comments: 0\n\n"
        "## Post\n\n"
        "Compare <div> & 'quotes' with [docs](https://example.com/docs)\n\n"
        "Also check *italic* and `inline()`\n\n"
        "```\n"
        "x = 1\n"
        "y = 2\n"
        "```\n\n"
        "## Comments (0 retrieved)"
    )
    assert outcome.body == expected_body


async def test_fetch_hackernews_skips_deleted_comments_and_preserves_nested_children() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": 777,
                "title": "Thread with deleted node",
                "author": "poster",
                "points": 10,
                "children": [
                    {
                        "id": 778,
                        "author": None,
                        "text": None,
                        "children": [
                            {
                                "id": 779,
                                "author": "survivor",
                                "text": (
                                    'See <a href="https://example.org/a">'
                                    "https:&#x2F;&#x2F;example.org&#x2F;a</a>"
                                ),
                                "children": [],
                            }
                        ],
                    }
                ],
            },
        )

    route = route_url("https://news.ycombinator.com/item?id=777")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_hackernews(route, client=client)

    assert "- Comments: 1\n" in outcome.body
    assert "## Comments (1 retrieved)\n\n### 1. survivor\n\n> See https://example.org/a" in (
        outcome.body
    )


@pytest.mark.parametrize(
    ("query_id", "expected_path"),
    [
        ("", b"/api/v1/items/"),
        ("a%2Fb%3Fc%23d+e%25", b"/api/v1/items/a%2Fb%3Fc%23d%20e%25"),
        ("%2E%2E", b"/api/v1/items/%2E%2E"),
        (".", b"/api/v1/items/%2E"),
    ],
)
async def test_fetch_hackernews_encodes_item_id_as_one_segment(
    query_id: str, expected_path: bytes
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "hn.algolia.com"
        assert request.url.raw_path == expected_path
        assert not request.url.fragment
        return httpx.Response(200, json={"children": [{"text": "Reply"}]})

    route = route_url(f"https://news.ycombinator.com/item?id={query_id}")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_hackernews(route, client=client)

    assert not outcome.body.startswith("# ")
    assert "unknown" not in outcome.body
    assert outcome.body.endswith("Reply")


async def test_fetch_hackernews_raises_backend_failed_error_on_http_and_invalid_json() -> None:
    route = route_url("https://news.ycombinator.com/item?id=404")

    def http_error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    async with httpx.AsyncClient(transport=httpx.MockTransport(http_error_handler)) as client:
        with pytest.raises(BackendFailedError) as http_exc:
            await fetch_hackernews(route, client=client)
    assert http_exc.value.error == "http 502"

    def bad_json_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not-json")

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_json_handler)) as client:
        with pytest.raises(BackendFailedError) as json_exc:
            await fetch_hackernews(route, client=client)
    assert json_exc.value.error.startswith("error: ")
