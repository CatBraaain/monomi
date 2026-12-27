import json
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error as PlaywrightError

from monomi import cli
from monomi.fetch.cookies import load_cookies

_URL = "https://News.Example.com:8443/article"
_COOKIE = {
    "name": "session",
    "value": "private-token",
    "domain": ".example.com",
    "path": "/article",
    "expires": 4102444800,
    "secure": True,
    "httpOnly": True,
    "sameSite": "Strict",
}


def test_storage_state_only_loads_applicable_cookies_without_widening_scope(tmp_path: Path) -> None:
    host_cookie = {**_COOKIE, "domain": "news.example.com", "expires": -1}
    unrelated = [
        {**_COOKIE, "domain": domain}
        for domain in ("example.com", ".ample.com", "ads.example.com", ".elsewhere.org")
    ]
    state = {
        "cookies": [
            _COOKIE,
            host_cookie,
            *unrelated,
            {**_COOKIE, "expires": 1},
            {**_COOKIE, "partitionKey": "https://elsewhere.org"},
        ],
        "origins": [{"origin": _URL, "localStorage": [{"name": "id", "value": "unused"}]}],
    }
    path = tmp_path / "cookies.txt"
    path.write_text(json.dumps(state), encoding="utf-8")

    assert load_cookies(str(path), _URL) == [_COOKIE, host_cookie]
    assert load_cookies(str(path), "https://notexample.com/") == []


def test_netscape_preserves_host_only_and_domain_cookies_and_session_expiry(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        "# Netscape HTTP Cookie File\n\n"
        "#HttpOnly_.example.com\tTRUE\t/article\tTRUE\t4102444800\tsession\tprivate-token\n"
        "news.example.com\tFALSE\t/\tFALSE\t0\tlocal\t\n"
        "example.com\tFALSE\t/\tFALSE\t0\tparent\tignored\n"
        "other.org\tFALSE\t/\tTRUE\t0\tother\tignored\n",
        encoding="utf-8",
    )
    domain_cookie = {key: value for key, value in _COOKIE.items() if key != "sameSite"}
    host_cookie = {
        "name": "local",
        "value": "",
        "domain": "news.example.com",
        "path": "/",
        "secure": False,
        "httpOnly": False,
        "expires": -1,
    }
    assert load_cookies(str(path), _URL) == [domain_cookie, host_cookie]
    assert load_cookies(str(path), "https://example.com/")[0] == domain_cookie


@pytest.mark.parametrize("host", ["127.0.0.1", "[::1]"])
def test_ip_cookies_require_an_exact_host_match(tmp_path: Path, host: str) -> None:
    path = tmp_path / "state"
    cookie = {**_COOKIE, "domain": host}
    state = {"cookies": [cookie, {**_COOKIE, "domain": ".0.1"}]}
    path.write_text(json.dumps(state), encoding="utf-8")
    assert load_cookies(str(path), f"http://{host}:8080/") == [cookie]


