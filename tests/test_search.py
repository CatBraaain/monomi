import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from playwright._impl._errors import TargetClosedError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from stealthserp import search as search_module
from stealthserp import signals as signals_module
from stealthserp.browser.session import BrowserDisconnectedError, BrowserLaunchError
from stealthserp.engines import (
    EngineName,
    EngineSpec,
    SearchResult,
    build_bing_url,
    build_duck_url,
    build_google_url,
    get_engine,
)
from stealthserp.engines import google as google_module
from stealthserp.search import (
    SearchFailedError,
    SearchFallback,
    SearchResponse,
    execute_search,
    format_search_json,
    format_search_markdown,
)
from stealthserp.signals import DeadlineExceededError

QUERY = "weather tokyo"
GOOGLE_RESULT_HTML = (
    '<div class="tF2Cxc" data-hveid="1" data-ved="2">'
    '<a href="https://example.test/google"><h3>Google Result</h3></a>'
    '<div class="VwiC3b">Google snippet</div></div>'
)
GOOGLE_INCOMPLETE_HTML = (
    '<div class="tF2Cxc" data-hveid="1" data-ved="2"><a><h3>Partial</h3></a></div>'
)
GOOGLE_RESULTS_PAGE_HEADER_HTML = (
    '<div data-hveid="1" data-ved="2" aria-label="共有" role="button"></div>'
    '<div role="navigation"><div data-hveid="3" data-ved="4" role="listitem">すべて</div>'
    '<div data-hveid="5" data-ved="6" role="listitem">動画</div></div>'
    '<div data-hveid="7" data-ved="8"><h3>AI モードの回答:</h3></div>'
)
DUCK_RESULT_HTML = (
    '<article data-testid="result">'
    '<h2><a data-testid="result-title-a" href="https://example.test/duck">Duck Result</a></h2>'
    '<div data-result="snippet">Duck snippet</div></article>'
)
DUCK_AD_HTML = (
    '<article data-testid="result">'
    '<h2><a data-testid="result-title-a" href="https://duckduckgo.com/%79.js">Ad</a></h2>'
    "</article>"
)
BING_RESULT_HTML = (
    '<ol id="b_results"><li class="b_algo">'
    '<h2><a href="https://example.test/bing">Bing Result</a></h2>'
    '<div class="b_caption"><p>Bing snippet</p></div></li></ol>'
)
CHALLENGE_HTML = '<html><body><form id="challenge-form"></form></body></html>'
EMPTY_HTML = "<html><head></head><body></body></html>"
DUCK_CAPTCHA_HTML = (
    Path(__file__).resolve().parent / "fixtures" / "duck" / "captcha.html"
).read_text(encoding="utf-8")
GOOGLE_BOOTSTRAP_HTML = (
    Path(__file__).resolve().parent / "fixtures" / "detect" / "google-bootstrap.html"
).read_text(encoding="utf-8")


class FakePage:
    def __init__(
        self,
        *,
        html: str = GOOGLE_RESULT_HTML,
        url: str | None = None,
        goto_error: Exception | None = None,
        content_impl: Callable[["FakePage"], Any] | None = None,
    ) -> None:
        self._html = html
        self._url = url
        self._goto_error = goto_error
        self._content_impl = content_impl
        self.goto_calls: list[dict[str, Any]] = []
        self.content_calls = 0

    @property
    def url(self) -> str:
        if self._url is not None:
            return self._url
        if self.goto_calls:
            return str(self.goto_calls[-1]["url"])
        return "about:blank"

    def set_url(self, new_url: str) -> None:
        self._url = new_url

    def set_html(self, new_html: str) -> None:
        self._html = new_html

    async def goto(self, url: str, **kwargs: Any) -> None:
        self.goto_calls.append({"url": url, **kwargs})
        if self._goto_error is not None:
            raise self._goto_error

    async def content(self) -> str:
        self.content_calls += 1
        if self._content_impl is not None:
            result = self._content_impl(self)
            if hasattr(result, "__await__"):
                return await result
            return result
        return self._html


class FakeResponse:
    status = 302

    def __init__(self, location: str | None) -> None:
        self.headers = {"location": location} if location is not None else {}


