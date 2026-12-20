from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

import httpx

from stealthweb.fetch.format import ThreadComment, format_error_reason, render_thread_markdown
from stealthweb.fetch.http import HTTP_REQUEST_TIMEOUT_SEC, HttpStatusError, fetch_http
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, HttpResponseData, RouteMatch

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

MISSING_DISCUSSION_TOKEN_ERROR = "GitHub discussions require a GITHUB_TOKEN (or GH_TOKEN)"

_GITHUB_API_BASE = "https://api.github.com"
_GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
_GITHUB_ACCEPT_HEADER = "application/vnd.github+json"
_GITHUB_PAGE_SIZE = 100
# gh may refresh an expiring token. Allow time for it to save the new credential.
_GH_AUTH_TIMEOUT_SEC = 60
_MAX_COMMENTS_PER_TYPE = 500
_NOT_FOUND_ERROR = "http 404"
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")

_DISCUSSION_QUERY = """
query($owner: String!, $name: String!, $number: Int!,
      $labelsAfter: String, $commentsAfter: String,
      $includeLabels: Boolean! = true, $includeComments: Boolean! = true) {
  repository(owner: $owner, name: $name) {
    discussion(number: $number) {
      title
      body
      closed
      author { login }
      labels(first: 100, after: $labelsAfter) @include(if: $includeLabels) {
        nodes { name }
        pageInfo { hasNextPage endCursor }
      }
      comments(first: 100, after: $commentsAfter) @include(if: $includeComments) {
        nodes { body author { login } }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
""".strip()


@dataclass(frozen=True)
class _RepoTarget:
    kind: Literal["repo"]
    owner: str
    repo: str
    normalized_url: str


@dataclass(frozen=True)
class _ThreadTarget:
    kind: Literal["issue", "pull", "discussion"]
    owner: str
    repo: str
    number: int
    normalized_url: str


_GitHubTarget = _RepoTarget | _ThreadTarget


