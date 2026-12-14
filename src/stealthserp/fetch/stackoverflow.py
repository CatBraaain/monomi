from __future__ import annotations

import asyncio
import html
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from stealthserp.fetch.types import (
    HTTP_REQUEST_TIMEOUT_SEC,
    BackendFailedError,
    BackendOutcome,
    RouteMatch,
    fetch_http,
)

if TYPE_CHECKING:
    from stealthserp.browser.session import BrowserSession

_SE_API_BASE_URL = "https://api.stackexchange.com/2.3"
_SO_FEED_BASE_URL = "https://stackoverflow.com/feeds/question"
_ANSWERS_PAGE_SIZE = 100
_MAX_ANSWERS = 500
_FEED_ACCEPT_HEADER = "application/atom+xml, application/xml, */*"
_FEED_LIMITATION_NOTE = (
    "Note: score, accepted and vote order are unavailable from the question feed."
)

_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")
_EXCESS_BLANK_LINES_RE = re.compile(r"\n{3,}")

_IGNORED_HTML_TAGS = frozenset({"script", "style", "noscript"})
_BLOCK_HTML_TAGS = frozenset({"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section"})
_BOLD_HTML_TAGS = frozenset({"strong", "b"})
_ITALIC_HTML_TAGS = frozenset({"em", "i"})
_STRIKE_HTML_TAGS = frozenset({"del", "s", "strike"})
_INLINE_CODE_HTML_TAGS = frozenset({"code", "kbd"})


@dataclass(frozen=True)
class StackOverflowQuestion:
    title: str | None
    author: str | None
    score: int | None
    answer_count: int | None
    tags: tuple[str, ...]
    body_markdown: str


@dataclass(frozen=True)
class StackOverflowAnswer:
    author: str | None
    score: int | None
    accepted: bool
    body_markdown: str


@dataclass(frozen=True)
class StackOverflowApiResult:
    question: StackOverflowQuestion
    answers: tuple[StackOverflowAnswer, ...]


@dataclass(frozen=True)
class StackOverflowFeedEntry:
    title: str | None
    author: str | None
    body_markdown: str


async def fetch_stackoverflow(
    route: RouteMatch,
    session: BrowserSession | None = None,
) -> BackendOutcome:
    _ = session
    question_id = route.params.get("question_id")
    if not question_id:
        raise BackendFailedError("error: missing Stack Overflow question_id")

    permalink = route.normalized_url
    stage_failures: list[str] = []

    try:
        api_result = await _fetch_from_stackexchange_api(question_id)
        markdown = render_stackoverflow_markdown(
            permalink=permalink,
            question_id=question_id,
            api_result=api_result,
        )
        return BackendOutcome(body=markdown)
    except BackendFailedError as exc:
        stage_failures.append(exc.error)

    try:
        feed_entries = await _fetch_from_question_feed(question_id)
        markdown = render_stackoverflow_markdown(
            permalink=permalink,
            question_id=question_id,
            feed_entries=feed_entries,
        )
        return BackendOutcome(body=markdown, stage_failures=tuple(stage_failures))
    except BackendFailedError as exc:
        stage_failures.append(exc.error)
        raise BackendFailedError(exc.error, stage_failures=tuple(stage_failures)) from exc


def parse_stackoverflow_atom(raw_xml: str) -> tuple[StackOverflowFeedEntry, ...]:
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError:
        return ()

    if _xml_local_name(root.tag) != "feed":
        return ()

    entries: list[StackOverflowFeedEntry] = []
    for child in root:
        if _xml_local_name(child.tag) != "entry":
            continue
        parsed_entry = _parse_feed_entry(child)
        if parsed_entry is not None:
            entries.append(parsed_entry)
    return tuple(entries)


