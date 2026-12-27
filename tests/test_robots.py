import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from monomi.robots import Robots

ORIGIN = "https://example.test"


async def test_matching_groups_combine_and_override_wildcard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rules = """User-agent: *
        Disallow: /
        User-agent: mono
        Disallow: /other
        User-agent: another
        User-agent: Monomi # our group
        Disallow: /a
        Allow: /a/public
        Disallow: /a/public
        User-agent: monomi
        Disallow: /b
        Disallow: /a/public/private
    """
    get = AsyncMock(return_value=httpx.Response(200, text=rules))
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    robots = Robots()
    assert await robots.allows(ORIGIN + "/other")
    assert not await robots.allows(ORIGIN + "/a")
    assert not await robots.allows(ORIGIN + "/b")
    assert await robots.allows(ORIGIN + "/a/public")
    assert not await robots.allows(ORIGIN + "/a/public/private")
    get.assert_awaited_once_with(ORIGIN + "/robots.txt")


async def test_end_anchor_is_not_part_of_the_matching_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rules = "User-agent: *\nAllow: /x\nDisallow: /x$\nDisallow: /x%24$"
    monkeypatch.setattr(
        httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, text=rules))
    )
    robots = Robots()
    assert await robots.allows(ORIGIN + "/x")
    assert not await robots.allows(ORIGIN + "/x%24")
    assert not await robots.allows(ORIGIN + "/x$")


@pytest.mark.parametrize(("first", "second"), [("monomi", "other"), ("other", "monomi")])
async def test_crawl_delay_between_agents_applies_to_the_whole_group(
    monkeypatch: pytest.MonkeyPatch, first: str, second: str
) -> None:
    rules = f"""User-agent: {first}
        Crawl-delay: 1
        User-agent: {second}
        Disallow: /private
        User-agent: other
        Crawl-delay: 5
        Disallow: /public
    """
    monkeypatch.setattr(
        httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, text=rules))
    )
    robots = Robots()
    assert not await robots.allows(ORIGIN + "/private")
    assert await robots.allows(ORIGIN + "/public")
    monkeypatch.setattr("monomi.robots.now_monotonic", lambda: 100.0)
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    robots.record_page_start(ORIGIN + "/public")
    await robots.reserve_page_start(ORIGIN + "/next")
    sleep.assert_awaited_once_with(1)


async def test_interval_spaces_page_requests_without_crawl_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    robots = Robots(interval_sec=0.5)
    monkeypatch.setattr("monomi.robots.now_monotonic", lambda: 100.0)
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    robots.record_page_start(ORIGIN + "/first")
    await robots.reserve_page_start(ORIGIN + "/second")
    sleep.assert_awaited_once_with(0.5)


async def test_wait_includes_connection_setup_but_not_response_latency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    robots = Robots(interval_sec=1)
    now = 100.0
    monkeypatch.setattr("monomi.robots.now_monotonic", lambda: now)

    async def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds
        if now == 101:
            # The request started 0.25 seconds after dispatch, then took 0.75 seconds.
            robots.record_page_start(ORIGIN + "/first", elapsed_sec=0.75)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    robots.record_page_start(ORIGIN + "/first")
    await robots.reserve_page_start(ORIGIN + "/second")
    assert now == 101.25


@pytest.mark.parametrize("cancel_middle", [False, True])
async def test_page_waits_for_the_previous_page_request_of_the_origin_to_start(
    monkeypatch: pytest.MonkeyPatch, cancel_middle: bool
) -> None:
    rules = "User-agent: *\nCrawl-delay: 1"
    monkeypatch.setattr(
        httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, text=rules))
    )
    robots = Robots()
    await robots.allows(ORIGIN + "/start")
    monkeypatch.setattr("monomi.robots.now_monotonic", lambda: 100.0)
    first_started = await robots.reserve_page_start(ORIGIN + "/first")
    if cancel_middle:
        middle = asyncio.create_task(robots.reserve_page_start(ORIGIN + "/middle"))
    following = asyncio.create_task(robots.reserve_page_start(ORIGIN + "/following"))
    await asyncio.sleep(0)
    if cancel_middle:
        middle.cancel()
        with pytest.raises(asyncio.CancelledError):
            await middle
    await asyncio.sleep(0)
    assert not following.done()
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)

    robots.record_page_start(ORIGIN + "/first")
    first_started.set()

    await asyncio.wait_for(following, timeout=5)
    sleep.assert_awaited_once_with(1)