class FakeRequest:
    def __init__(
        self,
        outcomes: dict[str, list[FakeResponse | Exception]],
        *,
        events: list[str] | None = None,
    ) -> None:
        self.outcomes = outcomes
        self.calls: list[str] = []
        self.on_get: Callable[[], None] | None = None
        self._events = events

    async def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append(url)
        if self._events is not None:
            self._events.append("get")
        if self.on_get is not None:
            self.on_get()
        outcome = self.outcomes[url].pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeContext:
    def __init__(
        self,
        page: FakePage,
        *,
        new_page_error: Exception | None = None,
        close_error: Exception | None = None,
        request: FakeRequest | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.page = page
        self.request = request
        self._events = events
        self._new_page_error = new_page_error
        self._close_error = close_error
        self.close_calls = 0

    async def new_page(self) -> FakePage:
        if self._new_page_error is not None:
            raise self._new_page_error
        return self.page

    async def close(self) -> None:
        self.close_calls += 1
        if self._events is not None:
            self._events.append("close")
        if self._close_error is not None:
            raise self._close_error


class FakeSession:
    def __init__(
        self,
        *contexts: FakeContext | Exception,
        ensure_started_error: Exception | None = None,
        restart_error: Exception | None = None,
    ) -> None:
        self._queue: list[FakeContext | Exception] = list(contexts)
        self.created_contexts: list[FakeContext] = []
        self._ensure_started_error = ensure_started_error
        self._restart_error = restart_error
        self.ensure_started_calls = 0
        self.restart_calls = 0
        self.new_context_calls = 0

    async def ensure_started(self) -> None:
        self.ensure_started_calls += 1
        if self._ensure_started_error is not None:
            raise self._ensure_started_error

    async def restart(self) -> None:
        self.restart_calls += 1
        if self._restart_error is not None:
            raise self._restart_error

    async def new_context(self) -> FakeContext:
        self.new_context_calls += 1
        if not self._queue:
            raise AssertionError("Unexpected new_context call with empty FakeSession queue")
        item = self._queue.pop(0)
        if isinstance(item, Exception):
            raise item
        self.created_contexts.append(item)
        return item

    async def close(self) -> list[str]:
        return []


def _fast_polling(monkeypatch: pytest.MonkeyPatch, timeout_sec: float = 0.05) -> None:
    monkeypatch.setattr(search_module, "RESULT_WAIT_TIMEOUT_SEC", timeout_sec)
    monkeypatch.setattr(search_module, "RESULT_POLL_INTERVAL_SEC", 0.01)


def test_format_search_markdown_escapes_text_wraps_urls_and_omits_empty_snippets() -> None:
    response = SearchResponse(
        query="weather\ntokyo",
        engine="duckduckgo",
        took_ms=42,
        results=[
            SearchResult(
                rank=1,
                url="https://example.com/(a)",
                title="[*title*]\r\n_b_",
                snippet="`code`\n[line]",
            ),
            SearchResult(
                rank=2,
                url="https://example.com/a b",
                title="",
                snippet="",
            ),
            SearchResult(
                rank=3,
                url="https://example.org/article",
                title="Article",
                snippet="",
            ),
        ],
        fallbacks=[],
    )

    markdown = format_search_markdown(response)

    assert markdown == (
        "# weather tokyo (duckduckgo)\n"
        "\n"
        "1. [\\[\\*title\\*\\] \\_b\\_](<https://example.com/(a)>)\n"
        "   \\`code\\` \\[line\\]\n"
        "2. [https://example.com/a b](<https://example.com/a b>)\n"
        "3. [Article](https://example.org/article)\n"
    )


def test_format_search_json_omits_empty_result_fields_and_preserves_fallbacks() -> None:
    response = SearchResponse(
        query=QUERY,
        engine="bing",
        took_ms=123,
        results=[
            SearchResult(rank=1, title="Title", url="https://a.test", snippet="Snippet"),
            SearchResult(rank=2, title="", url="https://b.test", snippet="", type="video"),
            SearchResult(rank=3, title="", url="", type=None),
        ],
        fallbacks=[
            SearchFallback(engine="google", reason="captcha"),
            SearchFallback(engine="duckduckgo", reason="no results"),
        ],
    )

    payload = format_search_json(response)

    assert payload == {
        "query": QUERY,
        "engine": "bing",
        "tookMs": 123,
        "results": [
            {
                "rank": 1,
                "title": "Title",
                "url": "https://a.test",
                "display_url": "a.test",
                "type": "organic",
                "snippet": "Snippet",
            },
            {"rank": 2, "url": "https://b.test", "display_url": "b.test", "type": "video"},
            {"rank": 3},
        ],
        "fallbacks": [
            {"engine": "google", "reason": "captcha"},
            {"engine": "duckduckgo", "reason": "no results"},
        ],
    }


def test_format_search_json_omits_fallbacks_when_none_failed() -> None:
    response = SearchResponse(
        query=QUERY,
        engine="google",
        took_ms=10,
        results=[SearchResult(rank=1, title="One", url="https://a.test", snippet="")],
        fallbacks=[],
    )

    assert "fallbacks" not in format_search_json(response)


def test_search_failed_error_formats_engine_reasons_in_order() -> None:
    error = SearchFailedError(
        [
            SearchFallback(engine="google", reason="timeout"),
            SearchFallback(engine="duckduckgo", reason="no results"),
            SearchFallback(engine="bing", reason="error: parser crashed"),
        ]
    )

    assert (
        str(error)
        == "Search failed: google: timeout; duckduckgo: no results; bing: error: parser crashed"
    )
    assert len(error.failures) == 3


async def test_execute_search_succeeds_on_google_passes_lang_and_closes_context() -> None:
    page = FakePage(html=GOOGLE_RESULT_HTML)
    context = FakeContext(page)
    session = FakeSession(context)

    response = await execute_search(session, QUERY, lang="JA")

    assert response.query == QUERY
    assert response.engine == "google"
    assert isinstance(response.took_ms, int)
    assert response.took_ms >= 0
    assert response.fallbacks == []
    assert response.results == [
        SearchResult(
            rank=1,
            title="Google Result",
            url="https://example.test/google",
            snippet="Google snippet",
        )
    ]
    assert page.goto_calls == [
        {
            "url": build_google_url(QUERY, lang="ja"),
            "wait_until": "domcontentloaded",
            "timeout": 30_000,
        }
    ]
    assert context.close_calls == 1
    assert session.ensure_started_calls == 1
    assert session.restart_calls == 0


async def test_execute_search_retries_challenge_once_without_calling_parser_and_records_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parse_calls: list[str] = []
    real_google = get_engine("google")

    def spy_parse(html: str, url: str) -> list[SearchResult]:
        parse_calls.append(html)
        return real_google.parse_html(html, url)

    monkeypatch.setattr(
        search_module,
        "get_engine",
        lambda name: (
            EngineSpec(
                name=real_google.name,
                ready_selectors=real_google.ready_selectors,
                build_url=real_google.build_url,
                parse_html=spy_parse,
            )
            if name == "google"
            else get_engine(name)
        ),
    )

    first_context = FakeContext(FakePage(html=CHALLENGE_HTML + GOOGLE_RESULT_HTML))
    second_context = FakeContext(FakePage(html=GOOGLE_RESULT_HTML))
    session = FakeSession(first_context, second_context)

    response = await execute_search(session, QUERY)

    assert response.engine == "google"
    assert response.fallbacks == [SearchFallback(engine="google", reason="captcha")]
    assert parse_calls == [GOOGLE_RESULT_HTML]
    assert first_context.close_calls == 1
    assert second_context.close_calls == 1
    assert session.restart_calls == 0


async def test_execute_search_uses_google_url_challenge_rule_before_parsing() -> None:
    first_context = FakeContext(
        FakePage(html=GOOGLE_RESULT_HTML, url="https://www.google.com/sorry/index")
    )
    second_context = FakeContext(FakePage(html=GOOGLE_RESULT_HTML))
    session = FakeSession(first_context, second_context)

    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert response.fallbacks == [SearchFallback(engine="google", reason="captcha")]


async def test_execute_search_retries_duck_captcha_fixture_without_calling_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parse_calls = 0
    real_duck = get_engine("duckduckgo")

    def spy_parse(html: str, url: str) -> list[SearchResult]:
        nonlocal parse_calls
        parse_calls += 1
        return real_duck.parse_html(html, url)

    monkeypatch.setattr(
        search_module,
        "get_engine",
        lambda name: EngineSpec(
            name=real_duck.name,
            ready_selectors=real_duck.ready_selectors,
            build_url=real_duck.build_url,
            parse_html=spy_parse,
        ),
    )

    session = FakeSession(
        FakeContext(FakePage(html=DUCK_CAPTCHA_HTML)),
        FakeContext(FakePage(html=DUCK_CAPTCHA_HTML)),
    )

    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(session, QUERY, engine="duckduckgo")

    assert str(exc_info.value) == "Search failed: duckduckgo: captcha"
    assert parse_calls == 0
    assert session.new_context_calls == 2


async def test_execute_search_accepts_custom_challenge_checker() -> None:
    checked: list[tuple[EngineName, str]] = []

    def custom_checker(engine_name: EngineName, url: str, html: str) -> bool:
        checked.append((engine_name, url))
        return "custom-block" in html

    session = FakeSession(
        FakeContext(FakePage(html="<html>custom-block</html>")),
        FakeContext(FakePage(html=GOOGLE_RESULT_HTML)),
    )

    response = await execute_search(
        session,
        QUERY,
        engine="google",
        challenge_checker=custom_checker,
    )

    assert response.fallbacks == [SearchFallback(engine="google", reason="captcha")]
    assert len(checked) == 2
    assert checked[0][0] == "google"


@pytest.mark.parametrize(
    ("open_error", "expected_reason"),
    [
        (PlaywrightTimeoutError("Timeout 30000ms exceeded."), "timeout"),
        (TimeoutError("deadline exceeded"), "timeout"),
        (
            RuntimeError("net::ERR_CONNECTION_RESET\nextra line"),
            "error: net::ERR_CONNECTION_RESET extra line",
        ),
    ],
)
async def test_execute_search_retries_page_open_failure_in_new_context(
    open_error: Exception,
    expected_reason: str,
) -> None:
    first_context = FakeContext(FakePage(goto_error=open_error))
    second_context = FakeContext(FakePage(html=GOOGLE_RESULT_HTML))
    session = FakeSession(first_context, second_context)

    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert response.fallbacks == [SearchFallback(engine="google", reason=expected_reason)]
    assert first_context.close_calls == 1
    assert second_context.close_calls == 1
    assert session.restart_calls == 0


@pytest.mark.parametrize("stage", ["new_context", "new_page", "goto"])
async def test_execute_search_restarts_session_after_browser_disconnect(stage: str) -> None:
    disconnect_error = TargetClosedError("Target page, context or browser has been closed")
    if stage == "new_context":
        first_item: FakeContext | Exception = disconnect_error
    elif stage == "new_page":
        first_item = FakeContext(FakePage(), new_page_error=disconnect_error)
    else:
        first_item = FakeContext(FakePage(goto_error=disconnect_error))

    second_context = FakeContext(FakePage(html=GOOGLE_RESULT_HTML))
    session = FakeSession(first_item, second_context)

    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert session.restart_calls == 1
    assert len(response.fallbacks) == 1
    assert response.fallbacks[0].engine == "google"
    assert response.fallbacks[0].reason.startswith("error: ")


async def test_content_disconnect_restarts_session_and_retries_same_engine() -> None:
    disconnect_error = TargetClosedError("Target page, context or browser has been closed")
    disconnected_page = FakePage(content_impl=lambda _page: (_ for _ in ()).throw(disconnect_error))
    session = FakeSession(
        FakeContext(disconnected_page),
        FakeContext(FakePage(html=GOOGLE_RESULT_HTML)),
    )

    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert session.new_context_calls == 2
    assert session.restart_calls == 1
    assert response.fallbacks == [
        SearchFallback(
            engine="google",
            reason="error: Target page, context or browser has been closed",
        )
    ]


async def test_content_disconnect_falls_back_to_next_engine_after_a_failed_retry() -> None:
    disconnect_error = TargetClosedError("Target page, context or browser has been closed")
    disconnected_page = FakePage(content_impl=lambda _page: (_ for _ in ()).throw(disconnect_error))
    session = FakeSession(
        FakeContext(disconnected_page),
        FakeContext(disconnected_page),
        FakeContext(FakePage(html=DUCK_RESULT_HTML)),
    )

    response = await execute_search(session, QUERY)

    assert response.engine == "duckduckgo"
    assert session.new_context_calls == 3
    assert session.restart_calls == 2
    assert response.fallbacks == [
        SearchFallback(
            engine="google",
            reason="error: Target page, context or browser has been closed",
        ),
        SearchFallback(
            engine="google",
            reason="error: Target page, context or browser has been closed",
        ),
    ]


async def test_execute_search_does_not_restart_after_final_engine_disconnect() -> None:
    disconnect_error = BrowserDisconnectedError("browser crashed")
    session = FakeSession(
        FakeContext(FakePage(goto_error=disconnect_error)),
        FakeContext(FakePage(goto_error=disconnect_error)),
    )

    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(session, QUERY, engine="google")

    assert str(exc_info.value) == "Search failed: google: error: browser crashed"
    assert session.restart_calls == 1


async def test_execute_search_falls_back_through_google_duck_bing_recording_all_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast_polling(monkeypatch)
    pages = [
        FakePage(html=CHALLENGE_HTML),
        FakePage(html=CHALLENGE_HTML),
        FakePage(goto_error=PlaywrightTimeoutError("timed out")),
        FakePage(html=EMPTY_HTML),
        FakePage(html=BING_RESULT_HTML),
    ]
    session = FakeSession(*(FakeContext(page) for page in pages))

    response = await execute_search(session, QUERY)

    assert response.engine == "bing"
    assert [page.goto_calls[0]["url"] for page in pages] == [
        build_google_url(QUERY),
        build_google_url(QUERY),
        build_duck_url(QUERY),
        build_duck_url(QUERY),
        build_bing_url(QUERY),
    ]
    assert response.fallbacks == [
        SearchFallback(engine="google", reason="captcha"),
        SearchFallback(engine="google", reason="captcha"),
        SearchFallback(engine="duckduckgo", reason="timeout"),
        SearchFallback(engine="duckduckgo", reason="no results"),
    ]
    assert response.results[0].url == "https://example.test/bing"


async def test_execute_search_reports_only_last_failure_per_engine_without_retrying_no_results_or_parser_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast_polling(monkeypatch)
    real_get_engine = get_engine

    def broken_bing_parser(_html: str, _url: str) -> list[SearchResult]:
        raise ArithmeticError("could not\nparse")

    def fake_get_engine(name: EngineName) -> EngineSpec:
        spec = real_get_engine(name)
        if name == "bing":
            return EngineSpec(
                name=spec.name,
                ready_selectors=spec.ready_selectors,
                build_url=spec.build_url,
                parse_html=broken_bing_parser,
            )
        return spec

    monkeypatch.setattr(search_module, "get_engine", fake_get_engine)

    session = FakeSession(
        FakeContext(FakePage(html=CHALLENGE_HTML)),
        FakeContext(FakePage(goto_error=PlaywrightTimeoutError("timed out"))),
        FakeContext(FakePage(html=EMPTY_HTML)),
        FakeContext(FakePage(html=BING_RESULT_HTML)),
    )

    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(session, QUERY)

    assert session.new_context_calls == 4
    assert exc_info.value.failures == [
        SearchFallback(engine="google", reason="timeout"),
        SearchFallback(engine="duckduckgo", reason="no results"),
        SearchFallback(engine="bing", reason="error: could not parse"),
    ]
    assert (
        str(exc_info.value)
        == "Search failed: google: timeout; duckduckgo: no results; bing: error: could not parse"
    )


async def test_execute_search_records_url_build_error_without_opening_context_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_get_engine = get_engine

    def broken_google_url(_query: str, _lang: str | None) -> str:
        raise ArithmeticError("invalid search url")

    def fake_get_engine(name: EngineName) -> EngineSpec:
        spec = real_get_engine(name)
        if name == "google":
            return EngineSpec(
                name=spec.name,
                ready_selectors=spec.ready_selectors,
                build_url=broken_google_url,
                parse_html=spec.parse_html,
            )
        return spec

    monkeypatch.setattr(search_module, "get_engine", fake_get_engine)

    duck_page = FakePage(html=DUCK_RESULT_HTML)
    session = FakeSession(FakeContext(duck_page))

    response = await execute_search(session, QUERY)

    assert response.engine == "duckduckgo"
    assert response.fallbacks == [
        SearchFallback(engine="google", reason="error: invalid search url")
    ]
    assert session.new_context_calls == 1
    assert duck_page.goto_calls[0]["url"] == build_duck_url(QUERY)


async def test_execute_search_does_not_open_context_when_bing_date_url_build_fails() -> None:
    session = FakeSession()

    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(
            session,
            "weather after:2026-10-01 before:2026-09-01",
            engine="bing",
        )

    assert session.ensure_started_calls == 1
    assert session.new_context_calls == 0
    assert (
        str(exc_info.value) == "Search failed: bing: error: start date must not be after end date"
    )


@pytest.mark.parametrize(
    ("engine_name", "html"),
    [("google", GOOGLE_INCOMPLETE_HTML), ("duckduckgo", DUCK_AD_HTML)],
)
async def test_empty_container_ends_attempt_after_one_parse(
    monkeypatch: pytest.MonkeyPatch, engine_name: EngineName, html: str
) -> None:
    spec = get_engine(engine_name)
    inputs: list[str] = []

    def parse_once(html: str, url: str) -> list[SearchResult]:
        inputs.append(html)
        return spec.parse_html(html, url)

    monkeypatch.setattr(search_module, "get_engine", lambda _: replace(spec, parse_html=parse_once))
    page = FakePage(html=html)
    session = FakeSession(FakeContext(page))
    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(session, QUERY, engine=engine_name)

    assert exc_info.value.failures == [SearchFallback(engine_name, "no results")]
    assert page.content_calls == session.new_context_calls == 1
    assert inputs == [html]


class PollClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> PollClock:
    clock = PollClock()
    monkeypatch.setattr(search_module, "time", clock)
    monkeypatch.setattr(search_module.asyncio, "sleep", clock.sleep)
    monkeypatch.setattr(signals_module, "_monotonic_clock", clock.monotonic)
    return clock


async def test_polling_starts_every_250ms_and_stops_before_five_seconds(clock: PollClock) -> None:
    starts: list[float] = []

    def read(_page: FakePage) -> str:
        starts.append(clock.now)
        clock.now += 0.125
        return EMPTY_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=read)))
    with pytest.raises(SearchFailedError, match="google: no results"):
        await execute_search(session, QUERY, engine="google")

    assert starts == [tick / 4 for tick in range(20)]
    assert clock.now == 5.0