def render_stackoverflow_markdown(
    *,
    permalink: str,
    question_id: str,
    api_result: StackOverflowApiResult | None = None,
    feed_entries: tuple[StackOverflowFeedEntry, ...] | None = None,
) -> str:
    question = api_result.question if api_result is not None else None
    feed_question = feed_entries[0] if feed_entries else None

    source = question or feed_question
    answers = _resolve_answers(api_result, feed_entries)

    lines = [f"# {source.title}", ""] if source and source.title else []
    if source and source.author:
        lines.append(f"- Author: {source.author}")
    lines.append(f"- Permalink: {permalink}")

    if question is not None:
        if question.score is not None:
            lines.append(f"- Score: {question.score}")
        if question.answer_count is not None:
            lines.append(f"- Answers: {len(answers)} retrieved / {question.answer_count} total")
        if question.tags:
            lines.append(f"- Tags: {', '.join(question.tags)}")
    else:
        lines.extend(["", _FEED_LIMITATION_NOTE])

    if source and source.body_markdown:
        lines.extend(["", "## Question", "", source.body_markdown])
    lines.extend(["", f"## Answers ({len(answers)} retrieved)"])

    for index, answer in enumerate(answers, start=1):
        heading = _format_answer_heading(index, answer)
        if heading:
            lines.extend(["", heading])
        if answer.body_markdown:
            lines.extend(["", answer.body_markdown])

    return "\n".join(lines).strip()


async def _fetch_from_stackexchange_api(question_id: str) -> StackOverflowApiResult:
    question_payload = await _fetch_se_api_json(
        f"{_SE_API_BASE_URL}/questions/{question_id}",
        params={"site": "stackoverflow", "filter": "withbody"},
    )
    question = _parse_api_question(question_payload, question_id)

    answers: list[StackOverflowAnswer] = []
    page = 1
    while len(answers) < _MAX_ANSWERS:
        answers_payload = await _fetch_se_api_json(
            f"{_SE_API_BASE_URL}/questions/{question_id}/answers",
            params={
                "site": "stackoverflow",
                "filter": "withbody",
                "order": "desc",
                "sort": "votes",
                "pagesize": str(_ANSWERS_PAGE_SIZE),
                "page": str(page),
            },
        )
        page_items = answers_payload.get("items")
        if not isinstance(page_items, list) or not page_items:
            break

        for raw_item in page_items:
            if isinstance(raw_item, dict):
                answers.append(_parse_api_answer(raw_item))

        has_more = bool(answers_payload.get("has_more"))
        should_continue = has_more and len(answers) < _MAX_ANSWERS
        if not should_continue:
            break

        page += 1

    return StackOverflowApiResult(
        question=question,
        answers=tuple(answers[:_MAX_ANSWERS]),
    )


async def _fetch_se_api_json(url: str, *, params: dict[str, str]) -> dict[str, Any]:
    http_response = await fetch_http(
        url,
        headers={"Accept": "application/json"},
        params=params,
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
    )
    try:
        payload = json.loads(http_response.text)
    except ValueError as exc:
        raise BackendFailedError("error: invalid StackExchange API JSON") from exc

    if not isinstance(payload, dict):
        raise BackendFailedError("error: unexpected StackExchange API response")
    await _sleep_for_backoff(payload)
    error_message = payload.get("error_message")
    if isinstance(error_message, str) and error_message.strip():
        raise BackendFailedError(f"error: StackExchange API: {_clean_single_line(error_message)}")
    return payload


async def _sleep_for_backoff(payload: dict[str, Any]) -> None:
    raw_backoff = payload.get("backoff")
    is_positive_backoff = (
        isinstance(raw_backoff, (int, float))
        and not isinstance(raw_backoff, bool)
        and raw_backoff > 0
    )
    if is_positive_backoff:
        await asyncio.sleep(float(raw_backoff))


async def _fetch_from_question_feed(question_id: str) -> tuple[StackOverflowFeedEntry, ...]:
    http_response = await fetch_http(
        f"{_SO_FEED_BASE_URL}/{question_id}",
        headers={"Accept": _FEED_ACCEPT_HEADER},
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
    )
    entries = parse_stackoverflow_atom(http_response.text)
    if not entries:
        raise BackendFailedError(
            f"error: Stack Overflow question feed returned no entries for {question_id}"
        )
    return entries


