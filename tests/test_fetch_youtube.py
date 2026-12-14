from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

import pytest

from stealthserp.fetch import youtube as youtube_module
from stealthserp.fetch.router import route_url
from stealthserp.fetch.types import BackendFailedError, HttpResponseData
from stealthserp.fetch.youtube import (
    YOUTUBE_YTDLP_TIMEOUT_SEC,
    fetch_youtube,
    format_duration,
    pick_subtitle_url,
    vtt_to_text,
)

YOUTUBE_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


class FakeSubprocess:
    def __init__(
        self,
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int = 0,
        delay_sec: float = 0.0,
    ) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self._final_returncode = returncode
        self._delay_sec = delay_sec
        self.returncode: int | None = None
        self.killed = False
        self.waited = False

    async def communicate(self) -> tuple[bytes, bytes]:
        if self._delay_sec > 0:
            await asyncio.sleep(self._delay_sec)
        self.returncode = self._final_returncode
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        self.waited = True
        return self.returncode if self.returncode is not None else -9


def test_youtube_ytdlp_timeout_constant_is_sixty_seconds() -> None:
    assert YOUTUBE_YTDLP_TIMEOUT_SEC == 60.0


def test_format_duration_handles_sub_hour_and_multi_hour_durations() -> None:
    assert format_duration(65) == "1:05"
    assert format_duration(3675) == "1:01:15"


def test_pick_subtitle_url_prefers_exact_ja_then_regional_ja_then_en_and_ignores_jav() -> None:
    assert (
        pick_subtitle_url(
            {
                "jav": [{"url": "https://example.com/jav.vtt", "ext": "vtt"}],
                "ja-orig": [{"url": "https://example.com/ja-orig.vtt", "ext": "vtt"}],
                "ja": [
                    {"url": "https://example.com/ja.json3", "ext": "json3"},
                    {"url": "https://example.com/ja.vtt", "ext": "vtt"},
                ],
                "en": [{"url": "https://example.com/en.vtt", "ext": "vtt"}],
            }
        )
        == "https://example.com/ja.vtt"
    )
    assert (
        pick_subtitle_url(
            {
                "jav": [{"url": "https://example.com/jav.vtt", "ext": "vtt"}],
                "en-US": [{"url": "https://example.com/en?fmt=vtt", "ext": "unknown"}],
            }
        )
        == "https://example.com/en?fmt=vtt"
    )
    assert pick_subtitle_url({"fr": [{"url": "https://example.com/fr.vtt", "ext": "vtt"}]}) is None


def test_vtt_to_text_keeps_numeric_speech_and_repeated_lines_but_not_cue_identifiers() -> None:
    raw_vtt = (
        "\ufeffWEBVTT - Generated captions\n"
        "Kind: captions\n"
        "Language: ja\n"
        "\n"
        "NOTE editorial comment\n"
        "still inside note block\n"
        "\n"
        "1\n"
        "00:00:01.000 --> 00:00:04.000 align:start position:0%\n"
        "hello <b>world</b> &amp; friends\n"
        "\n"
        "narrator-2\n"
        "00:04.000 --> 00:06.000\n"
        "42\n"
        "hello world & friends\n"
        "<00:00:05.000><c>NOTE this cue starts with NOTE</c>\n"
    )

    assert vtt_to_text(raw_vtt) == (
        "hello world & friends\n42\nhello world & friends\nNOTE this cue starts with NOTE"
    )


@pytest.mark.parametrize("raw_vtt", ["", "<html>Error</html>", "WEBVTT\n\nNOTE test\n\n1"])
def test_vtt_without_cues_does_not_emit_non_caption_text(raw_vtt: str) -> None:
    assert vtt_to_text(raw_vtt) == ""


async def test_fetch_youtube_renders_metadata_and_prefers_manual_subtitles_over_auto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_commands: list[tuple[str, ...]] = []
    requested_subtitle_urls: list[str] = []

    metadata = {
        "title": "Demo Video",
        "channel": "Demo Channel",
        "upload_date": "20260315",
        "duration": 125,
        "view_count": 0,
        "description": "Line 1\nLine 2",
        "subtitles": {
            "en": [{"url": "https://subs.example/manual-en.vtt", "ext": "vtt"}],
        },
        "automatic_captions": {
            "ja": [{"url": "https://subs.example/auto-ja.vtt", "ext": "vtt"}],
        },
    }

    async def fake_create_subprocess_exec(*args: str, **_kwargs: Any) -> FakeSubprocess:
        captured_commands.append(args)
        return FakeSubprocess(stdout=json.dumps(metadata).encode("utf-8"), returncode=0)

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        requested_subtitle_urls.append(url)
        return HttpResponseData(
            status_code=200,
            text="WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nManual English caption\n",
            url=url,
            headers={},
        )

    monkeypatch.setattr(
        youtube_module.asyncio,
        "create_subprocess_exec",
        fake_create_subprocess_exec,
    )
    monkeypatch.setattr(youtube_module, "fetch_http", fake_fetch_http)
    route = route_url("https://youtu.be/dQw4w9WgXcQ?si=token")

    outcome = await fetch_youtube(route)

    assert captured_commands == [
        (
            sys.executable,
            "-m",
            "yt_dlp",
            "--no-js-runtimes",
            "--js-runtimes",
            "deno",
            "--js-runtimes",
            "node",
            "--dump-single-json",
            "--no-warnings",
            "--no-playlist",
            "--skip-download",
            YOUTUBE_URL,
        )
    ]
    assert requested_subtitle_urls == ["https://subs.example/manual-en.vtt"]
    assert outcome.body == (
        "# Demo Video\n"
        "\n"
        "- Channel: Demo Channel\n"
        f"- URL: {YOUTUBE_URL}\n"
        "- Published: 2026-03-15\n"
        "- Duration: 2:05\n"
        "- Views: 0\n"
        "\n"
        "## Description\n"
        "\n"
        "Line 1\n"
        "Line 2\n"
        "\n"
        "## Transcript\n"
        "\n"
        "Manual English caption"
    )


