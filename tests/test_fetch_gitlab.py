import json
import subprocess
from unittest.mock import Mock

import httpx
import pytest

from stealthweb.fetch.gitlab import fetch_gitlab
from stealthweb.fetch.router import route_url
from stealthweb.fetch.types import BackendFailedError

_PROJECT_URL = "https://gitlab.com/group/sub/project"
_PROJECT_API = "https://gitlab.com/api/v4/projects/group%2Fsub%2Fproject"
_GRAPHQL_API = "https://gitlab.com/api/graphql"


@pytest.fixture(autouse=True)
def glab(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.delenv("GITLAB_TOKEN", raising=False)
    run = Mock(side_effect=FileNotFoundError)
    monkeypatch.setattr(subprocess, "run", run)
    return run


def _notes_page(field: str, nodes: list[dict], next_cursor: str | None = None) -> httpx.Response:
    page = {"hasNextPage": next_cursor is not None, "endCursor": next_cursor}
    thread = {"notes": {"nodes": nodes, "pageInfo": page}}
    return httpx.Response(200, json={"data": {"project": {field: thread}}})


@pytest.mark.parametrize("source", ["\n    # Sample\r\n\nREADME text.  \n", ""])
async def test_project_fetches_raw_readme_from_default_branch(
    source: str, monkeypatch: pytest.MonkeyPatch, glab: Mock
) -> None:
    canonical_url = "https://gitlab.com/Group/Sub/Project"
    monkeypatch.setenv("GITLAB_TOKEN", " env-token ")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer env-token"
        if str(request.url) == _PROJECT_API:
            return httpx.Response(
                200,
                json={
                    "web_url": canonical_url,
                    "path_with_namespace": "Group/Sub/Project",
                    "description": "A sample\r\nproject",
                    "default_branch": "release/v2",
                    "readme_url": f"{canonical_url}/-/blob/release/v2/docs/Read%20Me.rst",
                },
            )
        assert str(request.url.copy_with(query=None)) == (
            f"{_PROJECT_API}/repository/files/docs%2FRead%20Me.rst/raw"
        )
        assert request.url.params["ref"] == "release/v2"
        return httpx.Response(200, text=source)

    route = route_url(f"{_PROJECT_URL}?ref=other")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_gitlab(route, client=client)

    glab.assert_not_called()
    assert outcome.url == canonical_url
    assert outcome.body == (
        f"# Group/Sub/Project\n\n- URL: {canonical_url}\n"
        f"- Description: A sample project\n\n## README\n\n{source}"
    )


@pytest.mark.parametrize("readme_url", [None, f"{_PROJECT_URL}/-/blob/main/README.md"])
async def test_project_without_readme_keeps_metadata(readme_url: str | None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == _PROJECT_API:
            return httpx.Response(
                200,
                json={"web_url": _PROJECT_URL, "readme_url": readme_url, "default_branch": "main"},
            )
        assert readme_url is not None
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_gitlab(route_url(_PROJECT_URL), client=client)

    assert (
        outcome.body
        == f"# group/sub/project\n\n- URL: {_PROJECT_URL}\n\n## README\n\nNo README found"
    )


@pytest.mark.parametrize("section,field", [("issues", "issue"), ("merge_requests", "mergeRequest")])
@pytest.mark.parametrize("saved_token", [None, "cli-token"])
async def test_thread_includes_replies_across_pages_but_not_system_notes(
    section: str, field: str, saved_token: str | None, monkeypatch: pytest.MonkeyPatch, glab: Mock
) -> None:
    if saved_token:
        monkeypatch.setenv("GITLAB_TOKEN", "  ")
        monkeypatch.setenv("GITLAB_ACCESS_TOKEN", "other-host")
        monkeypatch.setenv("OAUTH_TOKEN", "other-host")
        glab.side_effect = None
        glab.return_value.stdout = saved_token + "\n"
    api_url = f"{_PROJECT_API}/{section}/7"
    canonical_url = f"{_PROJECT_URL}/-/{'work_items' if section == 'issues' else section}/7"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == ("Bearer cli-token" if saved_token else None)
        if str(request.url) == api_url:
            return httpx.Response(
                200,
                json={
                    "web_url": canonical_url,
                    "title": "A thread",
                    "author": {"username": "alice"},
                    "description": "    First line\n\nSecond line",
                },
            )
        assert request.method == "GET"
        assert str(request.url.copy_with(query=None)) == _GRAPHQL_API
        query = request.url.params["query"]
        assert f"{field}(iid: $iid)" in query
        assert "notes(first: 100, after: $after)" in query
        variables = json.loads(request.url.params["variables"])
        assert variables["fullPath"] == "group/sub/project"
        assert variables["iid"] == "7"
        if variables["after"] is None:
            return _notes_page(
                field,
                [
                    {"system": True, "body": "changed title"},
                    {"system": False, "body": "Comment", "author": {"username": "bob"}},
                ],
                next_cursor="cursor+/=",
            )
        assert variables["after"] == "cursor+/="
        return _notes_page(
            field, [{"system": False, "body": "    Reply", "author": {"username": "carol"}}]
        )

    route = route_url(f"{_PROJECT_URL}/-/{section}/7#note_123")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_gitlab(route, client=client)

    glab.assert_called_once()
    assert glab.call_args.args[0] == ["glab", "config", "get", "token", "--host", "gitlab.com"]
    options = glab.call_args.kwargs
    env = options["env"]
    assert not {"GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN"}.intersection(env)
    assert env["GLAB_NO_PROMPT"] == "true"
    assert env["GLAB_ENABLE_CI_AUTOLOGIN"] == "false"
    assert options["stdin"] == options["stderr"] == subprocess.DEVNULL
    assert options["timeout"] > 0
    assert outcome.url == canonical_url
    assert outcome.body == (
        f"# A thread\n\n- Author: alice\n- URL: {canonical_url}\n\n"
        "## Body\n\n    First line\n\nSecond line\n\n## Comments (2 retrieved)\n\n"
        "### 1. bob\n\nComment\n\n### 2. carol\n\n    Reply"
    )


@pytest.mark.parametrize(
    "failure",
    [None, subprocess.CalledProcessError(1, "glab"), subprocess.TimeoutExpired("glab", 5)],
)
async def test_missing_glab_login_uses_anonymous_rest(
    glab: Mock, failure: Exception | None
) -> None:
    glab.side_effect = failure
    glab.return_value.stdout = "  \n"

    def handler(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        return httpx.Response(200, json={"web_url": _PROJECT_URL})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await fetch_gitlab(route_url(_PROJECT_URL), client=client)


async def test_token_is_not_sent_to_redirect_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITLAB_TOKEN", "secret")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "gitlab.com":
            assert request.headers["authorization"] == "Bearer secret"
            return httpx.Response(302, headers={"Location": "https://example.org/redirect"})
        assert "authorization" not in request.headers
        return httpx.Response(200, json={"web_url": _PROJECT_URL})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await fetch_gitlab(route_url(_PROJECT_URL), client=client)


@pytest.mark.parametrize(
    "status,name,remaining,authenticated",
    [
        (403, "throttle_unauthenticated_api", "0", False),
        (429, "throttle_unauthenticated_api", "1", False),
        (429, "throttle_unauthenticated_api", None, False),
        (429, None, "0", False),
        (429, "other_unauthenticated_api", "0", False),
        (429, "throttle_unauthenticated_api", "0", True),
        (429, "unauthenticated_graphql_traffic_per_ip", "0", True),
    ],
)
async def test_no_login_hint_without_anonymous_quota_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    name: str | None,
    remaining: str | None,
    authenticated: bool,
) -> None:
    if authenticated:
        monkeypatch.setenv("GITLAB_TOKEN", "test-token")
    headers = {}
    if name is not None:
        headers["RateLimit-Name"] = name
    if remaining is not None:
        headers["RateLimit-Remaining"] = remaining

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as failure:
            await fetch_gitlab(route_url(_PROJECT_URL), client=client)
    assert failure.value.error == f"http {status}"
    assert not failure.value.warn_on_success


async def test_anonymous_graphql_limit_suggests_login() -> None:
    url = f"{_PROJECT_URL}/-/issues/1"

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url.copy_with(query=None)) == _GRAPHQL_API:
            return httpx.Response(
                429,
                headers={
                    "ratelimit-name": "unauthenticated_graphql_traffic_per_ip",
                    "ratelimit-remaining": "0",
                },
            )
        return httpx.Response(200, json={"web_url": url})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as failure:
            await fetch_gitlab(route_url(url), client=client)
    assert "glab auth login --hostname gitlab.com" in failure.value.error
    assert failure.value.warn_on_success


async def test_empty_thread_omits_unavailable_fields() -> None:
    url = f"{_PROJECT_URL}/-/issues/1"

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url.copy_with(query=None)) == _GRAPHQL_API:
            return _notes_page("issue", [])
        return httpx.Response(200, json={"web_url": url, "description": None})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_gitlab(route_url(url), client=client)

    assert outcome.body == f"- URL: {url}\n\n## Body\n\n## Comments (0 retrieved)"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>not JSON</html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"message": "missing project"}),
        httpx.Response(200, json={"web_url": "https://example.org/group/project"}),
        httpx.Response(
            200,
            json={
                "web_url": _PROJECT_URL,
                "default_branch": "main",
                "readme_url": f"{_PROJECT_URL}/-/blob/main/%2E%2E",
            },
        ),
        httpx.Response(
            200,
            json={
                "web_url": _PROJECT_URL,
                "default_branch": "main",
                "readme_url": "https://example.org/-/blob/main/README.md",
            },
        ),
    ],
)
async def test_invalid_project_response_fails_without_following_untrusted_urls(
    response: httpx.Response,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == _PROJECT_API
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError, match="GitLab"):
            await fetch_gitlab(route_url(_PROJECT_URL), client=client)


