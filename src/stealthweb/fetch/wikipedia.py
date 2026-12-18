from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import httpx

from stealthweb.fetch.format import format_error_reason
from stealthweb.fetch.http import HTTP_REQUEST_TIMEOUT_SEC, fetch_http
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, RouteMatch

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")


async def fetch_wikipedia(
    route: RouteMatch,
    session: BrowserSession | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> BackendOutcome:
    lang = route.params.get("lang", "")
    requested_title = route.params.get("title", "")
    if not lang or not requested_title:
        raise BackendFailedError("error: missing Wikipedia lang or title")

    response = await fetch_http(
        f"https://{lang}.wikipedia.org/w/api.php",
        headers={"Accept": "application/json"},
        params={
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "prop": "extracts",
            "explaintext": "1",
            "redirects": "1",
            "titles": requested_title,
        },
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
        client=client,
    )
    payload = _parse_json_object(response.text)
    page = _extract_first_page(payload)
    if page is None or _is_missing_page(page):
        raise BackendFailedError(f"error: Wikipedia page not found: {requested_title}")

    extract = page.get("extract")
    if not isinstance(extract, str) or not extract.strip():
        raise BackendFailedError(f"error: no plain text extract for {requested_title}")

    page_title = _optional_single_line(page.get("title"))
    markdown = _render_wikipedia_markdown(page_title, route.normalized_url, extract)
    return BackendOutcome(body=markdown, url=route.normalized_url)


def _render_wikipedia_markdown(title: str | None, normalized_url: str, extract: str) -> str:
    summary = _extract_first_paragraph(extract)
    lines = [f"# {title}", ""] if title else []
    lines.append(f"- URL: {normalized_url}")
    if summary is not None:
        lines.append(f"- Summary: {summary}")
    lines.extend(["", "## Article", "", extract.strip()])
    return "\n".join(lines).strip()


def _extract_first_paragraph(extract: str) -> str | None:
    unix_text = extract.replace("\r\n", "\n").replace("\r", "\n")
    for line in unix_text.split("\n"):
        cleaned = line.strip()
        if cleaned:
            return cleaned
    return None


def _extract_first_page(payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
    query_block = payload.get("query")
    if not isinstance(query_block, Mapping):
        return None
    pages = query_block.get("pages")
    if isinstance(pages, list):
        for item in pages:
            if isinstance(item, Mapping):
                return item
        return None
    if isinstance(pages, Mapping):
        for item in pages.values():
            if isinstance(item, Mapping):
                return item
    return None


def _is_missing_page(page: Mapping[str, Any]) -> bool:
    if "missing" not in page:
        return False
    missing_marker = page["missing"]
    return missing_marker is not False


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise BackendFailedError(format_error_reason(exc)) from exc
    if not isinstance(parsed, dict):
        raise BackendFailedError("error: MediaWiki API did not return a JSON object")
    return parsed


def _optional_single_line(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = _single_line(raw)
    return cleaned if cleaned else None


def _single_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text).strip()