async def test_polling_does_not_wait_for_stalled_read_before_starting_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast_polling(monkeypatch, timeout_sec=0.5)
    first_read_cancelled = asyncio.Event()

    async def read(page: FakePage) -> str:
        if page.content_calls == 1:
            try:
                await asyncio.Event().wait()
            finally:
                first_read_cancelled.set()
        return GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=read)))
    response = await execute_search(session, QUERY, engine="google")

    assert response.results[0].title == "Google Result"
    assert first_read_cancelled.is_set()


async def test_late_read_cannot_replace_last_snapshot(clock: PollClock) -> None:
    def read(page: FakePage) -> str:
        if page.content_calls == 1:
            return EMPTY_HTML
        clock.now = 5.001
        return GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=read)))
    with pytest.raises(SearchFailedError, match="google: no results"):
        await execute_search(session, QUERY, engine="google")

    assert session.new_context_calls == 1


async def test_container_parse_finishing_after_wait_deadline_still_returns_results(
    clock: PollClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = get_engine("google")

    def parse_slowly(html: str, url: str) -> list[SearchResult]:
        clock.now = 5.1
        return spec.parse_html(html, url)

    monkeypatch.setattr(
        search_module, "get_engine", lambda _: replace(spec, parse_html=parse_slowly)
    )
    session = FakeSession(FakeContext(FakePage()))

    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert response.results[0].url == "https://example.test/google"
    assert response.took_ms == 5100


async def test_final_snapshot_parse_after_wait_deadline_still_returns_results(
    clock: PollClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = get_engine("google")
    expected = SearchResult(rank=1, title="Final", url="https://example.test/final", snippet="")

    def parse_final(_html: str, _url: str) -> list[SearchResult]:
        clock.now += 0.05
        return [expected]

    monkeypatch.setattr(
        search_module, "get_engine", lambda _: replace(spec, parse_html=parse_final)
    )
    session = FakeSession(FakeContext(FakePage(html="<main>no ready selector</main>")))

    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert response.results == [expected]
    assert response.took_ms == 5050


async def test_challenge_check_finishing_after_wait_deadline_still_retries_as_captcha(
    clock: PollClock,
) -> None:
    calls = 0

    def slow_checker(_engine: EngineName, _url: str, html: str) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            clock.now = 5.1
            return "challenge-form" in html
        return False

    session = FakeSession(
        FakeContext(FakePage(html=CHALLENGE_HTML)),
        FakeContext(FakePage(html=GOOGLE_RESULT_HTML)),
    )

    response = await execute_search(
        session,
        QUERY,
        engine="google",
        challenge_checker=slow_checker,
    )

    assert response.engine == "google"
    assert response.fallbacks == [SearchFallback(engine="google", reason="captcha")]
    assert session.new_context_calls == 2


async def test_deadline_exceeded_before_next_engine_attempt_propagates_without_new_context(
    clock: PollClock,
) -> None:
    session = FakeSession(
        FakeContext(FakePage(html=EMPTY_HTML)),
        FakeContext(FakePage(html=DUCK_RESULT_HTML)),
    )

    with pytest.raises(DeadlineExceededError):
        await execute_search(session, QUERY, deadline=4.5)

    assert session.new_context_calls == 1


async def test_deadline_exceeded_before_same_engine_retry_propagates_without_new_context(
    clock: PollClock,
) -> None:
    def slow_challenge(_engine: EngineName, _url: str, html: str) -> bool:
        clock.now = 6.0
        return "challenge-form" in html

    session = FakeSession(
        FakeContext(FakePage(html=CHALLENGE_HTML)),
        FakeContext(FakePage(html=GOOGLE_RESULT_HTML)),
    )

    with pytest.raises(DeadlineExceededError):
        await execute_search(
            session,
            QUERY,
            engine="google",
            challenge_checker=slow_challenge,
            deadline=5.0,
        )

    assert session.new_context_calls == 1


async def test_deadline_already_exceeded_before_first_attempt_skips_session_start(
    clock: PollClock,
) -> None:
    session = FakeSession(FakeContext(FakePage(html=GOOGLE_RESULT_HTML)))

    with pytest.raises(DeadlineExceededError):
        await execute_search(session, QUERY, deadline=0.0)

    assert session.ensure_started_calls == 0
    assert session.new_context_calls == 0


async def test_took_ms_includes_only_successful_navigation_through_parse(
    clock: PollClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = get_engine("google")

    def timed_parse(html: str, url: str) -> list[SearchResult]:
        clock.now += 0.125
        return spec.parse_html(html, url)

    class TimedPage(FakePage):
        async def goto(self, url: str, **kwargs: Any) -> None:
            clock.now += 2.0
            await super().goto(url, **kwargs)

    class SlowContext(FakeContext):
        async def new_page(self) -> FakePage:
            clock.now += 31.0
            return await super().new_page()

    def read(page: FakePage) -> str:
        return EMPTY_HTML if page.content_calls == 1 else GOOGLE_RESULT_HTML

    monkeypatch.setattr(
        search_module, "get_engine", lambda _: replace(spec, parse_html=timed_parse)
    )
    page = TimedPage(content_impl=read)
    session = FakeSession(
        FakeContext(TimedPage(goto_error=TimeoutError())),
        SlowContext(page),
    )
    response = await execute_search(session, QUERY, engine="google")

    assert response.fallbacks == [SearchFallback("google", "timeout")]
    assert page.goto_calls[0]["timeout"] == 30_000
    assert format_search_json(response)["tookMs"] == 2375


async def test_execute_search_discards_unstable_snapshot_when_url_changes_during_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast_polling(monkeypatch, timeout_sec=0.5)
    stable_url = "https://www.google.com/search?q=weather+tokyo"
    reads = 0

    def shifting_content(page: FakePage) -> str:
        nonlocal reads
        reads += 1
        if reads == 1:
            page.set_url("https://www.google.com/sorry/index")
            return GOOGLE_RESULT_HTML
        if reads == 2:
            page.set_url(stable_url)
            return GOOGLE_RESULT_HTML
        return GOOGLE_RESULT_HTML

    page = FakePage(url=stable_url, content_impl=shifting_content)
    session = FakeSession(FakeContext(page))

    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert response.fallbacks == []
    assert reads == 3


async def test_execute_search_does_not_reopen_when_every_read_spans_url_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast_polling(monkeypatch, timeout_sec=0.04)
    step = 0

    def always_shifting(page: FakePage) -> str:
        nonlocal step
        step += 1
        page.set_url(f"https://www.google.com/search?step={step}")
        return GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=always_shifting)))

    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(session, QUERY, engine="google")

    assert session.new_context_calls == 1
    assert str(exc_info.value) == "Search failed: google: timeout"


