import re
from typing import Any

from stealthserp.fetch.types import FetchResponse

_H1_HEADING_RE = re.compile(r"^# (.+)$", re.MULTILINE)
_NUMBERED_SUBHEADING_RE = re.compile(r"^#{2,3} \d+\. (.+)$", re.MULTILINE)
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")


def extract_title_from_markdown(markdown: str) -> str | None:
    h1_title = _first_non_empty_match(_H1_HEADING_RE, markdown)
    if h1_title is not None:
        return h1_title
    return _first_non_empty_match(_NUMBERED_SUBHEADING_RE, markdown)


def format_camoufox_markdown(url: str, body: str, title: str | None) -> str:
    clean_body = body.strip()
    clean_title = _single_line(title).strip() if title is not None else ""
    if clean_title:
        return f"# {clean_title}\n\n- URL: {url}\n\n{clean_body}"
    return f"- URL: {url}\n\n{clean_body}"


def format_fetch_json(response: FetchResponse) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "url": response.url,
        "backend": response.backend,
    }
    if response.title is not None:
        payload["title"] = response.title
    payload["body"] = response.body
    payload["tookMs"] = response.took_ms
    payload["fallbacks"] = [
        {"backend": item.backend, "error": item.error} for item in response.fallbacks
    ]
    return payload


def _first_non_empty_match(pattern: re.Pattern[str], text: str) -> str | None:
    for match in pattern.finditer(text):
        extracted = match.group(1).strip()
        if extracted:
            return extracted
    return None


def _single_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text)
