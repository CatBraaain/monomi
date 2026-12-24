import json
import os
import stat
import sys
import time
from collections.abc import Iterator
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from urllib.parse import unquote, urlsplit

import idna
from playwright.async_api import StorageStateCookie

_MAX_EXPIRES_SECONDS = 253402300799
_NETSCAPE_FLAGS = {"TRUE": True, "FALSE": False}


def load_cookies(filename: str, url: str) -> list[StorageStateCookie]:
    try:
        content = Path(filename).read_text(encoding="utf-8-sig")
    except OSError:
        raise ValueError("Cannot read --cookies file") from None
    except UnicodeError:
        raise ValueError("Invalid --cookies file encoding") from None

    return _parse_cookies(content, url)


def load_cookies_from_directory(
    directory: Path, filename: str, url: str
) -> list[StorageStateCookie]:
    if filename in ("", ".", "..") or any(char in filename for char in "/\\:\0"):
        raise ValueError("Expected a cookies filename")

    if sys.platform == "win32":
        path = directory / filename
        if directory.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Cannot verify cookies directory")
        expected = path.lstat()
        if (
            not stat.S_ISREG(expected.st_mode)
            or expected.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("Expected a regular cookies file")
        with path.open(encoding="utf-8-sig") as stream:
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(expected, opened) or opened.st_nlink != 1:
                raise ValueError("Cannot verify cookies file")
            content = stream.read()
    else:
        content = _read_posix_cookie_file(directory, filename)
    return _parse_cookies(content, url)


def _read_posix_cookie_file(directory: Path, filename: str) -> str:
    def open_child(name: str, flags: int) -> int:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return os.open(
                name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=directory_fd
            )
        finally:
            os.close(directory_fd)

    with open(filename, encoding="utf-8-sig", opener=open_child) as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise ValueError("Expected a regular cookies file")
        return stream.read()


def _parse_cookies(content: str, url: str) -> list[StorageStateCookie]:
    host, is_ip = _canonical_host(unquote(urlsplit(url).hostname or ""))

    try:
        now = time.time()
        cookies = []
        for record in _parse_records(content):
            cookie = _validate_cookie(record)
            domain = cookie["domain"]
            matches_subdomain = not is_ip and domain.startswith(".") and host.endswith(domain)
            if host != domain.removeprefix(".") and not matches_subdomain:
                continue
            expires = cookie.get("expires", -1)
            if expires != -1 and expires <= now:
                continue
            if record.get("partitionKey") is not None:
                continue
            cookies.append(cookie)
        return cookies
    except (KeyError, ValueError, TypeError, RecursionError):
        raise ValueError(
            "Invalid --cookies file: expected Playwright storage state or Netscape cookies.txt"
        ) from None


def _parse_records(content: str) -> Iterator[dict]:
    if content.lstrip().startswith("{"):
        state = json.loads(content)
        if not isinstance(state.get("cookies"), list):
            raise ValueError
        for record in state["cookies"]:
            if not isinstance(record, dict):
                raise TypeError
            yield record
        return

    recognized = False
    for line in content.split("\n"):
        if line.startswith(("# Netscape HTTP Cookie File", "# HTTP Cookie File")):
            recognized = True
        http_only = line.startswith("#HttpOnly_")
        if not line.strip() or (line.startswith("#") and not http_only):
            continue
        domain, subdomains, path, secure, expiry, name, value = line.removeprefix(
            "#HttpOnly_"
        ).split("\t")
        if domain.startswith("..") or (expiry and not (expiry.isascii() and expiry.isdigit())):
            raise ValueError
        prefix = "." if _NETSCAPE_FLAGS[subdomains] else ""
        yield {
            "name": name,
            "value": value,
            "domain": prefix + domain.removeprefix("."),
            "path": path,
            "secure": _NETSCAPE_FLAGS[secure],
            "httpOnly": http_only,
            "expires": int(expiry or "0") or -1,
        }
        recognized = True
    if not recognized:
        raise ValueError


def _validate_cookie(record: dict) -> StorageStateCookie:
    name, value, domain, path = (record[key] for key in ("name", "value", "domain", "path"))
    for field in (name, value, domain, path):
        if not isinstance(field, str) or not field.isprintable():
            raise ValueError
    if not name or ";" in name or "=" in name or not path.startswith("/"):
        raise ValueError
    host, is_ip = _canonical_host(domain.removeprefix("."))
    include_subdomains = domain.startswith(".") and not is_ip
    cookie = StorageStateCookie(
        name=name, value=value, domain="." + host if include_subdomains else host, path=path
    )
    if "expires" in record:
        expires = record["expires"]
        if type(expires) not in (float, int) or not (
            expires == -1 or 0 <= expires <= _MAX_EXPIRES_SECONDS
        ):
            raise ValueError
        cookie["expires"] = expires
    if "secure" in record:
        if not isinstance(record["secure"], bool):
            raise ValueError
        cookie["secure"] = record["secure"]
    if "httpOnly" in record:
        if not isinstance(record["httpOnly"], bool):
            raise ValueError
        cookie["httpOnly"] = record["httpOnly"]
    if "sameSite" in record:
        if record["sameSite"] not in ("Strict", "Lax", "None"):
            raise ValueError
        cookie["sameSite"] = record["sameSite"]
    return cookie


def _canonical_host(host: str) -> tuple[str, bool]:
    if ":" in host:
        literal = host[1:-1] if host.startswith("[") and host.endswith("]") else host
        return f"[{IPv6Address(literal)}]", True
    try:
        return str(IPv4Address(host)), True
    except ValueError:
        return idna.encode(host, uts46=True).decode("ascii"), False