async def test_dom_read_error_falls_back_without_reopening(clock: PollClock) -> None:
    def unreadable(_page: FakePage) -> str:
        raise LookupError("DOM unavailable")

    session = FakeSession(
        FakeContext(FakePage(content_impl=unreadable)),
        FakeContext(FakePage(html=DUCK_RESULT_HTML)),
    )
    response = await execute_search(session, QUERY)

    assert response.engine == "duckduckgo"
    assert response.fallbacks == [SearchFallback("google", "error: DOM unavailable")]
    assert session.new_context_calls == 2


async def test_execute_search_recovers_after_transient_content_read_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast_polling(monkeypatch, timeout_sec=0.5)
    reads = 0

    def flaky_content(_page: FakePage) -> str:
        nonlocal reads
        reads += 1
        if reads == 1:
            raise RuntimeError("navigation in progress")
        return GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=flaky_content)))

    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert response.fallbacks == []
    assert reads == 2
    assert session.new_context_calls == 1


async def test_execute_search_preserves_result_and_warns_when_context_close_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    context = FakeContext(
        FakePage(html=GOOGLE_RESULT_HTML),
        close_error=RuntimeError("could not\nclose"),
    )
    session = FakeSession(context)

    response = await execute_search(session, QUERY, engine="google")
    captured = capsys.readouterr()

    assert response.engine == "google"
    assert len(response.results) == 1
    assert "could not close" in captured.err


