import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from playwright.async_api import StorageStateCookie
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from monomi import signals as signals_module
from monomi.browser.session import BrowserLaunchError, BrowserSession
from monomi.fetch import camoufox_backend
from monomi.fetch import runner as runner_module
from monomi.fetch.format import format_error_reason
from monomi.fetch.http import DEFAULT_USER_AGENT, fetch_http
from monomi.fetch.runner import execute_fetch
from monomi.fetch.types import (
    BackendFailedError,
    BackendName,
    BackendOutcome,
    FetchFailedError,
    FetchFallback,
    InvalidFetchUrlError,
    RouteMatch,
    RssNotFeedError,
)
from monomi.signals import DeadlineExceededError, current_deadline

ARTICLE_HTML = (Path(__file__).resolve().parent / "fixtures" / "flow" / "article.html").read_text(
    encoding="utf-8"
)


class SpyBrowserSession(BrowserSession):
    def __init__(self, close_warnings: list[str] | None = None) -> None:
        super().__init__()
        self._close_warnings = list(close_warnings or [])
        self.close_calls = 0

    async def close(self) -> list[str]:
        self.close_calls += 1
        return self._close_warnings


def test_api_fetch_does_not_import_browser_dependencies() -> None:
    code = """
import sys
from monomi import cli, fetch

assert set(fetch.__all__) <= set(dir(fetch))
url = "https://github.com/owner/repo"
assert fetch.route_url(url).backends[0] == "github"
assert "monomi.fetch.runner" not in sys.modules
assert "httpx" not in sys.modules

from monomi.fetch import BackendHandler, BackendOutcome, github

async def fetch_github(route, session):
    return BackendOutcome(body="Repository")

assert "monomi.browser.session" not in sys.modules
github.fetch_github = fetch_github
assert cli.main(["fetch", url]) == 0
loaded = {"trafilatura", "bs4", "playwright"} & sys.modules.keys()
assert not loaded, loaded
"""
    completed = subprocess.run(
        [sys.executable, "-c", code], check=False, capture_output=True, text=True
    )
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize("question_status", [200, 503])
async def test_execute_fetch_reuses_one_client_per_fetch_without_sharing_cookies(
    monkeypatch: pytest.MonkeyPatch, question_status: int
) -> None:
    clients: list[httpx.AsyncClient] = []
    requests: list[httpx.Request] = []
    client_class = httpx.AsyncClient
    question_path = "/2.3/questions/12345"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == question_path:
            return httpx.Response(
                question_status,
                json={"items": [{"body": "Question"}]},
                headers={"Set-Cookie": "session=private; Path=/"},
            )
        if request.url.path.endswith("/answers"):
            return httpx.Response(200, json={"items": []})
        return httpx.Response(502)

    def make_client() -> httpx.AsyncClient:
        client = client_class(transport=httpx.MockTransport(handler))
        clients.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", make_client)

    async def fail_browser(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise BackendFailedError("captcha")

    url = "https://stackoverflow.com/questions/12345"
    for attempt in (1, 2):
        if question_status == 200:
            response = await execute_fetch(url)
            assert response.fallbacks == []
            expected_paths = [question_path, f"{question_path}/answers"]
        else:
            with pytest.raises(FetchFailedError) as failure:
                await execute_fetch(url, backend_overrides={"camoufox": fail_browser})
            assert failure.value.failures == [
                FetchFallback("stackoverflow", "http 502"),
                FetchFallback("camoufox", "captcha"),
            ]
            expected_paths = [question_path, "/feeds/question/12345"]

        assert [request.url.path for request in requests] == expected_paths * attempt
        assert all("cookie" not in request.headers for request in requests)
        assert len(clients) == attempt
        assert clients[-1].is_closed


@pytest.mark.parametrize(
    ("url", "backend", "errors"),
    [
        ("https://stackoverflow.com/questions/1/title", "stackoverflow", ["http 403", "http 502"]),
        ("https://askubuntu.com/questions/1/title", "stackexchange", ["http 403", "http 502"]),
        ("https://gitlab.com/group/project/-/issues/1", "gitlab", ["http 403"]),
        ("https://news.ycombinator.com/item?id=42#comment", "hackernews", ["http 403"]),
        ("https://en.wikipedia.org/wiki/Python?oldid=1", "wikipedia", ["http 403"]),
        ("https://dev.to/org/article", "devto", ["http 403"]),
    ],
)
async def test_site_failure_opens_original_url_and_preserves_failed_stages(
    monkeypatch: pytest.MonkeyPatch, url: str, backend: BackendName, errors: list[str]
) -> None:
    monkeypatch.setenv("GITLAB_TOKEN", "test-token")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502 if request.url.path.startswith("/feeds/") else 403)

    client_class = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda: client_class(transport=httpx.MockTransport(handler))
    )

    async def browser(
        _session: Any, input_url: str, *, cookies: list[StorageStateCookie] | None = None
    ) -> BackendOutcome:
        assert input_url == url
        return BackendOutcome(body="Page", url=input_url)

    monkeypatch.setattr(camoufox_backend, "fetch_via_camoufox", browser)
    result = await execute_fetch(url, session=SpyBrowserSession())
    assert result.backend == "camoufox"
    assert result.url == url
    assert result.fallbacks == [FetchFallback(backend, error) for error in errors]


