import asyncio
import json
import signal
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import AsyncMock

import httpx
import pytest
from playwright.async_api import StorageStateCookie

from stealthweb import cli
from stealthweb.browser.camoufox import CamoufoxError
from stealthweb.browser.session import BrowserLaunchError
from stealthweb.engines.common import SearchResult
from stealthweb.fetch.types import FetchFailedError, FetchFallback, FetchResponse
from stealthweb.search import SearchFailedError, SearchFailure, SearchResponse
from stealthweb.usage import FULL_USAGE, SEARCH_USAGE


@contextmanager
def _captured_output() -> Generator[tuple[StringIO, StringIO], None, None]:
    stdout, stderr = StringIO(), StringIO()
    original_stdout, original_stderr = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = stdout, stderr
    try:
        yield stdout, stderr
    finally:
        sys.stdout, sys.stderr = original_stdout, original_stderr


@contextmanager
def _captured_cp932_streams() -> Generator[
    tuple[TextIOWrapper, BytesIO, TextIOWrapper, BytesIO], None, None
]:
    stdout_buffer, stderr_buffer = BytesIO(), BytesIO()
    stdout = TextIOWrapper(stdout_buffer, encoding="cp932", newline="\n")
    stderr = TextIOWrapper(stderr_buffer, encoding="cp932", newline="\n")
    original_stdout, original_stderr = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = stdout, stderr
    try:
        yield stdout, stdout_buffer, stderr, stderr_buffer
    finally:
        stdout.flush()
        stderr.flush()
        sys.stdout, sys.stderr = original_stdout, original_stderr


class _FakeSession:
    instances: ClassVar[list["_FakeSession"]] = []
    closed: ClassVar[list["_FakeSession"]] = []
    warnings_on_close: ClassVar[list[str]] = []
    on_close: ClassVar[Any] = None

    def __init__(self, *args: object, **kwargs: object) -> None:
        _FakeSession.instances.append(self)

    @property
    def is_closed(self) -> bool:
        return self in _FakeSession.closed

    async def close(self) -> list[str]:
        on_close = _FakeSession.on_close
        if on_close is not None:
            await on_close()
        _FakeSession.closed.append(self)
        return list(_FakeSession.warnings_on_close)


@pytest.fixture
def fake_sessions(monkeypatch: pytest.MonkeyPatch) -> Generator[list[_FakeSession], None, None]:
    monkeypatch.setattr(_FakeSession, "instances", [])
    monkeypatch.setattr(_FakeSession, "closed", [])
    monkeypatch.setattr(_FakeSession, "warnings_on_close", [])
    monkeypatch.setattr(_FakeSession, "on_close", None)
    monkeypatch.setattr("stealthweb.browser.session.SharedBrowserSession", _FakeSession)
    yield _FakeSession.instances


def _stub_execute_search(monkeypatch: pytest.MonkeyPatch, outcome: Any) -> list[str]:
    calls: list[str] = []

    async def fake_execute_search(
        session: Any,
        query: str,
        *,
        lang: str | None = None,
    ) -> Any:
        calls.append(f"{query}|{lang}")
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr("stealthweb.search.execute_search", fake_execute_search)
    return calls


def _stub_execute_fetch(monkeypatch: pytest.MonkeyPatch, outcome: Any) -> list[str]:
    calls: list[str] = []

    async def fake_execute_fetch(
        url: str,
        *,
        session: Any = None,
        no_adapters: bool = False,
        html: bool = False,
        cookies: list[StorageStateCookie] | None = None,
    ) -> Any:
        calls.append(url)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr("stealthweb.fetch.runner.execute_fetch", fake_execute_fetch)
    return calls


def _search_response() -> SearchResponse:
    return SearchResponse(
        query="query",
        engines=["google", "duckduckgo"],
        took_ms=12,
        results=[
            SearchResult(
                rank=1,
                title="Title",
                url="https://example.com",
                snippet="Snippet",
                engines=("google", "duckduckgo"),
            )
        ],
        errors=[
            SearchFailure(engine="startpage", reason="captcha"),
            SearchFailure(engine="bing", reason="timeout"),
            SearchFailure(engine="brave", reason="no results"),
        ],
    )


