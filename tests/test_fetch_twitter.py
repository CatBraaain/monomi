from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from stealthserp.fetch import twitter as twitter_module
from stealthserp.fetch.router import route_url
from stealthserp.fetch.runner import execute_fetch
from stealthserp.fetch.twitter import (
    MISSING_TWITTER_COOKIES_ERROR,
    TWIFORK_TIMEOUT_SEC,
    fetch_fxtwitter,
    fetch_twifork,
)
from stealthserp.fetch.types import (
    BackendFailedError,
    FetchFailedError,
    FetchFallback,
    HttpResponseData,
)

TWEET_URL = "https://x.com/alice/status/1234567890"
USER_URL = "https://x.com/alice"
SEARCH_URL = "https://x.com/search?q=stealthserp+cli"
LIVE_SEARCH_URL = "https://x.com/search?q=stealthserp+cli&f=live"


class FakeHttpClient:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class FakeTwikitClient:
    def __init__(
        self,
        *,
        tweet: Any = None,
        user: Any = None,
        user_tweets: list[Any] | None = None,
        search_tweets: list[Any] | None = None,
        delay_sec: float = 0.0,
        error: Exception | None = None,
    ) -> None:
        self.http = FakeHttpClient()
        self.cookies: dict[str, str] = {}
        self._tweet = tweet
        self._user = user
        self._user_tweets = user_tweets if user_tweets is not None else []
        self._search_tweets = search_tweets if search_tweets is not None else []
        self._delay_sec = delay_sec
        self._error = error
        self.calls: list[tuple[Any, ...]] = []

    def set_cookies(self, cookies: dict[str, str]) -> None:
        self.cookies = cookies

    async def _maybe_delay_or_fail(self) -> None:
        assert self.cookies == {"auth_token": "tok123", "ct0": "csrf456"}
        if self._delay_sec > 0:
            await asyncio.sleep(self._delay_sec)
        if self._error is not None:
            raise self._error

    async def get_tweet_by_id(self, tweet_id: str) -> Any:
        self.calls.append(("get_tweet_by_id", tweet_id))
        await self._maybe_delay_or_fail()
        return self._tweet

    async def get_user_by_screen_name(self, screen_name: str) -> Any:
        self.calls.append(("get_user_by_screen_name", screen_name))
        await self._maybe_delay_or_fail()
        return self._user

    async def get_user_tweets(self, user_id: str, tweet_type: str, count: int = 40) -> list[Any]:
        self.calls.append(("get_user_tweets", user_id, tweet_type, count))
        await self._maybe_delay_or_fail()
        return self._user_tweets

    async def search_tweet(self, query: str, product: str, count: int = 20) -> list[Any]:
        self.calls.append(("search_tweet", query, product, count))
        await self._maybe_delay_or_fail()
        return self._search_tweets


def _install_fake_client(monkeypatch: pytest.MonkeyPatch, client: FakeTwikitClient) -> None:
    monkeypatch.setitem(sys.modules, "twikit", SimpleNamespace(Client=lambda _language: client))


@pytest.fixture(autouse=True)
def isolate_twitter_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("stealthserp.paths.get_cache_dir", lambda: tmp_path)


def _write_valid_cookies(tmp_path: Path) -> None:
    cookie_path = tmp_path / "twitter-cookies.json"
    cookie_path.write_text(
        json.dumps({"auth_token": "tok123", "ct0": "csrf456"}),
        encoding="utf-8",
    )


def test_twitter_constants_and_lazy_twikit_import() -> None:
    assert TWIFORK_TIMEOUT_SEC == 120.0
    assert (
        MISSING_TWITTER_COOKIES_ERROR == "No Twitter cookies found. Run: stealthserp login twitter"
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, stealthserp.fetch.twitter; assert 'twikit' not in sys.modules",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr


async def test_fetch_fxtwitter_renders_full_tweet_with_iso_date_stats_media_poll_and_quote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_urls: list[str] = []

    payload = {
        "code": 200,
        "tweet": {
            "text": "Hello from fxtwitter!",
            "author": {"name": "Alice", "screen_name": "alice"},
            "created_at": "Sat Aug 01 00:00:00 +0000 2026",
            "likes": 10,
            "retweets": 4,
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
    }

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        requested_urls.append(url)
        return HttpResponseData(status_code=200, text=json.dumps(payload), url=url, headers={})

    monkeypatch.setattr(twitter_module, "fetch_http", fake_fetch_http)
    route = route_url("https://mobile.twitter.com/alice/status/1234567890?s=20")

    outcome = await fetch_fxtwitter(route)

    assert requested_urls == ["https://api.fxtwitter.com/status/1234567890"]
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
        "Quoted text"
    )
    assert "999 views" not in outcome.body


async def test_fetch_fxtwitter_omits_missing_posted_and_stats_and_supports_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "tweet": {
            "text": "Minimal tweet",
            "author": {"name": "Alice", "screen_name": "alice"},
            "poll": {"options": [{"label": "Option A", "votes": 12}]},
        }
    }

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        return HttpResponseData(status_code=200, text=json.dumps(payload), url=url, headers={})

    monkeypatch.setattr(twitter_module, "fetch_http", fake_fetch_http)
    route = route_url(TWEET_URL)

    outcome = await fetch_fxtwitter(route)

    assert "- Posted:" not in outcome.body
    assert "- Stats:" not in outcome.body
    assert "## Poll\n\n- Option A: 12" in outcome.body


