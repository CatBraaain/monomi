import asyncio
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from bs4 import BeautifulSoup
from playwright._impl._errors import TargetClosedError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from monomi import search as search_module
from monomi import signals as signals_module
from monomi.browser.session import (
    BrowserConnectionError,
    BrowserDisconnectedError,
    BrowserLaunchError,
)
from monomi.engines import (
    EngineName,
    EngineSpec,
    SearchResult,
    build_bing_url,
    build_brave_url,
    build_duck_url,
    build_google_url,
    build_startpage_url,
    get_engine,
)
from monomi.search import (
    SearchFailedError,
    SearchFailure,
    SearchResponse,
    execute_search,
    format_search_json,
    format_search_markdown,
)
from monomi.signals import DeadlineExceededError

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
RESULT_HTML: dict[EngineName, str] = {
    "google": GOOGLE_RESULT_HTML,
    "startpage": (
        '<div class="w-gl"><div class="result"><a class="result-title result-link" '
        'href="https://example.test/startpage">Startpage</a></div></div>'
    ),
    "duckduckgo": DUCK_RESULT_HTML,
    "bing": BING_RESULT_HTML,
    "brave": (
        '<div class="snippet" data-type="web"><a href="https://example.test/brave">'
        '<div class="search-snippet-title">Brave</div></a></div>'
    ),
}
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
        self.browser: FakeSession = self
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
        engines=["google", "duckduckgo"],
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
        errors=[],
    )

    markdown = format_search_markdown(response)

    assert markdown == (
        "# weather tokyo (google, duckduckgo)\n"
        "\n"
        "1. [\\[\\*title\\*\\] \\_b\\_](<https://example.com/(a)>)\n"
        "   \\`code\\` \\[line\\]\n"
        "2. [https://example.com/a b](<https://example.com/a b>)\n"
        "3. [Article](https://example.org/article)\n"
    )


def test_format_search_json_omits_empty_result_fields_and_preserves_errors() -> None:
    response = SearchResponse(
        query=QUERY,
        engines=["bing", "brave"],
        took_ms=123,
        results=[
            SearchResult(
                rank=1,
                title="Title",
                url="https://a.test",
                snippet="Snippet",
                engines=("bing", "brave"),
            ),
            SearchResult(
                rank=2, title="", url="https://b.test", snippet="", type="video", engines=("bing",)
            ),
            SearchResult(
                rank=3,
                title="",
                url="https://c.test",
                type=None,
                display_url="",
                engines=("brave",),
            ),
        ],
        errors=[
            SearchFailure(engine="google", reason="captcha"),
            SearchFailure(engine="duckduckgo", reason="no results"),
        ],
    )

    payload = format_search_json(response)

    assert payload == {
        "query": QUERY,
        "engines": ["bing", "brave"],
        "tookMs": 123,
        "results": [
            {
                "rank": 1,
                "title": "Title",
                "url": "https://a.test",
                "display_url": "a.test",
                "type": "organic",
                "snippet": "Snippet",
                "engines": ["bing", "brave"],
            },
            {
                "rank": 2,
                "url": "https://b.test",
                "display_url": "b.test",
                "type": "video",
                "engines": ["bing"],
            },
            {"rank": 3, "url": "https://c.test", "engines": ["brave"]},
        ],
        "errors": [
            {"engine": "google", "reason": "captcha"},
            {"engine": "duckduckgo", "reason": "no results"},
        ],
    }


def test_format_search_json_omits_errors_when_none_failed() -> None:
    response = SearchResponse(
        query=QUERY,
        engines=["google"],
        took_ms=10,
        results=[SearchResult(rank=1, title="One", url="https://a.test", snippet="")],
        errors=[],
    )

    assert "errors" not in format_search_json(response)


def test_search_failed_error_formats_engine_reasons_in_order() -> None:
    error = SearchFailedError(
        [
            SearchFailure(engine="google", reason="timeout"),
            SearchFailure(engine="duckduckgo", reason="no results"),
            SearchFailure(engine="bing", reason="error: parser crashed"),
        ]
    )

    assert (
        str(error)
        == "Search failed: google: timeout; duckduckgo: no results; bing: error: parser crashed"
    )
    assert len(error.failures) == 3


