from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any

from stealthweb.fetch.http import HTTP_REQUEST_TIMEOUT_SEC, fetch_http
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, RouteMatch

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

_FXTWITTER_API_BASE = "https://api.fxtwitter.com/2/conversation"
_TWITTER_TIMESTAMP_FORMAT = "%a %b %d %H:%M:%S %z %Y"
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")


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
    tweet, replies = parse_fxtwitter_response(http_response.text)
    markdown = render_tweet_markdown(
        tweet=tweet,
        permalink=route.normalized_url,
        replies=replies,
    )
    return BackendOutcome(body=markdown)


def parse_fxtwitter_response(raw_json: str) -> tuple[ParsedTweet, tuple[ParsedTweet, ...]]:
    """Return the main tweet of the conversation and the replies to it."""
    try:
        payload = json.loads(raw_json)
    except ValueError as exc:
        raise BackendFailedError("error: invalid fxtwitter JSON") from exc

    if not isinstance(payload, dict):
        raise BackendFailedError("error: fxtwitter returned no tweet")

    raw_tweet = payload.get("status")
    if not isinstance(raw_tweet, Mapping):
        code = payload.get("code")
        code_suffix = f" (code {code})" if code is not None else ""
        raise BackendFailedError(f"error: fxtwitter returned no tweet{code_suffix}")

    return _parse_fxtwitter_tweet(raw_tweet), _parse_fxtwitter_replies(payload.get("replies"))


def render_tweet_markdown(
    *,
    tweet: ParsedTweet,
    permalink: str,
    replies: tuple[ParsedTweet, ...],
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

    lines.extend(["", f"## Replies ({len(replies)} retrieved)"])
    for index, reply in enumerate(replies, start=1):
        lines.extend(_numbered_tweet(index, reply))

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


def _parse_fxtwitter_replies(raw_replies: Any) -> tuple[ParsedTweet, ...]:
    if not isinstance(raw_replies, list):
        return ()
    return tuple(
        _parse_fxtwitter_tweet(reply) for reply in raw_replies if isinstance(reply, Mapping)
    )


def _parse_fxtwitter_tweet(raw_tweet: Mapping[str, Any]) -> ParsedTweet:
    raw_author = raw_tweet.get("author")
    author_dict = raw_author if isinstance(raw_author, Mapping) else {}
    author_name = _extract_str_field(author_dict, "name") or ""
    screen_name = _extract_str_field(author_dict, "screen_name") or ""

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
        retweets=_parse_optional_int(raw_tweet.get("reposts")),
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
