from __future__ import annotations

import json
from typing import Any

import pytest

from stealthserp.fetch import reddit as reddit_module
from stealthserp.fetch.reddit import (
    build_reddit_embed_url,
    build_reddit_rss_url,
    fetch_reddit,
    parse_reddit_atom,
)
from stealthserp.fetch.router import route_url
from stealthserp.fetch.runner import execute_fetch
from stealthserp.fetch.types import (
    BackendFailedError,
    FetchFailedError,
    FetchFallback,
    HttpResponseData,
)

REDDIT_POST_URL = "https://www.reddit.com/r/python/comments/abc123/my_post_slug/"
REDDIT_SHORT_URL = "https://www.reddit.com/r/python/comments/abc123/"

SAMPLE_NAMESPACED_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <updated>2026-03-02T12:00:00+00:00</updated>
  <entry>
    <id>t3_abc123</id>
    <title>Using &amp; Testing Python</title>
    <author><name>/u/alice</name></author>
    <updated>2026-03-01T12:00:00+00:00</updated>
    <content type="html">&lt;!-- SC_OFF --&gt;&lt;div class="md"&gt;&lt;p&gt;Hello &lt;strong&gt;world&lt;/strong&gt; and &lt;a href="https://example.com"&gt;docs&lt;/a&gt;.&lt;/p&gt;&lt;blockquote&gt;&lt;p&gt;Quoted line&lt;/p&gt;&lt;/blockquote&gt;&lt;/div&gt;&lt;!-- SC_ON --&gt;</content>
  </entry>
  <entry>
    <id>t1_c1</id>
    <title>Comment 1</title>
    <author><name>/u/bob</name></author>
    <content type="html">&lt;p&gt;First &lt;code&gt;reply&lt;/code&gt;.&lt;/p&gt;</content>
  </entry>
  <entry>
    <id>t1_c2</id>
    <title>Comment 2</title>
    <content type="html">&lt;ul&gt;&lt;li&gt;Item one&lt;/li&gt;&lt;li&gt;Item two&lt;/li&gt;&lt;/ul&gt;</content>
  </entry>
