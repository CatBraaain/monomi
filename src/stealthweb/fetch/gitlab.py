from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote, urlsplit

from stealthweb.fetch.auth import read_cli_token
from stealthweb.fetch.format import ThreadComment, render_thread_markdown
from stealthweb.fetch.http import HttpStatusError, fetch_http
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, HttpResponseData, RouteMatch

if TYPE_CHECKING:
    import httpx

    from stealthweb.browser.session import BrowserSession

_PROJECTS_API = "https://gitlab.com/api/v4/projects"
_GRAPHQL_API = "https://gitlab.com/api/graphql"
_NOTES_QUERY = """
query($fullPath: ID!, $iid: String!, $after: String) {
  project(fullPath: $fullPath) {
    %s(iid: $iid) {
      notes(first: 100, after: $after) {
        nodes { system body author { username } }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
""".strip()


async def _resolve_gitlab_token() -> str | None:
    token = os.environ.get("GITLAB_TOKEN", "").strip()
    if token:
        if not token.isascii() or not token.isprintable():
            raise BackendFailedError("error: invalid GITLAB_TOKEN")
        return token

    # Read the saved login, not a token that glab inherited for another host.
    env = os.environ.copy()
    for key in ("GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN"):
        env.pop(key, None)
    env["GLAB_NO_PROMPT"] = "true"
    env["GLAB_ENABLE_CI_AUTOLOGIN"] = "false"
    return await read_cli_token(
        ["glab", "config", "get", "token", "--host", "gitlab.com"], env=env, timeout=5
    )


async def _fetch_api(
    url: str,
    *,
    token: str | None,
    client: httpx.AsyncClient | None,
    params: dict[str, str] | None = None,
) -> HttpResponseData:
    headers = {"Authorization": f"Bearer {token}"} if token else None
    try:
        return await fetch_http(url, headers=headers, params=params, client=client)
    except HttpStatusError as exc:
        if (
            token is None
            and exc.status_code == 429
            and exc.headers.get("RateLimit-Remaining") == "0"
            and exc.headers.get("RateLimit-Name")
            in ("throttle_unauthenticated_api", "unauthenticated_graphql_traffic_per_ip")
        ):
            raise BackendFailedError(
                f"{exc.error}: GitLab API rate limit reached for anonymous requests. "
                "Run `glab auth login --hostname gitlab.com` for a higher limit.",
                warn_on_success=True,
            ) from exc
        raise