async def test_fetch_fxtwitter_formats_created_timestamp_as_iso8601(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "tweet": {
            "text": "Timestamped tweet",
            "author": {"name": "Alice", "screen_name": "alice"},
            "created_timestamp": 1785542400,
        }
    }

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        return HttpResponseData(status_code=200, text=json.dumps(payload), url=url, headers={})

    monkeypatch.setattr(twitter_module, "fetch_http", fake_fetch_http)
    route = route_url(TWEET_URL)

    outcome = await fetch_fxtwitter(route)

    assert "- Posted: 2026-08-01T00:00:00Z" in outcome.body


async def test_fxtwitter_omits_missing_author_text_and_incomplete_poll_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "tweet": {
            "likes": 0,
            "quote": {"text": "Quote only"},
            "poll": {"options": [{"label": "Pending"}, {"votes": 5}]},
        }
    }

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        return HttpResponseData(status_code=200, text=json.dumps(payload), url=url, headers={})

    monkeypatch.setattr(twitter_module, "fetch_http", fake_fetch_http)

    outcome = await fetch_fxtwitter(route_url(TWEET_URL))
    assert outcome.body == (
        f"- URL: {TWEET_URL}\n- Stats: 0 likes\n\n## Poll\n\n- Pending"
        "\n\n## Quoted tweet\n\nQuote only"
    )


async def test_fetch_fxtwitter_raises_when_response_has_no_tweet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        return HttpResponseData(
            status_code=200,
            text=json.dumps({"code": 404}),
            url=url,
            headers={},
        )

    monkeypatch.setattr(twitter_module, "fetch_http", fake_fetch_http)
    route = route_url(TWEET_URL)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_fxtwitter(route)

    assert exc_info.value.error == "error: fxtwitter returned no tweet (code 404)"


@pytest.mark.parametrize(
    "cookie_content",
    [
        None,
        "",
        "   \n  ",
        "{not valid json",
        "{}",
        "[]",
        '[{"name": "only_name"}]',
        '[{"name": "auth_token", "value": "fixture"}]',
        '"just a string"',
    ],
)
async def test_fetch_twifork_fails_with_missing_cookies_error_for_absent_or_invalid_cookie_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cookie_content: str | None,
) -> None:
    cookie_path = tmp_path / "twitter-cookies.json"
    if cookie_content is not None:
        cookie_path.write_text(cookie_content, encoding="utf-8")

    def fail_if_client_created(_language: str) -> Any:
        raise AssertionError("twikit client should not be created without valid cookies")

    monkeypatch.setitem(sys.modules, "twikit", SimpleNamespace(Client=fail_if_client_created))
    route = route_url(TWEET_URL)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_twifork(route)

    assert exc_info.value.error == MISSING_TWITTER_COOKIES_ERROR