@pytest.mark.parametrize("query", [QUERY, "weather after:2026-10-01 before:2026-09-01"])
async def test_execute_search_starts_browser_before_url_build_and_propagates_launch_error(
    query: str,
) -> None:
    session = FakeSession(ensure_started_error=BrowserLaunchError("failed to launch browser"))

    with pytest.raises(BrowserLaunchError, match="failed to launch browser"):
        await execute_search(session, query, engine="bing")

    assert session.ensure_started_calls == 1
    assert session.new_context_calls == 0


async def test_execute_search_detects_delayed_challenge_without_calling_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast_polling(monkeypatch, timeout_sec=0.5)
    parse_inputs: list[str] = []
    real_google = get_engine("google")

    def spy_parse(html: str, url: str) -> list[SearchResult]:
        parse_inputs.append(html)
        return real_google.parse_html(html, url)

    monkeypatch.setattr(
        search_module,
        "get_engine",
        lambda _name: EngineSpec(
            name=real_google.name,
            ready_selectors=real_google.ready_selectors,
            build_url=real_google.build_url,
            parse_html=spy_parse,
        ),
    )

    reads = 0

    def delayed_challenge(_page: FakePage) -> str:
        nonlocal reads
        reads += 1
        return EMPTY_HTML if reads == 1 else CHALLENGE_HTML

    session = FakeSession(
        FakeContext(FakePage(content_impl=delayed_challenge)),
        FakeContext(FakePage(html=GOOGLE_RESULT_HTML)),
    )

    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert response.fallbacks == [SearchFallback(engine="google", reason="captcha")]
    assert parse_inputs == [GOOGLE_RESULT_HTML]