async def test_fetch_youtube_falls_back_to_auto_captions_and_uploader_when_manual_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metadata = {
        "title": "Auto Caption Demo",
        "uploader": "Fallback Uploader",
        "automatic_captions": {
            "ja-orig": [{"url": "https://subs.example/auto-ja.vtt", "ext": "vtt"}],
        },
    }

    async def fake_create_subprocess_exec(*_args: str, **_kwargs: Any) -> FakeSubprocess:
        return FakeSubprocess(stdout=json.dumps(metadata).encode("utf-8"), returncode=0)

    async def fake_fetch_http(url: str, **_kwargs: Any) -> HttpResponseData:
        assert url == "https://subs.example/auto-ja.vtt"
        return HttpResponseData(
            status_code=200,
            text="WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n日本語字幕\n",
            url=url,
            headers={},
        )

    monkeypatch.setattr(
        youtube_module.asyncio,
        "create_subprocess_exec",
        fake_create_subprocess_exec,
    )
    monkeypatch.setattr(youtube_module, "fetch_http", fake_fetch_http)
    route = route_url(YOUTUBE_URL)

    outcome = await fetch_youtube(route)

    assert "- Channel: Fallback Uploader" in outcome.body
    assert "- Published:" not in outcome.body
    assert "- Duration:" not in outcome.body
    assert "- Views:" not in outcome.body
    assert "## Description" not in outcome.body
    assert "## Transcript\n\n日本語字幕" in outcome.body


async def test_fetch_youtube_succeeds_without_subtitles_when_subtitle_fetch_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metadata = {
        "subtitles": {
            "ja": [{"url": "https://subs.example/broken.vtt", "ext": "vtt"}],
        },
    }

    async def fake_create_subprocess_exec(*_args: str, **_kwargs: Any) -> FakeSubprocess:
        return FakeSubprocess(stdout=json.dumps(metadata).encode("utf-8"), returncode=0)

    async def fake_fetch_http(_url: str, **_kwargs: Any) -> HttpResponseData:
        raise BackendFailedError("timeout")

    monkeypatch.setattr(
        youtube_module.asyncio,
        "create_subprocess_exec",
        fake_create_subprocess_exec,
    )
    monkeypatch.setattr(youtube_module, "fetch_http", fake_fetch_http)
    route = route_url(YOUTUBE_URL)

    outcome = await fetch_youtube(route)

    assert outcome.body == f"- URL: {YOUTUBE_URL}\n\n## Transcript\n\nNo subtitles available"


async def test_fetch_youtube_kills_subprocess_and_raises_timeout_when_ytdlp_exceeds_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slow_process = FakeSubprocess(delay_sec=1.0)

    async def fake_create_subprocess_exec(*_args: str, **_kwargs: Any) -> FakeSubprocess:
        return slow_process

    monkeypatch.setattr(youtube_module, "YOUTUBE_YTDLP_TIMEOUT_SEC", 0.02)
    monkeypatch.setattr(
        youtube_module.asyncio,
        "create_subprocess_exec",
        fake_create_subprocess_exec,
    )
    route = route_url(YOUTUBE_URL)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_youtube(route)

    assert exc_info.value.error == "timeout"
    assert slow_process.killed is True
    assert slow_process.waited is True


async def test_fetch_youtube_raises_error_when_ytdlp_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_create_subprocess_exec(*_args: str, **_kwargs: Any) -> FakeSubprocess:
        return FakeSubprocess(
            stderr=b"ERROR: Video unavailable\nSign in to confirm your age",
            returncode=1,
        )

    monkeypatch.setattr(
        youtube_module.asyncio,
        "create_subprocess_exec",
        fake_create_subprocess_exec,
    )
    route = route_url(YOUTUBE_URL)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_youtube(route)

    assert exc_info.value.error == "error: ERROR: Video unavailable Sign in to confirm your age"


async def test_fetch_youtube_raises_error_when_ytdlp_returns_invalid_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_create_subprocess_exec(*_args: str, **_kwargs: Any) -> FakeSubprocess:
        return FakeSubprocess(stdout=b"not json", returncode=0)

    monkeypatch.setattr(
        youtube_module.asyncio,
        "create_subprocess_exec",
        fake_create_subprocess_exec,
    )
    route = route_url(YOUTUBE_URL)

    with pytest.raises(BackendFailedError) as exc_info:
        await fetch_youtube(route)

    assert exc_info.value.error == "error: yt-dlp returned invalid JSON metadata"
