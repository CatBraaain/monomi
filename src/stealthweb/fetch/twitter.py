from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from stealthweb.fetch.format import format_error_reason
from stealthweb.fetch.http import HTTP_REQUEST_TIMEOUT_SEC, fetch_http
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, RouteMatch
from stealthweb.paths import get_twitter_cookies_path

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

TWIFORK_TIMEOUT_SEC = 120.0
MISSING_TWITTER_COOKIES_ERROR = "No Twitter cookies found. Run: stealthweb login twitter"

_FXTWITTER_API_BASE = "https://api.fxtwitter.com/status"
_TWIFORK_USER_TWEET_COUNT = 40
_TWIFORK_SEARCH_TWEET_COUNT = 20
_TWITTER_TIMESTAMP_FORMAT = "%a %b %d %H:%M:%S %z %Y"
_TWIKIT_HTTP_STATUS_RE = re.compile(r"^status: ([45]\d\d), message:")
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")
_CLIENT_CLOSE_ERRORS = (httpx.HTTPError, OSError, RuntimeError)


@dataclass(frozen=True)
class PollChoice:
    label: str
    votes: str


@dataclass(frozen=True)
class QuotedTweet:
    author_name: str
    screen_name: str
    text: str


@dataclass(frozen=True)
class ParsedTweet:
    author_name: str
    screen_name: str
    posted_iso: str | None
    likes: int | None
    retweets: int | None
    replies: int | None
    text: str
    media_urls: tuple[str, ...]
    poll_choices: tuple[PollChoice, ...]
    quote: QuotedTweet | None


async def fetch_fxtwitter(
    route: RouteMatch,
    session: BrowserSession | None = None,
) -> BackendOutcome:
    _ = session
    tweet_id = route.params.get("tweet_id")
    if not tweet_id:
        raise BackendFailedError("error: missing tweet_id")

    http_response = await fetch_http(
        f"{_FXTWITTER_API_BASE}/{tweet_id}",
        headers={"Accept": "application/json"},
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
    )
    parsed_tweet = parse_fxtwitter_response(http_response.text)
    markdown = render_tweet_markdown(
        tweet=parsed_tweet,
        permalink=route.normalized_url,
    )
    return BackendOutcome(body=markdown)


async def fetch_twifork(
    route: RouteMatch,
    session: BrowserSession | None = None,
) -> BackendOutcome:
    _ = session
    cookies = _load_twitter_cookies(get_twitter_cookies_path())
    try:
        async with asyncio.timeout(TWIFORK_TIMEOUT_SEC):
            from twikit import Client

            client = Client("en-US")
            try:
                client.set_cookies(cookies)
                markdown = await _fetch_via_twikit_client(client, route)
            finally:
                await _close_twikit_client(client)
    except BackendFailedError:
        raise
    except httpx.HTTPStatusError as exc:
        raise BackendFailedError(f"http {exc.response.status_code}") from None
    except Exception as exc:
        status = _TWIKIT_HTTP_STATUS_RE.match(str(exc))
        if status:
            raise BackendFailedError(f"http {status.group(1)}") from None
        raise BackendFailedError(format_error_reason(exc)) from exc

    return BackendOutcome(body=markdown)


def parse_fxtwitter_response(
    raw_json: str,
    *,
    fallback_screen_name: str | None = None,
) -> ParsedTweet:
    try:
        payload = json.loads(raw_json)
    except ValueError as exc:
        raise BackendFailedError("error: invalid fxtwitter JSON") from exc

    if not isinstance(payload, dict):
        raise BackendFailedError("error: fxtwitter returned no tweet")

    raw_tweet = payload.get("tweet")
    if not isinstance(raw_tweet, dict):
        code = payload.get("code")
        code_suffix = f" (code {code})" if code is not None else ""
        raise BackendFailedError(f"error: fxtwitter returned no tweet{code_suffix}")

    return _parse_fxtwitter_tweet(raw_tweet, fallback_screen_name=fallback_screen_name)


