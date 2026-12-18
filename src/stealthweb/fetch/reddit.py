from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString

from stealthweb.fetch.http import HTTP_REQUEST_TIMEOUT_SEC, fetch_http
from stealthweb.fetch.markup import (
    IGNORED_HTML_TAGS,
    clean_single_line,
    element_text,
    extract_atom_author_name,
    find_child_text,
    html_children_to_markdown,
    html_fragment_to_markdown,
    xml_local_name,
)
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, RouteMatch

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

_MAX_COMMENTS = 500
_REDDIT_RSS_PARAMS: dict[str, str] = {"limit": str(_MAX_COMMENTS), "sort": "top"}
_REDDIT_EMBED_PARAMS: dict[str, str] = {
    "ref_source": "embed",
    "ref": "share",
    "embed": "true",
}
_REDDIT_OEMBED_URL = "https://www.reddit.com/oembed"
_REDDIT_ACCEPT_HEADER = (
    "application/atom+xml, application/xml, application/json, text/html;q=0.9, */*;q=0.1"
)
_POST_ID_PREFIX = "t3_"
_COMMENT_ID_PREFIX = "t1_"
_ATOM_THREAD = "{http://purl.org/syndication/thread/1.0}"
_RSS_LIMITATION_NOTE = "Scores and reply hierarchy are not exposed by Reddit RSS."

_DISPLAYED_COMMENTS_RE = re.compile(r"\b(\d[\d,]*)\s+comments?\b", re.IGNORECASE)
_EMBED_AUTHOR_HREF_RE = re.compile(r"^/(?:u|user)/([^/?#]+)", re.IGNORECASE)


@dataclass(frozen=True)
class RedditEntry:
    entry_id: str
    title: str | None
    author: str | None
    body_markdown: str
    updated: str | None


@dataclass(frozen=True)
class RedditFeed:
    post: RedditEntry
    comments: tuple[RedditEntry, ...]
    updated: str | None = None
    displayed_comment_count: int | None = None


@dataclass(frozen=True)
class RedditEmbed:
    title: str | None
    author: str | None
    body_markdown: str | None
    displayed_comment_count: int | None


@dataclass(frozen=True)
class RedditOEmbed:
    title: str
    author: str | None


async def fetch_reddit(
    route: RouteMatch,
    session: BrowserSession | None = None,
) -> BackendOutcome:
    _ = session
    permalink = route.normalized_url
    post_id = route.params.get("post_id", "")
    stage_failures: list[str] = []

    try:
        feed = await _fetch_reddit_rss(permalink)
        markdown = render_reddit_markdown(
            permalink=permalink,
            post_id=post_id,
            feed=feed,
        )
        return BackendOutcome(body=markdown)
    except BackendFailedError as exc:
        stage_failures.append(exc.error)

    try:
        embed = await _fetch_reddit_embed(permalink)
        markdown = render_reddit_markdown(
            permalink=permalink,
            post_id=post_id,
            embed=embed,
        )
        return BackendOutcome(body=markdown, stage_failures=tuple(stage_failures))
    except BackendFailedError as exc:
        stage_failures.append(exc.error)

    try:
        oembed = await _fetch_reddit_oembed(permalink)
        markdown = render_reddit_markdown(
            permalink=permalink,
            post_id=post_id,
            oembed=oembed,
        )
        return BackendOutcome(body=markdown, stage_failures=tuple(stage_failures))
    except BackendFailedError as exc:
        stage_failures.append(exc.error)
        raise BackendFailedError(exc.error, stage_failures=tuple(stage_failures)) from exc


def build_reddit_rss_url(normalized_url: str) -> str:
    permalink_with_slash = normalized_url if normalized_url.endswith("/") else f"{normalized_url}/"
    return f"{permalink_with_slash}.rss"


def build_reddit_embed_url(normalized_url: str) -> str:
    path = urlsplit(normalized_url).path
    return f"https://embed.reddit.com{path}"