async def test_execute_search_succeeds_on_google_passes_lang_and_closes_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    page = FakePage(html=GOOGLE_RESULT_HTML)
    context = FakeContext(page)
    session = FakeSession(context)

    response = await execute_search(session, QUERY, lang="JA")

    assert response.query == QUERY
    assert response.engines == ["google"]
    assert isinstance(response.took_ms, int)
    assert response.took_ms >= 0
    assert response.errors == []
    assert response.results == [
        SearchResult(
            rank=1,
            title="Google Result",
            url="https://example.test/google",
            snippet="Google snippet",
            engines=("google",),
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


async def test_execute_search_retries_challenge_once_without_calling_parser_and_clears_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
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

    assert response.engines == ["google"]
    assert response.errors == []
    assert parse_calls == [GOOGLE_RESULT_HTML]
    assert first_context.close_calls == 1
    assert second_context.close_calls == 1
    assert session.restart_calls == 0


async def test_execute_search_uses_google_url_challenge_rule_before_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    first_context = FakeContext(
        FakePage(html=GOOGLE_RESULT_HTML, url="https://www.google.com/sorry/index")
    )
    second_context = FakeContext(FakePage(html=GOOGLE_RESULT_HTML))
    session = FakeSession(first_context, second_context)

    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert response.errors == []


async def test_execute_search_retries_duck_captcha_fixture_without_calling_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("duckduckgo",))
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
        await execute_search(session, QUERY)

    assert str(exc_info.value) == "Search failed: duckduckgo: captcha"
    assert parse_calls == 0
    assert session.new_context_calls == 2


async def test_execute_search_accepts_custom_challenge_checker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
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
        challenge_checker=custom_checker,
    )

    assert response.errors == []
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
    monkeypatch: pytest.MonkeyPatch,
    open_error: Exception,
    expected_reason: str,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    first_context = FakeContext(FakePage(goto_error=open_error))
    second_context = FakeContext(FakePage(html=GOOGLE_RESULT_HTML))
    session = FakeSession(first_context, second_context)

    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert response.errors == []

    both_failed = FakeSession(*(FakeContext(FakePage(goto_error=open_error)) for _ in range(2)))
    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(both_failed, QUERY)
    assert exc_info.value.failures == [SearchFailure(engine="google", reason=expected_reason)]
    assert first_context.close_calls == 1
    assert second_context.close_calls == 1
    assert session.restart_calls == 0


@pytest.mark.parametrize("stage", ["new_context", "new_page", "goto"])
async def test_execute_search_restarts_session_after_browser_disconnect(
    monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    disconnect_error = TargetClosedError("Target page, context or browser has been closed")
    if stage == "new_context":
        first_item: FakeContext | Exception = disconnect_error
    elif stage == "new_page":
        first_item = FakeContext(FakePage(), new_page_error=disconnect_error)
    else:
        first_item = FakeContext(FakePage(goto_error=disconnect_error))

    second_context = FakeContext(FakePage(html=GOOGLE_RESULT_HTML))
    session = FakeSession(first_item, second_context)

    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert session.restart_calls == 1
    assert response.errors == []


async def test_content_disconnect_restarts_session_and_retries_same_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    disconnect_error = TargetClosedError("Target page, context or browser has been closed")
    disconnected_page = FakePage(content_impl=lambda _page: (_ for _ in ()).throw(disconnect_error))
    session = FakeSession(
        FakeContext(disconnected_page),
        FakeContext(FakePage(html=GOOGLE_RESULT_HTML)),
    )

    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert session.new_context_calls == 2
    assert session.restart_calls == 1
    assert response.errors == []


async def test_content_disconnect_preserves_other_engine_after_a_failed_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google", "duckduckgo"))
    disconnect_error = TargetClosedError("Target page, context or browser has been closed")
    disconnected_page = FakePage(content_impl=lambda _page: (_ for _ in ()).throw(disconnect_error))
    session = FakeSession(
        FakeContext(disconnected_page),
        FakeContext(FakePage(html=DUCK_RESULT_HTML)),
        FakeContext(disconnected_page),
    )

    response = await execute_search(session, QUERY)

    assert response.engines == ["duckduckgo"]
    assert session.new_context_calls == 3
    assert session.restart_calls == 1
    assert response.errors == [
        SearchFailure(
            engine="google",
            reason="error: Target page, context or browser has been closed",
        ),
    ]


async def test_execute_search_does_not_restart_after_final_engine_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    disconnect_error = BrowserDisconnectedError("browser crashed")
    session = FakeSession(
        FakeContext(FakePage(goto_error=disconnect_error)),
        FakeContext(FakePage(goto_error=disconnect_error)),
    )

    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(session, QUERY)

    assert str(exc_info.value) == "Search failed: google: error: browser crashed"
    assert session.restart_calls == 1


@pytest.mark.usefixtures("clock")
async def test_execute_search_reports_only_final_failures_alongside_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google", "duckduckgo", "bing"))
    _fast_polling(monkeypatch)
    pages = [
        FakePage(html=CHALLENGE_HTML),
        FakePage(goto_error=PlaywrightTimeoutError("timed out")),
        FakePage(html=BING_RESULT_HTML),
        FakePage(html=EMPTY_HTML),
        FakePage(html=CHALLENGE_HTML),
    ]
    session = FakeSession(*(FakeContext(page) for page in pages))

    response = await execute_search(session, QUERY)

    assert response.engines == ["bing"]
    assert [page.goto_calls[0]["url"] for page in pages] == [
        build_google_url(QUERY),
        build_duck_url(QUERY),
        build_bing_url(QUERY),
        build_duck_url(QUERY),
        build_google_url(QUERY),
    ]
    assert response.errors == [
        SearchFailure(engine="google", reason="captcha"),
        SearchFailure(engine="duckduckgo", reason="no results"),
    ]
    assert response.results[0].url == "https://example.test/bing"


async def test_execute_search_reports_only_last_failure_per_engine_without_retrying_no_results_or_parser_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google", "duckduckgo", "bing"))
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
        FakeContext(FakePage(html=EMPTY_HTML)),
        FakeContext(FakePage(html=BING_RESULT_HTML)),
        FakeContext(FakePage(goto_error=PlaywrightTimeoutError("timed out"))),
    )

    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(session, QUERY)

    assert session.new_context_calls == 4
    assert exc_info.value.failures == [
        SearchFailure(engine="google", reason="timeout"),
        SearchFailure(engine="duckduckgo", reason="no results"),
        SearchFailure(engine="bing", reason="error: could not parse"),
    ]
    assert (
        str(exc_info.value)
        == "Search failed: google: timeout; duckduckgo: no results; bing: error: could not parse"
    )