def render_tweet_markdown(
    *,
    tweet: ParsedTweet,
    permalink: str,
    replies: tuple[ParsedTweet, ...] | None = None,
) -> str:
    author = _format_author(tweet.author_name, tweet.screen_name)
    lines = [f"# {author}", ""] if author else []
    if tweet.posted_iso:
        lines.append(f"- Posted: {tweet.posted_iso}")
    lines.append(f"- URL: {permalink}")

    stats_line = _format_stats_line(tweet)
    if stats_line is not None:
        lines.append(f"- Stats: {stats_line}")

    if tweet.text or tweet.media_urls:
        lines.extend(["", "## Tweet", ""])
    if tweet.text:
        lines.append(tweet.text)
    for media_url in tweet.media_urls:
        lines.append(f"- Media: {media_url}")

    if tweet.poll_choices:
        lines.extend(["", "## Poll", ""])
        for choice in tweet.poll_choices:
            tally = f": {choice.votes}" if choice.votes else ""
            lines.append(f"- {choice.label}{tally}")

    if tweet.quote is not None:
        quote = tweet.quote
        author = _format_author(quote.author_name, quote.screen_name)
        if author or quote.text:
            lines.extend(["", "## Quoted tweet"])
        if author:
            lines.extend(["", f"- Author: {author}"])
        if quote.text:
            lines.extend(["", quote.text])

    if replies is not None:
        lines.extend(["", f"## Replies ({len(replies)} retrieved)"])
        for index, reply in enumerate(replies, start=1):
            lines.extend(_numbered_tweet(index, reply))

    return "\n".join(lines).strip()


def render_twitter_list_markdown(
    *,
    header: str,
    url: str,
    tweets: tuple[ParsedTweet, ...],
    bio: str | None = None,
) -> str:
    lines = [f"# {header}", ""] if header else []
    lines.append(f"- URL: {url}")
    if bio:
        lines.append(f"- Bio: {bio}")

    lines.extend(["", f"## Tweets ({len(tweets)} retrieved)"])
    for index, tweet in enumerate(tweets, start=1):
        lines.extend(_numbered_tweet(index, tweet))
        for media_url in tweet.media_urls:
            lines.append(f"- Media: {media_url}")

    return "\n".join(lines).strip()


def _format_author(name: str, screen_name: str) -> str:
    if name and screen_name:
        return f"{name} (@{screen_name})"
    return name or (f"@{screen_name}" if screen_name else "")


def _numbered_tweet(index: int, tweet: ParsedTweet) -> list[str]:
    author = _format_author(tweet.author_name, tweet.screen_name)
    lines = ["", f"### {index}. {author}"] if author else []
    if tweet.text:
        lines.extend(["", tweet.text])
    return lines


def _load_twitter_cookies(cookie_path: Path) -> dict[str, str]:
    try:
        raw_text = cookie_path.read_text(encoding="utf-8")
    except (FileNotFoundError, UnicodeDecodeError) as exc:
        raise BackendFailedError(MISSING_TWITTER_COOKIES_ERROR) from exc
    except OSError as exc:
        raise BackendFailedError(format_error_reason(exc)) from exc

    if not raw_text.strip():
        raise BackendFailedError(MISSING_TWITTER_COOKIES_ERROR)

    try:
        parsed_payload = json.loads(raw_text)
    except ValueError as exc:
        raise BackendFailedError(MISSING_TWITTER_COOKIES_ERROR) from exc

    cookies = _normalize_cookie_payload(parsed_payload)
    if not cookies:
        raise BackendFailedError(MISSING_TWITTER_COOKIES_ERROR)
    return cookies


def _normalize_cookie_payload(raw_payload: Any) -> dict[str, str]:
    if isinstance(raw_payload, dict):
        return {
            key: value
            for key, value in raw_payload.items()
            if isinstance(key, str) and bool(key) and isinstance(value, str)
        }

    return {}


async def _close_twikit_client(client: Any) -> None:
    http_client = getattr(client, "http", None)
    aclose = getattr(http_client, "aclose", None)
    if not callable(aclose):
        return

    try:
        close_result = aclose()
        if asyncio.iscoroutine(close_result):
            await close_result
    except _CLIENT_CLOSE_ERRORS as exc:
        print(f"Warning: failed to close twikit HTTP client: {exc}", file=sys.stderr)


