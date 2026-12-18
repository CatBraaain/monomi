from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

from stealthweb.fetch.format import format_error_reason
from stealthweb.fetch.http import HTTP_REQUEST_TIMEOUT_SEC, fetch_http
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, RouteMatch

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

_ARXIV_API_URL = "https://export.arxiv.org/api/query"
_ARXIV_ERROR_ID_PREFIXES = ("http://arxiv.org/api/errors#", "https://arxiv.org/api/errors#")
_WHITESPACE_RE = re.compile(r"\s+")
_XML_LEADING_JUNK = "\ufeff \t\r\n"


@dataclass(frozen=True)
class _ArxivArticle:
    title: str
    authors: tuple[str, ...]
    published: str | None
    updated: str | None
    categories: tuple[str, ...]
    comment: str | None
    abstract: str


async def fetch_arxiv(
    route: RouteMatch,
    session: BrowserSession | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> BackendOutcome:
    arxiv_id = route.params.get("arxiv_id", "")
    if not arxiv_id:
        raise BackendFailedError("error: missing arXiv id")

    response = await fetch_http(
        _ARXIV_API_URL,
        params={"id_list": arxiv_id},
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
        client=client,
    )
    article = _parse_arxiv_atom(response.text, arxiv_id)
    markdown = _render_arxiv_markdown(article, route.normalized_url)
    return BackendOutcome(body=markdown, url=route.normalized_url)


def _parse_arxiv_atom(raw_xml: str, arxiv_id: str) -> _ArxivArticle:
    cleaned_xml = raw_xml.lstrip(_XML_LEADING_JUNK)
    if not cleaned_xml:
        raise BackendFailedError(f"error: arXiv API returned empty response for {arxiv_id}")

    parser = ET.XMLParser(encoding="utf-8")
    try:
        root = ET.fromstring(cleaned_xml.encode("utf-8"), parser=parser)
    except (ET.ParseError, ValueError) as exc:
        raise BackendFailedError(format_error_reason(exc)) from exc

    entry = _find_child_by_localname(root, "entry")
    if entry is None:
        raise BackendFailedError(f"error: arXiv API returned no entry for {arxiv_id}")

    entry_id = _child_text(entry, "id") or ""
    abstract = _collapse_whitespace(_child_text(entry, "summary") or "")
    if entry_id.startswith(_ARXIV_ERROR_ID_PREFIXES):
        raise BackendFailedError(f"error: {abstract or f'arXiv API error for {arxiv_id}'}")

    title = _collapse_whitespace(_child_text(entry, "title") or "")
    if not title and not abstract:
        raise BackendFailedError(f"error: arXiv API returned no entry for {arxiv_id}")

    authors = _extract_authors(entry)
    categories = _extract_categories(entry)
    raw_comment = _child_text(entry, "comment")
    comment = _collapse_whitespace(raw_comment) if raw_comment is not None else None

    return _ArxivArticle(
        title=title,
        authors=tuple(authors),
        published=_optional_collapsed(_child_text(entry, "published")),
        updated=_optional_collapsed(_child_text(entry, "updated")),
        categories=tuple(categories),
        comment=comment or None,
        abstract=abstract,
    )


def _render_arxiv_markdown(article: _ArxivArticle, normalized_url: str) -> str:
    lines = [f"# {article.title}", ""] if article.title else []
    if article.authors:
        lines.append(f"- Authors: {', '.join(article.authors)}")
    lines.append(f"- URL: {normalized_url}")
    if article.published is not None:
        lines.append(f"- Published: {article.published}")
    if article.updated is not None:
        lines.append(f"- Updated: {article.updated}")
    if article.categories:
        lines.append(f"- Categories: {', '.join(article.categories)}")
    if article.comment is not None:
        lines.append(f"- Comments: {article.comment}")
    lines.extend(["", "## Abstract", "", article.abstract])
    return "\n".join(lines).strip()


def _extract_authors(entry: ET.Element) -> list[str]:
    authors: list[str] = []
    for child in entry:
        if _local_name(child) != "author":
            continue
        name = _optional_collapsed(_child_text(child, "name"))
        if name is not None:
            authors.append(name)
    return authors


def _extract_categories(entry: ET.Element) -> list[str]:
    categories: list[str] = []
    seen: set[str] = set()
    for child in entry:
        if _local_name(child) != "category":
            continue
        raw_term = child.get("term")
        term = _collapse_whitespace(raw_term) if raw_term is not None else ""
        if term and term not in seen:
            seen.add(term)
            categories.append(term)
    return categories


def _find_child_by_localname(parent: ET.Element, name: str) -> ET.Element | None:
    for child in parent:
        if _local_name(child) == name:
            return child
    return None


def _child_text(parent: ET.Element, name: str) -> str | None:
    child = _find_child_by_localname(parent, name)
    if child is None:
        return None
    full_text = "".join(child.itertext())
    return full_text if full_text.strip() else None


def _local_name(element: ET.Element) -> str:
    tag = element.tag
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _optional_collapsed(raw: str | None) -> str | None:
    if raw is None:
        return None
    collapsed = _collapse_whitespace(raw)
    return collapsed if collapsed else None


def _collapse_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()
