import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from playwright._impl._errors import TargetClosedError
from playwright.async_api import StorageStateCookie
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from monomi import signals as signals_module
from monomi.browser import render
from monomi.browser.session import BrowserDisconnectedError, BrowserLaunchError
from monomi.fetch import camoufox_backend
from monomi.fetch.camoufox_backend import (
    extract_html_markdown,
    fetch_via_camoufox,
)
from monomi.fetch.types import BackendFailedError
from monomi.signals import DeadlineExceededError, current_deadline

ARTICLE_HTML = (Path(__file__).resolve().parent / "fixtures" / "flow" / "article.html").read_text(
    encoding="utf-8"
)
CHALLENGE_HTML = (
    "<html><head><title>Just a moment...</title></head>"
    '<body><form id="challenge-form"></form></body></html>'
)
AKAMAI_INTERSTITIAL_HTML = (
    Path(__file__).resolve().parent / "fixtures" / "detect" / "akamai-interstitial.html"
).read_text(encoding="utf-8")
EMPTY_HTML = "<html><head></head><body></body></html>"
ARTICLE_WITH_MATCHING_H1_HTML = (
    "<html><head><title>Example Field Guide</title></head><body><article>"
    "<h1>Example Field Guide</h1>"
    "<p>The northern visitors arrive in early spring. They fly across the bay and stop where "
    "the river meets the coast. Anyone with binoculars can spot them from the marked path.</p>"
    "</article></body></html>"
)


@pytest.fixture(autouse=True)
def no_scroll_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(render, "SCROLL_NETWORKIDLE_WAIT_SEC", 0)


@dataclass(frozen=True)
class FakeResponse:
    status: int


class FakePage:
    def __init__(
        self,
        *,
        html: str = ARTICLE_HTML,
        url: str | None = None,
        status: int | None = 200,
        goto_error: Exception | None = None,
        wait_for_load_state_impl: Callable[["FakePage", str, int | float | None], Any]
        | None = None,
        content_impl: Callable[["FakePage"], Any] | None = None,
    ) -> None:
        self._html = html
        self._url = url
        self._status = status
        self._goto_error = goto_error
        self._wait_for_load_state_impl = wait_for_load_state_impl
        self._content_impl = content_impl
        self.goto_calls: list[dict[str, Any]] = []
        self.wait_calls: list[dict[str, Any]] = []
        self.content_calls = 0

    def on(self, event: str, handler: Any) -> None:
        pass

    @property
    def url(self) -> str:
        if self._url is not None:
            return self._url
        if self.goto_calls:
            return str(self.goto_calls[-1]["url"])
        return "about:blank"

    def set_html(self, new_html: str) -> None:
        self._html = new_html

    def set_url(self, new_url: str) -> None:
        self._url = new_url

    async def goto(self, url: str, **kwargs: Any) -> FakeResponse | None:
        self.goto_calls.append({"url": url, **kwargs})
        if self._goto_error is not None:
            raise self._goto_error
        if self._status is None:
            return None
        return FakeResponse(status=self._status)

    async def wait_for_load_state(
        self,
        state: str = "load",
        *,
        timeout: float | None = None,
    ) -> None:
        self.wait_calls.append({"state": state, "timeout": timeout})
        if self._wait_for_load_state_impl is not None:
            result = self._wait_for_load_state_impl(self, state, timeout)
            if hasattr(result, "__await__"):
                await result

    async def evaluate(self, expression: str) -> Any:
        if expression.startswith("() => ["):
            return [1000, True]
        return 1000

    async def content(self) -> str:
        self.content_calls += 1
        if self._content_impl is not None:
            result = self._content_impl(self)
            if hasattr(result, "__await__"):
                return await result
            return result
        return self._html


class FakeContext:
    def __init__(
        self,
        page: FakePage,
        *,
        new_page_error: Exception | None = None,
    ) -> None:
        self.page = page
        self._new_page_error = new_page_error
        self.close_calls = 0

    async def new_page(self) -> FakePage:
        if self._new_page_error is not None:
            raise self._new_page_error
        return self.page

    async def close(self) -> None:
        self.close_calls += 1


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
        entry = self._queue.pop(0)
        if isinstance(entry, Exception):
            raise entry
        self.created_contexts.append(entry)
        return entry