async def test_fetch_twifork_tweet_renders_body_poll_quote_and_replies_and_closes_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_valid_cookies(tmp_path)

    fake_tweet = SimpleNamespace(
        text="Truncated...",
        full_text="Full note tweet text",
        user=SimpleNamespace(name="Alice", screen_name="alice"),
        created_at="Sat Aug 01 00:00:00 +0000 2026",
        favorite_count=15,
        retweet_count=3,
        reply_count=2,
        media=[
            SimpleNamespace(media_url="https://pbs.twimg.com/media/pic.png", url="https://t.co/x")
        ],
        poll=SimpleNamespace(choices=[{"number": "1", "label": "Tea", "count": "9"}]),
        quote=SimpleNamespace(
            full_text="Quoted full text",
            text="Quoted short",
            user=SimpleNamespace(name="Carol", screen_name="carol"),
        ),
        replies=[
            SimpleNamespace(
                full_text="First reply",
                text="First reply",
                user=SimpleNamespace(name="Bob", screen_name="bob"),
                media=[SimpleNamespace(media_url="https://example.com/reply.jpg")],
            )
        ],
    )
    fake_client = FakeTwikitClient(tweet=fake_tweet)

    _install_fake_client(monkeypatch, fake_client)
    route = route_url(TWEET_URL)

    outcome = await fetch_twifork(route)

    assert fake_client.cookies == {"auth_token": "tok123", "ct0": "csrf456"}
    assert fake_client.calls == [("get_tweet_by_id", "1234567890")]
    assert fake_client.http.closed is True
    assert outcome.body == (
        "# Alice (@alice)\n"
        "\n"
        "- Posted: 2026-08-01T00:00:00Z\n"
        f"- URL: {TWEET_URL}\n"
        "- Stats: 15 likes, 3 retweets, 2 replies\n"
        "\n"
        "## Tweet\n"
        "\n"
        "Full note tweet text\n"
        "- Media: https://pbs.twimg.com/media/pic.png\n"
        "\n"
        "## Poll\n"
        "\n"
        "- Tea: 9\n"
        "\n"
        "## Quoted tweet\n"
        "\n"
        "- Author: Carol (@carol)\n"
        "\n"
        "Quoted full text\n"
        "\n"
        "## Replies (1 retrieved)\n"
        "\n"
        "### 1. Bob (@bob)\n"
        "\n"
        "First reply"
    )


async def test_fetch_twifork_user_fetches_profile_and_tweets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_valid_cookies(tmp_path)
    fake_client = FakeTwikitClient(
        user=SimpleNamespace(
            id="42",
            name="Alice Dev",
            screen_name="alice",
            description="Building tools\nin Python",
        ),
        user_tweets=[
            SimpleNamespace(
                text="First tweet",
                user=SimpleNamespace(name="Alice Dev", screen_name="alice"),
                media=[SimpleNamespace(url="https://pbs.twimg.com/media/u1.jpg")],
            )
        ],
    )

    _install_fake_client(monkeypatch, fake_client)
    route = route_url(USER_URL)

    outcome = await fetch_twifork(route)

    assert fake_client.calls == [
        ("get_user_by_screen_name", "alice"),
        ("get_user_tweets", "42", "Tweets", 40),
    ]
    assert fake_client.http.closed is True
    assert outcome.body == (
        "# Alice Dev (@alice)\n"
        "\n"
        f"- URL: {USER_URL}\n"
        "- Bio: Building tools in Python\n"
        "\n"
        "## Tweets (1 retrieved)\n"
        "\n"
        "### 1. Alice Dev (@alice)\n"
        "\n"
        "First tweet\n"
        "- Media: https://pbs.twimg.com/media/u1.jpg"
    )


@pytest.mark.parametrize("search_url", [SEARCH_URL, LIVE_SEARCH_URL])
async def test_fetch_twifork_search_uses_only_query_and_preserves_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    search_url: str,
) -> None:
    _write_valid_cookies(tmp_path)
    fake_client = FakeTwikitClient(
        search_tweets=[
            SimpleNamespace(
                text="Found tweet",
                user=SimpleNamespace(name="Dave", screen_name="dave"),
                media=[],
            )
        ]
    )

    _install_fake_client(monkeypatch, fake_client)
    route = route_url(search_url)

    outcome = await fetch_twifork(route)

    assert fake_client.calls == [("search_tweet", "stealthserp cli", "Top", 20)]
    assert fake_client.http.closed is True
    assert outcome.body == (
        "# Twitter search: stealthserp cli\n"
        "\n"
        f"- URL: {search_url}\n"
        "\n"
        "## Tweets (1 retrieved)\n"
        "\n"
        "### 1. Dave (@dave)\n"
        "\n"
        "Found tweet"
    )


async def test_twifork_omits_missing_authors_and_body_placeholders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_valid_cookies(tmp_path)
    fake_client = FakeTwikitClient(
        tweet=SimpleNamespace(
            text="Original",
            replies=[SimpleNamespace(text="Anonymous reply")],
            quote=SimpleNamespace(user=SimpleNamespace(name="Quinn")),
        )
    )
    _install_fake_client(monkeypatch, fake_client)

    outcome = await fetch_twifork(route_url(TWEET_URL))
    assert outcome.body == (
        f"- URL: {TWEET_URL}\n\n## Tweet\n\nOriginal"
        "\n\n## Quoted tweet\n\n- Author: Quinn"
        "\n\n## Replies (1 retrieved)\n\nAnonymous reply"
    )