async def test_execute_search_waits_for_results_after_google_bootstrap_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast_polling(monkeypatch)

    def read(page: FakePage) -> str:
        return GOOGLE_BOOTSTRAP_HTML if page.content_calls == 1 else GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=read)))
    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert response.fallbacks == []
    assert response.results[0].title == "Google Result"
    assert session.new_context_calls == 1


async def test_execute_search_waits_past_google_header_without_linked_titles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast_polling(monkeypatch)

    def read(page: FakePage) -> str:
        if page.content_calls == 1:
            return GOOGLE_RESULTS_PAGE_HEADER_HTML
        return GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=read)))
    response = await execute_search(session, QUERY, engine="google")

    assert response.engine == "google"
    assert response.results[0].title == "Google Result"
    assert session.new_context_calls == 1


async def test_execute_search_reports_parser_error_after_wait_deadline_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fast_polling(monkeypatch, timeout_sec=0.04)
    real_google = get_engine("google")

    def failing_parser(_html: str, _url: str) -> list[SearchResult]:
        raise ValueError("broken html tree")

    monkeypatch.setattr(
        search_module,
        "get_engine",
        lambda _name: EngineSpec(
            name=real_google.name,
            ready_selectors=real_google.ready_selectors,
            build_url=real_google.build_url,
            parse_html=failing_parser,
        ),
    )

    session = FakeSession(FakeContext(FakePage(html=EMPTY_HTML)))

    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(session, QUERY, engine="google")

    assert session.new_context_calls == 1
    assert str(exc_info.value) == "Search failed: google: error: broken html tree"