def _fetch_response(body: str = "# Title\n\n- URL: https://example.com\n\nBody") -> FetchResponse:
    return FetchResponse(
        url="https://example.com",
        backend="camoufox",
        title="Title",
        body=body,
        took_ms=20,
        fallbacks=[FetchFallback(backend="rss", error="http 403")],
    )


def test_help_prints_full_usage_to_stdout() -> None:
    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["--help"])

    assert exit_code == 0
    assert stdout.getvalue() == f"{FULL_USAGE}\n"
    assert stderr.getvalue() == ""


def test_help_does_not_import_command_modules() -> None:
    script = """
import sys
from stealthweb.cli import main

exit_code = main(["--help"])
for name in ("browse", "browse_skill", "browser", "display", "fetch", "mcp_server", "search", "serve", "setup", "x11vnc"):
    if f"stealthweb.{name}" in sys.modules:
        sys.exit(f"Unexpected import: stealthweb.{name}")
sys.exit(exit_code)
"""
    completed = subprocess.run(
        [sys.executable, "-c", script], check=False, capture_output=True, text=True
    )
    assert completed.returncode == 0, completed.stderr


def test_no_arguments_prints_full_usage_to_stderr() -> None:
    with _captured_output() as (stdout, stderr):
        exit_code = cli.main([])

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == f"{FULL_USAGE}\n"


@pytest.mark.parametrize("flags", [["--unknown"], ["--engine", "google"]])
def test_unknown_flag_prints_subcommand_usage_to_stderr(flags: list[str]) -> None:
    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["search", "query", *flags])

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == f"{SEARCH_USAGE}\n"


def test_search_prints_markdown_and_passes_options(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    calls = _stub_execute_search(monkeypatch, _search_response())

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["search", "query", "--lang", "JA"])

    assert exit_code == 0
    assert stdout.getvalue() == (
        "# query (google, duckduckgo)\n\n1. [Title](https://example.com)\n   Snippet\n"
    )
    assert calls == ["query|JA"]
    assert stderr.getvalue() == ""
    assert [session.is_closed for session in fake_sessions] == [True]


def test_search_prints_single_line_json(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    _stub_execute_search(monkeypatch, _search_response())

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["search", "query", "--json"])

    assert exit_code == 0
    assert json.loads(stdout.getvalue()) == {
        "query": "query",
        "engines": ["google", "duckduckgo"],
        "tookMs": 12,
        "results": [
            {
                "rank": 1,
                "title": "Title",
                "url": "https://example.com",
                "display_url": "example.com",
                "type": "organic",
                "snippet": "Snippet",
                "engines": ["google", "duckduckgo"],
            }
        ],
        "errors": [
            {"engine": "startpage", "reason": "captcha"},
            {"engine": "bing", "reason": "timeout"},
            {"engine": "brave", "reason": "no results"},
        ],
    }
    assert stdout.getvalue().endswith("\n")
    assert stdout.getvalue().count("\n") == 1
    assert stderr.getvalue() == ""


def test_search_failure_prints_one_line_to_stderr(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    failure = SearchFailedError(
        [
            SearchFailure(engine="google", reason="captcha"),
            SearchFailure(engine="startpage", reason="timeout"),
            SearchFailure(engine="duckduckgo", reason="no results"),
            SearchFailure(engine="bing", reason="error: connection closed"),
            SearchFailure(engine="brave", reason="captcha"),
        ]
    )
    _stub_execute_search(monkeypatch, failure)

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["search", "query"])

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == (
        "Search failed: google: captcha; startpage: timeout; duckduckgo: no results; "
        "bing: error: connection closed; brave: captcha\n"
    )
    assert [session.is_closed for session in fake_sessions] == [True]


def test_search_launch_failure_prints_one_line_to_stderr(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    _stub_execute_search(monkeypatch, BrowserLaunchError("Timed out\nwhile launching\nthe browser"))

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["search", "query"])

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "Timed out while launching the browser\n"