async def _fetch_via_twikit_client(client: Any, route: RouteMatch) -> str:
    twitter_kind = route.params.get("twitter_kind")
    if twitter_kind == "tweet":
        return await _fetch_twifork_tweet(client, route)
    if twitter_kind == "user":
        return await _fetch_twifork_user(client, route)
    if twitter_kind == "search":
        return await _fetch_twifork_search(client, route)
    raise BackendFailedError(f"error: unsupported twitter route kind: {twitter_kind}")


async def _fetch_twifork_tweet(client: Any, route: RouteMatch) -> str:
    tweet_id = route.params.get("tweet_id")
    if not tweet_id:
        raise BackendFailedError("error: missing tweet_id")

    raw_tweet = await client.get_tweet_by_id(tweet_id)
    if raw_tweet is None:
        raise BackendFailedError(f"error: tweet not available: {tweet_id}")

    parsed_tweet = _extract_twikit_tweet(raw_tweet)
    raw_replies = getattr(raw_tweet, "replies", None)
    replies = _extract_twikit_tweet_sequence(raw_replies)
    return render_tweet_markdown(
        tweet=parsed_tweet,
        permalink=route.normalized_url,
        replies=replies,
    )


async def _fetch_twifork_user(client: Any, route: RouteMatch) -> str:
    screen_name = route.params.get("user")
    if not screen_name:
        raise BackendFailedError("error: missing Twitter username")

    user_obj = await client.get_user_by_screen_name(screen_name)
    user_id = getattr(user_obj, "id", None) if user_obj is not None else None
    if not user_id:
        raise BackendFailedError(f"error: user not found: {screen_name}")

    raw_tweets = await client.get_user_tweets(
        str(user_id),
        "Tweets",
        count=_TWIFORK_USER_TWEET_COUNT,
    )
    tweets = _extract_twikit_tweet_sequence(raw_tweets)
    resolved_name = _clean_single_line(getattr(user_obj, "name", "") or "")
    resolved_screen = _clean_single_line(getattr(user_obj, "screen_name", "") or "")
    header = _format_author(resolved_name or "", resolved_screen or "")
    raw_bio = getattr(user_obj, "description", None)
    bio = _clean_single_line(raw_bio) if isinstance(raw_bio, str) else None

    return render_twitter_list_markdown(
        header=header,
        url=route.normalized_url,
        tweets=tweets,
        bio=bio,
    )


async def _fetch_twifork_search(client: Any, route: RouteMatch) -> str:
    search_query = route.params.get("search_query")
    if not search_query:
        raise BackendFailedError("error: missing Twitter search query")

    raw_tweets = await client.search_tweet(
        search_query,
        "Top",
        count=_TWIFORK_SEARCH_TWEET_COUNT,
    )
    tweets = _extract_twikit_tweet_sequence(raw_tweets)
    return render_twitter_list_markdown(
        header=f"Twitter search: {search_query}",
        url=route.normalized_url,
        tweets=tweets,
    )


def _extract_twikit_tweet_sequence(raw_tweets: Any) -> tuple[ParsedTweet, ...]:
    if not isinstance(raw_tweets, Iterable) or isinstance(raw_tweets, (str, bytes)):
        return ()
    return tuple(_extract_twikit_tweet(item) for item in raw_tweets)