def test_extract_html_markdown_extracts_article_fixture() -> None:
    title, body = extract_html_markdown(ARTICLE_HTML, "https://example.com/guide")
    assert title == "Example Field Guide"
    assert body is not None
    assert "northern visitors arrive in early spring" in body
    assert "Home | Services | Contact" not in body


def test_extract_html_markdown_returns_none_for_empty_html() -> None:
    assert extract_html_markdown(EMPTY_HTML, "https://example.com/empty") == (None, None)


def test_extract_html_markdown_returns_body_that_starts_with_the_h1_matching_the_title() -> None:
    title, body = extract_html_markdown(ARTICLE_WITH_MATCHING_H1_HTML, "https://example.com/guide")
    assert title == "Example Field Guide"
    assert body is not None
    assert body.startswith("# Example Field Guide\n\n")


async def test_fetch_via_camoufox_outputs_the_title_once_when_body_starts_with_same_h1() -> None:
    page = FakePage(html=ARTICLE_WITH_MATCHING_H1_HTML, url="https://example.com/guide")
    session = FakeSession(FakeContext(page))

    outcome = await fetch_via_camoufox(session, "https://example.com/guide")

    assert outcome.body.startswith("# Example Field Guide\n\n- URL: https://example.com/guide\n\n")
    assert outcome.body.count("# Example Field Guide") == 1
    assert "northern visitors arrive in early spring" in outcome.body


async def test_fetch_via_camoufox_returns_markdown_and_final_redirected_url() -> None:
    page = FakePage(html=ARTICLE_HTML, url="https://example.com/final-guide")
    context = FakeContext(page)
    session = FakeSession(context)

    outcome = await fetch_via_camoufox(session, "https://example.com/start")

    assert outcome.url == "https://example.com/final-guide"
    assert outcome.stage_failures == ()
    assert outcome.body.startswith(
        "# Example Field Guide\n\n- URL: https://example.com/final-guide\n\n"
    )
    assert "northern visitors arrive in early spring" in outcome.body
    assert page.goto_calls == [
        {
            "url": "https://example.com/start",
            "wait_until": "domcontentloaded",
            "timeout": 30_000,
        }
    ]
    assert page.wait_calls == [
        {"state": "load", "timeout": 5_000},
        {"state": "networkidle", "timeout": 5_000},
    ]
    assert context.close_calls == 1


