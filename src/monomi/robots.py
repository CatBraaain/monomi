from __future__ import annotations

import asyncio
import math
import re
from collections import defaultdict
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import partial
from urllib.parse import quote, urlsplit

import httpx

from monomi.signals import DeadlineExceededError, check_deadline, now_monotonic

_AGENT = "monomi"
_MAX_CONCURRENT_FETCHES = 4
_PREFETCH_SCAN_BATCH = 16


class Robots:
    def __init__(self, interval_sec: float = 0.0, *, deadline: float | None = None) -> None:
        self._deadline = deadline
        self._rules: dict[str, _Rules | None] = {}
        self._fetch_errors: dict[str, str] = {}
        self._pending_fetches: dict[str, asyncio.Task[None]] = {}
        self._closed = False
        self._fetch_slots = asyncio.Semaphore(_MAX_CONCURRENT_FETCHES)
        self._next_start: dict[str, float] = {}
        self._interval_sec = interval_sec
        self._reservation_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._pending_starts: dict[str, asyncio.Event] = {}
        self._open_locks: dict[str, asyncio.Lock] = {}
        self._next_open: dict[str, tuple[float, asyncio.Event]] = {}

    async def load_rules(self, url: str) -> None:
        origin = _origin(url)
        if origin in self._rules:
            return
        if self._closed:
            raise asyncio.CancelledError
        if origin in self._fetch_errors:
            check_deadline(self._deadline)
            raise RuntimeError(self._fetch_errors[origin])

        fetch = self._pending_fetches.get(origin)
        if fetch is None:
            fetch = asyncio.create_task(self._load_origin(origin))
            self._pending_fetches[origin] = fetch
            fetch.add_done_callback(partial(self._finish_fetch, origin))
        await asyncio.shield(fetch)

    async def _load_origin(self, origin: str) -> None:
        remaining = None if self._deadline is None else self._deadline - now_monotonic()
        try:
            async with asyncio.timeout(remaining) as crawl_timeout, self._fetch_slots:
                check_deadline(self._deadline)
                rules = await _fetch_rules(origin, self._deadline)
                check_deadline(self._deadline)
                self._rules[origin] = rules
        except TimeoutError as exc:
            if not crawl_timeout.expired():
                raise
            raise DeadlineExceededError from exc

    def _finish_fetch(self, origin: str, fetch: asyncio.Task[None]) -> None:
        del self._pending_fetches[origin]
        if not fetch.cancelled() and (error := fetch.exception()) is not None:
            self._fetch_errors[origin] = str(error)

    async def aclose(self) -> None:
        self._closed = True
        pending = list(self._pending_fetches.values())
        for fetch in pending:
            if not fetch.cancelling():
                fetch.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    @asynccontextmanager
    async def prefetch_rules(self, urls: Iterator[str]) -> AsyncGenerator[None]:
        async def worker() -> None:
            for count, url in enumerate(urls, 1):
                if count % _PREFETCH_SCAN_BATCH == 0:
                    await asyncio.sleep(0)
                    check_deadline(self._deadline)
                origin = _origin(url)
                if origin in self._rules or origin in self._fetch_errors:
                    continue
                if origin not in self._pending_fetches:
                    await self.load_rules(url)

        workers = [asyncio.create_task(worker()) for _ in range(_MAX_CONCURRENT_FETCHES)]
        try:
            yield
        finally:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    async def allows(self, url: str) -> bool:
        await self.load_rules(url)
        rules = self._rules[_origin(url)]
        if rules is None:
            return False
        parsed = urlsplit(url)
        path = parsed.path or "/"
        if "?" in url.partition("#")[0]:
            path += "?" + parsed.query
        return rules.allows(_normalize(path.replace("*", "%2A").replace("$", "%24")))

    async def reserve_open(self, url: str) -> asyncio.Event:
        origin = _origin(url)
        delay = self._delay_sec(origin)
        skipped = asyncio.Event()
        if not delay:
            return skipped
        async with self._open_locks.setdefault(origin, asyncio.Lock()):
            previous = self._next_open.get(origin)
            if previous is not None:
                earliest, previous_skipped = previous
                try:
                    async with asyncio.timeout_at(earliest):
                        await previous_skipped.wait()
                except TimeoutError:
                    pass
            await self._wait_for_page_start(origin)
            self._next_open[origin] = (asyncio.get_running_loop().time() + delay, skipped)
        return skipped

    async def reserve_page_start(self, url: str) -> asyncio.Event:
        origin = _origin(url)
        started = asyncio.Event()
        if not self._delay_sec(origin):
            return started
        async with self._reservation_locks[origin]:
            previous = self._pending_starts.get(origin)
            if previous is not None:
                await previous.wait()
            await self._wait_for_page_start(origin)
            self._pending_starts[origin] = started
        return started

    async def _wait_for_page_start(self, origin: str) -> None:
        next_start = self._next_start.get(origin)
        while next_start is not None:
            remaining = next_start - now_monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(remaining)
            if self._next_start[origin] == next_start:
                break
            next_start = self._next_start[origin]

    def record_page_start(self, url: str, *, elapsed_sec: float = 0) -> None:
        origin = _origin(url)
        delay_sec = self._delay_sec(origin)
        if delay_sec:
            next_start = now_monotonic() - elapsed_sec + delay_sec
            self._next_start[origin] = max(self._next_start.get(origin, next_start), next_start)

    def _delay_sec(self, origin: str) -> float:
        rules = self._rules.get(origin)
        crawl_delay_sec = rules.delay_sec if rules is not None else 0.0
        return max(self._interval_sec, crawl_delay_sec)


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc.rsplit('@', 1)[-1]}"


