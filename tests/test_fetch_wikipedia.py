import httpx
import pytest

from stealthserp.fetch.format import extract_title_from_markdown
from stealthserp.fetch.router import route_url
from stealthserp.fetch.types import BackendFailedError
from stealthserp.fetch.wikipedia import fetch_wikipedia


async def test_fetch_wikipedia_queries_mediawiki_api_and_extracts_summary() -> None:
    seen_requests: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(
            (
                f"{request.url.scheme}://{request.url.host}{request.url.path}",
                dict(request.url.params),
            )
        )
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": [
                        {
                            "pageid": 23862,
                            "title": "Python (programming language)",
                            "extract": (
                                "Python is a high-level programming language.\n"
                                "It emphasizes code readability.\n\n"
                                "== History ==\n"
                                "Python was conceived in the late 1980s."
                            ),
                        }
                    ]
                }
            },
        )

    route = route_url("https://en.wikipedia.org/wiki/Python_(programming_language)")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_wikipedia(route, client=client)

    assert seen_requests == [
        (
            "https://en.wikipedia.org/w/api.php",
            {
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "prop": "extracts",
                "explaintext": "1",
                "redirects": "1",
                "titles": "Python_(programming_language)",
            },
        )
    ]
    assert outcome.url == "https://en.wikipedia.org/wiki/Python_(programming_language)"
    assert extract_title_from_markdown(outcome.body) == "Python (programming language)"
    expected_body = (
        "# Python (programming language)\n\n"
        "- URL: https://en.wikipedia.org/wiki/Python_(programming_language)\n"
        "- Summary: Python is a high-level programming language.\n\n"
        "## Article\n\n"
        "Python is a high-level programming language.\n"
        "It emphasizes code readability.\n\n"
        "== History ==\n"
        "Python was conceived in the late 1980s."
    )
    assert outcome.body == expected_body


async def test_fetch_wikipedia_supports_formatversion_1_pages_mapping() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": {
                        "42": {
                            "title": "日本",
                            "extract": "\n\n日本は東アジアの島国である。\n\n詳しい本文。",
                        }
                    }
                }
            },
        )

    route = route_url("https://ja.wikipedia.org/wiki/%E6%97%A5%E6%9C%AC")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_wikipedia(route, client=client)

    assert "# 日本\n" in outcome.body
    assert "- URL: https://ja.wikipedia.org/wiki/%E6%97%A5%E6%9C%AC\n" in outcome.body
    assert "- Summary: 日本は東アジアの島国である。\n" in outcome.body


@pytest.mark.parametrize(
    "pages_payload",
    [
        [{"title": "No Such Page", "missing": True}],
        {"-1": {"title": "No Such Page", "missing": ""}},
        [],
    ],
)
async def test_fetch_wikipedia_fails_when_page_is_missing(
    pages_payload: list[dict[str, object]] | dict[str, dict[str, object]],
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"query": {"pages": pages_payload}})

    route = route_url("https://en.wikipedia.org/wiki/No_Such_Page")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_wikipedia(route, client=client)

    assert "not found" in exc_info.value.error


async def test_fetch_wikipedia_omits_unavailable_page_title() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["titles"] == "A&B"
        return httpx.Response(200, json={"query": {"pages": [{"extract": "Article text."}]}})

    route = route_url("https://en.wikipedia.org/wiki/A%26B")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_wikipedia(route, client=client)

    assert outcome.body.startswith("- URL: https://en.wikipedia.org/wiki/A%26B\n")


async def test_fetch_wikipedia_fails_when_extract_is_empty() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"query": {"pages": [{"title": "Empty Page", "extract": "   "}]}},
        )

    route = route_url("https://en.wikipedia.org/wiki/Empty_Page")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_wikipedia(route, client=client)

    assert "no plain text extract" in exc_info.value.error


async def test_fetch_wikipedia_maps_http_and_timeout_errors() -> None:
    route = route_url("https://en.wikipedia.org/wiki/Python")

    def error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(error_handler)) as client:
        with pytest.raises(BackendFailedError) as http_exc:
            await fetch_wikipedia(route, client=client)
    assert http_exc.value.error == "http 500"

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow wiki", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        with pytest.raises(BackendFailedError) as timeout_exc:
            await fetch_wikipedia(route, client=client)
    assert timeout_exc.value.error == "timeout"