@pytest.fixture
def browser(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    session = AsyncMock()
    monkeypatch.setattr("monomi.browser.session.SharedBrowserSession", lambda: session)
    monkeypatch.setattr("monomi.fetch.runner.route_url", lambda url: pytest.fail("used adapters"))
    session.close.return_value = []
    return session


@pytest.mark.parametrize(
    "content",
    [
        None,
        b"\xffprivate-token",
        b"",
        b"{private-token",
        b'{"cookies": {}}',
        b'{"cookies": [null]}',
        b'{"cookies": [{"value": "private-token"}]}',
        b"# Netscape HTTP Cookie File\nmissing\tfields\tprivate-token",
        b"example.com\tFALSE\t/\tTRUE\tprivate-token\tkey\tvalue",
        b"example.com\tBAD\t/\tTRUE\t0\tkey\tprivate-token",
        *[
            json.dumps({"cookies": [_COOKIE, {**_COOKIE, key: value}]}).encode()
            for key, value in {
                "path": "relative",
                "domain": "",
                "expires": True,
                "secure": "false",
                "httpOnly": 0,
                "sameSite": "invalid",
            }.items()
        ],
    ],
)
def test_invalid_cookies_fail_before_browser_start_without_disclosing_values(
    content: bytes | None, tmp_path: Path, browser: AsyncMock, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "state"
    if content is not None:
        path.write_bytes(content)

    assert cli.main(["fetch", _URL, "--cookies", str(path)]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert len(output.err.splitlines()) == 1
    assert "--cookies" in output.err
    assert "private-token" not in output.err
    browser.ensure_started.assert_not_awaited()
    browser.new_context.assert_not_awaited()


@pytest.mark.parametrize(
    ("url", "no_adapters", "with_cookies"),
    [
        ("https://twitter.com/alice/status/123?s=20", True, False),
        (_URL, False, True),
        (_URL, True, True),
    ],
)
def test_direct_fetch_uses_input_url_and_applies_cookies_before_open_on_every_attempt(
    url: str,
    no_adapters: bool,
    with_cookies: bool,
    browser: AsyncMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = ["fetch", url]
    if no_adapters:
        args.append("--no-adapters")
    session_cookie = {**_COOKIE, "expires": int(time.time()) + 3600}
    if with_cookies:
        path = tmp_path / "state"
        path.write_text(json.dumps({"cookies": [session_cookie]}), encoding="utf-8")
        args.extend(["--cookies", str(path)])
        monkeypatch.setenv("DEBUGP", "1")
        monkeypatch.setenv("DEBUG", "pw:*")

    def check_debug_env(cookies: list[dict]) -> None:
        assert "DEBUGP" not in os.environ
        assert "DEBUG" not in os.environ

    first, second = AsyncMock(), AsyncMock()
    browser.new_context.side_effect = [first, second]
    for context in (first, second):
        context.add_cookies.side_effect = check_debug_env
        page = context.new_page.return_value
        page.on = Mock()
        page.url = "https://elsewhere.org/redirected"
        page.evaluate.side_effect = lambda js: [1000, True] if js.startswith("() => [") else 1000
        page.goto.return_value = Mock(status=200)
        page.content.return_value = (
            Path(__file__).parent / "fixtures/flow/article.html"
        ).read_text()
    first.new_page.return_value.goto.side_effect = TimeoutError()

    assert cli.main(args) == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert output.err == ""
    assert result["backend"] == "camoufox+trafilatura"
    assert result["url"] == "https://elsewhere.org/redirected"
    assert result["fallbacks"] == [{"backend": "camoufox+trafilatura", "error": "timeout"}]
    for context in (first, second):
        if with_cookies:
            context.add_cookies.assert_awaited_once_with([session_cookie])
            assert context.mock_calls[0][0] == "add_cookies"
            assert os.environ["DEBUGP"] == "1"
        else:
            context.add_cookies.assert_not_awaited()
        assert context.new_page.return_value.goto.await_args.args == (url,)
        context.close.assert_awaited_once()


def test_invalid_url_takes_precedence_over_an_unreadable_cookie_file(
    tmp_path: Path, browser: AsyncMock, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["fetch", "not-a-url", "--cookies", str(tmp_path / "missing")]) == 1
    assert capsys.readouterr().err == "expected an absolute http or https URL\n"
    browser.ensure_started.assert_not_awaited()


def test_cookie_values_are_redacted_in_unclassified_errors_and_cleanup_warnings(
    tmp_path: Path, browser: AsyncMock, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "state"
    path.write_text(json.dumps({"cookies": [_COOKIE]}), encoding="utf-8")
    context = browser.new_context.return_value
    context.new_page.side_effect = LookupError("page failed: private-token")
    context.close.side_effect = RuntimeError("context failed: private-token")
    browser.close.return_value = ["session failed: private-token"]

    assert cli.main(["fetch", _URL, "--cookies", str(path)]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "private-token" not in output.err
    assert "page failed" in output.err
    assert "context failed" in output.err
    assert "session failed" in output.err
    context.add_cookies.assert_awaited_once()

    assert cli.main(["fetch", _URL, "--no-adapters"]) == 1
    assert "session failed: private-token" in capsys.readouterr().err


@pytest.mark.parametrize("during_setup", [True, False])
def test_browser_error_does_not_expose_cookie_or_fall_back_to_adapters(
    during_setup: bool, tmp_path: Path, browser: AsyncMock, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "state"
    path.write_text("example.com\tTRUE\t/\tTRUE\t0\tsession\tprivate-token\n", encoding="utf-8")
    context = browser.new_context.return_value
    context.new_page.return_value.on = Mock()
    operation = context.add_cookies if during_setup else context.new_page.return_value.goto
    operation.side_effect = PlaywrightError("bad cookie\nprivate-token")

    assert cli.main(["fetch", _URL, "--cookies", str(path)]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert len(output.err.splitlines()) == 1
    assert output.err.startswith("Fetch failed: camoufox: error:")
    assert "private-token" not in output.err
    if during_setup:
        context.new_page.assert_not_awaited()
    else:
        assert "bad cookie" in output.err
    context.close.assert_awaited()
