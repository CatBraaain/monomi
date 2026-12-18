from __future__ import annotations

import asyncio
import html
import json
import re
import sys
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from stealthweb.fetch.format import format_error_reason
from stealthweb.fetch.http import HTTP_REQUEST_TIMEOUT_SEC, fetch_http
from stealthweb.fetch.types import BackendFailedError, BackendOutcome, RouteMatch

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

YOUTUBE_YTDLP_TIMEOUT_SEC = 60.0

_PREFERRED_SUBTITLE_LANGS = ("ja", "en")
_SECONDS_PER_HOUR = 3600
_SECONDS_PER_MINUTE = 60
_UPLOAD_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_VTT_INLINE_TAG_RE = re.compile(r"<[^>]+>")
_VTT_TIME = r"(?:\d{2,}:)?\d{2}:\d{2}[.,]\d{3}"
_VTT_TIMESTAMP_RE = re.compile(rf"^{_VTT_TIME}\s+-->\s+{_VTT_TIME}(?:\s|$)")
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")
_NO_SUBTITLES_TEXT = "No subtitles available"
_VTT_SKIP_BLOCKS = frozenset({"NOTE", "STYLE", "REGION", "WEBVTT"})


async def fetch_youtube(
    route: RouteMatch,
    session: BrowserSession | None = None,
) -> BackendOutcome:
    _ = session
    video_metadata = await _fetch_ytdlp_metadata(route.normalized_url)
    transcript = await _fetch_preferred_transcript(video_metadata)
    markdown = render_youtube_markdown(
        video_metadata=video_metadata,
        normalized_url=route.normalized_url,
        transcript=transcript,
    )
    return BackendOutcome(body=markdown)


def pick_subtitle_url(captions: Mapping[str, Any] | None) -> str | None:
    if not isinstance(captions, Mapping):
        return None

    for lang in _PREFERRED_SUBTITLE_LANGS:
        exact_url = _find_vtt_url_for_keys(captions, _matching_exact_lang_keys(captions, lang))
        if exact_url is not None:
            return exact_url

        regional_url = _find_vtt_url_for_keys(
            captions,
            _matching_regional_lang_keys(captions, lang),
        )
        if regional_url is not None:
            return regional_url

    return None


def vtt_to_text(raw_vtt: str) -> str:
    output_lines: list[str] = []
    normalized = raw_vtt.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    for block in re.split(r"\n[ \t]*\n", normalized):
        lines = block.strip().splitlines()
        if not lines or lines[0].split(maxsplit=1)[0] in _VTT_SKIP_BLOCKS:
            continue
        timing_index = 0 if _VTT_TIMESTAMP_RE.match(lines[0]) else 1
        if len(lines) <= timing_index or not _VTT_TIMESTAMP_RE.match(lines[timing_index]):
            continue
        for line in lines[timing_index + 1 :]:
            caption = html.unescape(_VTT_INLINE_TAG_RE.sub("", line)).strip()
            if caption:
                output_lines.append(caption)

    return "\n".join(output_lines)


def format_duration(duration_sec: float) -> str:
    total_seconds = int(duration_sec)
    hours = total_seconds // _SECONDS_PER_HOUR
    minutes = (total_seconds % _SECONDS_PER_HOUR) // _SECONDS_PER_MINUTE
    seconds = total_seconds % _SECONDS_PER_MINUTE
    if hours > 0:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def render_youtube_markdown(
    *,
    video_metadata: Mapping[str, Any],
    normalized_url: str,
    transcript: str | None,
) -> str:
    raw_title = video_metadata.get("title")
    title = _clean_single_line(raw_title) if isinstance(raw_title, str) else None

    channel = _extract_channel_name(video_metadata)
    published_date = _format_upload_date(video_metadata.get("upload_date"))
    duration = _extract_positive_duration(video_metadata.get("duration"))
    view_count = _extract_non_negative_int(video_metadata.get("view_count"))

    lines = [f"# {title}", ""] if title else []
    if channel is not None:
        lines.append(f"- Channel: {channel}")
    lines.append(f"- URL: {normalized_url}")
    if published_date is not None:
        lines.append(f"- Published: {published_date}")
    if duration is not None:
        lines.append(f"- Duration: {format_duration(duration)}")
    if view_count is not None:
        lines.append(f"- Views: {view_count}")

    raw_description = video_metadata.get("description")
    if isinstance(raw_description, str) and raw_description.strip():
        lines.extend(["", "## Description", "", raw_description.strip()])
    transcript_body = (
        transcript.strip() if transcript and transcript.strip() else _NO_SUBTITLES_TEXT
    )

    lines.extend(["", "## Transcript", "", transcript_body])
    return "\n".join(lines).strip()


