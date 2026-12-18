from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from stealthweb.fetch.format import format_error_reason
from stealthweb.fetch.http import HTTP_REQUEST_TIMEOUT_SEC, fetch_http
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, RouteMatch

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

_ALGOLIA_ITEM_BASE = "https://hn.algolia.com/api/v1/items"
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")
_EXCESS_BLANK_LINES_RE = re.compile(r"\n{3,}")
_BLOCK_TAGS = frozenset({"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "ul", "ol"})
_BOLD_TAGS = frozenset({"strong", "b"})
_ITALIC_TAGS = frozenset({"em", "i"})
_STRIKE_TAGS = frozenset({"del", "s", "strike"})
_INLINE_CODE_TAGS = frozenset({"code", "kbd"})


@dataclass(frozen=True)
class _RenderedComment:
    author: str | None
    body: str
    depth: int


async def fetch_hackernews(
    route: RouteMatch,
    session: BrowserSession | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> BackendOutcome:
    item_id = route.params.get("item_id")
    if item_id is None:
        raise BackendFailedError("error: missing Hacker News item_id")

    segment = quote(item_id, safe="") if item_id not in (".", "..") else "%2E" * len(item_id)
    response = await fetch_http(
        f"{_ALGOLIA_ITEM_BASE}/{segment}",
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
        client=client,
    )
    item_payload = _parse_json_object(response.text)
    markdown = _render_item_markdown(item_payload, route.normalized_url)
    return BackendOutcome(body=markdown, url=route.normalized_url)


def _render_item_markdown(
    item_payload: Mapping[str, Any],
    normalized_url: str,
) -> str:
    title = _optional_single_line(item_payload.get("title"))
    author = _optional_single_line(item_payload.get("author"))
    external_url = _optional_single_line(item_payload.get("url"))
    points = _optional_int(item_payload.get("points"))
    post_text = _html_to_markdown(_optional_str(item_payload.get("text")) or "")
    comments = _collect_comments(item_payload.get("children"), depth=0)

    lines = [f"# {title}", ""] if title else []
    if author is not None:
        lines.append(f"- Author: {author}")
    lines.append(f"- URL: {normalized_url}")
    if external_url is not None:
        lines.append(f"- Link: {external_url}")
    if points is not None:
        lines.append(f"- Points: {points}")
    lines.append(f"- Comments: {len(comments)}")

    if post_text:
        lines.extend(["", "## Post", "", post_text])

    lines.extend(["", f"## Comments ({len(comments)} retrieved)"])
    for index, comment in enumerate(comments, start=1):
        if comment.author:
            lines.extend(["", f"### {index}. {comment.author}"])
        lines.extend(["", _indent_quote(comment.body, comment.depth)])

    return "\n".join(lines).strip()


def _collect_comments(raw_children: Any, *, depth: int) -> list[_RenderedComment]:
    if not isinstance(raw_children, list):
        return []

    collected: list[_RenderedComment] = []
    for raw_child in raw_children:
        if not isinstance(raw_child, Mapping):
            continue
        raw_text = _optional_str(raw_child.get("text"))
        rendered_body = _html_to_markdown(raw_text) if raw_text is not None else ""
        if rendered_body:
            author = _optional_single_line(raw_child.get("author"))
            collected.append(_RenderedComment(author=author, body=rendered_body, depth=depth))
        collected.extend(_collect_comments(raw_child.get("children"), depth=depth + 1))

    return collected


def _indent_quote(markdown: str, depth: int) -> str:
    if depth <= 0:
        return markdown
    prefix = "> " * depth
    empty_prefix = prefix.rstrip()
    return "\n".join(f"{prefix}{line}" if line else empty_prefix for line in markdown.split("\n"))


def _html_to_markdown(fragment: str) -> str:
    if not fragment or not fragment.strip():
        return ""
    soup = BeautifulSoup(fragment, "lxml")
    for comment in soup.find_all(string=lambda node: isinstance(node, Comment)):
        comment.extract()
    for ignored_tag in soup.find_all(["script", "style"]):
        ignored_tag.decompose()
    root = soup.body if soup.body is not None else soup
    raw_markdown = _render_children(root, inside_pre=False)
    return _normalize_markdown(raw_markdown)


def _render_children(parent: Tag, *, inside_pre: bool) -> str:
    parts = [_render_node(child, inside_pre=inside_pre) for child in parent.children]
    return "".join(parts)


def _render_node(node: Any, *, inside_pre: bool) -> str:
    if isinstance(node, Comment):
        return ""
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""

    tag_name = node.name.lower()
    if tag_name == "br":
        return "\n"
    if tag_name == "hr":
        return "\n\n---\n\n"
    if tag_name == "pre":
        code_text = _render_children(node, inside_pre=True).strip("\n")
        return f"\n\n```\n{code_text}\n```\n\n" if code_text else ""
    if tag_name == "blockquote":
        quoted_inner = _normalize_markdown(_render_children(node, inside_pre=False))
        return f"\n\n{_indent_quote(quoted_inner, depth=1)}\n\n" if quoted_inner else ""
    if tag_name == "a":
        return _render_link(node, inside_pre=inside_pre)
    if tag_name == "li":
        item_text = _normalize_markdown(_render_children(node, inside_pre=False))
        return f"\n- {item_text}\n" if item_text else ""

    inner = _render_children(node, inside_pre=inside_pre)
    if tag_name in _INLINE_CODE_TAGS and not inside_pre:
        return f"`{inner}`" if inner else ""
    if tag_name in _BOLD_TAGS:
        return f"**{inner}**" if inner.strip() else inner
    if tag_name in _ITALIC_TAGS:
        return f"*{inner}*" if inner.strip() else inner
    if tag_name in _STRIKE_TAGS:
        return f"~~{inner}~~" if inner.strip() else inner
    if tag_name in _BLOCK_TAGS:
        block_text = inner.strip()
        return f"\n\n{block_text}\n\n" if block_text else ""

    return inner


def _render_link(anchor: Tag, *, inside_pre: bool) -> str:
    raw_href = anchor.get("href")
    href = raw_href.strip() if isinstance(raw_href, str) else ""
    label = _render_children(anchor, inside_pre=inside_pre).strip()
    if not href:
        return label
    if not label or label == href:
        return href
    return f"[{label}]({href})"


def _normalize_markdown(raw_text: str) -> str:
    unix_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    trimmed_lines = "\n".join(line.rstrip() for line in unix_text.split("\n"))
    return _EXCESS_BLANK_LINES_RE.sub("\n\n", trimmed_lines).strip()


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise BackendFailedError(format_error_reason(exc)) from exc
    if not isinstance(parsed, dict):
        raise BackendFailedError("error: HN Algolia API did not return a JSON object")
    return parsed


def _optional_str(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    return raw if raw.strip() else None


def _optional_single_line(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = _LINE_BREAK_RE.sub(" ", raw).strip()
    return cleaned if cleaned else None


def _optional_int(raw: Any) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw
