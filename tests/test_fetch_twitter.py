from __future__ import annotations

import json
from typing import Any

import pytest

from stealthweb.fetch import twitter as twitter_module
from stealthweb.fetch.router import route_url
from stealthweb.fetch.runner import execute_fetch
from stealthweb.fetch.twitter import fetch_fxtwitter
from stealthweb.fetch.types import (
    BackendFailedError,
    FetchFailedError,
    FetchFallback,
    HttpResponseData,
)

TWEET_URL = "https://x.com/alice/status/1234567890"
CONVERSATION_API_URL = "https://api.fxtwitter.com/2/conversation/1234567890"


def _conversation_payload(status: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"status": status, "thread": [status], "replies": [], "code": 200, **extra}


def _fake_fetch_http(payload: dict[str, Any]) -> Any:
    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        return HttpResponseData(status_code=200, text=json.dumps(payload), url=url, headers={})

    return fake_fetch_http


async def test_fetch_fxtwitter_renders_full_tweet_with_iso_date_stats_media_poll_quote_and_replies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_urls: list[str] = []

    payload = _conversation_payload(
        {
            "text": "Hello from fxtwitter!",
            "author": {"name": "Alice", "screen_name": "alice"},
            "created_at": "Sat Aug 01 00:00:00 +0000 2026",
            "likes": 10,
            "reposts": 4,
            "replies": 2,
            "views": 999,
            "media": {
                "all": [
                    {"type": "photo", "url": "https://pbs.twimg.com/media/one.jpg"},
                    {"type": "photo", "url": "https://pbs.twimg.com/media/two.jpg"},
                ]
            },
            "poll": {
                "choices": [
                    {"label": "Yes", "count": 7},
                    {"label": "No", "count": 3},
                ]
            },
            "quote": {
                "text": "Quoted text",
                "author": {"name": "Bob", "screen_name": "bob"},
            },
        },
        replies=[
            {
                "text": "First reply",
                "author": {"name": "Bob", "screen_name": "bob"},
                "media": {"all": [{"url": "https://pbs.twimg.com/media/reply.jpg"}]},
            },
            {"text": "Second reply", "author": {"name": "Carol", "screen_name": "carol"}},
        ],
    )

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        requested_urls.append(url)
        return HttpResponseData(status_code=200, text=json.dumps(payload), url=url, headers={})

    monkeypatch.setattr(twitter_module, "fetch_http", fake_fetch_http)
    route = route_url("https://mobile.twitter.com/alice/status/1234567890?s=20")

    outcome = await fetch_fxtwitter(route)

    assert requested_urls == [CONVERSATION_API_URL]
    assert outcome.body == (
        "# Alice (@alice)\n"
        "\n"
        "- Posted: 2026-08-01T00:00:00Z\n"
        f"- URL: {TWEET_URL}\n"
        "- Stats: 10 likes, 4 retweets, 2 replies\n"
        "\n"
        "## Tweet\n"
        "\n"
        "Hello from fxtwitter!\n"
        "- Media: https://pbs.twimg.com/media/one.jpg\n"
        "- Media: https://pbs.twimg.com/media/two.jpg\n"
        "\n"
        "## Poll\n"
        "\n"
        "- Yes: 7\n"
        "- No: 3\n"
        "\n"
        "## Quoted tweet\n"
        "\n"
        "- Author: Bob (@bob)\n"
        "\n"
        "Quoted text\n"
        "\n"
        "## Replies (2 retrieved)\n"
        "\n"
        "### 1. Bob (@bob)\n"
        "\n"
        "First reply\n"
        "\n"
        "### 2. Carol (@carol)\n"
        "\n"
        "Second reply"
    )
    assert "999 views" not in outcome.body