@pytest.mark.parametrize(
    "last_page,reason",
    [
        (httpx.Response(401), "http 401"),
        (httpx.Response(200, json={"data": {"project": None}}), "GraphQL project"),
        (
            httpx.Response(
                200,
                json={
                    "data": _notes_page("mergeRequest", []).json()["data"],
                    "errors": [{"message": "Access denied"}],
                },
            ),
            "GitLab GraphQL: Access denied",
        ),
        (
            httpx.Response(
                200, json={"data": {"project": {"mergeRequest": {"notes": {"nodes": []}}}}}
            ),
            "GitLab notes pageInfo",
        ),
        (_notes_page("mergeRequest", [{"system": False, "body": None}]), "GitLab note body"),
        (_notes_page("mergeRequest", [], next_cursor=""), "pagination did not advance"),
        (_notes_page("mergeRequest", [], next_cursor="first"), "pagination did not advance"),
    ],
)
async def test_bad_next_page_fails_instead_of_returning_partial_comments(
    last_page: httpx.Response, reason: str
) -> None:
    url = f"{_PROJECT_URL}/-/merge_requests/8"

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == f"{_PROJECT_API}/merge_requests/8":
            return httpx.Response(200, json={"web_url": url, "title": "Thread"})
        assert str(request.url.copy_with(query=None)) == _GRAPHQL_API
        cursor = json.loads(request.url.params["variables"])["after"]
        if cursor is None:
            return _notes_page(
                "mergeRequest", [{"system": False, "body": "First"}], next_cursor="first"
            )
        assert cursor == "first"
        return last_page

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError, match=reason):
            await fetch_gitlab(route_url(url), client=client)