def parse_reddit_atom(raw_xml: str) -> RedditFeed | None:
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError:
        return None

    if xml_local_name(root.tag) != "feed":
        return None

    post = None
    displayed_count = None
    comments: list[RedditEntry] = []
    for child in root:
        if xml_local_name(child.tag) != "entry":
            continue
        entry = _parse_atom_entry(child)
        if entry is None:
            continue
        if entry.entry_id.startswith(_POST_ID_PREFIX) and post is None:
            post = entry
            displayed_count = _post_reply_count(child)
        elif entry.entry_id.startswith(_COMMENT_ID_PREFIX) and len(comments) < _MAX_COMMENTS:
            comments.append(entry)

    if post is None:
        return None
    return RedditFeed(
        post=post,
        comments=tuple(comments),
        updated=find_child_text(root, "updated"),
        displayed_comment_count=displayed_count,
    )


def _post_reply_count(entry: ET.Element) -> int | None:
    total = entry.findtext(f"{_ATOM_THREAD}total")
    if total is None:
        replies = entry.find("{*}link[@rel='replies']")
        if replies is not None:
            total = replies.get(f"{_ATOM_THREAD}count")
    if total is None:
        return None
    try:
        count = int(total)
    except ValueError:
        return None
    return count if count >= 0 else None


def parse_reddit_embed(raw_html: str) -> RedditEmbed | None:
    soup = BeautifulSoup(raw_html, "html.parser")
    title = _extract_embed_title(soup)
    body_markdown = _extract_embed_body(soup)
    displayed_comment_count = _extract_displayed_comment_count(soup)

    has_embed_content = (
        title is not None or body_markdown is not None or displayed_comment_count is not None
    )
    if not has_embed_content:
        return None

    author = _extract_embed_author(soup)
    return RedditEmbed(
        title=title,
        author=author,
        body_markdown=body_markdown,
        displayed_comment_count=displayed_comment_count,
    )


def parse_reddit_oembed(raw_json: str) -> RedditOEmbed | None:
    try:
        payload = json.loads(raw_json)
    except ValueError:
        return None

    if not isinstance(payload, dict):
        return None

    raw_title = payload.get("title")
    title = clean_single_line(raw_title) if isinstance(raw_title, str) else None
    if not title:
        return None

    raw_author = payload.get("author_name")
    author = _normalize_author(raw_author) if isinstance(raw_author, str) else None
    return RedditOEmbed(title=title, author=author)


def render_reddit_markdown(
    *,
    permalink: str,
    post_id: str,
    feed: RedditFeed | None = None,
    embed: RedditEmbed | None = None,
    oembed: RedditOEmbed | None = None,
) -> str:
    post = feed.post if feed else embed
    source = post or oembed
    counts = feed or embed
    displayed_count = counts.displayed_comment_count if counts else None

    lines = [f"# {source.title}", ""] if source and source.title else []
    if source and source.author:
        lines.append(f"- Author: {source.author}")
    lines.append(f"- Permalink: {permalink}")
    if feed is not None and feed.updated:
        lines.append(f"- Updated: {feed.updated}")
    lines.append(f"- Comments: {_format_comments_summary(feed, displayed_count)}")

    if post and post.body_markdown:
        lines.extend(["", "## Post", "", post.body_markdown])

    if feed is not None:
        lines.extend(
            [
                "",
                f"## Comments ({len(feed.comments)} retrieved)",
                "",
                _RSS_LIMITATION_NOTE,
            ]
        )
        for index, comment in enumerate(feed.comments, start=1):
            if comment.author:
                lines.extend(["", f"### {index}. {comment.author}"])
            if comment.body_markdown:
                lines.extend(["", comment.body_markdown])

    return "\n".join(lines).strip()


async def _fetch_reddit_rss(permalink: str) -> RedditFeed:
    http_response = await fetch_http(
        build_reddit_rss_url(permalink),
        headers={"Accept": _REDDIT_ACCEPT_HEADER},
        params=_REDDIT_RSS_PARAMS,
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
    )
    feed = parse_reddit_atom(http_response.text)
    if feed is None:
        raise BackendFailedError("error: invalid Reddit RSS feed")
    return feed


