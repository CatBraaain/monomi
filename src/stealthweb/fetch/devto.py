from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

import httpx

from stealthweb.fetch.format import ThreadComment, render_thread_markdown
from stealthweb.fetch.http import fetch_http
from stealthweb.fetch.markup import html_fragment_to_markdown
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, RouteMatch

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

_FOREM_API_BASE = "https://dev.to/api"
_FOREM_HEADERS = {"Accept": "application/vnd.forem.api-v1+json"}
_ARTICLE_URL_PREFIX = "https://dev.to/"


async def fetch_devto(
    route: RouteMatch,
    session: BrowserSession | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> BackendOutcome:
    article_path = "/".join(quote(route.params[key], safe="") for key in ("author", "slug"))
    response = await fetch_http(
        f"{_FOREM_API_BASE}/articles/{article_path}",
        headers=_FOREM_HEADERS,
        client=client,
    )
    article = _parse_json(response.text)
    if not isinstance(article, dict):
        raise BackendFailedError("error: expected a DEV Community article")

    url = article.get("url")
    is_devto_page_url = (
        isinstance(url, str)
        and url.startswith(_ARTICLE_URL_PREFIX)
        and not any(char.isspace() for char in url)
        and bool(urlsplit(url).path.strip("/"))
    )
    if not is_devto_page_url:
        raise BackendFailedError("error: invalid DEV Community article url")
    article_id = article.get("id")
    if isinstance(article_id, bool) or not isinstance(article_id, int):
        raise BackendFailedError("error: invalid DEV Community article id")
    body_markdown = article.get("body_markdown")
    if not isinstance(body_markdown, str):
        raise BackendFailedError("error: invalid DEV Community article body")

    comments = await _fetch_comments(article_id, client)
    markdown = render_thread_markdown(
        title=_single_line(article.get("title")),
        author=_username(article.get("user")),
        url=url,
        body=body_markdown,
        comments=comments,
        body_heading="Article",
    )
    return BackendOutcome(body=markdown, url=url)


async def _fetch_comments(article_id: int, client: httpx.AsyncClient | None) -> list[ThreadComment]:
    response = await fetch_http(
        f"{_FOREM_API_BASE}/comments",
        params={"a_id": str(article_id)},
        headers=_FOREM_HEADERS,
        client=client,
    )
    comments = _parse_json(response.text)
    if not isinstance(comments, list):
        raise BackendFailedError("error: expected an array of DEV Community comments")
    return _flatten_comments(comments)


def _flatten_comments(raw_comments: list[Any]) -> list[ThreadComment]:
    comments: list[ThreadComment] = []
    for raw_comment in raw_comments:
        if not isinstance(raw_comment, dict):
            raise BackendFailedError("error: invalid DEV Community comment")
        body_html = raw_comment.get("body_html")
        children = raw_comment.get("children", [])
        if not isinstance(body_html, str) or not isinstance(children, list):
            raise BackendFailedError("error: invalid DEV Community comment")

        comments.append(
            ThreadComment(
                author=_username(raw_comment.get("user")),
                body=html_fragment_to_markdown(body_html),
            )
        )
        comments.extend(_flatten_comments(children))
    return comments


def _parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise BackendFailedError(f"error: invalid DEV Community JSON: {exc}") from exc


def _username(user: object) -> str | None:
    if not isinstance(user, dict):
        return None
    return _single_line(user.get("username"))


def _single_line(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    return " ".join(raw.split()) or None