def _parse_api_question(payload: dict[str, Any], question_id: str) -> StackOverflowQuestion:
    items = payload.get("items")
    first_item = items[0] if isinstance(items, list) and items else None
    if not isinstance(first_item, dict):
        raise BackendFailedError(f"error: StackExchange API returned no question {question_id}")

    raw_body = first_item.get("body")
    if not isinstance(raw_body, str) or not raw_body.strip():
        raise BackendFailedError(
            f"error: StackExchange API returned no body for question {question_id}"
        )

    raw_title = first_item.get("title")
    title = (
        _clean_single_line(html.unescape(raw_title))
        if isinstance(raw_title, str) and raw_title.strip()
        else None
    )

    raw_tags = first_item.get("tags")
    tags = (
        tuple(tag for tag in raw_tags if isinstance(tag, str) and tag.strip())
        if isinstance(raw_tags, list)
        else ()
    )

    return StackOverflowQuestion(
        title=title,
        author=_extract_owner_name(first_item),
        score=_parse_optional_int(first_item.get("score")),
        answer_count=_parse_optional_int(first_item.get("answer_count")),
        tags=tags,
        body_markdown=_html_fragment_to_markdown(raw_body),
    )


def _parse_api_answer(item: dict[str, Any]) -> StackOverflowAnswer:
    raw_body = item.get("body")
    body_markdown = _html_fragment_to_markdown(raw_body) if isinstance(raw_body, str) else ""
    return StackOverflowAnswer(
        author=_extract_owner_name(item),
        score=_parse_optional_int(item.get("score")),
        accepted=item.get("is_accepted") is True,
        body_markdown=body_markdown,
    )


def _extract_owner_name(item: dict[str, Any]) -> str | None:
    owner = item.get("owner")
    if not isinstance(owner, dict):
        return None
    raw_name = owner.get("display_name")
    if not isinstance(raw_name, str):
        return None
    return _clean_single_line(html.unescape(raw_name))


def _parse_feed_entry(entry_element: ET.Element) -> StackOverflowFeedEntry | None:
    raw_body = _extract_feed_body(entry_element)
    if not raw_body:
        return None

    raw_title = _find_child_text(entry_element, "title")
    title = _clean_single_line(html.unescape(raw_title)) if raw_title else None
    raw_author = _extract_atom_author_name(entry_element)
    author = _clean_single_line(html.unescape(raw_author)) if raw_author else None
    return StackOverflowFeedEntry(
        title=title,
        author=author,
        body_markdown=_html_fragment_to_markdown(raw_body),
    )


def _extract_feed_body(entry_element: ET.Element) -> str | None:
    for preferred_tag in ("summary", "content"):
        for child in entry_element:
            if _xml_local_name(child.tag) != preferred_tag:
                continue
            if len(child) > 0:
                return "".join(ET.tostring(sub, encoding="unicode") for sub in child)
            text = _element_text(child)
            if text:
                return text
    return None


def _extract_atom_author_name(entry_element: ET.Element) -> str | None:
    for child in entry_element:
        local = _xml_local_name(child.tag)
        if local == "author":
            author_name = _find_child_text(child, "name")
            if author_name:
                return author_name
        elif local == "name":
            direct_name = _element_text(child)
            if direct_name:
                return direct_name
    return None


def _resolve_answers(
    api_result: StackOverflowApiResult | None,
    feed_entries: tuple[StackOverflowFeedEntry, ...] | None,
) -> tuple[StackOverflowAnswer, ...]:
    if api_result is not None:
        return api_result.answers
    if not feed_entries:
        return ()
    return tuple(
        StackOverflowAnswer(
            author=entry.author,
            score=None,
            accepted=False,
            body_markdown=entry.body_markdown,
        )
        for entry in feed_entries[1:]
    )


