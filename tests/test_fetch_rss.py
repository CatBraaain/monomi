import httpx
import pytest

from stealthserp.fetch.format import extract_title_from_markdown
from stealthserp.fetch.router import route_url
from stealthserp.fetch.rss import fetch_rss
from stealthserp.fetch.runner import execute_fetch
from stealthserp.fetch.types import (
    BackendFailedError,
    BackendOutcome,
    FetchFallback,
    RouteMatch,
    RssNotFeedError,
)

RSS_20_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
     xmlns:dc="http://purl.org/dc/elements/1.1/"
     xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Example Engineering Blog</title>
    <item>
      <title>First Release</title>
      <dc:creator>Alice</dc:creator>
      <pubDate>Mon, 01 Jan 2025 00:00:00 GMT</pubDate>
      <link>https://example.com/blog/first-release</link>
      <description>Short excerpt</description>
      <content:encoded><![CDATA[<p>Hello <strong>world</strong> with <a href="https://example.com/docs">docs</a>.</p>]]></content:encoded>
    </item>
    <item>
      <title>Second Release</title>
      <link>https://example.com/blog/second-release</link>
      <description>Plain summary &amp; notes.</description>
    </item>
  </channel>
</rss>
"""

ATOM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom News</title>
  <entry>
    <title>Atom Entry One</title>
    <author><name>Bob</name><email>bob@example.com</email></author>
    <published>2025-02-01T10:00:00Z</published>
    <link rel="self" href="https://example.com/atom/1.xml"/>
    <link rel="alternate" href="https://example.com/posts/1"/>
    <content type="xhtml">
      <div xmlns="http://www.w3.org/1999/xhtml"><p>XHTML <em>body</em></p></div>
    </content>
  </entry>
</feed>
"""

RDF_10_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
         xmlns="http://purl.org/rss/1.0/"
         xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel rdf:about="https://example.com/rdf">
    <title>RDF Journal</title>
  </channel>
  <item rdf:about="https://example.com/rdf/item1">
    <title>RDF Entry</title>
    <link>https://example.com/rdf/item1</link>
    <dc:creator>Carol</dc:creator>
    <dc:date>2025-03-01</dc:date>
    <description>RDF summary text.</description>
  </item>