async def _fetch_rules(origin: str, deadline: float | None) -> _Rules | None:
    async def check_request_deadline(request: httpx.Request) -> None:
        check_deadline(deadline)

    try:
        async with (
            asyncio.timeout(30),
            httpx.AsyncClient(
                follow_redirects=True,
                max_redirects=5,
                timeout=None,
                headers={"User-Agent": _AGENT},
                event_hooks={"request": [check_request_deadline]},
            ) as client,
        ):
            response = await client.get(origin + "/robots.txt")
    except (TimeoutError, httpx.TimeoutException, httpx.NetworkError, httpx.ProxyError):
        return _Rules()
    except httpx.RemoteProtocolError as exc:
        # HTTPcore reports a pre-response disconnect as a protocol error: https://github.com/encode/httpcore/blob/1.0.9/httpcore/_async/http11.py#L230
        if str(exc) == "Server disconnected without sending a response.":
            return _Rules()
        return None
    except (httpx.HTTPError, httpx.InvalidURL):
        return None
    if response.is_success:
        return _parse_rules(response.content.decode("utf-8-sig", errors="replace"))
    if response.is_client_error:
        return _Rules()
    return None


@dataclass
class _Rules:
    patterns: list[tuple[str, bool]] = field(default_factory=list)
    delay_sec: float = 0

    def allows(self, path: str) -> bool:
        if path == "/robots.txt":
            return True
        matches = (
            (len(pattern.removesuffix("$")), allow)
            for pattern, allow in self.patterns
            if _matches(pattern, path)
        )
        return max(matches, default=(0, True))[1]


def _parse_rules(body: str) -> _Rules:
    specific: _Rules | None = None
    fallback = _Rules()
    for agents, group in _groups(body):
        if _AGENT in agents:
            if specific is None:
                specific = _Rules()
            selected = specific
        elif "*" in agents:
            selected = fallback
        else:
            continue
        selected.patterns.extend(group.patterns)
        selected.delay_sec = max(selected.delay_sec, group.delay_sec)
    return specific or fallback


def _groups(body: str) -> Iterator[tuple[set[str], _Rules]]:
    agents: set[str] = set()
    group = _Rules()
    in_rules = False
    for line in body.splitlines():
        name, separator, value = line.partition("#")[0].partition(":")
        if not separator:
            continue
        name = name.strip().lower()
        value = value.strip()
        if name == "user-agent":
            if in_rules:
                yield agents, group
                agents = set()
                group = _Rules()
                in_rules = False
            agents.add(value.lower())
        elif not agents:
            continue
        elif name == "crawl-delay":
            if re.fullmatch(r"[0-9]+(?:\.[0-9]*)?|\.[0-9]+", value):
                delay = float(value)
                if math.isfinite(delay):
                    group.delay_sec = max(group.delay_sec, delay)
        elif name in ("allow", "disallow"):
            in_rules = True
            if value.startswith("/"):
                pattern = value.removesuffix("$").replace("$", "%24")
                if value.endswith("$"):
                    pattern += "$"
                group.patterns.append((_normalize(pattern), name == "allow"))
    if agents:
        yield agents, group


def _normalize(path: str) -> str:
    def decode_unreserved(match: re.Match[str]) -> str:
        char = chr(int(match[0][1:], 16))
        if char.isascii() and (char.isalnum() or char in "-._~"):
            return char
        return match[0].upper()

    encoded = quote(path, safe="%:/?[]@!$&'()*+,;=")
    return re.sub(r"%[0-9a-fA-F]{2}", decode_unreserved, encoded)


def _matches(pattern: str, path: str) -> bool:
    anchored = pattern.endswith("$")
    prefix = pattern.removesuffix("$")
    if "*" not in prefix:
        return path == prefix if anchored else path.startswith(prefix)
    glob = prefix.replace("[", "[[]").replace("?", "[?]")
    return fnmatchcase(path, glob if anchored else glob + "*")