def test_search_unexpected_error_prints_error_line(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    _stub_execute_search(monkeypatch, RuntimeError("boom\nboom"))

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["search", "query"])

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "error: boom boom\n"
    assert [session.is_closed for session in fake_sessions] == [True]


def test_close_warning_goes_to_stderr_without_changing_exit_code(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    _stub_execute_search(monkeypatch, _search_response())
    monkeypatch.setattr(_FakeSession, "warnings_on_close", ["could not close browser connection"])

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["search", "query"])

    assert exit_code == 0
    assert stdout.getvalue().startswith("# query (google, duckduckgo)\n")
    assert stderr.getvalue() == "Warning: could not close browser connection\n"


def _signal_cases() -> list[pytest.ParameterSet]:
    cases = [(signal.SIGINT, 130), (signal.SIGTERM, 143)]
    if hasattr(signal, "SIGHUP"):
        cases.append((signal.SIGHUP, 129))
    return [
        pytest.param(signum, expected, id=signal.Signals(signum).name) for signum, expected in cases
    ]


@pytest.mark.parametrize(("signum", "expected_exit_code"), _signal_cases())
def test_search_signal_closes_connection_and_exits_with_signal_code(
    monkeypatch: pytest.MonkeyPatch,
    fake_sessions: list[_FakeSession],
    signum: int,
    expected_exit_code: int,
) -> None:
    async def interrupted_execute_search(
        session: Any,
        query: str,
        *,
        lang: str | None = None,
    ) -> Any:
        loop = asyncio.get_running_loop()
        loop.call_later(0.05, signal.raise_signal, signum)
        await asyncio.sleep(5)

    monkeypatch.setattr("stealthweb.search.execute_search", interrupted_execute_search)

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["search", "query"])

    assert exit_code == expected_exit_code
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == ""
    assert [session.is_closed for session in fake_sessions] == [True]


@pytest.mark.parametrize(("signum", "expected_exit_code"), _signal_cases())
def test_search_signal_during_final_close_still_closes_connection(
    monkeypatch: pytest.MonkeyPatch,
    fake_sessions: list[_FakeSession],
    signum: int,
    expected_exit_code: int,
) -> None:
    async def signal_then_finish_close() -> None:
        signal.raise_signal(signum)
        await asyncio.sleep(0.05)

    monkeypatch.setattr(_FakeSession, "on_close", signal_then_finish_close)
    _stub_execute_search(monkeypatch, _search_response())

    with _captured_output() as (stdout, _stderr):
        exit_code = cli.main(["search", "query"])

    assert exit_code == expected_exit_code
    assert stdout.getvalue() == ""
    assert [session.is_closed for session in fake_sessions] == [True]


def test_fetch_prints_markdown_with_single_trailing_newline(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    calls = _stub_execute_fetch(monkeypatch, _fetch_response(body="# Title\n\nBody"))

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["fetch", "https://example.com/"])

    assert exit_code == 0
    assert stdout.getvalue() == "# Title\n\nBody\n"
    assert calls == ["https://example.com/"]
    assert stderr.getvalue() == ""
    assert [session.is_closed for session in fake_sessions] == [True]


@pytest.mark.parametrize("args", [[], ["--json"]])
def test_fetch_html_preserves_rendered_body(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession], args: list[str]
) -> None:
    from stealthweb.fetch.types import BackendOutcome

    url = "https://example.com/"
    html = "<html>\n# Not a title\n</html>"
    browser = AsyncMock(return_value=BackendOutcome(body=html, url=url))
    monkeypatch.setattr("stealthweb.fetch.camoufox_backend.fetch_via_camoufox", browser)
    with _captured_output() as (stdout, stderr):
        assert cli.main(["fetch", url, "--format", "html", *args]) == 0
    browser.assert_awaited_once_with(fake_sessions[0], url, cookies=[], html=True)
    assert stderr.getvalue() == ""
    if args:
        payload = json.loads(stdout.getvalue())
        assert payload["body"] == html
        assert "title" not in payload
    else:
        assert stdout.getvalue() == html + "\n"