</feed>
"""


def _ok_response(text: str, url: str = REDDIT_POST_URL) -> HttpResponseData:
    return HttpResponseData(status_code=200, text=text, url=url, headers={})


def test_build_reddit_rss_and_embed_urls_match_normalized_path() -> None:
    assert build_reddit_rss_url(REDDIT_POST_URL) == f"{REDDIT_POST_URL}.rss"
    assert build_reddit_rss_url(REDDIT_SHORT_URL) == f"{REDDIT_SHORT_URL}.rss"
    assert (
        build_reddit_embed_url(REDDIT_POST_URL)
        == "https://embed.reddit.com/r/python/comments/abc123/my_post_slug/"
    )
    assert (
        build_reddit_embed_url(REDDIT_SHORT_URL)
        == "https://embed.reddit.com/r/python/comments/abc123/"
    )


async def test_fetch_reddit_parses_rss_feed_and_short_circuits_later_stages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_calls: list[tuple[str, dict[str, str] | None]] = []

    async def fake_fetch_http(
        url: str,
        *,
        params: dict[str, str] | None = None,
        **_kwargs: Any,
    ) -> HttpResponseData:
        requested_calls.append((url, params))
        return _ok_response(SAMPLE_NAMESPACED_ATOM, url=url)

    monkeypatch.setattr(reddit_module, "fetch_http", fake_fetch_http)
    route = route_url("https://old.reddit.com/r/python/comments/abc123/my_post_slug?sort=new")

    outcome = await fetch_reddit(route)

    assert requested_calls == [
        (f"{REDDIT_POST_URL}.rss", {"limit": "500", "sort": "top"}),
    ]
    assert outcome.stage_failures == ()
    assert outcome.body == (
        "# Using & Testing Python\n"
        "\n"
        "- Author: u/alice\n"
        f"- Permalink: {REDDIT_POST_URL}\n"
        "- Updated: 2026-03-02T12:00:00+00:00\n"
        "- Comments: 2 fetched\n"
        "\n"
        "## Post\n"
        "\n"
        "Hello **world** and [docs](https://example.com).\n"
        "\n"
        "> Quoted line\n"
        "\n"
        "## Comments (2 retrieved)\n"
        "\n"
        "Scores and reply hierarchy are not exposed by Reddit RSS.\n"
        "\n"
        "### 1. u/bob\n"
        "\n"
        "First `reply`.\n"
        "\n"
        "- Item one\n"
        "- Item two"
    )


def test_parse_reddit_atom_caps_comments_at_five_hundred() -> None:
    comment_entries = "".join(
        f"<entry><id>t1_c{index}</id><name>/u/user{index}</name>"
        f"<content>&lt;p&gt;Body {index}&lt;/p&gt;</content></entry>"
        for index in range(520)
    )
    xml = (
        "<feed>"
        "<entry><id>t3_abc123</id><title>Many comments</title>"
        "<content>&lt;p&gt;Post&lt;/p&gt;</content></entry>"
        f"{comment_entries}"
        "</feed>"
    )

    feed = parse_reddit_atom(xml)

    assert feed is not None
    assert len(feed.comments) == 500
    assert feed.comments[0].entry_id == "t1_c0"
    assert feed.comments[-1].entry_id == "t1_c499"


async def test_fetch_reddit_falls_back_to_embed_and_records_rss_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_urls: list[str] = []

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        requested_urls.append(url)
        if url.endswith(".rss"):
            raise BackendFailedError("http 403")
        return _ok_response(
            """
            <html><body>
              <h1 id="embed-title">Embed Post Title</h1>
              <a href="https://www.reddit.com/u/carol">u/carol</a>
              <div id="embed-body"><p>Body from embed.</p></div>
              <span>1,234 comments</span>
            </body></html>
            """,
            url=url,
        )

    monkeypatch.setattr(reddit_module, "fetch_http", fake_fetch_http)
    route = route_url(REDDIT_SHORT_URL)

    outcome = await fetch_reddit(route)

    assert requested_urls == [
        f"{REDDIT_SHORT_URL}.rss",
        "https://embed.reddit.com/r/python/comments/abc123/",
    ]
    assert outcome.stage_failures == ("http 403",)
    assert outcome.body == (
        "# Embed Post Title\n"
        "\n"
        "- Author: u/carol\n"
        f"- Permalink: {REDDIT_SHORT_URL}\n"
        "- Comments: unavailable (Reddit displays 1234)\n"
        "\n"
        "## Post\n"
        "\n"
        "Body from embed."
    )
    assert "## Comments" not in outcome.body


async def test_fetch_reddit_falls_back_to_oembed_when_rss_and_embed_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_calls: list[tuple[str, dict[str, str] | None]] = []

    async def fake_fetch_http(
        url: str,
        *,
        params: dict[str, str] | None = None,
        **_kwargs: Any,
    ) -> HttpResponseData:
        requested_calls.append((url, params))
        if url.endswith(".rss"):
            raise BackendFailedError("http 429")
        if "embed.reddit.com" in url:
            raise BackendFailedError("timeout")
        return _ok_response(
            json.dumps({"title": "oEmbed Title", "author_name": "u/dave"}),
            url=url,
        )

    monkeypatch.setattr(reddit_module, "fetch_http", fake_fetch_http)
    route = route_url(REDDIT_SHORT_URL)

    outcome = await fetch_reddit(route)

    assert len(requested_calls) == 3
    assert requested_calls[2] == ("https://www.reddit.com/oembed", {"url": REDDIT_SHORT_URL})
    assert outcome.stage_failures == ("http 429", "timeout")
    assert outcome.body == (
        "# oEmbed Title\n"
        "\n"
        "- Author: u/dave\n"
        f"- Permalink: {REDDIT_SHORT_URL}\n"
        "- Comments: unavailable"
    )


async def test_fetch_reddit_omits_missing_optional_fields_in_oembed_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        if "/oembed" in url:
            return _ok_response(json.dumps({"title": "Title Without Author"}), url=url)
        return _ok_response("<html>not reddit content</html>", url=url)

    monkeypatch.setattr(reddit_module, "fetch_http", fake_fetch_http)
    route = route_url(REDDIT_SHORT_URL)

    outcome = await fetch_reddit(route)

    assert "- Author:" not in outcome.body
    assert "- Updated:" not in outcome.body
    assert "- Comments: unavailable" in outcome.body
    assert outcome.stage_failures == (
        "error: invalid Reddit RSS feed",
        "error: invalid Reddit embed response",
    )


async def test_fetch_reddit_raises_with_all_stage_failures_when_every_stage_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        if url.endswith(".rss"):
            raise BackendFailedError("http 403")
        if "embed.reddit.com" in url:
            raise BackendFailedError("timeout")
        raise BackendFailedError("http 503")

    monkeypatch.setattr(reddit_module, "fetch_http", fake_fetch_http)
    route = route_url(REDDIT_SHORT_URL)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_reddit(route)

    assert exc_info.value.error == "http 503"
    assert exc_info.value.stage_failures == ("http 403", "timeout", "http 503")


@pytest.mark.parametrize(
    ("metadata", "summary"),
    [
        ("", "0 fetched"),
        ("<thr:total>42</thr:total>", "0 fetched / 42 displayed"),
        ('<link rel="replies" thr:count="0"/>', "0 fetched / 0 displayed"),
    ],
)
async def test_reddit_only_uses_explicit_post_reply_counts_and_feed_timestamp(
    monkeypatch: pytest.MonkeyPatch, metadata: str, summary: str
) -> None:
    calls = []

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        calls.append(url)
        return _ok_response(
            '<feed xmlns:thr="http://purl.org/syndication/thread/1.0">'
            "<entry><id>t3_abc123</id><updated>2026-03-01</updated>"
            f"{metadata}<content>About 10 comments</content></entry></feed>"
        )

    monkeypatch.setattr(reddit_module, "fetch_http", fake_fetch_http)
    outcome = await fetch_reddit(route_url(REDDIT_SHORT_URL))

    assert calls == [f"{REDDIT_SHORT_URL}.rss"]
    assert outcome.body.startswith(
        f"- Permalink: {REDDIT_SHORT_URL}\n- Comments: {summary}\n\n## Post\n\nAbout 10 comments"
    )


async def test_execute_fetch_records_reddit_stage_failures_and_uses_last_on_total_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        if url.endswith(".rss"):
            raise BackendFailedError("http 403")
        if "embed.reddit.com" in url:
            return _ok_response('<h1 id="embed-title">Embed OK</h1>5 comments', url=url)
        raise AssertionError("oembed should not be called")

    monkeypatch.setattr(reddit_module, "fetch_http", fake_fetch_http)

    response = await execute_fetch(REDDIT_SHORT_URL)

    assert response.backend == "reddit"
    assert response.title == "Embed OK"
    assert response.fallbacks == [FetchFallback(backend="reddit", error="http 403")]

    async def always_fail(url: str, **_kwargs: Any) -> HttpResponseData:
        if url.endswith(".rss"):
            raise BackendFailedError("http 403")
        if "embed.reddit.com" in url:
            raise BackendFailedError("http 404")
        raise BackendFailedError("http 500")

    monkeypatch.setattr(reddit_module, "fetch_http", always_fail)

    with pytest.raises(FetchFailedError) as exc_info:
        await execute_fetch(REDDIT_SHORT_URL)

    assert str(exc_info.value) == "Fetch failed: reddit: http 500"