async def _fetch_ytdlp_metadata(video_url: str) -> dict[str, Any]:
    command = (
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
        video_url,
    )
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise BackendFailedError(format_error_reason(exc)) from exc

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            process.communicate(),
            timeout=YOUTUBE_YTDLP_TIMEOUT_SEC,
        )
    except TimeoutError as exc:
        await _kill_subprocess(process)
        raise BackendFailedError("timeout") from exc
    except asyncio.CancelledError:
        await _kill_subprocess(process)
        raise

    if process.returncode != 0:
        detail = _extract_ytdlp_error_detail(stderr_bytes, stdout_bytes, process.returncode)
        raise BackendFailedError(f"error: {detail}")

    stdout_text = stdout_bytes.decode("utf-8", errors="replace").strip()
    try:
        parsed_metadata = json.loads(stdout_text)
    except ValueError as exc:
        raise BackendFailedError("error: yt-dlp returned invalid JSON metadata") from exc

    if not isinstance(parsed_metadata, dict):
        raise BackendFailedError("error: yt-dlp returned unexpected metadata payload")
    return parsed_metadata


async def _fetch_preferred_transcript(video_metadata: Mapping[str, Any]) -> str | None:
    subtitle_url = pick_subtitle_url(video_metadata.get("subtitles")) or pick_subtitle_url(
        video_metadata.get("automatic_captions")
    )
    if subtitle_url is None:
        return None

    try:
        subtitle_response = await fetch_http(
            subtitle_url,
            timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
        )
    except BackendFailedError:
        return None

    converted = vtt_to_text(subtitle_response.text)
    return converted or None


async def _kill_subprocess(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            return
    await process.wait()


def _extract_ytdlp_error_detail(
    stderr_bytes: bytes,
    stdout_bytes: bytes,
    return_code: int | None,
) -> str:
    stderr_text = _clean_single_line(stderr_bytes.decode("utf-8", errors="replace"))
    if stderr_text:
        return stderr_text
    stdout_text = _clean_single_line(stdout_bytes.decode("utf-8", errors="replace"))
    if stdout_text:
        return stdout_text
    return f"yt-dlp exited with code {return_code}"


def _matching_exact_lang_keys(captions: Mapping[str, Any], lang: str) -> list[str]:
    return [key for key in captions if isinstance(key, str) and key.lower() == lang]


def _matching_regional_lang_keys(captions: Mapping[str, Any], lang: str) -> list[str]:
    prefixes = (f"{lang}-", f"{lang}_")
    return [key for key in captions if isinstance(key, str) and key.lower().startswith(prefixes)]


def _find_vtt_url_for_keys(captions: Mapping[str, Any], keys: Sequence[str]) -> str | None:
    for key in keys:
        tracks = captions.get(key)
        if not isinstance(tracks, list):
            continue
        for track in tracks:
            if not isinstance(track, Mapping):
                continue
            url = track.get("url")
            if not isinstance(url, str) or not url.strip():
                continue
            ext = str(track.get("ext") or "").lower()
            lowered_url = url.lower()
            is_vtt_track = ext == "vtt" or ".vtt" in lowered_url or "fmt=vtt" in lowered_url
            if is_vtt_track:
                return url
    return None


def _extract_channel_name(video_metadata: Mapping[str, Any]) -> str | None:
    for field_name in ("channel", "uploader"):
        raw_channel = video_metadata.get(field_name)
        if isinstance(raw_channel, str):
            cleaned = _clean_single_line(raw_channel)
            if cleaned:
                return cleaned
    return None


def _format_upload_date(raw_upload_date: Any) -> str | None:
    if not isinstance(raw_upload_date, str):
        return None
    match = _UPLOAD_DATE_RE.fullmatch(raw_upload_date.strip())
    if match is None:
        return None
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"


def _extract_positive_duration(raw_duration: Any) -> float | None:
    if isinstance(raw_duration, bool) or not isinstance(raw_duration, (int, float)):
        return None
    return float(raw_duration) if raw_duration > 0 else None


def _extract_non_negative_int(raw_count: Any) -> int | None:
    if isinstance(raw_count, bool) or not isinstance(raw_count, int):
        return None
    return raw_count if raw_count >= 0 else None


def _clean_single_line(text: str) -> str | None:
    cleaned = _LINE_BREAK_RE.sub(" ", text).strip()
    return cleaned or None