async def test_fetch_fxtwitter_omits_missing_posted_and_stats_and_supports_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _conversation_payload(
        {
            "text": "Minimal tweet",
            "author": {"name": "Alice", "screen_name": "alice"},
            "poll": {"options": [{"label": "Option A", "votes": 12}]},
        }
    )

    monkeypatch.setattr(twitter_module, "fetch_http", _fake_fetch_http(payload))
    route = route_url(TWEET_URL)

    outcome = await fetch_fxtwitter(route)

    assert "- Posted:" not in outcome.body
    assert "- Stats:" not in outcome.body
    assert "## Poll\n\n- Option A: 12" in outcome.body


async def test_fetch_fxtwitter_formats_created_timestamp_as_iso8601(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _conversation_payload(
        {
            "text": "Timestamped tweet",
            "author": {"name": "Alice", "screen_name": "alice"},
            "created_timestamp": 1785542400,
        }
    )

    monkeypatch.setattr(twitter_module, "fetch_http", _fake_fetch_http(payload))
    route = route_url(TWEET_URL)

    outcome = await fetch_fxtwitter(route)

    assert "- Posted: 2026-08-01T00:00:00Z" in outcome.body


async def test_fxtwitter_omits_missing_author_text_and_incomplete_poll_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _conversation_payload(
        {
            "likes": 0,
            "quote": {"text": "Quote only"},
            "poll": {"options": [{"label": "Pending"}, {"votes": 5}]},
        }
    )

    monkeypatch.setattr(twitter_module, "fetch_http", _fake_fetch_http(payload))

    outcome = await fetch_fxtwitter(route_url(TWEET_URL))
    assert outcome.body == (
        f"- URL: {TWEET_URL}\n- Stats: 0 likes\n\n## Poll\n\n- Pending"
        "\n\n## Quoted tweet\n\nQuote only\n\n## Replies (0 retrieved)"
    )


@pytest.mark.parametrize("replies_member", ["missing", "null"])
async def test_fetch_fxtwitter_reports_zero_replies_when_replies_are_missing_or_null(
    monkeypatch: pytest.MonkeyPatch,
    replies_member: str,
) -> None:
    payload = _conversation_payload({"text": "Lone tweet", "author": {"screen_name": "alice"}})
    if replies_member == "null":
        payload["replies"] = None
    else:
        del payload["replies"]

    monkeypatch.setattr(twitter_module, "fetch_http", _fake_fetch_http(payload))

    outcome = await fetch_fxtwitter(route_url(TWEET_URL))

    assert outcome.body.endswith("## Replies (0 retrieved)")
    assert "###" not in outcome.body


async def test_fetch_fxtwitter_raises_when_response_has_no_tweet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "status": None,
        "thread": None,
        "replies": None,
        "author": None,
        "cursor": None,
        "code": 404,
    }

    monkeypatch.setattr(twitter_module, "fetch_http", _fake_fetch_http(payload))
    route = route_url(TWEET_URL)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_fxtwitter(route)

    assert exc_info.value.error == "error: fxtwitter returned no tweet (code 404)"


async def test_execute_fetch_returns_tweet_without_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _conversation_payload(
        {"text": "Public tweet", "author": {"name": "Alice", "screen_name": "alice"}}
    )
    monkeypatch.setattr(twitter_module, "fetch_http", _fake_fetch_http(payload))

    response = await execute_fetch("https://twitter.com/alice/status/1234567890?s=20")

    assert response.backend == "fxtwitter"
    assert response.url == TWEET_URL
    assert response.title == "Alice (@alice)"
    assert response.fallbacks == []
    assert "## Tweet\n\nPublic tweet" in response.body


async def test_execute_fetch_reports_fxtwitter_failure_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_fetch_http(_url: str, **_kwargs: Any) -> HttpResponseData:
        raise BackendFailedError("http 503")

    monkeypatch.setattr(twitter_module, "fetch_http", failing_fetch_http)

    with pytest.raises(FetchFailedError) as exc_info:
        await execute_fetch(TWEET_URL)

    assert exc_info.value.failures == [FetchFallback(backend="fxtwitter", error="http 503")]
    assert str(exc_info.value) == "Fetch failed: fxtwitter: http 503"