async def test_execute_search_records_url_build_error_without_opening_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google", "duckduckgo"))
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

    assert response.engines == ["duckduckgo"]
    assert response.errors == [SearchFailure(engine="google", reason="error: invalid search url")]
    assert session.new_context_calls == 1
    assert duck_page.goto_calls[0]["url"] == build_duck_url(QUERY)


async def test_execute_search_does_not_open_context_when_bing_date_url_build_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("bing",))
    session = FakeSession()

    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(
            session,
            "weather after:2026-10-01 before:2026-09-01",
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
    monkeypatch.setattr(search_module, "ENGINE_ORDER", (engine_name,))
    spec = get_engine(engine_name)
    inputs: list[str] = []

    def parse_once(html: str, url: str) -> list[SearchResult]:
        inputs.append(html)
        return spec.parse_html(html, url)

    monkeypatch.setattr(search_module, "get_engine", lambda _: replace(spec, parse_html=parse_once))
    page = FakePage(html=html)
    session = FakeSession(FakeContext(page))
    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(session, QUERY)

    assert exc_info.value.failures == [SearchFailure(engine_name, "no results")]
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


@pytest.fixture
def parsed_html(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    parsed: list[str] = []
    original = BeautifulSoup.__init__

    def record_parse(soup: BeautifulSoup, markup: str, *args: Any, **kwargs: Any) -> None:
        parsed.append(markup)
        original(soup, markup, *args, **kwargs)

    monkeypatch.setattr(BeautifulSoup, "__init__", record_parse)
    return parsed


@pytest.mark.parametrize("engine", RESULT_HTML)
@pytest.mark.parametrize("ready", [True, False], ids=["ready", "deadline"])
async def test_each_snapshot_is_parsed_once(
    engine: EngineName,
    ready: bool,
    monkeypatch: pytest.MonkeyPatch,
    clock: PollClock,
    parsed_html: list[str],
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", (engine,))
    monkeypatch.setattr(search_module, "RESULT_WAIT_TIMEOUT_SEC", 0.5)
    if not ready:
        spec = replace(get_engine(engine), ready_selectors=(".missing",))
        monkeypatch.setattr(search_module, "get_engine", lambda _: spec)

    html = RESULT_HTML[engine]
    polls_per_search = 1 if ready else 2
    for _ in range(2):
        page = FakePage(html=html)
        response = await execute_search(FakeSession(FakeContext(page)), QUERY)
        assert response.engines == [engine]
        assert page.content_calls == polls_per_search

    assert parsed_html == [html] * (2 * polls_per_search)


async def test_cloudflare_and_url_challenges_skip_html_parsing(
    monkeypatch: pytest.MonkeyPatch, parsed_html: list[str]
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    session = FakeSession(
        FakeContext(FakePage(html=CHALLENGE_HTML)),
        FakeContext(FakePage(url="https://www.google.com/sorry/index")),
    )

    with pytest.raises(SearchFailedError, match="google: captcha"):
        await execute_search(session, QUERY)
    assert parsed_html == []


async def test_polling_starts_every_250ms_and_stops_before_ten_seconds(
    monkeypatch: pytest.MonkeyPatch, clock: PollClock
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    starts: list[float] = []

    def read(_page: FakePage) -> str:
        starts.append(clock.now)
        clock.now += 0.125
        return EMPTY_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=read)))
    with pytest.raises(SearchFailedError, match="google: no results"):
        await execute_search(session, QUERY)

    assert starts == [tick / 4 for tick in range(40)]
    assert clock.now == 10.0


async def test_polling_does_not_wait_for_stalled_read_before_starting_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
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
    response = await execute_search(session, QUERY)

    assert response.results[0].title == "Google Result"
    assert first_read_cancelled.is_set()


async def test_late_read_cannot_replace_last_snapshot(
    monkeypatch: pytest.MonkeyPatch, clock: PollClock
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))

    def read(page: FakePage) -> str:
        if page.content_calls == 1:
            return EMPTY_HTML
        clock.now = 10.001
        return GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=read)))
    with pytest.raises(SearchFailedError, match="google: no results"):
        await execute_search(session, QUERY)

    assert session.new_context_calls == 1