def test_fetch_prints_json(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    _stub_execute_fetch(monkeypatch, _fetch_response())

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["fetch", "https://example.com/", "--json"])

    assert exit_code == 0
    assert json.loads(stdout.getvalue()) == {
        "url": "https://example.com",
        "backend": "camoufox+trafilatura",
        "title": "Title",
        "body": "# Title\n\n- URL: https://example.com\n\nBody",
        "tookMs": 20,
        "fallbacks": [{"backend": "RSS", "error": "http 403"}],
    }
    assert stdout.getvalue().count("\n") == 1
    assert stderr.getvalue() == ""


@pytest.mark.parametrize(
    "site, status, args",
    [("GitHub", 403, []), ("GitHub", 429, ["--json"]), ("GitLab", 429, ["--json"])],
)
def test_rate_limit_hint_preserves_browser_result(
    monkeypatch: pytest.MonkeyPatch,
    fake_sessions: list[_FakeSession],
    site: str,
    status: int,
    args: list[str],
) -> None:
    from stealthweb.fetch.types import BackendOutcome

    backend = site.lower()
    url = f"https://{backend}.com/octocat/hello"
    body = "# Browser result\n\nFull text"
    monkeypatch.setattr(
        f"stealthweb.fetch.{backend}._resolve_{backend}_token", AsyncMock(return_value=None)
    )
    if site == "GitLab":
        headers = {"RateLimit-Name": "throttle_unauthenticated_api", "RateLimit-Remaining": "0"}
        login = "glab auth login --hostname gitlab.com"
    else:
        headers = {"X-RateLimit-Remaining": "0"}
        login = "gh auth login"
    api = AsyncMock(return_value=httpx.Response(status, headers=headers))
    monkeypatch.setattr(httpx.AsyncClient, "request", api)
    browser = AsyncMock(return_value=BackendOutcome(body=body, url=url))
    monkeypatch.setattr("stealthweb.fetch.camoufox_backend.fetch_via_camoufox", browser)

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["fetch", url, *args])

    assert exit_code == 0
    api.assert_awaited_once()
    browser.assert_awaited_once_with(fake_sessions[0], url, cookies=[])
    warning = stderr.getvalue()
    assert warning.startswith(f"Warning: http {status}: {site} API rate limit")
    assert warning.count(login) == 1
    assert "higher limit" in warning
    if args:
        payload = json.loads(stdout.getvalue())
        assert payload["body"] == body
        assert payload["backend"] == "camoufox+trafilatura"
        assert payload["fallbacks"] == [
            {"backend": site, "error": warning.removeprefix("Warning: ").strip()}
        ]
    else:
        assert stdout.getvalue() == body + "\n"


def test_fetch_invalid_url_prints_one_line_to_stderr(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    from stealthweb.fetch.types import InvalidFetchUrlError

    _stub_execute_fetch(monkeypatch, InvalidFetchUrlError("expected an absolute http or https URL"))

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["fetch", "ftp://example.com/"])

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "expected an absolute http or https URL\n"


def test_fetch_failure_prints_fetch_failed_line(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    _stub_execute_fetch(
        monkeypatch,
        FetchFailedError(
            [
                FetchFallback(backend="rss", error="http 403"),
                FetchFallback(backend="camoufox", error="captcha"),
            ]
        ),
    )

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["fetch", "https://example.com/"])

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "Fetch failed: rss: http 403; camoufox: captcha\n"


@pytest.mark.parametrize(("signum", "expected_exit_code"), _signal_cases())
def test_fetch_signal_closes_connection_and_exits_with_signal_code(
    monkeypatch: pytest.MonkeyPatch,
    fake_sessions: list[_FakeSession],
    signum: int,
    expected_exit_code: int,
) -> None:
    async def interrupted_execute_fetch(
        url: str,
        *,
        session: Any = None,
        no_adapters: bool = False,
        html: bool = False,
        cookies: list[StorageStateCookie] | None = None,
    ) -> Any:
        loop = asyncio.get_running_loop()
        loop.call_later(0.05, signal.raise_signal, signum)
        await asyncio.sleep(5)

    monkeypatch.setattr("stealthweb.fetch.runner.execute_fetch", interrupted_execute_fetch)

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["fetch", "https://example.com/"])

    assert exit_code == expected_exit_code
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == ""
    assert [session.is_closed for session in fake_sessions] == [True]