async def fetch_gitlab(
    route: RouteMatch,
    session: BrowserSession | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> BackendOutcome:
    project = quote(route.params["project"], safe="")
    api_url = f"{_PROJECTS_API}/{project}"
    section = route.params.get("section")
    if section:
        api_url += f"/{section}/{route.params['iid']}"

    token = await _resolve_gitlab_token()
    response = await _fetch_api(api_url, token=token, client=client)
    item = _parse_json(response.text)
    if not isinstance(item, dict):
        raise BackendFailedError("error: expected a GitLab project, issue or merge request")
    url = item.get("web_url")
    if (
        not isinstance(url, str)
        or not url.startswith("https://gitlab.com/")
        or any(char.isspace() for char in url)
        or not urlsplit(url).path.strip("/")
    ):
        raise BackendFailedError("error: invalid GitLab web_url")
    description = item.get("description")
    if description is not None and not isinstance(description, str):
        raise BackendFailedError("error: invalid GitLab description")

    if section:
        comments = await _fetch_comments(route, token, client)
        markdown = render_thread_markdown(
            title=_single_line(item.get("title")),
            author=_username(item),
            url=url,
            body=description or "",
            comments=comments,
        )
    else:
        title = _single_line(item.get("path_with_namespace")) or route.params["project"]
        lines = [f"# {title}", "", f"- URL: {url}"]
        if summary := _single_line(description):
            lines.append(f"- Description: {summary}")
        readme = await _fetch_readme(api_url, item, token, client)
        lines.extend(["", "## README", "", readme])
        markdown = "\n".join(lines)
    return BackendOutcome(body=markdown, url=url)


async def _fetch_readme(
    api_url: str, project: dict[str, Any], token: str | None, client: httpx.AsyncClient | None
) -> str:
    readme_url = project.get("readme_url")
    if readme_url is None:
        return "No README found"

    branch = project.get("default_branch")
    if not isinstance(branch, str) or not branch:
        raise BackendFailedError("error: missing GitLab default_branch for README")
    if not isinstance(readme_url, str) or not readme_url.startswith(project["web_url"] + "/"):
        raise BackendFailedError("error: invalid GitLab readme_url")
    blob_path = unquote(urlsplit(readme_url).path)
    prefix = f"{urlsplit(project['web_url']).path}/-/blob/{branch}/"
    file_path = blob_path.removeprefix(prefix)
    if file_path == blob_path or any(part in ("", ".", "..") for part in file_path.split("/")):
        raise BackendFailedError("error: invalid GitLab README path")

    try:
        response = await _fetch_api(
            f"{api_url}/repository/files/{quote(file_path, safe='')}/raw",
            token=token,
            params={"ref": branch},
            client=client,
        )
    except BackendFailedError as exc:
        if exc.error == "http 404":
            return "No README found"
        raise
    return response.text


async def _fetch_comments(
    route: RouteMatch, token: str | None, client: httpx.AsyncClient | None
) -> list[ThreadComment]:
    field = "issue" if route.params["section"] == "issues" else "mergeRequest"
    query = _NOTES_QUERY % field
    comments: list[ThreadComment] = []
    seen_cursors: set[str] = set()
    cursor = None
    while True:
        variables = {
            "fullPath": route.params["project"],
            "iid": route.params["iid"],
            "after": cursor,
        }
        response = await _fetch_api(
            _GRAPHQL_API,
            token=token,
            params={"query": query, "variables": json.dumps(variables)},
            client=client,
        )
        connection = _notes_connection(_parse_json(response.text), field)
        notes = connection.get("nodes")
        if not isinstance(notes, list):
            raise BackendFailedError("error: expected an array of GitLab notes")
        for note in notes:
            if not isinstance(note, dict) or not isinstance(note.get("system"), bool):
                raise BackendFailedError("error: invalid GitLab note")
            if note["system"]:
                continue
            body = note.get("body")
            if not isinstance(body, str):
                raise BackendFailedError("error: invalid GitLab note body")
            comments.append(ThreadComment(author=_username(note), body=body.strip("\r\n")))

        page = connection.get("pageInfo")
        if not isinstance(page, dict) or not isinstance(page.get("hasNextPage"), bool):
            raise BackendFailedError("error: invalid GitLab notes pageInfo")
        if not page["hasNextPage"]:
            return comments
        cursor = page.get("endCursor")
        if not isinstance(cursor, str) or not cursor.strip() or cursor in seen_cursors:
            raise BackendFailedError("error: GitLab note pagination did not advance")
        seen_cursors.add(cursor)


def _notes_connection(payload: object, field: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise BackendFailedError("error: invalid GitLab GraphQL response")
    errors = payload.get("errors")
    if errors:
        if isinstance(errors, list) and isinstance(errors[0], dict):
            message = _single_line(errors[0].get("message"))
            if message:
                raise BackendFailedError(f"error: GitLab GraphQL: {message}")
        raise BackendFailedError("error: GitLab GraphQL returned errors")
    node = payload
    for key in ("data", "project", field, "notes"):
        child = node.get(key)
        if not isinstance(child, dict):
            raise BackendFailedError(f"error: invalid GitLab GraphQL {key}")
        node = child
    return node


def _parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise BackendFailedError(f"error: invalid GitLab JSON: {exc}") from exc


def _username(item: dict[str, Any]) -> str | None:
    author = item.get("author")
    return _single_line(author.get("username")) if isinstance(author, dict) else None


def _single_line(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    return " ".join(raw.splitlines()).strip() or None
