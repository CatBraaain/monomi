import base64
import json
import subprocess
from typing import Any
from unittest.mock import Mock

import httpx
import pytest

from stealthweb.fetch.format import extract_title_from_markdown
from stealthweb.fetch.github import fetch_github
from stealthweb.fetch.router import route_url
from stealthweb.fetch.types import BackendFailedError


def _clear_github_tokens(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    run = Mock(side_effect=FileNotFoundError)
    monkeypatch.setattr(subprocess, "run", run)
    return run


@pytest.mark.parametrize("path", ["../repo", "owner/."])
async def test_fetch_github_prevents_dot_segments_from_changing_the_api_path(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    _clear_github_tokens(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid repository path reached the API")

    route = route_url(f"https://github.com/{path}")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError, match="repository path"):
            await fetch_github(route, client=client)


async def test_fetch_github_repo_renders_metadata_and_decoded_readme(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)
    readme_source = "\n    # Hello World\n\nReadme text.  \r\n\n"
    encoded_readme = base64.b64encode(readme_source.encode("utf-8")).decode("ascii")
    multiline_base64 = f"{encoded_readme[:12]}\n{encoded_readme[12:]}\n"
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if request.url.path == "/repos/octocat/hello-world":
            return httpx.Response(
                200,
                json={
                    "full_name": "octocat/hello-world",
                    "owner": {"login": "octocat"},
                    "description": "Sample\nrepository",
                    "stargazers_count": 42,
                    "language": "Python",
                },
            )
        if request.url.path == "/repos/octocat/hello-world/readme":
            return httpx.Response(
                200,
                json={"encoding": "base64", "content": multiline_base64},
            )
        return httpx.Response(404)

    route = route_url("https://www.github.com/octocat/hello-world/?tab=readme")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    assert seen_paths == ["/repos/octocat/hello-world", "/repos/octocat/hello-world/readme"]
    assert outcome.url == "https://github.com/octocat/hello-world"
    assert extract_title_from_markdown(outcome.body) == "octocat/hello-world"
    expected_body = (
        "# octocat/hello-world\n\n"
        "- Author: octocat\n"
        "- URL: https://github.com/octocat/hello-world\n"
        "- Description: Sample repository\n"
        "- Stars: 42\n"
        "- Language: Python\n\n"
        "## README\n\n"
        "\n    # Hello World\n\nReadme text.  \r\n\n"
    )
    assert outcome.body == expected_body


async def test_fetch_github_repo_header_uses_the_requested_owner_and_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/readme"):
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={"full_name": "octocat/renamed", "owner": {"login": "octocat"}},
        )

    route = route_url("https://github.com/octocat/former-name")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    assert outcome.body.split("\n\n")[0] == "# octocat/former-name"
    assert "- URL: https://github.com/octocat/former-name\n" in outcome.body
    assert "renamed" not in outcome.body


@pytest.mark.parametrize("readme", ["", " \t\r\n"])
async def test_fetch_github_preserves_empty_and_whitespace_readmes(
    monkeypatch: pytest.MonkeyPatch, readme: str
) -> None:
    _clear_github_tokens(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/readme"):
            content = base64.b64encode(readme.encode()).decode()
            return httpx.Response(200, json={"encoding": "base64", "content": content})
        return httpx.Response(200, json={"full_name": "octocat/empty"})

    route = route_url("https://github.com/octocat/empty")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    assert outcome.body.endswith("## README\n\n" + readme)


async def test_fetch_github_repo_handles_missing_readme_and_optional_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/octocat/minimal":
            return httpx.Response(
                200,
                json={
                    "full_name": "octocat/minimal",
                    "owner": {"login": "octocat"},
                    "description": None,
                    "stargazers_count": 0,
                    "language": None,
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    route = route_url("https://github.com/octocat/minimal")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    expected_body = (
        "# octocat/minimal\n\n"
        "- Author: octocat\n"
        "- URL: https://github.com/octocat/minimal\n"
        "- Stars: 0\n\n"
        "## README\n\n"
        "No README found"
    )
    assert outcome.body == expected_body


async def test_fetch_github_repo_propagates_non_404_readme_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/octocat/broken-readme":
            return httpx.Response(
                200,
                json={"full_name": "octocat/broken-readme", "owner": {"login": "octocat"}},
            )
        return httpx.Response(503, text="service unavailable")

    route = route_url("https://github.com/octocat/broken-readme")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_github(route, client=client)

    assert exc_info.value.error == "http 503"


@pytest.mark.parametrize(("available", "retrieved"), [(499, 499), (500, 500), (501, 500)])
async def test_fetch_github_issue_renders_labels_body_and_paginated_comments(
    monkeypatch: pytest.MonkeyPatch, available: int, retrieved: int
) -> None:
    _clear_github_tokens(monkeypatch)
    comments = [
        {"user": {"login": f"user{i}"}, "body": f"Comment {i}"} for i in range(1, available + 1)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/octocat/hello/issues/42":
            return httpx.Response(
                200,
                json={
                    "title": "Fix parser bug",
                    "user": {"login": "alice"},
                    "state": "open",
                    "labels": [{"name": "bug"}, {"name": "priority"}],
                    "body": "Steps to reproduce.",
                },
            )
        if request.url.path == "/repos/octocat/hello/issues/42/comments":
            page = int(request.url.params["page"])
            assert page <= 5
            return httpx.Response(200, json=comments[(page - 1) * 100 : page * 100])
        return httpx.Response(404)

    route = route_url("https://github.com/octocat/hello/issues/42")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    assert outcome.url == "https://github.com/octocat/hello/issues/42"
    assert "# Fix parser bug\n" in outcome.body
    assert "- Author: alice\n" in outcome.body
    assert "- URL: https://github.com/octocat/hello/issues/42\n" in outcome.body
    assert "- State: open\n" in outcome.body
    assert "- Labels: bug, priority\n" in outcome.body
    assert "## Body\n\nSteps to reproduce." in outcome.body
    assert f"## Comments ({retrieved} retrieved)\n" in outcome.body
    assert "### 1. user1\n\nComment 1" in outcome.body
    assert outcome.body.endswith(f"### {retrieved}. user{retrieved}\n\nComment {retrieved}")


async def test_fetch_github_omits_missing_issue_and_comment_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/comments"):
            return httpx.Response(200, json=[{"user": {"login": "reader"}, "body": None}])
        return httpx.Response(200, json={"body": "Text"})

    route = route_url("https://github.com/octocat/hello/issues/8")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    assert outcome.body == (
        "- URL: https://github.com/octocat/hello/issues/8\n\n## Body\n\nText\n\n"
        "## Comments (1 retrieved)\n\n### 1. reader"
    )


async def test_fetch_github_rejects_repeated_rest_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/comments"):
            return httpx.Response(200, json={"title": "Thread"})
        assert request.url.host == "api.github.com"
        assert request.url.params["page"] in ("1", "2")
        return httpx.Response(
            200,
            json=[{"id": 1, "body": "Comment"}],
            headers={"Link": '<https://example.org/next>; rel="next"'},
        )

    route = route_url("https://github.com/octocat/hello/issues/5")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError, match="pagination"):
            await fetch_github(route, client=client)


async def test_fetch_github_issue_renders_zero_comments_without_placeholders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/octocat/hello/issues/5":
            return httpx.Response(
                200,
                json={
                    "title": "Empty issue",
                    "user": {"login": "bob"},
                    "state": "closed",
                    "labels": [],
                    "body": None,
                },
            )
        return httpx.Response(200, json=[])

    route = route_url("https://github.com/octocat/hello/issues/5")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    expected_body = (
        "# Empty issue\n\n"
        "- Author: bob\n"
        "- URL: https://github.com/octocat/hello/issues/5\n"
        "- State: closed\n\n"
        "## Body\n\n"
        "## Comments (0 retrieved)"
    )
    assert outcome.body == expected_body


@pytest.mark.parametrize(
    ("pull_state_payload", "expected_state"),
    [
        ({"state": "open", "merged": False, "merged_at": None}, "open"),
        ({"state": "closed", "merged": False, "merged_at": None}, "closed"),
        ({"state": "closed", "merged": True, "merged_at": None}, "merged"),
        ({"state": "closed", "merged": False, "merged_at": "2025-01-01T00:00:00Z"}, "merged"),
    ],
)
async def test_fetch_github_pull_resolves_state_and_orders_issue_then_review_comments(
    monkeypatch: pytest.MonkeyPatch,
    pull_state_payload: dict[str, Any],
    expected_state: str,
) -> None:
    _clear_github_tokens(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/octocat/hello/pulls/10":
            return httpx.Response(
                200,
                json={
                    "title": "Add feature",
                    "user": {"login": "carol"},
                    "body": "Implements the feature.",
                    "labels": [{"name": "enhancement"}],
                    **pull_state_payload,
                },
            )
        if request.url.path == "/repos/octocat/hello/issues/10/comments":
            return httpx.Response(
                200,
                json=[{"user": {"login": "dave"}, "body": "General comment"}],
            )
        if request.url.path == "/repos/octocat/hello/pulls/10/comments":
            return httpx.Response(
                200,
                json=[{"user": {"login": "erin"}, "body": "Inline review note"}],
            )
        return httpx.Response(404)

    route = route_url("https://github.com/octocat/hello/pull/10/files")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    expected_body = (
        "# Add feature\n\n"
        "- Author: carol\n"
        "- URL: https://github.com/octocat/hello/pull/10\n"
        f"- State: {expected_state}\n"
        "- Labels: enhancement\n\n"
        "## Body\n\n"
        "Implements the feature.\n\n"
        "## Comments (2 retrieved)\n\n"
        "### 1. dave\n\n"
        "General comment\n\n"
        "### 2. erin\n\n"
        "Inline review note"
    )
    assert outcome.body == expected_body


async def test_fetch_github_pull_limits_issue_and_review_comments_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/comments"):
            return httpx.Response(200, json={"title": "Pull request"})
        kind = "General" if "/issues/" in request.url.path else "Review"
        page = int(request.url.params["page"])
        assert page <= 5
        start = (page - 1) * 100 + 1
        return httpx.Response(
            200,
            json=[{"body": f"{kind} {i}"} for i in range(start, start + 100)],
            headers={"Link": '<https://api.github.com/next>; rel="next"'},
        )

    route = route_url("https://github.com/octocat/hello/pull/10")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    assert "## Comments (1000 retrieved)\n" in outcome.body
    assert "General 500\n\nReview 1\n" in outcome.body
    assert outcome.body.endswith("Review 500")


async def test_fetch_github_discussion_fails_without_token_and_sends_no_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)
    request_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(200, json={})

    route = route_url("https://github.com/octocat/hello/discussions/7")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_github(route, client=client)

    assert exc_info.value.error == "GitHub discussions require a GITHUB_TOKEN (or GH_TOKEN)"
    assert request_count == 0


@pytest.mark.parametrize("source", ["GITHUB_TOKEN", "gh"])
async def test_fetch_github_discussion_queries_graphql_and_renders_markdown(
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    run = _clear_github_tokens(monkeypatch)
    if source == "gh":
        run.side_effect = None
        run.return_value.stdout = "ghp_discussion_secret\n"
    else:
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_discussion_secret")
    captured_request: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_request["method"] = request.method
        captured_request["url"] = str(request.url)
        captured_request["auth"] = request.headers.get("authorization")
        captured_request["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "data": {
                    "repository": {
                        "discussion": {
                            "title": "Design RFC",
                            "body": "Let us discuss the architecture.",
                            "closed": False,
                            "author": {"login": "frank"},
                            "labels": {"nodes": [{"name": "rfc"}]},
                            "comments": {
                                "nodes": [
                                    {"author": {"login": "grace"}, "body": "Looks solid."},
                                ]
                            },
                        }
                    }
                }
            },
        )

    route = route_url("https://github.com/octocat/hello/discussions/7")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    assert captured_request["method"] == "POST"
    assert captured_request["url"] == "https://api.github.com/graphql"
    assert captured_request["auth"] == "Bearer ghp_discussion_secret"
    assert captured_request["body"]["variables"] == {
        "owner": "octocat",
        "name": "hello",
        "number": 7,
    }
    expected_body = (
        "# Design RFC\n\n"
        "- Author: frank\n"
        "- URL: https://github.com/octocat/hello/discussions/7\n"
        "- State: open\n"
        "- Labels: rfc\n\n"
        "## Body\n\n"
        "Let us discuss the architecture.\n\n"
        "## Comments (1 retrieved)\n\n"
        "### 1. grace\n\n"
        "Looks solid."
    )
    assert outcome.body == expected_body


@pytest.mark.parametrize("longer_connection", ["comments", "labels"])
async def test_fetch_github_discussion_paginates_comments_and_labels_independently(
    monkeypatch: pytest.MonkeyPatch, longer_connection: str
) -> None:
    _clear_github_tokens(monkeypatch)
    monkeypatch.setenv("GH_TOKEN", "test-token")
    comments = [{"body": f"Message {i}"} for i in range(1, 102)]
    labels = [{"name": f"tag{i}"} for i in range(1, 102)]
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert calls <= 2
        payload = json.loads(request.content)
        assert "hasNextPage" in payload["query"] and "endCursor" in payload["query"]
        variables = payload["variables"]
        discussion = {}
        for key, nodes in (("comments", comments), ("labels", labels)):
            has_more = key == longer_connection and calls == 1
            if calls == 2:
                if key != longer_connection:
                    assert not variables["include" + key.title()]
                    continue
                assert variables[key + "After"] == key + "-cursor"
            discussion[key] = {
                "nodes": nodes[:100] if calls == 1 else nodes[100:],
                "pageInfo": {"hasNextPage": has_more, "endCursor": key + "-cursor"},
            }
        return httpx.Response(200, json={"data": {"repository": {"discussion": discussion}}})

    route = route_url("https://github.com/octocat/hello/discussions/7")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_github(route, client=client)

    assert calls == 2
    assert outcome.body.startswith("- URL: https://github.com/octocat/hello/discussions/7\n")
    assert "- State:" not in outcome.body
    assert "unknown" not in outcome.body
    assert outcome.body.count("Message 1\n") == 1
    assert outcome.body.count("tag1,") == 1
    if longer_connection == "comments":
        assert "## Comments (101 retrieved)" in outcome.body
        assert outcome.body.endswith("Message 101")
    else:
        assert "## Comments (100 retrieved)" in outcome.body
        assert "tag100, tag101\n" in outcome.body


@pytest.mark.parametrize("cursor", [None, "repeated"])
async def test_fetch_github_discussion_rejects_invalid_next_cursor(
    monkeypatch: pytest.MonkeyPatch, cursor: str | None
) -> None:
    _clear_github_tokens(monkeypatch)
    monkeypatch.setenv("GH_TOKEN", "test-token")
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert calls <= 2
        comments = {
            "nodes": [{"body": "Comment"}],
            "pageInfo": {"hasNextPage": True, "endCursor": cursor},
        }
        return httpx.Response(
            200, json={"data": {"repository": {"discussion": {"comments": comments}}}}
        )

    route = route_url("https://github.com/octocat/hello/discussions/8")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError, match="pagination"):
            await fetch_github(route, client=client)


async def test_fetch_github_discussion_reports_graphql_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)
    monkeypatch.setenv("GH_TOKEN", "ghp_fallback_token")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"errors": [{"message": "Could not resolve to a Discussion"}]},
        )

    route = route_url("https://github.com/octocat/hello/discussions/99")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_github(route, client=client)

    assert exc_info.value.error == "error: GitHub GraphQL: Could not resolve to a Discussion"