async def test_execute_search_deduplicates_and_limits_results_from_custom_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_google = get_engine("google")
    many_results = [
        SearchResult(rank=90, title="First", url="https://dup.test/0", snippet=""),
        SearchResult(rank=91, title="Duplicate", url="https://dup.test/0", snippet=""),
        *[
            SearchResult(rank=100 + index, title=f"Result {index}", url=f"https://dup.test/{index}")
            for index in range(1, 14)
        ],
    ]

    monkeypatch.setattr(
        search_module,
        "get_engine",
        lambda _name: EngineSpec(
            name="google",
            ready_selectors=real_google.ready_selectors,
            build_url=real_google.build_url,
            parse_html=lambda _html, _url: many_results,
        ),
    )

    session = FakeSession(FakeContext(FakePage(html=GOOGLE_RESULT_HTML)))

    response = await execute_search(session, QUERY, engine="google")

    assert len(response.results) == 10
    assert [item.rank for item in response.results] == list(range(1, 11))
    assert response.results[0].title == "First"
    assert response.results[9].url == "https://dup.test/9"


GOOGLE_OPAQUE_RESULT_HTML = (
    '<div class="tF2Cxc" data-hveid="1" data-ved="2">'
    '<a href="/goto?url=CAESa&gsessionid=g"><h3>Opaque A</h3></a>'
    '<cite>example.org › preview</cite><div class="VwiC3b">Snippet A</div></div>'
    '<div class="tF2Cxc" data-hveid="3" data-ved="4">'
    '<a href="/goto?url=CAESb&gsessionid=g"><h3>Opaque B</h3></a>'
    '<div class="VwiC3b">Snippet B</div></div>'
)
OPAQUE_A = "https://www.google.com/goto?url=CAESa&gsessionid=g"
OPAQUE_B = "https://www.google.com/goto?url=CAESb&gsessionid=g"


