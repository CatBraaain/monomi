from __future__ import annotations

import json
from typing import Any

import pytest

from stealthweb.fetch import stackoverflow as so_module
from stealthweb.fetch.router import route_url
from stealthweb.fetch.runner import execute_fetch
from stealthweb.fetch.stackexchange_sites import stackexchange_site
from stealthweb.fetch.stackoverflow import fetch_stackoverflow, parse_stackoverflow_atom
from stealthweb.fetch.types import (
    BackendFailedError,
    BackendOutcome,
    FetchFailedError,
    FetchFallback,
    HttpResponseData,
    RouteMatch,
)

SO_QUESTION_URL = "https://stackoverflow.com/questions/12345"

SAMPLE_SO_FEED_XML = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>How to parse &amp; render?</title>
    <author><name>Alice &amp; Co</name></author>
    <summary type="html">&lt;p&gt;Question body with &lt;code&gt;x = 1&lt;/code&gt;.&lt;/p&gt;</summary>
  </entry>
  <entry>
    <title>Answer by Bob</title>
    <author><name>Bob</name></author>
    <content type="html">&lt;pre&gt;&lt;code&gt;print(&quot;hi&quot;)
&lt;/code&gt;&lt;/pre&gt;</content>
  </entry>
</feed>
"""


def _json_response(payload: dict[str, Any], url: str = SO_QUESTION_URL) -> HttpResponseData:
    return HttpResponseData(status_code=200, text=json.dumps(payload), url=url, headers={})


@pytest.mark.parametrize(
    ("hostname", "site"),
    [
        ("stackoverflow.com", "stackoverflow"),
        ("meta.stackoverflow.com", "meta.stackoverflow"),
        ("ja.stackoverflow.com", "ja.stackoverflow"),
        ("pt.meta.stackoverflow.com", "pt.meta.stackoverflow"),
        ("agents.meta.stackoverflow.com", "agents.meta.stackoverflow"),
        ("superuser.com", "superuser"),
        ("meta.askubuntu.com", "meta.askubuntu"),
        ("stackapps.com", "stackapps"),
        ("mathoverflow.net", "mathoverflow.net"),
        ("meta.mathoverflow.net", "meta.mathoverflow.net"),
        ("meta.stackexchange.com", "meta"),
        ("3dprinting.stackexchange.com", "3dprinting"),
        ("unix.meta.stackexchange.com", "unix.meta"),
    ],
)
def test_stackexchange_site_returns_api_parameter(hostname: str, site: str) -> None:
    assert stackexchange_site(hostname) == site


@pytest.mark.parametrize(
    "hostname",
    [
        "stackexchange.com",
        "api.stackexchange.com",
        "unknown.stackexchange.com",
        "unknown.meta.stackexchange.com",
        "meta.unix.stackexchange.com",
        "meta.stackapps.com",
        "agents.stackoverflow.com",
        "meta.ja.stackoverflow.com",
        "unix.stackexchange.com.example.org",
    ],
)
def test_stackexchange_site_rejects_hosts_outside_the_site_list(hostname: str) -> None:
    assert stackexchange_site(hostname) is None


@pytest.mark.parametrize(
    ("hostname", "site", "permalink"),
    [
        ("www.stackoverflow.com", "stackoverflow", SO_QUESTION_URL),
        (
            "unix.meta.stackexchange.com",
            "unix.meta",
            "https://unix.meta.stackexchange.com/questions/12345",
        ),
    ],
)
async def test_fetch_stackoverflow_fetches_api_paginates_to_500_and_honors_backoff(
    monkeypatch: pytest.MonkeyPatch, hostname: str, site: str, permalink: str
) -> None:
    calls: list[tuple[str, dict[str, str] | None]] = []
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async def fake_fetch_http(
        url: str,
        *,
        params: dict[str, str] | None = None,
        **_kwargs: Any,
    ) -> HttpResponseData:
        calls.append((url, params))
        if not url.endswith("/answers"):
            return _json_response(
                {
                    "backoff": 2,
                    "items": [
                        {
                            "title": "A &amp; B",
                            "body": "<p>Question <strong>body</strong></p>",
                            "owner": {"display_name": "O&#39;Connor"},
                            "score": 0,
                            "answer_count": 600,
                            "tags": ["python", "httpx"],
                        }
                    ],
                },
                url=url,
            )

        page = int((params or {})["page"])
        answer_payload: dict[str, Any] = {
            "has_more": True,
            "items": [
                {
                    "body": f"<p>Answer {page}-{index}</p>",
                    "owner": {"display_name": "Responder"},
                    "score": 20 - index,
                    "is_accepted": page == 1 and index == 0,
                }
                for index in range(100)
            ],
        }
        if page in (2, 5):
            answer_payload["backoff"] = page + 1
        return _json_response(answer_payload, url=url)

    monkeypatch.setattr(so_module.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(so_module, "fetch_http", fake_fetch_http)
    route = route_url(f"https://{hostname}/questions/12345/some-slug")

    outcome = await fetch_stackoverflow(route)

    assert len(calls) == 6
    assert calls[0] == (
        "https://api.stackexchange.com/2.3/questions/12345",
        {"site": site, "filter": "withbody"},
    )
    assert [params for _url, params in calls[1:]] == [
        {
            "site": site,
            "filter": "withbody",
            "order": "desc",
            "sort": "votes",
            "pagesize": "100",
            "page": str(page),
        }
        for page in range(1, 6)
    ]
    assert sleeps == [2.0, 3.0, 6.0]
    assert outcome.stage_failures == ()
    assert outcome.body.startswith("# A & B\n\n- Author: O'Connor\n")
    assert f"- Permalink: {permalink}" in outcome.body
    assert "- Score: 0\n- Answers: 500 retrieved / 600 total\n- Tags: python, httpx" in outcome.body
    assert "## Question\n\nQuestion **body**" in outcome.body
    assert "## Answers (500 retrieved)" in outcome.body
    assert "### 1. Responder (accepted, score 20)\n\nAnswer 1-0" in outcome.body
    assert "### 2. Responder (score 19)\n\nAnswer 1-1" in outcome.body


async def test_fetch_stackoverflow_stops_pagination_when_has_more_is_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    call_count = 0
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(so_module.asyncio, "sleep", fake_sleep)

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        nonlocal call_count
        call_count += 1
        if not url.endswith("/answers"):
            return _json_response(
                {
                    "items": [
                        {
                            "body": "<pre><code>x = 1\n</code></pre>",
                        }
                    ]
                },
                url=url,
            )
        return _json_response(
            {
                "has_more": False,
                "backoff": 4,
                "items": [
                    {
                        "body": "<p>Only answer</p>",
                        "is_accepted": True,
                    }
                ],
            },
            url=url,
        )

    monkeypatch.setattr(so_module, "fetch_http", fake_fetch_http)
    route = route_url(SO_QUESTION_URL)

    outcome = await fetch_stackoverflow(route)

    assert call_count == 2
    assert sleeps == [4.0]
    assert outcome.body.startswith(f"- Permalink: {SO_QUESTION_URL}\n")
    assert "- Author:" not in outcome.body
    assert "- Score:" not in outcome.body
    assert "- Tags:" not in outcome.body
    assert "- Answers:" not in outcome.body
    assert "```\nx = 1\n```" in outcome.body
    assert "### 1. (accepted)" in outcome.body


async def test_empty_answer_list_succeeds_without_requesting_the_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        assert "api.stackexchange.com" in url
        items = [] if url.endswith("/answers") else [{"body": "Question"}]
        return _json_response({"items": items}, url=url)

    monkeypatch.setattr(so_module, "fetch_http", fake_fetch_http)
    outcome = await fetch_stackoverflow(route_url(SO_QUESTION_URL))

    assert outcome.stage_failures == ()
    assert "## Answers (0 retrieved)" in outcome.body


@pytest.mark.parametrize("payload", [{}, {"items": {}}, {"items": [{"body": "Answer"}, None]}])
async def test_malformed_answer_list_falls_back_to_the_question_feed(
    monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> None:
    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        if url.endswith("/answers"):
            return _json_response(payload, url=url)
        if url.endswith("/questions/12345"):
            return _json_response({"items": [{"body": "Question"}]}, url=url)
        assert url == "https://unix.stackexchange.com/feeds/question/12345"
        return HttpResponseData(status_code=200, text=SAMPLE_SO_FEED_XML, url=url, headers={})

    monkeypatch.setattr(so_module, "fetch_http", fake_fetch_http)
    route = route_url("https://unix.stackexchange.com/questions/12345")
    outcome = await fetch_stackoverflow(route)

    assert outcome.stage_failures == (
        "error: invalid StackExchange API answers for question 12345",
    )
    assert "### 1. Bob" in outcome.body


@pytest.mark.parametrize("hostname", ["stackoverflow.com", "ja.meta.stackoverflow.com"])
async def test_fetch_stackoverflow_falls_back_to_question_feed_on_api_failure(
    monkeypatch: pytest.MonkeyPatch, hostname: str
) -> None:
    requested_urls: list[str] = []

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        requested_urls.append(url)
        if "api.stackexchange.com" in url:
            raise BackendFailedError("http 503")
        return HttpResponseData(
            status_code=200,
            text=SAMPLE_SO_FEED_XML,
            url=url,
            headers={},
        )

    monkeypatch.setattr(so_module, "fetch_http", fake_fetch_http)
    route = route_url(f"http://{hostname}/questions/12345/slug?sort=votes")

    outcome = await fetch_stackoverflow(route)

    assert requested_urls == [
        "https://api.stackexchange.com/2.3/questions/12345",
        f"https://{hostname}/feeds/question/12345",
    ]
    assert outcome.stage_failures == ("http 503",)
    assert outcome.body == (
        "# How to parse & render?\n"
        "\n"
        "- Author: Alice & Co\n"
        f"- Permalink: https://{hostname}/questions/12345\n"
        "\n"
        "Note: score, accepted and vote order are unavailable from the question feed.\n"
        "\n"
        "## Question\n"
        "\n"
        "Question body with `x = 1`.\n"
        "\n"
        "## Answers (1 retrieved)\n"
        "\n"
        "### 1. Bob\n"
        "\n"
        "```\n"
        'print("hi")\n'
        "```"
    )


async def test_fetch_stackoverflow_falls_back_when_api_returns_throttle_error_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        if "api.stackexchange.com" in url:
            return _json_response({"error_message": "too many requests from this IP"}, url=url)
        return HttpResponseData(status_code=200, text=SAMPLE_SO_FEED_XML, url=url, headers={})

    monkeypatch.setattr(so_module, "fetch_http", fake_fetch_http)
    route = route_url(SO_QUESTION_URL)

    outcome = await fetch_stackoverflow(route)

    assert outcome.stage_failures == ("error: StackExchange API: too many requests from this IP",)
    assert "### 1. Bob" in outcome.body


@pytest.mark.parametrize("hostname", ["stackoverflow.com", "mathoverflow.net"])
async def test_fetch_stackoverflow_raises_with_both_stage_failures_when_api_and_feed_fail(
    monkeypatch: pytest.MonkeyPatch, hostname: str
) -> None:
    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        if "api.stackexchange.com" in url:
            raise BackendFailedError("timeout")
        raise BackendFailedError("http 404")

    monkeypatch.setattr(so_module, "fetch_http", fake_fetch_http)
    route = route_url(f"https://{hostname}/questions/12345")

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_stackoverflow(route)

    assert exc_info.value.error == "http 404"
    assert exc_info.value.stage_failures == ("timeout", "http 404")


def test_parse_stackoverflow_atom_rejects_non_feed_xml() -> None:
    assert parse_stackoverflow_atom("<html><body>not atom</body></html>") == ()
    assert parse_stackoverflow_atom("not xml") == ()


async def test_execute_fetch_records_stackoverflow_stage_failure_in_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        if "api.stackexchange.com" in url:
            raise BackendFailedError("http 429")
        return HttpResponseData(status_code=200, text=SAMPLE_SO_FEED_XML, url=url, headers={})

    monkeypatch.setattr(so_module, "fetch_http", fake_fetch_http)

    response = await execute_fetch(SO_QUESTION_URL)

    assert response.backend == "stackoverflow"
    assert response.title == "How to parse & render?"
    assert response.fallbacks == [FetchFallback(backend="stackoverflow", error="http 429")]

    async def both_fail(url: str, **_kwargs: Any) -> HttpResponseData:
        if "api.stackexchange.com" in url:
            raise BackendFailedError("http 429")
        raise BackendFailedError("timeout")

    async def fail_browser(_route: RouteMatch, _session: Any) -> BackendOutcome:
        raise BackendFailedError("captcha")

    monkeypatch.setattr(so_module, "fetch_http", both_fail)

    with pytest.raises(FetchFailedError) as exc_info:
        await execute_fetch(SO_QUESTION_URL, backend_overrides={"camoufox": fail_browser})

    assert str(exc_info.value) == "Fetch failed: stackoverflow: timeout; camoufox: captcha"