async def test_fetch_github_discussion_reports_missing_discussion_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)
    monkeypatch.setenv("GH_TOKEN", "ghp_fallback_token")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"repository": {"discussion": None}}})

    route = route_url("https://github.com/octocat/hello/discussions/99")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_github(route, client=client)

    assert exc_info.value.error == "error: GitHub discussion 99 not found"


@pytest.mark.parametrize(
    ("github_token", "gh_token", "expected_auth_header"),
    [
        (None, None, "Bearer ghp_cli"),
        ("   ", " ", "Bearer ghp_cli"),
        ("ghp_primary", None, "Bearer ghp_primary"),
        (None, "ghp_secondary", "Bearer ghp_secondary"),
        ("   ", "ghp_secondary", "Bearer ghp_secondary"),
        ("ghp_primary", "ghp_secondary", "Bearer ghp_primary"),
    ],
)
async def test_fetch_github_sends_expected_authorization_header(
    monkeypatch: pytest.MonkeyPatch,
    github_token: str | None,
    gh_token: str | None,
    expected_auth_header: str | None,
) -> None:
    run = _clear_github_tokens(monkeypatch)
    run.side_effect = None
    run.return_value.stdout = "ghp_cli\n"
    if github_token is not None:
        monkeypatch.setenv("GITHUB_TOKEN", github_token)
    if gh_token is not None:
        monkeypatch.setenv("GH_TOKEN", gh_token)

    seen_auth_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth_headers.append(request.headers.get("authorization"))
        if request.url.path.endswith("/readme"):
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={"full_name": "octocat/auth-check", "owner": {"login": "octocat"}},
        )

    route = route_url("https://github.com/octocat/auth-check")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await fetch_github(route, client=client)

    assert seen_auth_headers == [expected_auth_header, expected_auth_header]
    if expected_auth_header == "Bearer ghp_cli":
        run.assert_called_once()
        assert run.call_args.args[0] == ["gh", "auth", "token", "--hostname", "github.com"]
        env = run.call_args.kwargs["env"]
        assert "GH_TOKEN" not in env and "GITHUB_TOKEN" not in env
        assert env["GH_PROMPT_DISABLED"] == "1"
        assert run.call_args.kwargs["stdin"] == subprocess.DEVNULL
        assert run.call_args.kwargs["stderr"] == subprocess.DEVNULL
        assert run.call_args.kwargs["timeout"] > 0
    else:
        run.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError(),
        subprocess.CalledProcessError(1, "gh"),
        subprocess.TimeoutExpired("gh", 1),
        None,
    ],
    ids=["missing", "logged-out", "timeout", "blank"],
)
async def test_fetch_github_uses_anonymous_rest_when_gh_has_no_token(
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception | None,
) -> None:
    run = _clear_github_tokens(monkeypatch)
    run.side_effect = failure
    run.return_value.stdout = "  \n"

    def handler(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        if request.url.path.endswith("/readme"):
            return httpx.Response(404)
        return httpx.Response(200, json={"full_name": "octocat/auth-check"})

    route = route_url("https://github.com/octocat/auth-check")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await fetch_github(route, client=client)
    run.assert_called_once()


@pytest.mark.parametrize(
    ("status", "remaining", "authenticated"),
    [
        (403, None, False),
        (403, "1", False),
        (429, None, False),
        (500, "0", False),
        (403, "0", True),
        (429, "0", True),
    ],
)
async def test_github_omits_login_hint_unless_anonymous_quota_is_exhausted(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    remaining: str | None,
    authenticated: bool,
) -> None:
    _clear_github_tokens(monkeypatch)
    if authenticated:
        monkeypatch.setenv("GH_TOKEN", "test-token")

    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"X-RateLimit-Remaining": remaining} if remaining is not None else {}
        return httpx.Response(status, headers=headers)

    route = route_url("https://github.com/octocat/hello")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_github(route, client=client)
    assert exc_info.value.error == f"http {status}"
    assert not exc_info.value.warn_on_success


async def test_fetch_github_maps_timeout_and_http_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_github_tokens(monkeypatch)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    route = route_url("https://github.com/octocat/slow")
    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_github(route, client=client)

    assert exc_info.value.error == "timeout"