@pytest.mark.parametrize(("signum", "expected_exit_code"), _signal_cases())
def test_fetch_signal_during_final_close_still_closes_connection(
    monkeypatch: pytest.MonkeyPatch,
    fake_sessions: list[_FakeSession],
    signum: int,
    expected_exit_code: int,
) -> None:
    async def signal_then_finish_close() -> None:
        signal.raise_signal(signum)
        await asyncio.sleep(0.05)

    monkeypatch.setattr(_FakeSession, "on_close", signal_then_finish_close)
    _stub_execute_fetch(monkeypatch, _fetch_response())

    with _captured_output() as (stdout, _stderr):
        exit_code = cli.main(["fetch", "https://example.com/"])

    assert exit_code == expected_exit_code
    assert stdout.getvalue() == ""
    assert [session.is_closed for session in fake_sessions] == [True]


def test_display_delegates_to_run_display(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_run_display(action: str) -> int:
        calls.append(action)
        return 0

    monkeypatch.setattr("stealthweb.display.run_display", fake_run_display)

    assert cli.main(["display", "hide"]) == 0
    assert calls == ["hide"]


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_server_delegates_to_dispatch_serve(monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    calls: list[Any] = []

    def fake_dispatch_serve(command: Any) -> int:
        calls.append(command)
        return 7

    monkeypatch.setattr("stealthweb.serve.commands.dispatch_serve", fake_dispatch_serve)

    assert cli.main(["server", action, "--port", "9380"]) == 7
    assert calls[0].action == action
    assert calls[0].port == 9380


def test_skill_writes_the_cli_bundle_without_output(tmp_path: Path) -> None:
    parent = tmp_path / "new" / "my skills"
    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["skill", str(parent)])

    assert exit_code == 0
    assert stdout.getvalue() == stderr.getvalue() == ""
    skill = parent / "stealthweb-browse"
    assert "stealthweb browse open" in (skill / "SKILL.md").read_text(encoding="utf-8")
    references = list((skill / "references").glob("*.md"))
    assert len(references) == 9
    for path in references:
        assert "stealthweb browse " in path.read_text(encoding="utf-8"), path


@pytest.mark.parametrize("existing", ["file", "directory"])
def test_skill_does_not_overwrite_an_existing_destination(tmp_path: Path, existing: str) -> None:
    destination = tmp_path / "stealthweb-browse"
    if existing == "directory":
        destination.mkdir()
        original = destination / "SKILL.md"
    else:
        original = destination
    original.write_text("original", encoding="utf-8")

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["skill", str(tmp_path)])

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert len(stderr.getvalue().splitlines()) == 1
    assert "stealthweb-browse" in stderr.getvalue()
    assert original.read_text(encoding="utf-8") == "original"
    if existing == "directory":
        assert list(destination.iterdir()) == [original]


def test_skill_reports_source_error_before_creating_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_render(target: str) -> None:
        raise ValueError("SKILL.md:\ninvalid frontmatter")

    monkeypatch.setattr("stealthweb.browse_skill.render_skill", fail_render)
    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["skill", str(tmp_path)])

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "error: SKILL.md: invalid frontmatter\n"
    assert not list(tmp_path.iterdir())