async def test_cancelled_page_waiter_releases_the_next_page_of_the_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rules = "User-agent: *\nCrawl-delay: 0.01"
    monkeypatch.setattr(
        httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, text=rules))
    )
    robots = Robots()
    await robots.allows(ORIGIN + "/start")
    robots.record_page_start(ORIGIN + "/start")
    waiting = asyncio.create_task(robots.reserve_page_start(ORIGIN + "/waiting"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    following = asyncio.create_task(robots.reserve_page_start(ORIGIN + "/following"))

    assert (await asyncio.wait_for(following, timeout=5)).is_set() is False


async def test_concurrent_checks_of_one_origin_fetch_rules_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get = AsyncMock(return_value=httpx.Response(200, text="User-agent: *\nDisallow: /private"))
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    robots = Robots()
    assert await asyncio.gather(robots.allows(ORIGIN + "/a"), robots.allows(ORIGIN + "/b")) == [
        True,
        True,
    ]
    get.assert_awaited_once_with(ORIGIN + "/robots.txt")


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/rates/2026.pdf#part", False),
        ("/rates/2026.pdf?v=1", True),
        ("/download?file=x&old=yes#today", False),
        ("/downloadXfile=x&old=yes", True),
        ("/A%62c", False),
        ("/abc", True),
        ("/caf%C3%A9", False),
        ("/a%2fb", False),
        ("/a/b", True),
        ("/literal*$", False),
        ("/literalx$", True),
    ],
)
async def test_wildcard_groups_match_normalized_paths_and_queries(
    monkeypatch: pytest.MonkeyPatch, path: str, allowed: bool
) -> None:
    rules = """User-agent: *
        Disallow: /rates/*.pdf$
        Disallow: /download?file=*&old=yes$
        User-agent: *
        Disallow: /%41bc
        Disallow: /café
        Disallow: /a%2Fb
        Disallow: /literal%2A%24$
    """
    monkeypatch.setattr(
        httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, text=rules))
    )
    assert await Robots().allows(ORIGIN + path) is allowed


@pytest.mark.parametrize(
    ("outcome", "allowed"),
    [
        (httpx.Response(403), True),
        (httpx.Response(404), True),
        (TimeoutError(), True),
        (httpx.ConnectError("unreachable"), True),
        (httpx.Response(503), False),
        (httpx.Response(302), False),
    ],
)
async def test_robots_fetch_failures_apply_to_the_whole_origin(
    monkeypatch: pytest.MonkeyPatch, outcome: httpx.Response | Exception, allowed: bool
) -> None:
    get = AsyncMock(side_effect=[outcome])
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    robots = Robots()
    assert await robots.allows(ORIGIN + "/start") is allowed
    assert await robots.allows(ORIGIN + "/other") is allowed
    get.assert_awaited_once()


@pytest.mark.parametrize(
    ("response", "allowed"),
    [
        (b"", True),
        (b"HTTP/1.1 302 Found\r\nLocation: http://example.test:bad/\r\n\r\n", False),
        (b"HTTP/1.1 503 Unavailable\r\n\r\n", False),
    ],
)
async def test_disconnect_before_response_allows_crawling_but_not_invalid_redirects_or_5xx(
    response: bytes, allowed: bool
) -> None:
    async def respond(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(response)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        assert await Robots().allows(f"http://127.0.0.1:{port}/start") is allowed


@pytest.mark.parametrize("redirects", [5, 6])
async def test_robots_follows_up_to_five_redirects_for_the_original_origin(
    monkeypatch: pytest.MonkeyPatch, redirects: int
) -> None:
    requests = []

    async def respond(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if len(requests) <= redirects:
            return httpx.Response(302, headers={"location": f"https://rules.test/{len(requests)}"})
        return httpx.Response(200, text="User-agent: *\nDisallow: /private")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    robots = Robots()
    assert not await robots.allows(ORIGIN + "/private")
    assert await robots.allows(ORIGIN + "/public") is (redirects == 5)
    assert requests == [ORIGIN + "/robots.txt", *(f"https://rules.test/{i}" for i in range(1, 6))]