async def test_passes_rendered_html_and_final_url_to_trafilatura(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    final_url = "https://example.com/final"
    html = "<html><body>Rendered content</body></html>"
    metadata = Mock(return_value=SimpleNamespace(title="Rendered title"))
    extract = Mock(return_value="A **Markdown** paragraph.\n\n## Header")
    monkeypatch.setattr(camoufox_backend.trafilatura, "extract_metadata", metadata)
    monkeypatch.setattr(camoufox_backend.trafilatura, "extract", extract)
    session = FakeSession(FakeContext(FakePage(url=final_url, html=html)))

    outcome = await fetch_via_camoufox(session, "https://example.com/start")

    metadata.assert_called_once_with(html, default_url=final_url, extensive=False)
    extract.assert_called_once_with(
        html, url=final_url, output_format="markdown", with_metadata=False
    )
    assert outcome.body == (
        "# Rendered title\n\n- URL: https://example.com/final\n\nA **Markdown** paragraph.\n\n## Header"
    )


async def test_fetch_via_camoufox_html_returns_rendered_snapshot_without_extraction() -> None:
    rendered_html = "<!DOCTYPE html>\n<html><body>\n# Rendered &amp; unchanged\n</body></html>\n"

    async def render_on_idle(page: FakePage, state: str, _timeout: float | None) -> None:
        if state == "networkidle":
            page.set_html(rendered_html)
            page.set_url("https://example.com/rendered")

    extractor = Mock(side_effect=AssertionError("HTML must not be extracted"))
    page = FakePage(html="<html>initial</html>", wait_for_load_state_impl=render_on_idle)
    context = FakeContext(page)
    session = FakeSession(context)

    outcome = await fetch_via_camoufox(
        session, "https://example.com/start", html=True, extractor=extractor
    )

    assert outcome.url == "https://example.com/rendered"
    assert outcome.body == rendered_html
    assert [call["state"] for call in page.wait_calls] == ["load", "networkidle"]
    assert context.close_calls == 1
    extractor.assert_not_called()


async def test_fetch_reads_again_if_the_url_changes_during_final_content() -> None:
    class NavigatingPage(FakePage):
        scrolled = False

        async def evaluate(self, expression: str) -> Any:
            if "scrollBy" in expression:
                self.scrolled = True
            return await super().evaluate(expression)

        async def content(self) -> str:
            if self.scrolled and self.url.endswith("/start"):
                self.set_url("https://example.com/final")
                return EMPTY_HTML
            return ARTICLE_HTML

    session = FakeSession(FakeContext(NavigatingPage()))
    outcome = await fetch_via_camoufox(session, "https://example.com/start", html=True)

    assert outcome.url == "https://example.com/final"
    assert outcome.body == ARTICLE_HTML
    assert session.new_context_calls == 1


async def test_fetch_limits_scrolls_and_checks_the_final_document_for_challenges() -> None:
    class GrowingPage(FakePage):
        scrolls = 0

        async def evaluate(self, expression: str) -> Any:
            if "scrollBy" in expression:
                self.scrolls += 1
                self.set_html(CHALLENGE_HTML)
            if expression.startswith("() => ["):
                return [1000 + self.scrolls, False]
            return 1000

    page = GrowingPage()
    session = FakeSession(FakeContext(page), FakeContext(FakePage(html=ARTICLE_HTML)))

    outcome = await fetch_via_camoufox(session, "https://example.com/start", html=True)

    assert page.scrolls == 20
    assert outcome.stage_failures == ("captcha",)
    assert outcome.body == ARTICLE_HTML


async def test_fetch_via_camoufox_html_accepts_empty_document() -> None:
    session = FakeSession(FakeContext(FakePage(html=EMPTY_HTML)))

    outcome = await fetch_via_camoufox(session, "https://example.com/empty", html=True)

    assert outcome.body == EMPTY_HTML


async def test_fetch_via_camoufox_html_reapplies_cookies_after_challenge() -> None:
    events: list[tuple[str, int]] = []
    cookies: list[StorageStateCookie] = [
        {"name": "session", "value": "private", "domain": "example.com", "path": "/"}
    ]

    class CookiePage(FakePage):
        def __init__(self, index: int, html: str) -> None:
            super().__init__(html=html)
            self.index = index

        async def goto(self, url: str, **kwargs: Any) -> FakeResponse | None:
            events.append(("goto", self.index))
            return await super().goto(url, **kwargs)

    class CookieContext(FakeContext):
        def __init__(self, index: int, html: str) -> None:
            super().__init__(CookiePage(index, html))
            self.index = index

        async def add_cookies(self, applied: list[StorageStateCookie]) -> None:
            assert applied == [{**cookies[0], "expires": -1}]
            events.append(("cookies", self.index))

    contexts = [CookieContext(0, CHALLENGE_HTML), CookieContext(1, EMPTY_HTML)]
    session = FakeSession(*contexts)

    outcome = await fetch_via_camoufox(
        session, "https://example.com/empty", html=True, cookies=cookies
    )

    assert outcome.body == EMPTY_HTML
    assert outcome.stage_failures == ("captcha",)
    assert events == [("cookies", 0), ("goto", 0), ("cookies", 1), ("goto", 1)]
    assert all(context.close_calls == 1 for context in contexts)


@pytest.mark.parametrize("html", [False, True])
@pytest.mark.parametrize("status_code", [404, 503])
async def test_fetch_via_camoufox_does_not_retry_http_error_status(
    status_code: int, html: bool
) -> None:
    context = FakeContext(FakePage(status=status_code))
    session = FakeSession(context)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_via_camoufox(session, "https://example.com/missing", html=html)

    assert exc_info.value.error == f"http {status_code}"
    assert exc_info.value.stage_failures == (f"http {status_code}",)
    assert session.new_context_calls == 1
    assert context.close_calls == 1


async def test_fetch_via_camoufox_retries_once_after_challenge_and_records_stage_failure() -> None:
    first_context = FakeContext(FakePage(html=CHALLENGE_HTML))
    second_context = FakeContext(FakePage(html=ARTICLE_HTML, url="https://example.com/ok"))
    session = FakeSession(first_context, second_context)

    outcome = await fetch_via_camoufox(session, "https://example.com/ok")

    assert outcome.url == "https://example.com/ok"
    assert outcome.stage_failures == ("captcha",)
    assert session.new_context_calls == 2
    assert session.restart_calls == 0
    assert first_context.close_calls == 1
    assert second_context.close_calls == 1


async def test_fetch_via_camoufox_fails_with_both_stage_failures_when_retry_also_challenges() -> (
    None
):
    first_context = FakeContext(FakePage(html=CHALLENGE_HTML))
    second_context = FakeContext(FakePage(html=CHALLENGE_HTML))
    session = FakeSession(first_context, second_context)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_via_camoufox(session, "https://example.com/blocked")

    assert exc_info.value.error == "captcha"
    assert exc_info.value.stage_failures == ("captcha", "captcha")
    assert session.new_context_calls == 2
    assert first_context.close_calls == 1
    assert second_context.close_calls == 1


@pytest.mark.parametrize("html", [False, True])
async def test_fetch_via_camoufox_waits_for_akamai_interstitial_to_clear_then_extracts(
    monkeypatch: pytest.MonkeyPatch,
    html: bool,
) -> None:
    monkeypatch.setattr(render, "CHALLENGE_POLL_INTERVAL_SEC", 0.02)
    interstitial_until = time.monotonic() + 0.15

    def interstitial_then_article(_page: FakePage) -> str:
        if time.monotonic() < interstitial_until:
            return AKAMAI_INTERSTITIAL_HTML
        return ARTICLE_HTML

    page = FakePage(url="https://example.com/hotel", content_impl=interstitial_then_article)
    context = FakeContext(page)
    session = FakeSession(context)

    outcome = await fetch_via_camoufox(session, "https://example.com/hotel", html=html)

    assert outcome.url == "https://example.com/hotel"
    assert outcome.stage_failures == ()
    assert "northern visitors arrive in early spring" in outcome.body
    assert "sec-if-cpt-container" not in outcome.body
    assert [call["state"] for call in page.wait_calls] == [
        "load",
        "networkidle",
        "load",
        "networkidle",
    ]
    assert session.new_context_calls == 1
    assert context.close_calls == 1


async def test_fetch_via_camoufox_rewaits_load_states_when_interstitial_clears_during_stage_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(render, "CHALLENGE_POLL_INTERVAL_SEC", 0.02)

    def article_once_networkidle_is_awaited(
        page: FakePage, state: str, _timeout: float | None
    ) -> None:
        if state == "networkidle":
            page.set_html(ARTICLE_HTML)

    page = FakePage(
        html=AKAMAI_INTERSTITIAL_HTML,
        url="https://example.com/hotel",
        wait_for_load_state_impl=article_once_networkidle_is_awaited,
    )
    session = FakeSession(FakeContext(page))

    outcome = await fetch_via_camoufox(session, "https://example.com/hotel")

    assert outcome.stage_failures == ()
    assert "northern visitors arrive in early spring" in outcome.body
    assert [call["state"] for call in page.wait_calls] == [
        "load",
        "networkidle",
        "load",
        "networkidle",
    ]


async def test_fetch_via_camoufox_fails_with_captcha_when_akamai_interstitial_never_clears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(render, "CHALLENGE_POLL_INTERVAL_SEC", 0.02)
    monkeypatch.setattr(render, "INTERSTITIAL_WAIT_SEC", 0.05)
    contexts = [
        FakeContext(FakePage(html=AKAMAI_INTERSTITIAL_HTML, url="https://example.com/hotel"))
        for _ in range(2)
    ]
    session = FakeSession(*contexts)

    started_at = time.monotonic()
    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_via_camoufox(session, "https://example.com/hotel")
    elapsed_sec = time.monotonic() - started_at

    assert exc_info.value.error == "captcha"
    assert exc_info.value.stage_failures == ("captcha", "captcha")
    assert session.new_context_calls == 2
    assert all(context.close_calls == 1 for context in contexts)
    assert elapsed_sec < 1.0


async def test_fetch_via_camoufox_fails_with_captcha_when_interstitial_read_never_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(render, "CHALLENGE_POLL_INTERVAL_SEC", 0.02)
    monkeypatch.setattr(render, "INTERSTITIAL_WAIT_SEC", 0.05)
    reads_during_stage_waits = 4

    async def interstitial_then_hang(page: FakePage) -> str:
        if page.content_calls > reads_during_stage_waits:
            await asyncio.Event().wait()
        return AKAMAI_INTERSTITIAL_HTML

    contexts = [
        FakeContext(FakePage(url="https://example.com/hotel", content_impl=interstitial_then_hang))
        for _ in range(2)
    ]
    session = FakeSession(*contexts)

    started_at = time.monotonic()
    async with asyncio.timeout(2):
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_via_camoufox(session, "https://example.com/hotel")
    elapsed_sec = time.monotonic() - started_at

    assert exc_info.value.error == "captcha"
    assert exc_info.value.stage_failures == ("captcha", "captcha")
    assert session.new_context_calls == 2
    assert all(context.close_calls == 1 for context in contexts)
    assert elapsed_sec < 1.0


async def test_fetch_via_camoufox_keeps_prior_stage_failure_when_retry_hits_http_error() -> None:
    first_context = FakeContext(FakePage(html=CHALLENGE_HTML))
    second_context = FakeContext(FakePage(status=500))
    session = FakeSession(first_context, second_context)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_via_camoufox(session, "https://example.com/flaky")

    assert exc_info.value.error == "http 500"
    assert exc_info.value.stage_failures == ("captcha", "http 500")
    assert session.new_context_calls == 2


async def test_fetch_via_camoufox_retries_open_timeout_and_records_stage_failure() -> None:
    first_context = FakeContext(FakePage(goto_error=PlaywrightTimeoutError("goto timed out")))
    second_context = FakeContext(FakePage(html=ARTICLE_HTML, url="https://example.com/slow"))
    session = FakeSession(first_context, second_context)

    outcome = await fetch_via_camoufox(session, "https://example.com/slow")

    assert outcome.stage_failures == ("timeout",)
    assert session.new_context_calls == 2
    assert session.restart_calls == 0


@pytest.mark.parametrize(
    ("last_error", "expected_reason"),
    [
        (PlaywrightTimeoutError("goto timed out"), "timeout"),
        (RuntimeError("open failed"), "error: open failed"),
    ],
)
async def test_two_open_failures_report_the_last_reason_and_close_both_contexts(
    last_error: Exception, expected_reason: str
) -> None:
    first = FakeContext(FakePage(goto_error=RuntimeError("first failure")))
    second = FakeContext(FakePage(goto_error=last_error))
    session = FakeSession(first, second)

    with pytest.raises(BackendFailedError) as failure:
        await fetch_via_camoufox(session, "https://example.com/flaky")

    assert failure.value.error == expected_reason
    assert failure.value.stage_failures == ("error: first failure", expected_reason)
    assert session.new_context_calls == 2
    assert first.close_calls == second.close_calls == 1


async def test_fetch_via_camoufox_restarts_session_after_browser_disconnect() -> None:
    first_context = FakeContext(FakePage(goto_error=TargetClosedError("Target closed")))
    second_context = FakeContext(FakePage(html=ARTICLE_HTML, url="https://example.com/recovered"))
    session = FakeSession(first_context, second_context)

    outcome = await fetch_via_camoufox(session, "https://example.com/recovered")

    assert outcome.url == "https://example.com/recovered"
    assert len(outcome.stage_failures) == 1
    assert outcome.stage_failures[0].startswith("error: ")
    assert session.restart_calls == 1
    assert session.new_context_calls == 2


async def test_fetch_via_camoufox_restarts_session_on_browser_disconnected_error() -> None:
    session = FakeSession(
        BrowserDisconnectedError("browser disconnected"),
        FakeContext(FakePage(html=ARTICLE_HTML, url="https://example.com/recovered")),
    )

    outcome = await fetch_via_camoufox(session, "https://example.com/recovered")

    assert outcome.stage_failures == ("error: browser disconnected",)
    assert session.restart_calls == 1


async def test_fetch_via_camoufox_propagates_browser_launch_error_without_retry() -> None:
    session = FakeSession(ensure_started_error=BrowserLaunchError("camoufox launch failed"))

    with pytest.raises(BrowserLaunchError, match="camoufox launch failed"):
        await fetch_via_camoufox(session, "https://example.com/guide")

    assert session.ensure_started_calls == 1


@pytest.mark.parametrize("title", ["Empty article", ""])
async def test_fetch_returns_metadata_without_retry_when_the_body_is_empty(title: str) -> None:
    url = "https://example.com/empty"
    html = f"<html><head><title>{title}</title></head><body></body></html>"
    context = FakeContext(FakePage(html=html, url=url))
    session = FakeSession(context)

    outcome = await fetch_via_camoufox(session, "https://example.com/start")

    heading = f"# {title}\n\n" if title else ""
    assert outcome.body == f"{heading}- URL: {url}"
    assert outcome.url == url
    assert outcome.stage_failures == ()
    assert session.new_context_calls == 1
    assert context.close_calls == 1


async def test_fetch_extraction_error_still_fails_without_retry() -> None:
    session = FakeSession(FakeContext(FakePage()))
    extractor = Mock(side_effect=ValueError("invalid document"))

    with pytest.raises(BackendFailedError) as failure:
        await fetch_via_camoufox(session, "https://example.com/invalid", extractor=extractor)

    assert failure.value.stage_failures == ("error: invalid document",)
    assert session.new_context_calls == 1


@pytest.mark.parametrize(
    ("final_url", "expected_checks"),
    [("https://example.com/start", 1), ("https://example.com/redirect", 2)],
)
async def test_stage_reuses_the_default_check_only_at_the_same_url(
    monkeypatch: pytest.MonkeyPatch, final_url: str, expected_checks: int
) -> None:
    checker = Mock(wraps=render.is_fetch_challenge)
    monkeypatch.setattr(render, "is_fetch_challenge", checker)
    first = ("https://example.com/start", "<p>&#65;</p>")
    latest = (final_url, first[1].encode().decode())
    read = AsyncMock(side_effect=[first, latest])

    result = await render._wait_for_stage(AsyncMock(), "load", 5, checker, read)

    assert checker.call_count == expected_checks
    assert result.snapshot is latest


async def test_stage_detects_a_challenge_when_an_encoded_attribute_changes() -> None:
    url = "https://example.com/start"
    first = (url, '<form id="cap&#115;cha-form"></form>')
    latest = (url, '<form id="cap&#116;cha-form"></form>')
    read = AsyncMock(side_effect=[first, latest])

    with pytest.raises(render.PageChallenge, match="captcha"):
        await render._wait_for_stage(AsyncMock(), "load", 5, render.is_fetch_challenge, read)

    assert read.await_count == 2


async def test_stage_calls_custom_checker_again_for_identical_snapshots() -> None:
    checker = Mock(side_effect=[False, True])
    read = AsyncMock(return_value=("https://example.com/start", ARTICLE_HTML))

    with pytest.raises(render.PageChallenge, match="captcha"):
        await render._wait_for_stage(AsyncMock(), "load", 5, checker, read)


async def test_stage_does_not_reuse_an_interstitial_as_a_clear_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(render, "is_akamai_challenge", Mock(side_effect=[True, False]))
    read = AsyncMock(return_value=("https://example.com/start", CHALLENGE_HTML))

    with pytest.raises(render.PageChallenge, match="captcha"):
        await render._wait_for_stage(AsyncMock(), "load", 5, render.is_fetch_challenge, read)


async def test_stage_rechecks_akamai_and_rejects_an_identical_snapshot_after_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = ("https://example.com/start", ARTICLE_HTML)
    read = AsyncMock(side_effect=[first, (*first,)])
    clock = Mock(wraps=time)
    monkeypatch.setattr(render, "time", clock)

    def check_akamai(html: str) -> bool:
        if read.await_count == 2:
            clock.monotonic.return_value = float("inf")
        return False

    monkeypatch.setattr(render, "is_akamai_challenge", check_akamai)
    result = await render._wait_for_stage(AsyncMock(), "load", 5, render.is_fetch_challenge, read)

    assert read.await_count == 2
    assert result.snapshot is first


async def test_fetch_via_camoufox_aborts_load_wait_promptly_on_challenge_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(render, "CHALLENGE_POLL_INTERVAL_SEC", 0.02)
    wait_cancelled = False

    async def slow_load_wait(_page: FakePage, _state: str, _timeout: float | None) -> None:
        nonlocal wait_cancelled
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            wait_cancelled = True
            raise

    def delayed_challenge_content(page: FakePage) -> str:
        if page.content_calls >= 3:
            return CHALLENGE_HTML
        return "<html><body>Loading...</body></html>"

    first_page = FakePage(
        wait_for_load_state_impl=slow_load_wait,
        content_impl=delayed_challenge_content,
    )
    second_page = FakePage(html=ARTICLE_HTML, url="https://example.com/after-challenge")
    session = FakeSession(FakeContext(first_page), FakeContext(second_page))

    started_at = time.monotonic()
    outcome = await fetch_via_camoufox(session, "https://example.com/after-challenge")
    elapsed_sec = time.monotonic() - started_at

    assert wait_cancelled is True
    assert [call["state"] for call in first_page.wait_calls] == ["load"]
    assert elapsed_sec < 1.0
    assert outcome.stage_failures == ("captcha",)
    assert outcome.url == "https://example.com/after-challenge"


async def test_fetch_via_camoufox_aborts_networkidle_wait_promptly_on_challenge_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(render, "CHALLENGE_POLL_INTERVAL_SEC", 0.02)
    networkidle_cancelled = False
    in_networkidle = False

    async def stage_wait(_page: FakePage, state: str, _timeout: float | None) -> None:
        nonlocal networkidle_cancelled, in_networkidle
        if state == "load":
            return
        in_networkidle = True
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            networkidle_cancelled = True
            raise

    def content_turns_into_challenge(page: FakePage) -> str:
        if in_networkidle and page.content_calls >= 4:
            return CHALLENGE_HTML
        return "<html><body>Hydrating...</body></html>"

    first_page = FakePage(
        wait_for_load_state_impl=stage_wait,
        content_impl=content_turns_into_challenge,
    )
    second_page = FakePage(html=ARTICLE_HTML, url="https://example.com/ok")
    session = FakeSession(FakeContext(first_page), FakeContext(second_page))

    started_at = time.monotonic()
    outcome = await fetch_via_camoufox(session, "https://example.com/ok")
    elapsed_sec = time.monotonic() - started_at

    assert networkidle_cancelled is True
    assert [call["state"] for call in first_page.wait_calls] == ["load", "networkidle"]
    assert elapsed_sec < 1.0
    assert outcome.stage_failures == ("captcha",)
    assert outcome.url == "https://example.com/ok"


async def test_slow_read_does_not_delay_the_next_quarter_second_poll() -> None:
    assert render.CHALLENGE_POLL_INTERVAL_SEC == 0.25
    starts: list[float] = []

    async def wait_for_load(*_args: Any) -> None:
        await asyncio.Event().wait()

    async def slow_content(_page: FakePage) -> str:
        starts.append(time.monotonic())
        if len(starts) == 1:
            await asyncio.Event().wait()
        return CHALLENGE_HTML

    page = FakePage(wait_for_load_state_impl=wait_for_load, content_impl=slow_content)
    session = FakeSession(FakeContext(page), FakeContext(FakePage()))
    async with asyncio.timeout(2):
        outcome = await fetch_via_camoufox(session, "https://example.com/slow")

    assert outcome.stage_failures == ("captcha",)
    assert starts[1] - starts[0] == pytest.approx(0.25, abs=0.08)


async def test_stage_deadlines_exclude_late_html_and_prevent_additional_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(render, "PAGE_LOAD_WAIT_SEC", 0.03)
    monkeypatch.setattr(render, "NETWORKIDLE_WAIT_SEC", 0.03)

    async def wait_for_state(*_args: Any) -> None:
        await asyncio.Event().wait()

    async def late_html(_page: FakePage) -> str:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return ARTICLE_HTML
        raise AssertionError("Unexpected event")

    pages = [
        FakePage(wait_for_load_state_impl=wait_for_state, content_impl=late_html) for _ in range(2)
    ]
    session = FakeSession(*(FakeContext(page) for page in pages))
    extractor = Mock(return_value=("Late title", "Late body"))

    async with asyncio.timeout(1):
        with pytest.raises(BackendFailedError) as failure:
            await fetch_via_camoufox(session, "https://example.com/late", extractor=extractor)

    assert failure.value.stage_failures == ("timeout", "timeout")
    assert [page.content_calls for page in pages] == [2, 2]
    extractor.assert_not_called()


async def test_fetch_via_camoufox_proceeds_when_load_and_networkidle_time_out() -> None:
    async def timeout_wait(_page: FakePage, _state: str, _timeout: float | None) -> None:
        raise PlaywrightTimeoutError("stage timed out")

    page = FakePage(
        html=ARTICLE_HTML, url="https://example.com/steady", wait_for_load_state_impl=timeout_wait
    )
    session = FakeSession(FakeContext(page))

    outcome = await fetch_via_camoufox(session, "https://example.com/steady")

    assert outcome.url == "https://example.com/steady"
    assert [call["state"] for call in page.wait_calls] == ["load", "networkidle"]
    assert "Example Field Guide" in outcome.body


async def test_fetch_via_camoufox_stops_before_first_attempt_when_deadline_expired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(signals_module, "_monotonic_clock", lambda: 100.0)
    session = FakeSession(FakeContext(FakePage(html=ARTICLE_HTML)))
    token = current_deadline.set(100.0)
    try:
        with pytest.raises(DeadlineExceededError):
            await fetch_via_camoufox(session, "https://example.com/expired")
    finally:
        current_deadline.reset(token)

    assert session.ensure_started_calls == 0
    assert session.new_context_calls == 0


async def test_fetch_via_camoufox_does_not_create_retry_context_after_deadline_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 10.0
    monkeypatch.setattr(signals_module, "_monotonic_clock", lambda: now)

    def challenge_and_advance_clock(_page: FakePage) -> str:
        nonlocal now
        now = 25.0
        return CHALLENGE_HTML

    first_context = FakeContext(FakePage(content_impl=challenge_and_advance_clock))
    second_context = FakeContext(FakePage(html=ARTICLE_HTML))
    session = FakeSession(first_context, second_context)

    token = current_deadline.set(20.0)
    try:
        with pytest.raises(DeadlineExceededError):
            await fetch_via_camoufox(session, "https://example.com/retry-expired")
    finally:
        current_deadline.reset(token)

    assert session.ensure_started_calls == 1
    assert session.new_context_calls == 1
    assert first_context.close_calls == 1
    assert second_context.close_calls == 0