def _parse_fxtwitter_tweet(
    raw_tweet: Mapping[str, Any],
    *,
    fallback_screen_name: str | None = None,
) -> ParsedTweet:
    raw_author = raw_tweet.get("author")
    author_dict = raw_author if isinstance(raw_author, Mapping) else {}
    author_name = _extract_str_field(author_dict, "name") or ""
    screen_name = _extract_str_field(author_dict, "screen_name") or fallback_screen_name or ""

    posted_iso = _format_posted_iso8601(
        raw_tweet.get("created_at"),
        raw_tweet.get("created_timestamp"),
    )
    raw_text = raw_tweet.get("text")
    text = raw_text.strip() if isinstance(raw_text, str) else ""

    return ParsedTweet(
        author_name=author_name,
        screen_name=screen_name,
        posted_iso=posted_iso,
        likes=_parse_optional_int(raw_tweet.get("likes")),
        retweets=_parse_optional_int(raw_tweet.get("retweets")),
        replies=_parse_optional_int(raw_tweet.get("replies")),
        text=text,
        media_urls=_extract_fxtwitter_media_urls(raw_tweet.get("media")),
        poll_choices=_extract_fxtwitter_poll_choices(raw_tweet.get("poll")),
        quote=_extract_fxtwitter_quote(raw_tweet.get("quote")),
    )


def _extract_fxtwitter_media_urls(raw_media: Any) -> tuple[str, ...]:
    if not isinstance(raw_media, Mapping):
        return ()

    candidates = raw_media.get("all")
    if not isinstance(candidates, list):
        photos = raw_media.get("photos")
        videos = raw_media.get("videos")
        combined: list[Any] = []
        if isinstance(photos, list):
            combined.extend(photos)
        if isinstance(videos, list):
            combined.extend(videos)
        candidates = combined

    urls: list[str] = []
    for item in candidates:
        if not isinstance(item, Mapping):
            continue
        url = item.get("url")
        if isinstance(url, str) and url.strip():
            urls.append(url.strip())
    return tuple(urls)


def _extract_fxtwitter_poll_choices(raw_poll: Any) -> tuple[PollChoice, ...]:
    if not isinstance(raw_poll, Mapping):
        return ()

    raw_choices = raw_poll.get("choices")
    if not isinstance(raw_choices, list):
        raw_choices = raw_poll.get("options")
    return _parse_poll_choice_items(raw_choices)


def _extract_fxtwitter_quote(raw_quote: Any) -> QuotedTweet | None:
    if not isinstance(raw_quote, Mapping):
        return None
    raw_author = raw_quote.get("author")
    author_dict = raw_author if isinstance(raw_author, Mapping) else {}
    author_name = _extract_str_field(author_dict, "name") or ""
    screen_name = _extract_str_field(author_dict, "screen_name") or ""
    raw_text = raw_quote.get("text")
    text = raw_text.strip() if isinstance(raw_text, str) else ""
    return QuotedTweet(author_name=author_name, screen_name=screen_name, text=text)


def _extract_twikit_tweet(raw_tweet: Any) -> ParsedTweet:
    user = getattr(raw_tweet, "user", None)
    author_name = _clean_single_line(getattr(user, "name", "") or "") or ""
    screen_name = _clean_single_line(getattr(user, "screen_name", "") or "") or ""

    posted_iso = _format_posted_iso8601(getattr(raw_tweet, "created_at", None))
    raw_full_text = getattr(raw_tweet, "full_text", None)
    raw_text = (
        raw_full_text
        if isinstance(raw_full_text, str) and raw_full_text.strip()
        else getattr(raw_tweet, "text", None)
    )
    text = raw_text.strip() if isinstance(raw_text, str) else ""

    return ParsedTweet(
        author_name=author_name,
        screen_name=screen_name,
        posted_iso=posted_iso,
        likes=_parse_optional_int(getattr(raw_tweet, "favorite_count", None)),
        retweets=_parse_optional_int(getattr(raw_tweet, "retweet_count", None)),
        replies=_parse_optional_int(getattr(raw_tweet, "reply_count", None)),
        text=text,
        media_urls=_extract_twikit_media_urls(getattr(raw_tweet, "media", None)),
        poll_choices=_extract_twikit_poll_choices(getattr(raw_tweet, "poll", None)),
        quote=_extract_twikit_quote(getattr(raw_tweet, "quote", None)),
    )


def _extract_twikit_media_urls(raw_media: Any) -> tuple[str, ...]:
    if not isinstance(raw_media, Iterable) or isinstance(raw_media, (str, bytes)):
        return ()

    urls: list[str] = []
    for item in raw_media:
        media_url = getattr(item, "media_url", None) or getattr(item, "url", None)
        if isinstance(media_url, str) and media_url.strip():
            urls.append(media_url.strip())
    return tuple(urls)