@pytest.mark.parametrize("source", ["twikit", "httpx"])
async def test_twifork_reports_only_http_status_without_response_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    _write_valid_cookies(tmp_path)
    if source == "twikit":
        error = RuntimeError('status: 403, message: "private body\nsecond line"')
    else:
        error = httpx.HTTPStatusError(
            "private body", request=httpx.Request("GET", TWEET_URL), response=httpx.Response(403)
        )
    fake_client = FakeTwikitClient(error=error)
    _install_fake_client(monkeypatch, fake_client)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_twifork(route_url(TWEET_URL))
    assert exc_info.value.error == "http 403"
    assert exc_info.value.stage_failures == ("http 403",)
    assert fake_client.http.closed


async def test_fetch_twifork_maps_timeout_and_closes_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_valid_cookies(tmp_path)
    fake_client = FakeTwikitClient(delay_sec=1.0)

    monkeypatch.setattr(twitter_module, "TWIFORK_TIMEOUT_SEC", 0.02)
    _install_fake_client(monkeypatch, fake_client)
    route = route_url(TWEET_URL)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_twifork(route)

    assert exc_info.value.error == "timeout"
    assert fake_client.http.closed is True


async def test_fetch_twifork_formats_client_exception_and_closes_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_valid_cookies(tmp_path)
    fake_client = FakeTwikitClient(error=RuntimeError("rate limit exceeded\ntry later"))

    _install_fake_client(monkeypatch, fake_client)
    route = route_url(TWEET_URL)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_twifork(route)

    assert exc_info.value.error == "error: rate limit exceeded try later"
    assert fake_client.http.closed is True


@pytest.mark.parametrize("cookies_saved", [True, False])
async def test_execute_fetch_uses_twifork_first_with_cookies_or_after_fxtwitter_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cookies_saved: bool,
) -> None:
    if cookies_saved:
        _write_valid_cookies(tmp_path)
    fake_client = FakeTwikitClient(
        tweet=SimpleNamespace(
            text="Recovered tweet",
            user=SimpleNamespace(name="Alice", screen_name="alice"),
            replies=[],
        )
    )

    async def failing_fetch_http(_url: str, **_kwargs: Any) -> HttpResponseData:
        _write_valid_cookies(tmp_path)
        raise BackendFailedError("http 503")

    monkeypatch.setattr(twitter_module, "fetch_http", failing_fetch_http)
    _install_fake_client(monkeypatch, fake_client)

    response = await execute_fetch(TWEET_URL)

    assert response.backend == "twifork"
    assert response.url == TWEET_URL
    assert response.title == "Alice (@alice)"
    expected_fallbacks = (
        [] if cookies_saved else [FetchFallback(backend="fxtwitter", error="http 503")]
    )
    assert response.fallbacks == expected_fallbacks
    assert fake_client.calls == [("get_tweet_by_id", "1234567890")]
    assert "## Replies (0 retrieved)" in response.body


@pytest.mark.parametrize("invalid_file", [False, True])
async def test_execute_fetch_falls_back_to_fxtwitter_when_saved_cookies_fail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    invalid_file: bool,
) -> None:
    if invalid_file:
        (tmp_path / "twitter-cookies.json").write_text("{invalid", encoding="utf-8")
    else:
        _write_valid_cookies(tmp_path)
    fake_client = FakeTwikitClient(error=RuntimeError("expired"))
    _install_fake_client(monkeypatch, fake_client)

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        return HttpResponseData(
            status_code=200, text='{"tweet":{"text":"Public tweet"}}', url=url, headers={}
        )

    monkeypatch.setattr(twitter_module, "fetch_http", fake_fetch_http)
    response = await execute_fetch(TWEET_URL)

    assert response.backend == "fxtwitter"
    assert "Public tweet" in response.body
    expected_error = MISSING_TWITTER_COOKIES_ERROR if invalid_file else "error: expired"
    assert response.fallbacks == [FetchFallback(backend="twifork", error=expected_error)]


async def test_execute_fetch_reports_both_failures_in_public_first_order_without_cookies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_fetch_http(_url: str, **_kwargs: Any) -> HttpResponseData:
        raise BackendFailedError("http 503")

    monkeypatch.setattr(twitter_module, "fetch_http", failing_fetch_http)
    with pytest.raises(FetchFailedError) as exc_info:
        await execute_fetch(TWEET_URL)

    assert exc_info.value.failures == [
        FetchFallback(backend="fxtwitter", error="http 503"),
        FetchFallback(backend="twifork", error=MISSING_TWITTER_COOKIES_ERROR),
    ]