async def test_container_parse_finishing_after_wait_deadline_still_returns_results(
    clock: PollClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    spec = get_engine("google")

    def parse_slowly(html: str, url: str) -> list[SearchResult]:
        clock.now = 10.1
        return spec.parse_html(html, url)

    monkeypatch.setattr(
        search_module, "get_engine", lambda _: replace(spec, parse_html=parse_slowly)
    )
    session = FakeSession(FakeContext(FakePage()))

    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert response.results[0].url == "https://example.test/google"
    assert response.took_ms == 10100


async def test_final_snapshot_parse_after_wait_deadline_still_returns_results(
    clock: PollClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    spec = get_engine("google")
    expected = SearchResult(rank=1, title="Final", url="https://example.test/final", snippet="")

    def parse_final(_html: str, _url: str) -> list[SearchResult]:
        clock.now += 0.05
        return [expected]

    monkeypatch.setattr(
        search_module, "get_engine", lambda _: replace(spec, parse_html=parse_final)
    )
    session = FakeSession(FakeContext(FakePage(html="<main>no ready selector</main>")))

    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert response.results == [replace(expected, engines=("google",))]
    assert response.took_ms == 10050


async def test_challenge_check_finishing_after_wait_deadline_still_retries_as_captcha(
    monkeypatch: pytest.MonkeyPatch,
    clock: PollClock,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    calls = 0

    def slow_checker(_engine: EngineName, _url: str, html: str) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            clock.now = 10.1
            return "challenge-form" in html
        return False

    session = FakeSession(
        FakeContext(FakePage(html=CHALLENGE_HTML)),
        FakeContext(FakePage(html=GOOGLE_RESULT_HTML)),
    )

    response = await execute_search(
        session,
        QUERY,
        challenge_checker=slow_checker,
    )

    assert response.engines == ["google"]
    assert response.errors == []
    assert session.new_context_calls == 2


async def test_deadline_exceeded_during_polling_propagates_instead_of_returning_no_results(
    monkeypatch: pytest.MonkeyPatch,
    clock: PollClock,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    session = FakeSession(FakeContext(FakePage(html=EMPTY_HTML)))

    with pytest.raises(DeadlineExceededError):
        await execute_search(session, QUERY, deadline=4.5)

    assert session.new_context_calls == 1


async def test_deadline_exceeded_before_same_engine_retry_propagates_without_new_context(
    monkeypatch: pytest.MonkeyPatch,
    clock: PollClock,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))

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
            challenge_checker=slow_challenge,
            deadline=5.0,
        )

    assert session.new_context_calls == 1


async def test_deadline_already_exceeded_before_first_attempt_skips_session_start(
    monkeypatch: pytest.MonkeyPatch,
    clock: PollClock,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    session = FakeSession(FakeContext(FakePage(html=GOOGLE_RESULT_HTML)))

    with pytest.raises(DeadlineExceededError):
        await execute_search(session, QUERY, deadline=0.0)

    assert session.ensure_started_calls == 0
    assert session.new_context_calls == 0


async def test_took_ms_includes_retries_context_setup_and_parsing(
    clock: PollClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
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
    response = await execute_search(session, QUERY)

    assert response.errors == []
    assert page.goto_calls[0]["timeout"] == 30_000
    assert format_search_json(response)["tookMs"] == 35375


async def test_execute_search_discards_unstable_snapshot_when_url_changes_during_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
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

    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert response.errors == []
    assert reads == 3


async def test_execute_search_does_not_reopen_when_every_read_spans_url_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    _fast_polling(monkeypatch, timeout_sec=0.04)
    step = 0

    def always_shifting(page: FakePage) -> str:
        nonlocal step
        step += 1
        page.set_url(f"https://www.google.com/search?step={step}")
        return GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=always_shifting)))

    with pytest.raises(SearchFailedError) as exc_info:
        await execute_search(session, QUERY)

    assert session.new_context_calls == 1
    assert str(exc_info.value) == "Search failed: google: timeout"


async def test_dom_read_error_leaves_other_engine_unaffected_without_reopening(
    monkeypatch: pytest.MonkeyPatch, clock: PollClock
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google", "duckduckgo"))

    def unreadable(_page: FakePage) -> str:
        raise LookupError("DOM unavailable")

    session = FakeSession(
        FakeContext(FakePage(content_impl=unreadable)),
        FakeContext(FakePage(html=DUCK_RESULT_HTML)),
    )
    response = await execute_search(session, QUERY)

    assert response.engines == ["duckduckgo"]
    assert response.errors == [SearchFailure("google", "error: DOM unavailable")]
    assert session.new_context_calls == 2


async def test_execute_search_recovers_after_transient_content_read_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    _fast_polling(monkeypatch, timeout_sec=0.5)
    reads = 0

    def flaky_content(_page: FakePage) -> str:
        nonlocal reads
        reads += 1
        if reads == 1:
            raise RuntimeError("navigation in progress")
        return GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=flaky_content)))

    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert response.errors == []
    assert reads == 2
    assert session.new_context_calls == 1