async def test_execute_fetch_html_bypasses_adapters_and_omits_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://github.com/owner/repo?view=readme#section"
    final_url = "https://github.com/owner/repo/final"
    rendered_html = "<html>\n# Not a Markdown title\n</html>\n"
    cookies: list[StorageStateCookie] = [
        {"name": "session", "value": "private", "domain": "github.com", "path": "/"}
    ]
    session = SpyBrowserSession()

    async def browser(
        browser_session: Any,
        input_url: str,
        *,
        cookies: list[StorageStateCookie] | None = None,
        html: bool = False,
    ) -> BackendOutcome:
        assert browser_session is session
        assert input_url == url
        assert cookies == [
            {"name": "session", "value": "private", "domain": "github.com", "path": "/"}
        ]
        assert html is True
        return BackendOutcome(body=rendered_html, url=final_url, stage_failures=("captcha",))

    async def unexpected_adapter(_route: RouteMatch, _session: Any) -> BackendOutcome:
        pytest.fail("HTML must bypass site-specific adapters")

    monkeypatch.setattr(camoufox_backend, "fetch_via_camoufox", browser)
    result = await execute_fetch(
        url,
        session=session,
        cookies=cookies,
        html=True,
        backend_overrides={"github": unexpected_adapter},
    )

    assert result.backend == "camoufox"
    assert result.url == final_url
    assert result.body == rendered_html
    assert result.title is None
    assert result.fallbacks == [FetchFallback("camoufox", "captcha")]


async def test_execute_fetch_html_bypasses_adapters_without_cookies() -> None:
    seen_routes: list[RouteMatch] = []

    async def browser(route: RouteMatch, _session: Any) -> BackendOutcome:
        seen_routes.append(route)
        return BackendOutcome(body="<html>page</html>")

    async def unexpected_adapter(_route: RouteMatch, _session: Any) -> BackendOutcome:
        pytest.fail("HTML must bypass site-specific adapters")

    url = "https://github.com/owner/repo?view=readme#section"
    response = await execute_fetch(
        url,
        html=True,
        session=SpyBrowserSession(),
        backend_overrides={"github": unexpected_adapter, "camoufox": browser},
    )

    assert response.backend == "camoufox"
    assert seen_routes == [
        RouteMatch(backends=("camoufox",), normalized_url=url, params={}, input_url=url)
    ]


