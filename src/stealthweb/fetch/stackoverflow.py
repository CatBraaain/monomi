from __future__ import annotations

import asyncio
import html
import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from stealthweb.fetch.http import HTTP_REQUEST_TIMEOUT_SEC, fetch_http
from stealthweb.fetch.markup import (
    clean_single_line,
    element_text,
    extract_atom_author_name,
    find_child_text,
    html_fragment_to_markdown,
    xml_local_name,
)
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, RouteMatch

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

_SE_API_BASE_URL = "https://api.stackexchange.com/2.3"
_ANSWERS_PAGE_SIZE = 100
_MAX_ANSWERS = 500
_FEED_ACCEPT_HEADER = "application/atom+xml, application/xml, */*"
_FEED_LIMITATION_NOTE = (
    "Note: score, accepted and vote order are unavailable from the question feed."
)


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
        site_name = route.params.get("site", "Stack Overflow")
        raise BackendFailedError(f"error: missing {site_name} question_id")

    permalink = route.normalized_url
    stage_failures: list[str] = []

    try:
        site = route.params.get("site", "stackoverflow")
        api_result = await _fetch_from_stackexchange_api(question_id, site)
        markdown = render_stackoverflow_markdown(
            permalink=permalink,
            question_id=question_id,
            api_result=api_result,
        )
        return BackendOutcome(body=markdown)
    except BackendFailedError as exc:
        stage_failures.append(exc.error)

    try:
        feed_entries = await _fetch_from_question_feed(route, question_id)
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

    if xml_local_name(root.tag) != "feed":
        return ()

    entries: list[StackOverflowFeedEntry] = []
    for child in root:
        if xml_local_name(child.tag) != "entry":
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


async def _fetch_from_stackexchange_api(question_id: str, site: str) -> StackOverflowApiResult:
    question_payload = await _fetch_se_api_json(
        f"{_SE_API_BASE_URL}/questions/{question_id}",
        params={"site": site, "filter": "withbody"},
    )
    question = _parse_api_question(question_payload, question_id)

    answers: list[StackOverflowAnswer] = []
    page = 1
    while len(answers) < _MAX_ANSWERS:
        answers_payload = await _fetch_se_api_json(
            f"{_SE_API_BASE_URL}/questions/{question_id}/answers",
            params={
                "site": site,
                "filter": "withbody",
                "order": "desc",
                "sort": "votes",
                "pagesize": str(_ANSWERS_PAGE_SIZE),
                "page": str(page),
            },
        )
        page_items = answers_payload.get("items")
        if not isinstance(page_items, list) or not all(
            isinstance(item, dict) for item in page_items
        ):
            raise BackendFailedError(
                f"error: invalid StackExchange API answers for question {question_id}"
            )
        if not page_items:
            break

        answers.extend(_parse_api_answer(item) for item in page_items)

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
        raise BackendFailedError(f"error: StackExchange API: {clean_single_line(error_message)}")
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


async def _fetch_from_question_feed(
    route: RouteMatch, question_id: str
) -> tuple[StackOverflowFeedEntry, ...]:
    feed_url = urljoin(route.normalized_url, f"/feeds/question/{question_id}")
    http_response = await fetch_http(
        feed_url,
        headers={"Accept": _FEED_ACCEPT_HEADER},
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
    )
    entries = parse_stackoverflow_atom(http_response.text)
    if not entries:
        site_name = route.params.get("site", "Stack Overflow")
        raise BackendFailedError(
            f"error: {site_name} question feed returned no entries for {question_id}"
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
        clean_single_line(html.unescape(raw_title))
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
        body_markdown=html_fragment_to_markdown(raw_body),
    )


def _parse_api_answer(item: dict[str, Any]) -> StackOverflowAnswer:
    raw_body = item.get("body")
    body_markdown = html_fragment_to_markdown(raw_body) if isinstance(raw_body, str) else ""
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
    return clean_single_line(html.unescape(raw_name))


def _parse_feed_entry(entry_element: ET.Element) -> StackOverflowFeedEntry | None:
    raw_body = _extract_feed_body(entry_element)
    if not raw_body:
        return None

    raw_title = find_child_text(entry_element, "title")
    title = clean_single_line(html.unescape(raw_title)) if raw_title else None
    raw_author = extract_atom_author_name(entry_element)
    author = clean_single_line(html.unescape(raw_author)) if raw_author else None
    return StackOverflowFeedEntry(
        title=title,
        author=author,
        body_markdown=html_fragment_to_markdown(raw_body),
    )


def _extract_feed_body(entry_element: ET.Element) -> str | None:
    for preferred_tag in ("summary", "content"):
        for child in entry_element:
            if xml_local_name(child.tag) != preferred_tag:
                continue
            if len(child) > 0:
                return "".join(ET.tostring(sub, encoding="unicode") for sub in child)
            text = element_text(child)
            if text:
                return text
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


def _parse_optional_int(raw_number: Any) -> int | None:
    if isinstance(raw_number, bool) or not isinstance(raw_number, int):
        return None
    return raw_number