def _extract_twikit_poll_choices(raw_poll: Any) -> tuple[PollChoice, ...]:
    if raw_poll is None:
        return ()

    raw_choices = getattr(raw_poll, "choices", None)
    if not isinstance(raw_choices, list):
        raw_choices = getattr(raw_poll, "options", None)
    return _parse_poll_choice_items(raw_choices)


def _parse_poll_choice_items(raw_choices: Any) -> tuple[PollChoice, ...]:
    if not isinstance(raw_choices, list):
        return ()

    choices: list[PollChoice] = []
    for item in raw_choices:
        if not isinstance(item, Mapping):
            continue
        raw_label = item.get("label")
        label = _clean_single_line(raw_label) if isinstance(raw_label, str) else None
        if not label:
            continue
        raw_votes = item.get("votes") if item.get("votes") is not None else item.get("count")
        votes = str(raw_votes) if raw_votes is not None else ""
        choices.append(PollChoice(label=label, votes=votes))
    return tuple(choices)


def _extract_twikit_quote(raw_quote: Any) -> QuotedTweet | None:
    if raw_quote is None:
        return None
    user = getattr(raw_quote, "user", None)
    author_name = _clean_single_line(getattr(user, "name", "") or "") or ""
    screen_name = _clean_single_line(getattr(user, "screen_name", "") or "") or ""
    raw_full_text = getattr(raw_quote, "full_text", None)
    raw_text = (
        raw_full_text
        if isinstance(raw_full_text, str) and raw_full_text.strip()
        else getattr(raw_quote, "text", None)
    )
    text = raw_text.strip() if isinstance(raw_text, str) else ""
    return QuotedTweet(author_name=author_name, screen_name=screen_name, text=text)


def _format_stats_line(tweet: ParsedTweet) -> str | None:
    parts: list[str] = []
    if tweet.likes is not None:
        parts.append(f"{tweet.likes} likes")
    if tweet.retweets is not None:
        parts.append(f"{tweet.retweets} retweets")
    if tweet.replies is not None:
        parts.append(f"{tweet.replies} replies")
    return ", ".join(parts) if parts else None


def _format_posted_iso8601(
    raw_created_at: Any,
    raw_timestamp: Any = None,
) -> str | None:
    if isinstance(raw_created_at, datetime):
        return _datetime_to_iso8601(raw_created_at)

    if isinstance(raw_created_at, str) and raw_created_at.strip():
        candidate = raw_created_at.strip()
        parsed_dt = _parse_timestamp_string(candidate)
        if parsed_dt is not None:
            return _datetime_to_iso8601(parsed_dt)

    if isinstance(raw_timestamp, (int, float)) and not isinstance(raw_timestamp, bool):
        return _datetime_to_iso8601(datetime.fromtimestamp(float(raw_timestamp), tz=UTC))

    return None


def _parse_timestamp_string(timestamp_text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(timestamp_text)
    except ValueError:
        pass

    try:
        return datetime.strptime(timestamp_text, _TWITTER_TIMESTAMP_FORMAT)
    except ValueError:
        pass

    try:
        return parsedate_to_datetime(timestamp_text)
    except (TypeError, ValueError):
        return None


def _datetime_to_iso8601(timestamp: datetime) -> str:
    if timestamp.tzinfo is not None:
        return timestamp.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return timestamp.isoformat()


def _extract_str_field(mapping: Mapping[str, Any], key: str) -> str | None:
    raw = mapping.get(key)
    if not isinstance(raw, str):
        return None
    return _clean_single_line(raw)


def _parse_optional_int(raw_count: Any) -> int | None:
    if isinstance(raw_count, bool) or not isinstance(raw_count, int):
        return None
    return raw_count


def _clean_single_line(text: str) -> str | None:
    cleaned = _LINE_BREAK_RE.sub(" ", text).strip()
    return cleaned or None