def _format_answer_heading(index: int, answer: StackOverflowAnswer) -> str:
    metadata_parts: list[str] = []
    if answer.accepted:
        metadata_parts.append("accepted")
    if answer.score is not None:
        metadata_parts.append(f"score {answer.score}")

    label = answer.author or ""
    if metadata_parts:
        label = f"{label} ({', '.join(metadata_parts)})".strip()
    return f"### {index}. {label}" if label else ""


def _html_fragment_to_markdown(raw_html: str) -> str:
    soup = BeautifulSoup(raw_html, "html.parser")
    rendered = _render_html_children(soup.contents)
    return _normalize_markdown_whitespace(rendered)


def _render_html_children(nodes: Iterable[Any]) -> str:
    return "".join(_render_html_node(node) for node in nodes)


def _render_html_node(node: Any) -> str:
    if isinstance(node, Comment):
        return ""
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""

    tag_name = node.name.lower()
    if tag_name in _IGNORED_HTML_TAGS:
        return ""
    if tag_name == "br":
        return "\n"
    if tag_name == "hr":
        return "\n\n---\n\n"
    if tag_name == "pre":
        code_text = node.get_text().rstrip("\n")
        fence = "````" if "```" in code_text else "```"
        return f"\n\n{fence}\n{code_text}\n{fence}\n\n"
    if tag_name == "blockquote":
        inner = _normalize_markdown_whitespace(_render_html_children(node.contents))
        if not inner:
            return ""
        quoted = "\n".join(f"> {line}" if line else ">" for line in inner.split("\n"))
        return f"\n\n{quoted}\n\n"
    if tag_name == "a":
        href = str(node.get("href") or "").strip()
        label = _render_html_children(node.contents).strip()
        if not href:
            return label
        return f"[{label or href}]({href})"
    if tag_name == "img":
        src = str(node.get("src") or "").strip()
        alt = str(node.get("alt") or "").strip()
        return f"![{alt}]({src})" if src else ""
    if tag_name in _BOLD_HTML_TAGS:
        return _wrap_inline(_render_html_children(node.contents), "**")
    if tag_name in _ITALIC_HTML_TAGS:
        return _wrap_inline(_render_html_children(node.contents), "*")
    if tag_name in _STRIKE_HTML_TAGS:
        return _wrap_inline(_render_html_children(node.contents), "~~")
    if tag_name in _INLINE_CODE_HTML_TAGS:
        return _wrap_inline(node.get_text(), "`")
    if tag_name == "li":
        item_text = _normalize_markdown_whitespace(_render_html_children(node.contents))
        return f"- {item_text}\n" if item_text else ""
    if tag_name in ("ul", "ol"):
        list_text = _render_html_children(node.contents).strip("\n")
        return f"\n\n{list_text}\n\n" if list_text else ""
    if tag_name in _BLOCK_HTML_TAGS:
        inner = _render_html_children(node.contents)
        return f"\n\n{inner}\n\n"
    return _render_html_children(node.contents)


def _wrap_inline(text: str, marker: str) -> str:
    stripped = text.strip()
    if not stripped:
        return text
    return f"{marker}{stripped}{marker}"


def _normalize_markdown_whitespace(text: str) -> str:
    cleaned_lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    joined = "\n".join(cleaned_lines)
    return _EXCESS_BLANK_LINES_RE.sub("\n\n", joined).strip()


def _parse_optional_int(raw_number: Any) -> int | None:
    if isinstance(raw_number, bool) or not isinstance(raw_number, int):
        return None
    return raw_number


def _find_child_text(parent: ET.Element, local_name: str) -> str | None:
    for child in parent:
        if _xml_local_name(child.tag) == local_name:
            return _element_text(child)
    return None


def _element_text(element: ET.Element) -> str | None:
    raw = "".join(element.itertext()).strip()
    return raw or None


def _xml_local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _clean_single_line(text: str) -> str | None:
    cleaned = _LINE_BREAK_RE.sub(" ", text).strip()
    return cleaned or None