def test_mcp_delegates_to_run_mcp_server(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def fake_run_mcp_server() -> int:
        calls.append("mcp")
        return 129

    monkeypatch.setattr("stealthweb.mcp_server.run_mcp_server", fake_run_mcp_server)

    assert cli.main(["mcp"]) == 129
    assert calls == ["mcp"]


def test_keyboard_interrupt_exits_130(monkeypatch: pytest.MonkeyPatch) -> None:
    def raising_dispatch(command: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_dispatch", raising_dispatch)

    assert cli.main(["mcp"]) == 130


def test_search_json_reconfigures_cp932_stdout_to_utf8(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    unicode_response = SearchResponse(
        query="weather tokyo",
        engines=["bing"],
        took_ms=15,
        results=[
            SearchResult(
                rank=1,
                title="Tokyo · Café 🚀",
                url="https://example.com",
                snippet="Temp 20°C · émoji 🚀",
                engines=("bing",),
            )
        ],
        errors=[],
    )
    _stub_execute_search(monkeypatch, unicode_response)

    with _captured_cp932_streams() as (stdout, stdout_buffer, stderr, stderr_buffer):
        exit_code = cli.main(["search", "weather tokyo", "--json"])
        assert stdout.encoding.lower() == "utf-8"
        assert stderr.encoding.lower() == "utf-8"
        assert stderr.errors == "backslashreplace"

    assert exit_code == 0
    assert json.loads(stdout_buffer.getvalue().decode("utf-8")) == {
        "query": "weather tokyo",
        "engines": ["bing"],
        "tookMs": 15,
        "results": [
            {
                "rank": 1,
                "title": "Tokyo · Café 🚀",
                "url": "https://example.com",
                "display_url": "example.com",
                "type": "organic",
                "snippet": "Temp 20°C · émoji 🚀",
                "engines": ["bing"],
            }
        ],
    }
    assert stderr_buffer.getvalue() == b""


def test_fetch_reconfigures_cp932_stdout_to_utf8(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    _stub_execute_fetch(monkeypatch, _fetch_response(body="# Café\n\nWeather · 🚀"))

    with _captured_cp932_streams() as (_stdout, stdout_buffer, _stderr, stderr_buffer):
        exit_code = cli.main(["fetch", "https://example.com/"])

    assert exit_code == 0
    assert stdout_buffer.getvalue().decode("utf-8") == "# Café\n\nWeather · 🚀\n"
    assert stderr_buffer.getvalue() == b""


def test_stderr_reconfigures_cp932_to_utf8_with_backslashreplace(
    monkeypatch: pytest.MonkeyPatch, fake_sessions: list[_FakeSession]
) -> None:
    _stub_execute_fetch(
        monkeypatch,
        FetchFailedError([FetchFallback(backend="camoufox", error="café · 🚀 \ud800")]),
    )

    with _captured_cp932_streams() as (_stdout, stdout_buffer, _stderr, stderr_buffer):
        exit_code = cli.main(["fetch", "https://example.com/"])

    assert exit_code == 1
    assert stdout_buffer.getvalue() == b""
    assert stderr_buffer.getvalue().decode("utf-8") == "Fetch failed: camoufox: café · 🚀 \\ud800\n"


def test_main_reconfigures_stdio_before_dispatching_subcommand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_streams: list[tuple[str, str, str | None]] = []

    async def fake_run_mcp_server() -> int:
        observed_streams.append(
            (sys.stdout.encoding.lower(), sys.stderr.encoding.lower(), sys.stderr.errors)
        )
        return 0

    monkeypatch.setattr("stealthweb.mcp_server.run_mcp_server", fake_run_mcp_server)

    with _captured_cp932_streams():
        exit_code = cli.main(["mcp"])

    assert exit_code == 0
    assert observed_streams == [("utf-8", "utf-8", "backslashreplace")]


def test_setup_prints_ready_line_to_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "stealthweb.setup.prepare_camoufox_launch", lambda: "/cache/camoucat/camoucat-bin"
    )
    monkeypatch.setattr("stealthweb.setup._missing_shared_libraries", lambda _path: [])

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["setup"])

    assert exit_code == 0
    assert stdout.getvalue() == "Camoucat is ready at /cache/camoucat/camoucat-bin\n"
    assert stderr.getvalue() == ""


def test_setup_failure_prints_one_line_to_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_prepare() -> str:
        raise CamoufoxError("Failed to install Camoucat 159.0.\nsecond line")

    monkeypatch.setattr("stealthweb.setup.prepare_camoufox_launch", failing_prepare)

    with _captured_output() as (stdout, stderr):
        exit_code = cli.main(["setup"])

    assert exit_code == 1
    assert stdout.getvalue() == ""
    assert stderr.getvalue() == "Failed to install Camoucat 159.0. second line\n"