async def test_execute_search_preserves_result_and_warns_when_context_close_fails(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    context = FakeContext(
        FakePage(html=GOOGLE_RESULT_HTML),
        close_error=RuntimeError("could not\nclose"),
    )
    session = FakeSession(context)

    response = await execute_search(session, QUERY)
    captured = capsys.readouterr()

    assert response.engines == ["google"]
    assert len(response.results) == 1
    assert "could not close" in captured.err


@pytest.mark.parametrize("query", [QUERY, "weather after:2026-10-01 before:2026-09-01"])
async def test_execute_search_starts_browser_before_url_build_and_propagates_launch_error(
    monkeypatch: pytest.MonkeyPatch,
    query: str,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    session = FakeSession(ensure_started_error=BrowserLaunchError("failed to launch browser"))

    with pytest.raises(BrowserLaunchError, match="failed to launch browser"):
        await execute_search(session, query)

    assert session.ensure_started_calls == 1
    assert session.new_context_calls == 0


async def test_execute_search_detects_delayed_challenge_without_calling_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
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

    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert response.errors == []
    assert parse_inputs == [GOOGLE_RESULT_HTML]


async def test_execute_search_waits_for_results_after_google_bootstrap_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    _fast_polling(monkeypatch)

    def read(page: FakePage) -> str:
        return GOOGLE_BOOTSTRAP_HTML if page.content_calls == 1 else GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=read)))
    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert response.errors == []
    assert response.results[0].title == "Google Result"
    assert session.new_context_calls == 1


async def test_execute_search_waits_past_google_header_without_linked_titles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    _fast_polling(monkeypatch)

    def read(page: FakePage) -> str:
        if page.content_calls == 1:
            return GOOGLE_RESULTS_PAGE_HEADER_HTML
        return GOOGLE_RESULT_HTML

    session = FakeSession(FakeContext(FakePage(content_impl=read)))
    response = await execute_search(session, QUERY)

    assert response.engines == ["google"]
    assert response.results[0].title == "Google Result"
    assert session.new_context_calls == 1


async def test_execute_search_reports_parser_error_after_wait_deadline_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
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
        await execute_search(session, QUERY)

    assert session.new_context_calls == 1
    assert str(exc_info.value) == "Search failed: google: error: broken html tree"


async def test_execute_search_deduplicates_and_limits_results_from_custom_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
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

    response = await execute_search(session, QUERY)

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


async def test_execute_search_resolves_google_opaque_links_through_context_request_before_closing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    events: list[str] = []
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse("https://target.test/a")],
            OPAQUE_B: [FakeResponse("https://target.test/b")],
        },
        events=events,
    )
    context = FakeContext(FakePage(html=GOOGLE_OPAQUE_RESULT_HTML), request=request, events=events)

    response = await execute_search(FakeSession(context), QUERY)

    assert [(item.rank, item.url) for item in response.results] == [
        (1, "https://target.test/a"),
        (2, "https://target.test/b"),
    ]
    results = format_search_json(response)["results"]
    assert results[0]["display_url"] == "example.org › preview"
    assert "display_url" not in results[1]
    assert events == ["get", "get", "close"]


async def test_execute_search_keeps_direct_and_resolved_results_if_one_link_is_unresolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse(None)],
            OPAQUE_B: [FakeResponse("https://target.test/b")],
        }
    )
    html = GOOGLE_OPAQUE_RESULT_HTML + GOOGLE_RESULT_HTML
    context = FakeContext(FakePage(html=html), request=request)

    response = await execute_search(FakeSession(context), QUERY)

    assert [(item.rank, item.url) for item in response.results] == [
        (1, "https://target.test/b"),
        (2, "https://example.test/google"),
    ]
    assert format_search_json(response)["results"][1]["display_url"] == "example.test › google"
    assert request.calls == [OPAQUE_A, OPAQUE_B]