async def test_execute_fetch_html_does_not_fall_back_to_adapters_after_failure() -> None:
    async def browser(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise BackendFailedError("captcha", stage_failures=("captcha", "captcha"))

    async def unexpected_adapter(_route: RouteMatch, _session: Any) -> BackendOutcome:
        pytest.fail("HTML must bypass site-specific adapters")

    with pytest.raises(FetchFailedError) as failure:
        await execute_fetch(
            "https://github.com/owner/repo",
            html=True,
            session=SpyBrowserSession(),
            backend_overrides={"github": unexpected_adapter, "camoufox": browser},
        )

    assert failure.value.failures == [FetchFallback("camoufox", "captcha")]


async def test_execute_fetch_does_not_create_browser_session_for_non_camoufox_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_sessions: list[SpyBrowserSession] = []

    def make_spy_session() -> SpyBrowserSession:
        created = SpyBrowserSession()
        created_sessions.append(created)
        return created

    monkeypatch.setattr("monomi.browser.session.BrowserSession", make_spy_session)

    async def fake_hackernews(route: RouteMatch, session: Any) -> BackendOutcome:
        assert session is None
        assert route.params == {"item_id": "123"}
        return BackendOutcome(
            body="# HackerNews Post\n\n- Permalink: https://news.ycombinator.com/item?id=123\n\nBody"
        )

    response = await execute_fetch(
        "https://news.ycombinator.com/item?id=123",
        backend_overrides={"hackernews": fake_hackernews},
    )

    assert created_sessions == []
    assert response.backend == "hackernews"
    assert response.url == "https://news.ycombinator.com/item?id=123"
    assert response.title == "HackerNews Post"
    assert response.fallbacks == []
    assert response.took_ms >= 0


async def test_execute_fetch_lazily_creates_and_closes_browser_session_for_camoufox(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    created_sessions: list[SpyBrowserSession] = []

    def make_spy_session() -> SpyBrowserSession:
        created = SpyBrowserSession(close_warnings=["xvfb did not exit cleanly"])
        created_sessions.append(created)
        return created

    monkeypatch.setattr("monomi.browser.session.BrowserSession", make_spy_session)
    seen_sessions: list[Any] = []

    async def fake_rss(_route: RouteMatch, session: Any) -> BackendOutcome:
        seen_sessions.append(session)
        raise RssNotFeedError("not a feed")

    async def fake_camoufox(_route: RouteMatch, session: Any) -> BackendOutcome:
        seen_sessions.append(session)
        return BackendOutcome(
            body="# Final Page\n\n- URL: https://example.com/final\n\nHello",
            url="https://example.com/final",
        )

    response = await execute_fetch(
        "https://example.com/start",
        backend_overrides={"rss": fake_rss, "camoufox": fake_camoufox},
    )

    assert seen_sessions[0] is None
    assert len(created_sessions) == 1
    owned_session = created_sessions[0]
    assert seen_sessions[1] is owned_session
    assert owned_session.close_calls == 1
    assert response.backend == "camoufox"
    assert response.url == "https://example.com/final"
    assert response.title == "Final Page"
    assert response.fallbacks == [
        FetchFallback(backend="rss", error="response is not a feed (no RSS/Atom entries)")
    ]
    assert "Warning: xvfb did not exit cleanly" in capsys.readouterr().err


async def test_execute_fetch_does_not_close_caller_provided_session() -> None:
    caller_session = SpyBrowserSession()

    async def fake_rss(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise RssNotFeedError("not a feed")

    async def fake_camoufox(_route: RouteMatch, session: Any) -> BackendOutcome:
        assert session is caller_session
        return BackendOutcome(
            body="- URL: https://example.com/a\n\nText", url="https://example.com/a"
        )

    response = await execute_fetch(
        "https://example.com/a",
        session=caller_session,
        backend_overrides={"rss": fake_rss, "camoufox": fake_camoufox},
    )

    assert response.title is None
    assert caller_session.close_calls == 0


async def test_execute_fetch_omits_rss_not_feed_from_fetch_failed_error() -> None:
    async def fake_rss(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise RssNotFeedError("html page")

    async def fake_camoufox(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise BackendFailedError("captcha", stage_failures=("captcha", "captcha"))

    with pytest.raises(FetchFailedError) as exc_info:
        await execute_fetch(
            "https://example.com/article",
            session=SpyBrowserSession(),
            backend_overrides={"rss": fake_rss, "camoufox": fake_camoufox},
        )

    assert exc_info.value.failures == [FetchFallback(backend="camoufox", error="captcha")]
    assert str(exc_info.value) == "Fetch failed: camoufox: captcha"


async def test_execute_fetch_records_all_stage_failures_in_fallbacks_on_success() -> None:
    async def fake_github(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise BackendFailedError(
            "http 403",
            stage_failures=("http 429", "http 403"),
        )

    async def fake_camoufox(_route: RouteMatch, _session: Any) -> BackendOutcome:
        return BackendOutcome(
            body="# Repo\n\n- URL: https://github.com/octocat/hello\n\nREADME",
            url="https://github.com/octocat/hello",
            stage_failures=("captcha",),
        )

    response = await execute_fetch(
        "https://github.com/octocat/hello",
        session=SpyBrowserSession(),
        backend_overrides={"github": fake_github, "camoufox": fake_camoufox},
    )

    assert response.backend == "camoufox"
    assert response.fallbacks == [
        FetchFallback(backend="github", error="http 429"),
        FetchFallback(backend="github", error="http 403"),
        FetchFallback(backend="camoufox", error="captcha"),
    ]


async def test_execute_fetch_uses_last_stage_failure_per_backend_in_fetch_failed_error() -> None:
    async def fake_github(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise BackendFailedError(
            "http 502",
            stage_failures=("http 403", "timeout", "http 502"),
        )

    async def fake_camoufox(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise BackendFailedError(
            "no content",
            stage_failures=("captcha", "no content"),
        )

    with pytest.raises(FetchFailedError) as exc_info:
        await execute_fetch(
            "https://github.com/octocat/hello",
            session=SpyBrowserSession(),
            backend_overrides={"github": fake_github, "camoufox": fake_camoufox},
        )

    assert exc_info.value.failures == [
        FetchFallback(backend="github", error="http 502"),
        FetchFallback(backend="camoufox", error="no content"),
    ]
    assert str(exc_info.value) == "Fetch failed: github: http 502; camoufox: no content"


async def test_execute_fetch_measures_took_ms_for_successful_attempt_only() -> None:
    async def slow_failing_rss(_route: RouteMatch, _session: Any) -> BackendOutcome:
        await asyncio.sleep(0.08)
        raise BackendFailedError("http 500")

    async def fast_camoufox(_route: RouteMatch, _session: Any) -> BackendOutcome:
        await asyncio.sleep(0.01)
        return BackendOutcome(
            body="# Fast\n\n- URL: https://example.com/fast\n\nBody",
            url="https://example.com/fast",
        )

    response = await execute_fetch(
        "https://example.com/fast",
        session=SpyBrowserSession(),
        backend_overrides={"rss": slow_failing_rss, "camoufox": fast_camoufox},
    )

    assert response.took_ms >= 5
    assert response.took_ms < 70
    assert response.fallbacks == [FetchFallback(backend="rss", error="http 500")]


async def test_execute_fetch_propagates_browser_launch_error_and_closes_owned_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_sessions: list[SpyBrowserSession] = []

    def make_spy_session() -> SpyBrowserSession:
        created = SpyBrowserSession()
        created_sessions.append(created)
        return created

    monkeypatch.setattr("monomi.browser.session.BrowserSession", make_spy_session)

    async def fake_rss(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise RssNotFeedError("not a feed")

    async def failing_camoufox(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise BrowserLaunchError("failed to launch browser")

    with pytest.raises(BrowserLaunchError, match="failed to launch browser"):
        await execute_fetch(
            "https://example.com/page",
            backend_overrides={"rss": fake_rss, "camoufox": failing_camoufox},
        )

    assert len(created_sessions) == 1
    assert created_sessions[0].close_calls == 1


@pytest.mark.parametrize("html", [False, True])
async def test_execute_fetch_raises_invalid_fetch_url_error_for_bad_url(html: bool) -> None:
    with pytest.raises(InvalidFetchUrlError):
        await execute_fetch("not-a-url", html=html)


async def test_fetch_http_returns_response_with_default_user_agent_and_follows_redirects() -> None:
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.extensions["timeout"] == {
            "connect": 15.0,
            "read": 15.0,
            "write": 15.0,
            "pool": 15.0,
        }
        seen_headers.append(dict(request.headers))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "https://example.com/final"})
        return httpx.Response(200, text="hello world", headers={"X-Test": "ok"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        response = await fetch_http("https://example.com/start", client=client)

    assert response.status_code == 200
    assert response.text == "hello world"
    assert response.url == "https://example.com/final"
    assert response.headers["x-test"] == "ok"
    assert seen_headers[0]["user-agent"] == DEFAULT_USER_AGENT


async def test_fetch_http_respects_explicit_user_agent_header() -> None:
    seen_user_agent: str | None = None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal seen_user_agent
        seen_user_agent = request.headers.get("user-agent")
        return httpx.Response(200, text="ok")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        await fetch_http(
            "https://example.com/custom",
            headers={"user-agent": "custom-agent/2.0"},
            client=client,
        )

    assert seen_user_agent == "custom-agent/2.0"


async def test_fetch_http_maps_http_error_status_to_backend_failed_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_http("https://example.com/rate-limit", client=client)

    assert exc_info.value.error == "http 429"
    assert exc_info.value.stage_failures == ("http 429",)


async def test_fetch_http_maps_timeout_to_timeout_reason() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out reading body", request=request)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_http("https://example.com/slow", client=client)

    assert exc_info.value.error == "timeout"


async def test_http_deadline_covers_the_whole_response_stream() -> None:
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(20):
                await asyncio.sleep(0.01)
                yield b"chunk"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=SlowStream())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as failure:
            await fetch_http("https://example.com/stream", timeout_sec=0.05, client=client)
        assert not client.is_closed
    assert failure.value.error == "timeout"


async def test_fetch_http_maps_network_error_to_error_reason() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_http("https://example.com/down", client=client)

    assert exc_info.value.error == "error: connection refused"


def test_format_error_reason_normalizes_timeouts_and_multiline_messages() -> None:
    assert format_error_reason(TimeoutError("too slow")) == "timeout"
    assert format_error_reason(PlaywrightTimeoutError("pw timeout")) == "timeout"
    assert format_error_reason(httpx.ConnectTimeout("connect timeout")) == "timeout"
    assert format_error_reason(RuntimeError("line 1\nline 2")) == "error: line 1 line 2"
    assert format_error_reason(RuntimeError("")) == "error: RuntimeError"


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("html", [False, True])
async def test_execute_fetch_uses_default_camoufox_handler_end_to_end(
    monkeypatch: pytest.MonkeyPatch, retry: bool, html: bool
) -> None:
    now = 0.0
    clock = SimpleNamespace(monotonic=lambda: now)
    monkeypatch.setattr(runner_module, "time", clock)
    monkeypatch.setattr(camoufox_backend, "time", clock)

    class SimpleResponse:
        status = 200

    class SimplePage:
        url = "https://example.com/redirected-guide"

        def on(self, event: str, handler: Any) -> None:
            pass

        async def goto(self, _url: str, **_kwargs: Any) -> SimpleResponse:
            nonlocal now
            if retry and now == 0:
                now += 3.0
                raise TimeoutError
            now += 0.025
            return SimpleResponse()

        async def wait_for_load_state(self, _state: str, **_kwargs: Any) -> None:
            return None

        async def evaluate(self, expression: str) -> Any:
            return [1000, True] if expression.startswith("() => [") else 1000

        async def content(self) -> str:
            return ARTICLE_HTML

    class SimpleContext:
        def __init__(self) -> None:
            self.closed = False

        async def new_page(self) -> SimplePage:
            return SimplePage()

        async def close(self) -> None:
            self.closed = True

    class SimpleSession(BrowserSession):
        def __init__(self) -> None:
            super().__init__()
            self.contexts: list[SimpleContext] = []

        async def ensure_started(self) -> None:
            return None

        async def new_context(self) -> Any:
            context = SimpleContext()
            self.contexts.append(context)
            return context

    async def fake_rss(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise RssNotFeedError("not a feed")

    session = SimpleSession()
    response = await execute_fetch(
        "https://example.com/start",
        session=session,
        html=html,
        backend_overrides={"rss": fake_rss},
    )

    assert response.backend == "camoufox"
    assert response.url == "https://example.com/redirected-guide"
    if html:
        assert response.title is None
        assert response.body == ARTICLE_HTML
        expected_failures = []
    else:
        assert response.title == "Example Field Guide"
        assert "northern visitors arrive in early spring" in response.body
        expected_failures = [
            FetchFallback(backend="rss", error="response is not a feed (no RSS/Atom entries)")
        ]
    if retry:
        expected_failures.append(FetchFallback(backend="camoufox", error="timeout"))
    assert response.fallbacks == expected_failures
    assert response.took_ms == 25
    assert len(session.contexts) == (2 if retry else 1)
    assert all(context.closed for context in session.contexts)


def test_backend_import_specs_match_fixed_module_and_function_contract() -> None:
    expected: dict[BackendName, tuple[str, str]] = {
        "stackoverflow": ("monomi.fetch.stackoverflow", "fetch_stackoverflow"),
        "stackexchange": ("monomi.fetch.stackoverflow", "fetch_stackoverflow"),
        "youtube": ("monomi.fetch.youtube", "fetch_youtube"),
        "fxtwitter": ("monomi.fetch.twitter", "fetch_fxtwitter"),
        "github": ("monomi.fetch.github", "fetch_github"),
        "gitlab": ("monomi.fetch.gitlab", "fetch_gitlab"),
        "devto": ("monomi.fetch.devto", "fetch_devto"),
        "hackernews": ("monomi.fetch.hackernews", "fetch_hackernews"),
        "wikipedia": ("monomi.fetch.wikipedia", "fetch_wikipedia"),
        "arxiv": ("monomi.fetch.arxiv", "fetch_arxiv"),
        "rss": ("monomi.fetch.rss", "fetch_rss"),
    }
    assert runner_module._BACKEND_IMPORT_SPECS == expected


@pytest.mark.parametrize(
    ("exc", "expected_error"),
    [
        (OverflowError("timestamp out of range"), "error: timestamp out of range"),
        (AttributeError("missing field"), "error: missing field"),
        (IndexError("list index out of range"), "error: list index out of range"),
    ],
)
async def test_execute_fetch_falls_back_on_unlisted_backend_exceptions(
    exc: Exception,
    expected_error: str,
) -> None:
    async def broken_github(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise exc

    async def ok_camoufox(_route: RouteMatch, _session: Any) -> BackendOutcome:
        return BackendOutcome(
            body="# Repo\n\n- URL: https://github.com/octocat/hello\n\nREADME",
        )

    response = await execute_fetch(
        "https://github.com/octocat/hello",
        session=SpyBrowserSession(),
        backend_overrides={"github": broken_github, "camoufox": ok_camoufox},
    )

    assert response.backend == "camoufox"
    assert response.fallbacks == [FetchFallback(backend="github", error=expected_error)]


async def test_execute_fetch_stops_before_next_backend_when_deadline_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 10.0
    monkeypatch.setattr(signals_module, "_monotonic_clock", lambda: now)
    created_sessions: list[SpyBrowserSession] = []

    def make_spy_session() -> SpyBrowserSession:
        created = SpyBrowserSession()
        created_sessions.append(created)
        return created

    monkeypatch.setattr("monomi.browser.session.BrowserSession", make_spy_session)
    camoufox_called = False

    async def slow_github(_route: RouteMatch, _session: Any) -> BackendOutcome:
        nonlocal now
        assert current_deadline.get() == 20.0
        now = 25.0
        raise BackendFailedError("http 503")

    async def should_not_run(_route: RouteMatch, _session: Any) -> BackendOutcome:
        nonlocal camoufox_called
        camoufox_called = True
        return BackendOutcome(body="# Should not run")

    with pytest.raises(DeadlineExceededError):
        await execute_fetch(
            "https://github.com/octocat/hello",
            backend_overrides={"github": slow_github, "camoufox": should_not_run},
            deadline=20.0,
        )

    assert camoufox_called is False
    assert created_sessions == []
    assert current_deadline.get() is None


async def test_execute_fetch_propagates_deadline_exceeded_from_backend_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 40.0
    monkeypatch.setattr(signals_module, "_monotonic_clock", lambda: now)
    first_called = False
    second_called = False

    async def first_backend(_route: RouteMatch, _session: Any) -> BackendOutcome:
        nonlocal now, first_called
        first_called = True
        now = 55.0
        await fetch_http("https://example.com/blocked")
        return BackendOutcome(body="# Never")

    async def second_backend(_route: RouteMatch, _session: Any) -> BackendOutcome:
        nonlocal second_called
        second_called = True
        return BackendOutcome(body="# Fallback")

    with pytest.raises(DeadlineExceededError):
        await execute_fetch(
            "https://github.com/octocat/hello",
            session=SpyBrowserSession(),
            backend_overrides={"github": first_backend, "camoufox": second_backend},
            deadline=50.0,
        )

    assert first_called is True
    assert second_called is False
    assert current_deadline.get() is None


async def test_execute_fetch_default_deadline_keeps_current_deadline_none() -> None:
    observed_deadlines: list[float | None] = []

    async def fake_hackernews(_route: RouteMatch, _session: Any) -> BackendOutcome:
        observed_deadlines.append(current_deadline.get())
        return BackendOutcome(
            body="# Post\n\n- Permalink: https://news.ycombinator.com/item?id=123\n\nBody"
        )

    response = await execute_fetch(
        "https://news.ycombinator.com/item?id=123",
        backend_overrides={"hackernews": fake_hackernews},
    )

    assert response.backend == "hackernews"
    assert observed_deadlines == [None]
    assert current_deadline.get() is None


async def test_fetch_http_does_not_send_request_when_deadline_expired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(signals_module, "_monotonic_clock", lambda: 100.0)
    request_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(200, text="ok")

    token = current_deadline.set(100.0)
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(DeadlineExceededError):
                await fetch_http("https://example.com/never-sent", client=client)
    finally:
        current_deadline.reset(token)

    assert request_count == 0