</rdf:RDF>
"""


async def test_fetch_rss_parses_rss_20_feed() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=RSS_20_XML)

    route = route_url("https://example.com/feed.xml")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_rss(route, client=client)

    assert outcome.url == "https://example.com/feed.xml"
    assert extract_title_from_markdown(outcome.body) == "Example Engineering Blog"
    expected_body = (
        "# Example Engineering Blog\n\n"
        "- URL: https://example.com/feed.xml\n"
        "- Entries: 2 retrieved\n\n"
        "## Entries (2 retrieved)\n\n"
        "### 1. First Release\n\n"
        "- Author: Alice\n"
        "- Published: Mon, 01 Jan 2025 00:00:00 GMT\n"
        "- Link: https://example.com/blog/first-release\n\n"
        "Hello **world** with [docs](https://example.com/docs).\n\n"
        "### 2. Second Release\n\n"
        "- Link: https://example.com/blog/second-release\n\n"
        "Plain summary & notes."
    )
    assert outcome.body == expected_body


async def test_fetch_rss_parses_atom_feed() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=ATOM_XML)

    route = route_url("https://example.com/atom.xml")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_rss(route, client=client)

    expected_body = (
        "# Atom News\n\n"
        "- URL: https://example.com/atom.xml\n"
        "- Entries: 1 retrieved\n\n"
        "## Entries (1 retrieved)\n\n"
        "### 1. Atom Entry One\n\n"
        "- Author: Bob\n"
        "- Published: 2025-02-01T10:00:00Z\n"
        "- Link: https://example.com/posts/1\n\n"
        "XHTML *body*"
    )
    assert outcome.body == expected_body


async def test_fetch_rss_parses_rdf_10_feed() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=RDF_10_XML)

    route = route_url("https://example.com/index.rdf")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_rss(route, client=client)

    expected_body = (
        "# RDF Journal\n\n"
        "- URL: https://example.com/index.rdf\n"
        "- Entries: 1 retrieved\n\n"
        "## Entries (1 retrieved)\n\n"
        "### 1. RDF Entry\n\n"
        "- Author: Carol\n"
        "- Published: 2025-03-01\n"
        "- Link: https://example.com/rdf/item1\n\n"
        "RDF summary text."
    )
    assert outcome.body == expected_body


async def test_fetch_rss_requests_original_url_and_omits_missing_titles_and_published() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://example.com/feed?q=a%2Fb&x=1&x=2"
        return httpx.Response(
            200,
            text=(
                "<feed><entry><updated>2025-02-01</updated>"
                "<summary>Only text</summary></entry></feed>"
            ),
        )

    route = RouteMatch(
        backends=("rss", "camoufox"),
        input_url="https://example.com/feed?q=a%2Fb&x=1&x=2",
        normalized_url="https://example.com/other",
        params={},
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_rss(route, client=client)

    assert outcome.url == "https://example.com/feed?q=a%2Fb&x=1&x=2"
    assert outcome.body == (
        "- URL: https://example.com/feed?q=a%2Fb&x=1&x=2\n"
        "- Entries: 1 retrieved\n\n## Entries (1 retrieved)\n\nOnly text"
    )


async def test_fetch_rss_limits_entries_to_twenty() -> None:
    items_xml = "".join(
        f"<item><title>Post {i}</title><link>https://example.com/{i}</link></item>"
        for i in range(1, 26)
    )
    large_feed = f"<rss version='2.0'><channel><title>Big Feed</title>{items_xml}</channel></rss>"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=large_feed)

    route = route_url("https://example.com/big.xml")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_rss(route, client=client)

    assert "- Entries: 20 retrieved\n" in outcome.body
    assert "## Entries (20 retrieved)\n" in outcome.body
    headings = [line for line in outcome.body.splitlines() if line.startswith("### ")]
    assert headings == [f"### {i}. Post {i}" for i in range(1, 21)]


@pytest.mark.parametrize(
    "non_feed_body",
    [
        "<!DOCTYPE html><html><head><title>Page</title></head><body><p>Hello</p></body></html>",
        '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><body>Hi</body></html>',
        '<?xml version="1.0"?><urlset><url><loc>https://example.com/</loc></url></urlset>',
        '<?xml version="1.0"?><rss version="2.0"><channel><title>Empty</title></channel></rss>',
        '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Empty</title></feed>',
        "<rss><channel><item></rss>",
        "   ",
    ],
)
async def test_fetch_rss_raises_rss_not_feed_error_for_non_feed_or_empty_feed(
    non_feed_body: str,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=non_feed_body)

    route = route_url("https://example.com/article")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RssNotFeedError):
            await fetch_rss(route, client=client)


async def test_fetch_rss_propagates_http_timeout_and_connection_errors_as_backend_failed() -> None:
    route = route_url("https://example.com/feed.xml")

    def status_500_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="internal error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(status_500_handler)) as client:
        with pytest.raises(BackendFailedError) as http_exc:
            await fetch_rss(route, client=client)
    assert http_exc.value.error == "http 500"

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("feed timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        with pytest.raises(BackendFailedError) as timeout_exc:
            await fetch_rss(route, client=client)
    assert timeout_exc.value.error == "timeout"

    def connect_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(connect_handler)) as client:
        with pytest.raises(BackendFailedError) as connect_exc:
            await fetch_rss(route, client=client)
    assert connect_exc.value.error == "error: connection refused"


async def test_execute_fetch_distinguishes_rss_not_feed_from_rss_http_failure() -> None:
    async def html_rss_handler(route: RouteMatch, _session: object) -> BackendOutcome:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html><body>Not a feed</body></html>")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_rss(route, client=client)

    async def failing_rss_handler(route: RouteMatch, _session: object) -> BackendOutcome:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="server error")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_rss(route, client=client)

    async def fake_camoufox(route: RouteMatch, _session: object) -> BackendOutcome:
        return BackendOutcome(
            body=f"# Web Page\n\n- URL: {route.input_url}\n\nArticle body",
            url=route.input_url,
        )

    html_response = await execute_fetch(
        "https://example.com/page",
        backend_overrides={"rss": html_rss_handler, "camoufox": fake_camoufox},
    )
    assert html_response.backend == "camoufox"
    assert html_response.fallbacks == []

    error_response = await execute_fetch(
        "https://example.com/down",
        backend_overrides={"rss": failing_rss_handler, "camoufox": fake_camoufox},
    )
    assert error_response.backend == "camoufox"
    assert error_response.fallbacks == [FetchFallback(backend="rss", error="http 500")]