async def test_execute_search_reports_no_results_when_all_google_links_are_unresolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google", "duckduckgo"))
    request = FakeRequest({OPAQUE_A: [FakeResponse(None)], OPAQUE_B: [FakeResponse(None)]})
    google_context = FakeContext(FakePage(html=GOOGLE_OPAQUE_RESULT_HTML), request=request)
    duck_context = FakeContext(FakePage(html=DUCK_RESULT_HTML))

    response = await execute_search(FakeSession(google_context, duck_context), QUERY)

    assert response.engines == ["duckduckgo"]
    assert response.errors == [SearchFailure(engine="google", reason="no results")]
    assert request.calls == [OPAQUE_A, OPAQUE_B]


async def test_execute_search_deduplicates_results_resolved_to_the_same_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse("https://target.test/same")],
            OPAQUE_B: [FakeResponse("https://target.test/same")],
        }
    )
    context = FakeContext(FakePage(html=GOOGLE_OPAQUE_RESULT_HTML), request=request)

    response = await execute_search(FakeSession(context), QUERY)

    assert [(item.rank, item.url) for item in response.results] == [(1, "https://target.test/same")]
    assert response.results[0].display_url == "example.org › preview"


async def test_execute_search_resolves_first_ten_google_candidates_before_deduplication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    target = "https://target.test/same"
    request = FakeRequest(
        {
            OPAQUE_A: [FakeResponse(target)],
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

    response = await execute_search(FakeSession(context), QUERY)

    assert request.calls == [OPAQUE_A, OPAQUE_B]
    assert [(item.rank, item.title) for item in response.results] == [
        (1, "Opaque A"),
        *[(i - 2, f"Row {i}") for i in range(4, 11)],
    ]


async def test_took_ms_includes_result_url_resolution(
    monkeypatch: pytest.MonkeyPatch, clock: PollClock
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))

    def slow_get() -> None:
        clock.now += 0.5

    request = FakeRequest({OPAQUE_A: [FakeResponse("https://target.test/a")]})
    request.on_get = slow_get
    context = FakeContext(
        FakePage(html=f'<div class="tF2Cxc"><a href="{OPAQUE_A}"><h3>A</h3></a></div>'),
        request=request,
    )

    response = await execute_search(FakeSession(context), QUERY)

    assert format_search_json(response)["tookMs"] == 500


async def test_execute_search_warns_and_drops_opaque_links_when_result_url_resolution_raises(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    request = FakeRequest(
        {OPAQUE_A: [RuntimeError("request context\nclosed")], OPAQUE_B: [FakeResponse(None)]}
    )
    html = GOOGLE_OPAQUE_RESULT_HTML + (
        '<div class="tF2Cxc"><a href="https://direct.test/page"><h3>Direct</h3></a></div>'
    )
    context = FakeContext(FakePage(html=html), request=request)

    response = await execute_search(FakeSession(context), QUERY)

    assert [item.url for item in response.results] == ["https://direct.test/page"]
    assert request.calls == [OPAQUE_A, OPAQUE_B]
    assert (
        capsys.readouterr().err
        == "Warning: failed to resolve result URLs: request context closed\n"
    )


async def test_execute_search_does_not_use_context_request_for_engines_without_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("duckduckgo",))
    request = FakeRequest({})
    context = FakeContext(FakePage(html=DUCK_RESULT_HTML), request=request)

    response = await execute_search(FakeSession(context), QUERY)

    assert [item.url for item in response.results] == ["https://example.test/duck"]
    assert request.calls == []


async def test_all_engines_open_together_and_report_in_priority_order() -> None:
    expected_urls = [
        build_google_url(QUERY, "ja"),
        build_startpage_url(QUERY, "ja"),
        build_duck_url(QUERY, "ja"),
        build_bing_url(QUERY, "ja"),
        build_brave_url(QUERY, "ja"),
    ]
    opened = asyncio.Barrier(len(expected_urls))

    class ParallelPage(FakePage):
        async def goto(self, url: str, **kwargs: Any) -> None:
            await super().goto(url, **kwargs)
            await opened.wait()

    contexts = [FakeContext(ParallelPage(html=html)) for html in RESULT_HTML.values()]
    session = FakeSession(*contexts)
    async with asyncio.timeout(2):
        response = await execute_search(session, QUERY, lang="JA")

    assert response.query == QUERY
    assert response.engines == ["google", "startpage", "duckduckgo", "bing", "brave"]
    assert response.errors == []
    assert [item.engines for item in response.results] == [(name,) for name in response.engines]
    assert [context.page.goto_calls[0]["url"] for context in contexts] == expected_urls
    assert all(context.close_calls == 1 for context in contexts)
    assert session.ensure_started_calls == 1


async def _search_rankings(
    monkeypatch: pytest.MonkeyPatch, rankings: dict[EngineName, list[str]]
) -> SearchResponse:
    def engine_with_results(name: EngineName) -> EngineSpec:
        rows = [
            SearchResult(
                rank=rank,
                title=name,
                url=f"https://example.test/{slug}",
                snippet="" if name == "google" else name,
                display_url="" if name == "google" else name,
                type="video" if name == "google" else "organic",
            )
            for rank, slug in enumerate(rankings[name], start=1)
        ]
        return replace(
            get_engine(name), ready_selectors=("body",), parse_html=lambda _html, _url: rows
        )

    monkeypatch.setattr(search_module, "get_engine", engine_with_results)
    monkeypatch.setattr(search_module, "ENGINE_ORDER", tuple(rankings))
    return await execute_search(
        FakeSession(*(FakeContext(FakePage(html=EMPTY_HTML)) for _ in rankings)), QUERY
    )


async def test_merge_uses_exact_url_and_keeps_representative_fields_without_filling_gaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = await _search_rankings(
        monkeypatch,
        {
            "google": ["only", "shared", "shared", "other", "second"],
            "startpage": ["only/", "second", "third", "shared"],
        },
    )
    assert [item.url for item in response.results] == [
        f"https://example.test/{slug}"
        for slug in ["shared", "second", "only", "only/", "other", "third"]
    ]
    assert response.results[0] == SearchResult(
        rank=1,
        title="google",
        url="https://example.test/shared",
        type="video",
        snippet="",
        display_url="",
        engines=("google", "startpage"),
    )
    assert "display_url" not in format_search_json(response)["results"][0]


async def test_equal_scores_use_representative_rank_before_engine_priority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = await _search_rankings(
        monkeypatch,
        {
            "google": ["g", "g2", "g3", "later"],
            "startpage": ["s", "earlier"],
            "duckduckgo": ["d", "later", "d3", "earlier"],
        },
    )
    assert [item.url for item in response.results[:2]] == [
        "https://example.test/earlier",
        "https://example.test/later",
    ]


async def test_equal_scores_do_not_depend_on_floating_point_addition_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = await _search_rankings(
        monkeypatch,
        {
            "google": ["a", "g2", "b"],
            "startpage": ["s1", "s2", "a", "s4", "s5", "s6", "b"],
            "duckduckgo": ["b", "d2", "d3", "d4", "d5", "d6", "a"],
        },
    )
    assert [item.url for item in response.results[:2]] == [
        "https://example.test/a",
        "https://example.test/b",
    ]


async def test_result_at_ranks_five_and_ten_beats_a_single_second_but_not_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = await _search_rankings(
        monkeypatch,
        {
            "google": ["g1", "g2", "g3", "g4", "shared"],
            "startpage": [*(f"s{i}" for i in range(1, 10)), "shared"],
        },
    )
    assert [item.url for item in response.results[:5]] == [
        f"https://example.test/{slug}" for slug in ["g1", "s1", "shared", "g2", "s2"]
    ]


async def test_merged_limit_uses_number_of_engines_and_retains_all_successes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    common = [str(i) for i in range(10)]
    response = await _search_rankings(
        monkeypatch,
        {
            "google": common,
            "startpage": common,
            "duckduckgo": common,
            "bing": common,
            "brave": ["unique"],
        },
    )
    assert response.engines == ["google", "startpage", "duckduckgo", "bing", "brave"]
    assert [item.rank for item in response.results] == list(range(1, 11))
    assert [item.url for item in response.results] == [f"https://example.test/{i}" for i in common]
    assert all(item.engines == tuple(response.engines[:-1]) for item in response.results)


async def test_captcha_retry_does_not_wait_for_another_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google", "duckduckgo"))
    retried = asyncio.Event()

    async def wait_for_retry(_page: FakePage) -> str:
        await retried.wait()
        return DUCK_RESULT_HTML

    def on_retry(_page: FakePage) -> str:
        retried.set()
        return GOOGLE_RESULT_HTML

    session = FakeSession(
        FakeContext(FakePage(html=CHALLENGE_HTML)),
        FakeContext(FakePage(content_impl=wait_for_retry)),
        FakeContext(FakePage(content_impl=on_retry)),
    )
    async with asyncio.timeout(2):
        response = await execute_search(session, QUERY)
    assert response.engines == ["google", "duckduckgo"]
    assert response.errors == []


async def test_disconnects_share_one_restart_after_cleanup_and_retry_in_parallel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google", "duckduckgo", "bing"))
    initial = [
        FakeContext(FakePage(goto_error=BrowserDisconnectedError("browser closed"))),
        FakeContext(FakePage(html=DUCK_RESULT_HTML)),
        FakeContext(FakePage(goto_error=TargetClosedError())),
    ]
    retries_opened = asyncio.Barrier(2)

    class RetryPage(FakePage):
        async def goto(self, url: str, **kwargs: Any) -> None:
            await super().goto(url, **kwargs)
            await retries_opened.wait()

    class Session(FakeSession):
        def __init__(self) -> None:
            super().__init__()
            self.browser = FakeSession(*initial)

        async def restart(self) -> None:
            assert all(context.close_calls == 1 for context in initial)
            await super().restart()
            self.browser = FakeSession(
                FakeContext(RetryPage(html=GOOGLE_RESULT_HTML)),
                FakeContext(RetryPage(html=BING_RESULT_HTML)),
            )

    session = Session()
    async with asyncio.timeout(2):
        response = await execute_search(session, QUERY)

    assert response.engines == ["google", "duckduckgo", "bing"]
    assert response.errors == []
    assert session.restart_calls == 1
    assert session.browser.new_context_calls == 2
    assert all(context.close_calls == 1 for context in session.browser.created_contexts)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (BrowserLaunchError("launch\nfailed"), "error: launch failed"),
        (BrowserConnectionError("error: connection failed"), "error: connection failed"),
        (BrowserConnectionError("timeout"), "timeout"),
        (TimeoutError(), "timeout"),
    ],
)
async def test_restart_failure_only_affects_disconnected_engines(
    monkeypatch: pytest.MonkeyPatch, error: Exception, reason: str
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google", "duckduckgo", "bing", "brave"))
    session = FakeSession(
        BrowserDisconnectedError("closed"),
        FakeContext(FakePage(html=DUCK_RESULT_HTML)),
        TargetClosedError(),
        FakeContext(FakePage(html=CHALLENGE_HTML)),
        FakeContext(FakePage(goto_error=BrowserDisconnectedError("closed on retry"))),
        restart_error=error,
    )
    response = await execute_search(session, QUERY)
    assert response.engines == ["duckduckgo"]
    assert response.errors == [
        SearchFailure("google", reason),
        SearchFailure("bing", reason),
        SearchFailure("brave", "error: closed on retry"),
    ]
    assert session.restart_calls == 1
    assert session.new_context_calls == 5


async def test_restart_launch_timeout_uses_chained_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))
    error = BrowserLaunchError("failed to launch")
    error.__cause__ = PlaywrightTimeoutError("launch timeout")
    session = FakeSession(TargetClosedError(), restart_error=error)
    with pytest.raises(SearchFailedError, match="^Search failed: google: timeout$"):
        await execute_search(session, QUERY)