async def _fetch_reddit_embed(permalink: str) -> RedditEmbed:
    http_response = await fetch_http(
        build_reddit_embed_url(permalink),
        headers={"Accept": _REDDIT_ACCEPT_HEADER},
        params=_REDDIT_EMBED_PARAMS,
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
    )
    embed = parse_reddit_embed(http_response.text)
    if embed is None:
        raise BackendFailedError("error: invalid Reddit embed response")
    return embed


async def _fetch_reddit_oembed(permalink: str) -> RedditOEmbed:
    http_response = await fetch_http(
        _REDDIT_OEMBED_URL,
        headers={"Accept": "application/json"},
        params={"url": permalink},
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
    )
    oembed = parse_reddit_oembed(http_response.text)
    if oembed is None:
        raise BackendFailedError("error: invalid Reddit oEmbed response")
    return oembed


def _parse_atom_entry(entry_element: ET.Element) -> RedditEntry | None:
    entry_id = find_child_text(entry_element, "id")
    if not entry_id:
        return None

    is_post_or_comment = entry_id.startswith((_POST_ID_PREFIX, _COMMENT_ID_PREFIX))
    if not is_post_or_comment:
        return None

    raw_title = find_child_text(entry_element, "title")
    title = clean_single_line(html.unescape(raw_title)) if raw_title else None
    author = _normalize_author(extract_atom_author_name(entry_element))
    updated = find_child_text(entry_element, "updated")
    raw_content = _extract_atom_content(entry_element)
    body_markdown = html_fragment_to_markdown(raw_content) if raw_content else ""

    return RedditEntry(
        entry_id=entry_id,
        title=title,
        author=author,
        body_markdown=body_markdown,
        updated=updated,
    )


def _extract_atom_content(entry_element: ET.Element) -> str | None:
    for child in entry_element:
        if xml_local_name(child.tag) != "content":
            continue
        if len(child) > 0:
            return "".join(ET.tostring(sub, encoding="unicode") for sub in child)
        return element_text(child)
    return None


def _extract_embed_title(soup: BeautifulSoup) -> str | None:
    title_tag = soup.find(id="embed-title")
    if title_tag is None:
        return None
    return clean_single_line(title_tag.get_text())


def _extract_embed_author(soup: BeautifulSoup) -> str | None:
    for selector in ("#embed-author", '[data-testid="post_author_link"]'):
        author_tag = soup.select_one(selector)
        if author_tag is not None:
            normalized = _normalize_author(author_tag.get_text())
            if normalized:
                return normalized

    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"])
        match = _EMBED_AUTHOR_HREF_RE.match(urlsplit(href).path)
        if match is not None:
            return f"u/{match.group(1)}"
    return None


def _extract_embed_body(soup: BeautifulSoup) -> str | None:
    for selector in ("#embed-body", '[data-testid="post-content"]', '[slot="text-body"]'):
        body_tag = soup.select_one(selector)
        if body_tag is not None:
            normalized = html_children_to_markdown(body_tag.contents)
            if normalized:
                return normalized
    return None


def _extract_displayed_comment_count(soup: BeautifulSoup) -> int | None:
    text_parts = [
        str(node)
        for node in soup.descendants
        if isinstance(node, NavigableString)
        and not isinstance(node, Comment)
        and (node.parent is None or node.parent.name not in IGNORED_HTML_TAGS)
    ]
    visible_text = " ".join(text_parts)
    match = _DISPLAYED_COMMENTS_RE.search(visible_text)
    if match is None:
        return None
    return int(match.group(1).replace(",", ""))


def _format_comments_summary(feed: RedditFeed | None, displayed_count: int | None) -> str:
    if feed is not None:
        fetched_count = len(feed.comments)
        if displayed_count is None:
            return f"{fetched_count} fetched"
        return f"{fetched_count} fetched / {displayed_count} displayed"
    if displayed_count is not None:
        return f"unavailable (Reddit displays {displayed_count})"
    return "unavailable"


def _normalize_author(raw_author: str | None) -> str | None:
    if raw_author is None:
        return None
    cleaned = clean_single_line(raw_author)
    if not cleaned:
        return None
    if cleaned.startswith("/u/"):
        return cleaned[1:]
    return cleaned