async def test_execute_search_resolves_google_opaque_links_through_context_request_before_closing() -> (
    None
):
    events: list[str] = []
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse("https://target.test/a")],
            OPAQUE_B: [FakeResponse("https://target.test/b")],
        },
        events=events,
    )
    context = FakeContext(FakePage(html=GOOGLE_OPAQUE_RESULT_HTML), request=request, events=events)

    response = await execute_search(FakeSession(context), QUERY, engine="google")

    assert [(item.rank, item.url) for item in response.results] == [
        (1, "https://target.test/a"),
        (2, "https://target.test/b"),
    ]
    results = format_search_json(response)["results"]
    assert results[0]["display_url"] == "example.org › preview"
    assert "display_url" not in results[1]
    assert events == ["get", "get", "close"]


async def test_execute_search_keeps_direct_results_after_google_resolution_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(google_module, "OPAQUE_LINK_RETRY_DELAY_SEC", 0.0)
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse(None), FakeResponse(None)],
            OPAQUE_B: [FakeResponse("https://target.test/b")],
        }
    )
    html = GOOGLE_OPAQUE_RESULT_HTML + GOOGLE_RESULT_HTML
    context = FakeContext(FakePage(html=html), request=request)

    response = await execute_search(FakeSession(context), QUERY, engine="google")

    assert [(item.rank, item.url) for item in response.results] == [
        (1, "https://example.test/google")
    ]
    assert format_search_json(response)["results"][0]["display_url"] == "example.test › google"
    assert request.calls == [OPAQUE_A, OPAQUE_A]


async def test_execute_search_falls_back_when_google_resolution_stops_without_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(google_module, "OPAQUE_LINK_RETRY_DELAY_SEC", 0.0)
    request = FakeRequest({OPAQUE_A: [FakeResponse(None), FakeResponse(None)]})
    google_context = FakeContext(FakePage(html=GOOGLE_OPAQUE_RESULT_HTML), request=request)
    duck_context = FakeContext(FakePage(html=DUCK_RESULT_HTML))

    response = await execute_search(FakeSession(google_context, duck_context), QUERY)

    assert response.engine == "duckduckgo"
    assert response.fallbacks == [SearchFallback(engine="google", reason="no results")]
    assert request.calls == [OPAQUE_A, OPAQUE_A]


async def test_execute_search_deduplicates_results_resolved_to_the_same_url() -> None:
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse("https://target.test/same")],
            OPAQUE_B: [FakeResponse("https://target.test/same")],
        }
    )
    context = FakeContext(FakePage(html=GOOGLE_OPAQUE_RESULT_HTML), request=request)

    response = await execute_search(FakeSession(context), QUERY, engine="google")

    assert [(item.rank, item.url) for item in response.results] == [(1, "https://target.test/same")]
    assert response.results[0].display_url == "example.org › preview"


async def test_execute_search_resolves_first_ten_google_candidates_before_deduplication() -> None:
    target = "https://target.test/same"
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse(target), FakeResponse(target)],
            OPAQUE_B: [FakeResponse(target)],
        }
    )
    html = (
        GOOGLE_OPAQUE_RESULT_HTML
        + (f'<div class="tF2Cxc"><a href="{OPAQUE_A}"><h3>Repeated A</h3></a></div>')
        + "".join(
            f'<div class="tF2Cxc"><a href="https://target.test/{i}"><h3>Row {i}</h3></a></div>'
            for i in range(4, 12)
        )
    )
    context = FakeContext(FakePage(html=html), request=request)

    response = await execute_search(FakeSession(context), QUERY, engine="google")

    assert request.calls == [OPAQUE_A, OPAQUE_B, OPAQUE_A]
    assert [(item.rank, item.title) for item in response.results] == [
        (1, "Opaque A"),
        *[(i - 2, f"Row {i}") for i in range(4, 11)],
    ]


async def test_took_ms_includes_result_url_resolution(clock: PollClock) -> None:
    def slow_get() -> None:
        clock.now += 0.5

    request = FakeRequest({OPAQUE_A: [FakeResponse("https://target.test/a")]})
    request.on_get = slow_get
    context = FakeContext(
        FakePage(html=f'<div class="tF2Cxc"><a href="{OPAQUE_A}"><h3>A</h3></a></div>'),
        request=request,
    )

    response = await execute_search(FakeSession(context), QUERY, engine="google")

    assert format_search_json(response)["tookMs"] == 500


async def test_execute_search_warns_and_drops_opaque_links_when_result_url_resolution_raises(
    capsys: pytest.CaptureFixture[str],
) -> None:
    request = FakeRequest({OPAQUE_A: [RuntimeError("request context\nclosed")]})
    html = GOOGLE_OPAQUE_RESULT_HTML + (
        '<div class="tF2Cxc"><a href="https://direct.test/page"><h3>Direct</h3></a></div>'
    )
    context = FakeContext(FakePage(html=html), request=request)

    response = await execute_search(FakeSession(context), QUERY, engine="google")

    assert [item.url for item in response.results] == ["https://direct.test/page"]
    assert request.calls == [OPAQUE_A]
    assert (
        capsys.readouterr().err
        == "Warning: failed to resolve result URLs: request context closed\n"
    )


async def test_execute_search_does_not_use_context_request_for_engines_without_resolver() -> None:
    request = FakeRequest({})
    context = FakeContext(FakePage(html=DUCK_RESULT_HTML), request=request)

    response = await execute_search(FakeSession(context), QUERY, engine="duckduckgo")

    assert [item.url for item in response.results] == ["https://example.test/duck"]
    assert request.calls == []