async def test_deadline_during_restart_prevents_new_context(
    monkeypatch: pytest.MonkeyPatch, clock: PollClock
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google",))

    class SlowRestartSession(FakeSession):
        async def restart(self) -> None:
            await super().restart()
            clock.now = 1.0

    session = SlowRestartSession(TargetClosedError())
    with pytest.raises(DeadlineExceededError):
        await execute_search(session, QUERY, deadline=1.0)
    assert session.restart_calls == session.new_context_calls == 1


async def test_expiry_in_one_engine_cancels_another_and_waits_for_cleanup(
    monkeypatch: pytest.MonkeyPatch, clock: PollClock
) -> None:
    monkeypatch.setattr(search_module, "ENGINE_ORDER", ("google", "duckduckgo"))
    opened = asyncio.Event()

    class BlockedPage(FakePage):
        async def goto(self, url: str, **kwargs: Any) -> None:
            opened.set()
            await asyncio.Event().wait()

    async def finish_late(_page: FakePage) -> str:
        await opened.wait()
        clock.now = 1.0
        return GOOGLE_RESULT_HTML

    contexts = [FakeContext(FakePage(content_impl=finish_late)), FakeContext(BlockedPage())]
    async with asyncio.timeout(2):
        with pytest.raises(DeadlineExceededError):
            await execute_search(FakeSession(*contexts), QUERY, deadline=1.0)
    assert all(context.close_calls == 1 for context in contexts)


async def test_cancellation_closes_all_open_contexts_before_returning() -> None:
    opened = asyncio.Barrier(6)

    class BlockedPage(FakePage):
        async def goto(self, url: str, **kwargs: Any) -> None:
            await opened.wait()
            await asyncio.Event().wait()

    contexts = [FakeContext(BlockedPage()) for _ in range(5)]
    session = FakeSession(*contexts)
    async with asyncio.timeout(2):
        task = asyncio.create_task(execute_search(session, QUERY))
        try:
            await opened.wait()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert all(context.close_calls == 1 for context in contexts)
    assert session.new_context_calls == 5
    assert session.restart_calls == 0