async def fetch_github(
    route: RouteMatch,
    session: BrowserSession | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> BackendOutcome:
    target = _parse_target(route)
    token = await _resolve_github_token()

    match target.kind:
        case "repo":
            markdown = await _fetch_repo_markdown(target, token=token, client=client)
        case "issue":
            markdown = await _fetch_issue_markdown(target, token=token, client=client)
        case "pull":
            markdown = await _fetch_pull_markdown(target, token=token, client=client)
        case "discussion":
            markdown = await _fetch_discussion_markdown(target, token=token, client=client)

    return BackendOutcome(body=markdown, url=target.normalized_url)


def _parse_target(route: RouteMatch) -> _GitHubTarget:
    raw_kind = route.params.get("github_kind")
    owner = route.params.get("owner", "")
    repo = route.params.get("repo", "")
    if not owner or not repo:
        raise BackendFailedError("error: missing GitHub repository owner or name")

    if raw_kind == "repo":
        return _RepoTarget(
            kind="repo",
            owner=owner,
            repo=repo,
            normalized_url=route.normalized_url,
        )

    if raw_kind not in ("issue", "pull", "discussion"):
        raise BackendFailedError(f"error: unsupported GitHub route kind: {raw_kind}")

    raw_number = route.params.get("number", "")
    try:
        item_number = int(raw_number)
    except ValueError as exc:
        raise BackendFailedError(f"error: invalid GitHub item number: {raw_number}") from exc
    if item_number <= 0:
        raise BackendFailedError(f"error: invalid GitHub item number: {raw_number}")

    return _ThreadTarget(
        kind=raw_kind,
        owner=owner,
        repo=repo,
        number=item_number,
        normalized_url=route.normalized_url,
    )


async def _resolve_github_token() -> str | None:
    token_names = ("GITHUB_TOKEN", "GH_TOKEN")
    for env_name in token_names:
        candidate = os.environ.get(env_name, "").strip()
        if candidate:
            return candidate

    # Whitespace-only variables can hide the stored token from gh.
    env = {key: value for key, value in os.environ.items() if key not in token_names}
    env["GH_PROMPT_DISABLED"] = "1"
    return await asyncio.to_thread(_read_gh_token, env)


def _read_gh_token(env: dict[str, str]) -> str | None:
    try:
        result = subprocess.run(
            ["gh", "auth", "token", "--hostname", "github.com"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_GH_AUTH_TIMEOUT_SEC,
            check=True,
            encoding="ascii",
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    token = result.stdout.strip()
    return token if token and token.isprintable() else None


def _build_github_headers(token: str | None) -> dict[str, str]:
    headers = {"Accept": _GITHUB_ACCEPT_HEADER}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return headers


async def _fetch_repo_markdown(
    target: _RepoTarget,
    *,
    token: str | None,
    client: httpx.AsyncClient | None,
) -> str:
    repo_path = _repo_api_path(target.owner, target.repo)
    repo_payload = await _fetch_github_json_object(repo_path, token=token, client=client)
    readme_text = await _fetch_readme_text(repo_path, token=token, client=client)
    return _render_repo_markdown(target, repo_payload, readme_text)


async def _fetch_readme_text(
    repo_path: str,
    *,
    token: str | None,
    client: httpx.AsyncClient | None,
) -> str | None:
    try:
        readme_payload = await _fetch_github_json_object(
            f"{repo_path}/readme",
            token=token,
            client=client,
        )
    except BackendFailedError as exc:
        if exc.error == _NOT_FOUND_ERROR:
            return None
        raise

    encoded_content = readme_payload.get("content")
    if readme_payload.get("encoding") != "base64" or not isinstance(encoded_content, str):
        raise BackendFailedError("error: missing base64 content in GitHub README response")

    try:
        decoded_bytes = base64.b64decode("".join(encoded_content.split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise BackendFailedError(format_error_reason(exc)) from exc

    return decoded_bytes.decode("utf-8", errors="replace")


async def _fetch_issue_markdown(
    target: _ThreadTarget,
    *,
    token: str | None,
    client: httpx.AsyncClient | None,
) -> str:
    repo_path = _repo_api_path(target.owner, target.repo)
    issue_payload = await _fetch_github_json_object(
        f"{repo_path}/issues/{target.number}",
        token=token,
        client=client,
    )
    comments = await _fetch_paginated_comments(
        f"{repo_path}/issues/{target.number}/comments",
        token=token,
        client=client,
    )
    return render_thread_markdown(
        title=_optional_single_line(issue_payload.get("title")),
        author=_nested_login(issue_payload, "user"),
        url=target.normalized_url,
        state=_optional_single_line(issue_payload.get("state")),
        labels=_extract_rest_labels(issue_payload.get("labels")),
        body=(_optional_str(issue_payload.get("body")) or "").strip(),
        comments=comments,
    )


async def _fetch_pull_markdown(
    target: _ThreadTarget,
    *,
    token: str | None,
    client: httpx.AsyncClient | None,
) -> str:
    repo_path = _repo_api_path(target.owner, target.repo)
    pull_payload = await _fetch_github_json_object(
        f"{repo_path}/pulls/{target.number}",
        token=token,
        client=client,
    )
    issue_comments = await _fetch_paginated_comments(
        f"{repo_path}/issues/{target.number}/comments",
        token=token,
        client=client,
    )
    review_comments = await _fetch_paginated_comments(
        f"{repo_path}/pulls/{target.number}/comments",
        token=token,
        client=client,
    )
    return render_thread_markdown(
        title=_optional_single_line(pull_payload.get("title")),
        author=_nested_login(pull_payload, "user"),
        url=target.normalized_url,
        state=_resolve_pull_state(pull_payload),
        labels=_extract_rest_labels(pull_payload.get("labels")),
        body=(_optional_str(pull_payload.get("body")) or "").strip(),
        comments=[*issue_comments, *review_comments],
    )


async def _fetch_discussion_markdown(
    target: _ThreadTarget,
    *,
    token: str | None,
    client: httpx.AsyncClient | None,
) -> str:
    if token is None:
        raise BackendFailedError(MISSING_DISCUSSION_TOKEN_ERROR)

    variables: dict[str, Any] = {
        "owner": target.owner,
        "name": target.repo,
        "number": target.number,
    }
    discussion = await _fetch_discussion_page(variables, token=token, client=client)
    page = discussion
    seen_comments: set[str] = set()
    seen_labels: set[str] = set()
    comments: list[ThreadComment] = []
    labels: list[str] = []

    while True:
        comments_after = labels_after = None
        if variables.get("includeComments", True):
            comments.extend(_extract_discussion_comments(page))
            comments_after = _next_cursor(page.get("comments"), seen_comments)
        if variables.get("includeLabels", True):
            labels.extend(_extract_graphql_labels(page.get("labels")))
            labels_after = _next_cursor(page.get("labels"), seen_labels)
        if comments_after is None and labels_after is None:
            break
        variables.update(
            commentsAfter=comments_after,
            labelsAfter=labels_after,
            includeComments=comments_after is not None,
            includeLabels=labels_after is not None,
        )
        page = await _fetch_discussion_page(variables, token=token, client=client)

    return render_thread_markdown(
        title=_optional_single_line(discussion.get("title")),
        author=_nested_login(discussion, "author"),
        url=target.normalized_url,
        state=_resolve_discussion_state(discussion),
        labels=labels,
        body=(_optional_str(discussion.get("body")) or "").strip(),
        comments=comments,
    )


def _next_cursor(connection: Any, seen: set[str]) -> str | None:
    if not isinstance(connection, Mapping):
        return None
    page_info = connection.get("pageInfo")
    if not isinstance(page_info, Mapping) or not page_info.get("hasNextPage"):
        return None
    cursor = _optional_str(page_info.get("endCursor"))
    if not cursor or cursor in seen or not connection.get("nodes"):
        raise BackendFailedError("error: GitHub discussion pagination did not advance")
    seen.add(cursor)
    return cursor


async def _fetch_discussion_page(
    variables: dict[str, Any],
    *,
    token: str,
    client: httpx.AsyncClient | None,
) -> Mapping[str, Any]:
    response = await fetch_http(
        _GITHUB_GRAPHQL_URL,
        method="POST",
        headers=_build_github_headers(token),
        json_body={"query": _DISCUSSION_QUERY, "variables": variables},
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
        client=client,
    )
    payload = _parse_json_object(response.text, context="GitHub GraphQL response")
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        first_error = errors[0]
        message = (
            _optional_single_line(first_error.get("message"))
            if isinstance(first_error, Mapping)
            else None
        )
        raise BackendFailedError(f"error: GitHub GraphQL: {message or 'unknown error'}")

    root_data = payload.get("data")
    repository = root_data.get("repository") if isinstance(root_data, Mapping) else None
    discussion = repository.get("discussion") if isinstance(repository, Mapping) else None
    if not isinstance(discussion, Mapping):
        raise BackendFailedError(f"error: GitHub discussion {variables['number']} not found")
    return discussion


async def _fetch_github_rest(
    api_path: str,
    *,
    token: str | None,
    client: httpx.AsyncClient | None,
    params: Mapping[str, str] | None = None,
) -> HttpResponseData:
    try:
        return await fetch_http(
            f"{_GITHUB_API_BASE}{api_path}",
            headers=_build_github_headers(token),
            params=params,
            timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
            client=client,
        )
    except HttpStatusError as exc:
        if (
            token is None
            and exc.status_code in (403, 429)
            and exc.headers.get("X-RateLimit-Remaining") == "0"
        ):
            raise BackendFailedError(
                f"{exc.error}: GitHub API rate limit reached (60 requests/hour without authentication). "
                "Run `gh auth login` for a higher limit (typically 5,000 requests/hour).",
                warn_on_success=True,
            ) from exc
        raise


async def _fetch_github_json_object(
    api_path: str,
    *,
    token: str | None,
    client: httpx.AsyncClient | None,
) -> dict[str, Any]:
    response = await _fetch_github_rest(api_path, token=token, client=client)
    return _parse_json_object(response.text, context=f"GitHub API {api_path}")


async def _fetch_paginated_comments(
    api_path: str,
    *,
    token: str | None,
    client: httpx.AsyncClient | None,
) -> list[ThreadComment]:
    comments: list[ThreadComment] = []
    page = 1
    seen_pages: set[bytes] = set()
    while True:
        response = await _fetch_github_rest(
            api_path,
            token=token,
            params={"per_page": str(_GITHUB_PAGE_SIZE), "page": str(page)},
            client=client,
        )
        batch = _parse_json_list(response.text, context=f"GitHub API {api_path}")
        if not batch:
            break
        page_digest = hashlib.sha256(response.text.encode()).digest()
        if page_digest in seen_pages:
            raise BackendFailedError("error: GitHub comment pagination did not advance")
        seen_pages.add(page_digest)
        for raw_comment in batch:
            if not isinstance(raw_comment, Mapping):
                continue
            comments.append(
                ThreadComment(
                    author=_nested_login(raw_comment, "user"),
                    body=(_optional_str(raw_comment.get("body")) or "").strip(),
                )
            )
            if len(comments) == _MAX_COMMENTS_PER_TYPE:
                return comments
        if "link" in response.headers:
            links = httpx.Response(response.status_code, headers=response.headers).links
            if "next" not in links:
                break
        elif len(batch) < _GITHUB_PAGE_SIZE:
            break
        page += 1
    return comments


def _render_repo_markdown(
    target: _RepoTarget,
    repo_payload: Mapping[str, Any],
    readme_text: str | None,
) -> str:
    author = _nested_login(repo_payload, "owner")
    description = _optional_single_line(repo_payload.get("description"))
    stars = _optional_int(repo_payload.get("stargazers_count"))
    language = _optional_single_line(repo_payload.get("language"))

    lines = [f"# {target.owner}/{target.repo}", ""]
    if author is not None:
        lines.append(f"- Author: {author}")
    lines.append(f"- URL: {target.normalized_url}")
    if description is not None:
        lines.append(f"- Description: {description}")
    if stars is not None:
        lines.append(f"- Stars: {stars}")
    if language is not None:
        lines.append(f"- Language: {language}")

    lines.extend(
        ["", "## README", "", readme_text if readme_text is not None else "No README found"]
    )
    return "\n".join(lines)


def _repo_api_path(owner: str, repo: str) -> str:
    if owner in (".", "..") or repo in (".", ".."):
        raise BackendFailedError("error: invalid GitHub repository path")
    return f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"


def _resolve_pull_state(pull_payload: Mapping[str, Any]) -> str | None:
    is_merged = (
        pull_payload.get("merged") is True
        or _optional_str(pull_payload.get("merged_at")) is not None
    )
    if is_merged:
        return "merged"
    return _optional_single_line(pull_payload.get("state"))


def _resolve_discussion_state(discussion_payload: Mapping[str, Any]) -> str | None:
    closed_flag = discussion_payload.get("closed")
    if closed_flag is True:
        return "closed"
    if closed_flag is False:
        return "open"
    return None


def _extract_rest_labels(raw_labels: Any) -> list[str]:
    if not isinstance(raw_labels, list):
        return []
    labels: list[str] = []
    for item in raw_labels:
        if not isinstance(item, Mapping):
            continue
        label_name = _optional_single_line(item.get("name"))
        if label_name is not None:
            labels.append(label_name)
    return labels


def _extract_graphql_labels(raw_labels: Any) -> list[str]:
    if not isinstance(raw_labels, Mapping):
        return []
    return _extract_rest_labels(raw_labels.get("nodes"))


def _extract_discussion_comments(discussion: Mapping[str, Any]) -> list[ThreadComment]:
    comments_block = discussion.get("comments")
    if not isinstance(comments_block, Mapping):
        return []
    nodes = comments_block.get("nodes")
    if not isinstance(nodes, list):
        return []

    comments: list[ThreadComment] = []
    for node in nodes:
        if not isinstance(node, Mapping):
            continue
        comments.append(
            ThreadComment(
                author=_nested_login(node, "author"),
                body=(_optional_str(node.get("body")) or "").strip(),
            )
        )
    return comments


def _parse_json_object(raw_text: str, *, context: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise BackendFailedError(format_error_reason(exc)) from exc
    if not isinstance(parsed, dict):
        raise BackendFailedError(f"error: {context} did not return a JSON object")
    return parsed


def _parse_json_list(raw_text: str, *, context: str) -> list[Any]:
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise BackendFailedError(format_error_reason(exc)) from exc
    if not isinstance(parsed, list):
        raise BackendFailedError(f"error: {context} did not return a JSON array")
    return parsed


def _nested_login(mapping: Mapping[str, Any], key: str) -> str | None:
    nested = mapping.get(key)
    if not isinstance(nested, Mapping):
        return None
    return _optional_single_line(nested.get("login"))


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
