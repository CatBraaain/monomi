import re
from dataclasses import dataclass
from typing import Any

from stealthweb.fetch.types import BackendName, FetchResponse

BACKEND_DISPLAY_NAMES: dict[BackendName, str] = {
    "reddit": "Reddit",
    "stackoverflow": "StackOverflow",
    "stackexchange": "StackExchange",
    "youtube": "YouTube",
    "fxtwitter": "Twitter",
    "twifork": "Twitter",
    "github": "GitHub",
    "gitlab": "GitLab",
    "devto": "DEV Community",
    "hackernews": "HackerNews",
    "wikipedia": "Wikipedia",
    "arxiv": "arXiv",
    "rss": "RSS",
    "camoufox": "camoufox+trafilatura",
}

_H1_HEADING_RE = re.compile(r"^# (.+)$", re.MULTILINE)
_NUMBERED_SUBHEADING_RE = re.compile(r"^#{2,3} \d+\. (.+)$", re.MULTILINE)
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")


@dataclass(frozen=True)
class ThreadComment:
    author: str | None
    body: str


def render_thread_markdown(
    *,
    title: str | None,
    author: str | None,
    url: str,
    body: str,
    comments: list[ThreadComment],
    body_heading: str = "Body",
    state: str | None = None,
    labels: list[str] | None = None,
) -> str:
    lines = [f"# {title}", ""] if title else []
    if author is not None:
        lines.append(f"- Author: {author}")
    lines.append(f"- URL: {url}")
    if state is not None:
        lines.append(f"- State: {state}")
    if labels:
        lines.append(f"- Labels: {', '.join(labels)}")

    lines.extend(["", f"## {body_heading}"])
    if body:
        lines.extend(["", body.strip("\r\n")])
    lines.extend(["", f"## Comments ({len(comments)} retrieved)"])
    for index, comment in enumerate(comments, start=1):
        if comment.author:
            lines.extend(["", f"### {index}. {comment.author}"])
        if comment.body:
            lines.extend(["", comment.body])

    return "\n".join(lines).strip()


def extract_title_from_markdown(markdown: str) -> str | None:
    h1_title = _first_non_empty_match(_H1_HEADING_RE, markdown)
    if h1_title is not None:
        return h1_title
    return _first_non_empty_match(_NUMBERED_SUBHEADING_RE, markdown)


def format_camoufox_markdown(url: str, body: str, title: str | None) -> str:
    clean_body = body.strip()
    clean_title = _single_line(title).strip() if title is not None else ""
    if clean_title:
        clean_body = _drop_leading_title_heading(clean_body, clean_title)
    blocks = [f"# {clean_title}" if clean_title else "", f"- URL: {url}", clean_body]
    return "\n\n".join(block for block in blocks if block)


def format_error_reason(exc: BaseException) -> str:
    if _is_timeout_exception(exc):
        return "timeout"
    message = _single_line(str(exc)).strip() or type(exc).__name__
    return f"error: {message}"


def format_fetch_json(response: FetchResponse) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "url": response.url,
        "backend": BACKEND_DISPLAY_NAMES[response.backend],
    }
    if response.title is not None:
        payload["title"] = response.title
    payload["body"] = response.body
    payload["tookMs"] = response.took_ms
    if response.fallbacks:
        payload["fallbacks"] = [
            {"backend": BACKEND_DISPLAY_NAMES[item.backend], "error": item.error}
            for item in response.fallbacks
        ]
    return payload


def _first_non_empty_match(pattern: re.Pattern[str], text: str) -> str | None:
    for match in pattern.finditer(text):
        extracted = match.group(1).strip()
        if extracted:
            return extracted
    return None


def _is_timeout_exception(exc: BaseException) -> bool:
    import httpx

    return isinstance(exc, (TimeoutError, httpx.TimeoutException)) or (
        type(exc).__name__ == "TimeoutError"
    )


def _single_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text)


def _drop_leading_title_heading(body: str, title: str) -> str:
    first_line, _, rest = body.partition("\n")
    if first_line == f"# {title}":
        return rest.lstrip("\n")
    return body
