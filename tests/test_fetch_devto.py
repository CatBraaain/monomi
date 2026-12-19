import httpx
import pytest

from stealthweb.fetch.devto import fetch_devto
from stealthweb.fetch.router import route_url
from stealthweb.fetch.types import BackendFailedError

_ARTICLE_URL = "https://dev.to/alice/my-article"
_ARTICLE_API = "https://dev.to/api/articles/alice/my-article"
_COMMENTS_API = "https://dev.to/api/comments"
_FOREM_V1_ACCEPT = "application/vnd.forem.api-v1+json"
_BODY_MARKDOWN = "\n    Hello **world**  \n"


async def test_article_includes_replies_in_thread_order() -> None:
    canonical_url = f"{_ARTICLE_URL}-1jpm"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "dev.to"
        assert request.headers["accept"] == _FOREM_V1_ACCEPT
        if str(request.url) == _ARTICLE_API:
            return httpx.Response(
                200,
                json={
                    "id": 42,
                    "url": canonical_url,
                    "title": "A sample\r\narticle",
                    "body_markdown": _BODY_MARKDOWN,
                    "user": {"username": "alice", "name": "Alice"},
                },
            )
        assert str(request.url.copy_with(query=None)) == _COMMENTS_API
        assert request.url.params["a_id"] == "42"
        return httpx.Response(
            200,
            json=[
                {
                    "body_html": '<p>First with a <a href="https://example.org/">link</a></p>',
                    "user": {"username": "bob"},
                    "children": [
                        {
                            "body_html": "<p>Reply</p>\n\n<p>Second line</p>",
                            "user": {"username": "carol"},
                            "children": [],
                        }
                    ],
                },
                {"body_html": "<p>Second</p>", "user": {"username": "dave"}, "children": []},
            ],
        )

    route = route_url(f"{_ARTICLE_URL}?preview=1")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_devto(route, client=client)

    assert outcome.url == canonical_url
    assert outcome.body == (
        f"# A sample article\n\n- Author: alice\n- URL: {canonical_url}\n\n"
        "## Article\n\n    Hello **world**  \n\n## Comments (3 retrieved)\n\n"
        "### 1. bob\n\nFirst with a [link](https://example.org/)\n\n"
        "### 2. carol\n\nReply\n\nSecond line\n\n### 3. dave\n\nSecond"
    )


async def test_leaf_comments_without_children_key_are_included() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == _ARTICLE_API:
            return httpx.Response(200, json={"id": 7, "url": _ARTICLE_URL, "body_markdown": ""})
        return httpx.Response(
            200,
            json=[
                {
                    "body_html": "<p>Parent</p>",
                    "user": {"username": "bob"},
                    "children": [{"body_html": "<p>Leaf</p>", "user": {"username": "carol"}}],
                },
                {"body_html": "<p>Top-level leaf</p>", "user": {"username": "dave"}},
            ],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_devto(route_url(_ARTICLE_URL), client=client)

    assert outcome.body == (
        f"- URL: {_ARTICLE_URL}\n\n## Article\n\n## Comments (3 retrieved)\n\n"
        "### 1. bob\n\nParent\n\n### 2. carol\n\nLeaf\n\n### 3. dave\n\nTop-level leaf"
    )


async def test_empty_article_without_title_or_author_omits_unavailable_fields() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == _ARTICLE_API:
            return httpx.Response(
                200,
                json={"id": 7, "url": _ARTICLE_URL, "title": None, "body_markdown": ""},
            )
        assert str(request.url.copy_with(query=None)) == _COMMENTS_API
        assert request.url.params["a_id"] == "7"
        return httpx.Response(200, json=[])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_devto(route_url(_ARTICLE_URL), client=client)

    assert outcome.url == _ARTICLE_URL
    assert outcome.body == f"- URL: {_ARTICLE_URL}\n\n## Article\n\n## Comments (0 retrieved)"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, json={"error": "not found", "status": 404}),
        httpx.Response(200, text="<html>not JSON</html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"message": "missing article"}),
        httpx.Response(
            200, json={"id": 1, "body_markdown": "Body", "url": "https://example.org/a/b"}
        ),
        httpx.Response(200, json={"id": 1, "body_markdown": "Body", "url": "https://dev.to/"}),
        httpx.Response(200, json={"id": 1, "body_markdown": "Body", "url": "https://dev.to/a b"}),
        httpx.Response(200, json={"id": "1", "body_markdown": "Body", "url": _ARTICLE_URL}),
        httpx.Response(200, json={"id": 1, "body_markdown": None, "url": _ARTICLE_URL}),
    ],
)
async def test_invalid_article_response_fails_without_following_untrusted_urls(
    response: httpx.Response,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == _ARTICLE_API
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError, match="http 404|error: .*DEV Community"):
            await fetch_devto(route_url(_ARTICLE_URL), client=client)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404),
        httpx.Response(200, json={"error": "not found"}),
        httpx.Response(200, text="<html>not JSON</html>"),
        httpx.Response(200, json=["<p>not an object</p>"]),
        httpx.Response(200, json=[{"body_html": None, "children": []}]),
        httpx.Response(200, json=[{"body_html": "<p>First</p>", "children": [None]}]),
        httpx.Response(200, json=[{"body_html": "<p>First</p>", "children": {}}]),
    ],
)
async def test_bad_comment_tree_fails_instead_of_returning_partial_comments(
    response: httpx.Response,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == _ARTICLE_API:
            return httpx.Response(
                200,
                json={"id": 7, "url": _ARTICLE_URL, "title": "Article", "body_markdown": "Body"},
            )
        assert request.url.host == "dev.to"
        assert request.url.params["a_id"] == "7"
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError, match="http 404|error: .*DEV Community"):
            await fetch_devto(route_url(_ARTICLE_URL), client=client)
