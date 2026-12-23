from __future__ import annotations

import os
import stat
import sys
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any

from stealthweb.signals import check_deadline

_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000


class CrawlError(Exception):
    pass


@dataclass
class CrawlProgress:
    format: str = "markdown"
    urls: dict[str, None] = field(default_factory=dict)
    pages: list[dict[str, str]] = field(default_factory=list)
    links: dict[tuple[str, str, str], None] = field(default_factory=dict)
    _save_lock: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)

    def link_records(self) -> list[dict[str, str]]:
        return [
            {"url": url, "text": text, "found_on": found_on} for url, text, found_on in self.links
        ]

    def record_save(self, url: str, path: str, deadline: float | None) -> None:
        # Only publication and the timeout snapshot share this lock, never file I/O.
        with self._save_lock:
            check_deadline(deadline)
            self.pages.append({"url": url, "path": path})

    def snapshot(self) -> CrawlProgress:
        with self._save_lock:
            return CrawlProgress(
                format=self.format,
                urls=self.urls.copy(),
                pages=self.pages.copy(),
                links=self.links.copy(),
            )

    def as_json(self) -> dict[str, Any]:
        result: dict[str, Any] = {"urls": list(self.urls), "links": self.link_records()}
        if self.format != "links":
            result["pages"] = self.pages
        return result

    def as_text(self) -> str:
        if self.format == "links":
            return "\n".join(self.urls)
        if self.pages and "path" in self.pages[0]:
            return "\n".join(f"{page['url']}\t{page['path']}" for page in self.pages)
        if self.format == "html":
            return "\n\n".join(f"{page['url']}\n{page['body']}" for page in self.pages)
        return "\n\n".join(page["body"] for page in self.pages)


@dataclass
class PageDirectory:
    path: Path
    restricted: bool
    deadline: float | None
    next_index: int = 1

    def save(self, progress: CrawlProgress, url: str, body: str) -> None:
        suffix = "html" if progress.format == "html" else "md"
        while True:
            path = self.path / f"{self.next_index:04d}.{suffix}"
            self.next_index += 1
            try:
                with open(path, "x", encoding="utf-8", newline="", opener=self._open) as stream:
                    stream.write(body)
                progress.record_save(url, str(path), self.deadline)
                return
            except FileExistsError:
                continue
            except (OSError, ValueError) as exc:
                raise CrawlError(f"Cannot save {path}: {exc}") from exc

    def _open(self, path: str, flags: int) -> int:
        check_deadline(self.deadline)
        if not self.restricted:
            return os.open(path, flags, 0o600)
        # The worker owns the handles even if the caller times out during a write.
        with ExitStack() as stack:
            fd = _open_child(self.path, stack, create=False)
            check_deadline(self.deadline)
            if fd is None:
                return os.open(path, flags, 0o600)
            return os.open(Path(path).name, flags, 0o600, dir_fd=fd)


def valid_output_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and name not in ("", ".", "..")
        and not any(c in name for c in "/\\:\0")
    )


def prepare_page_directory(
    name: str, root: Path | None, deadline: float | None = None
) -> PageDirectory:
    if root is not None and not valid_output_name(name):
        raise CrawlError("Invalid outputDir: expected a single directory name")
    path = Path(name) if root is None else root / name
    try:
        if root is None:
            path.mkdir(parents=True, exist_ok=True)
        else:
            root.mkdir(parents=True, exist_ok=True)
            with ExitStack() as stack:
                _open_child(path, stack, create=True)
    except (OSError, ValueError) as exc:
        raise CrawlError(f"Cannot save to {path}: {exc}") from exc
    return PageDirectory(path, root is not None, deadline)


def _open_child(directory: Path, stack: ExitStack, *, create: bool) -> int | None:
    root, name = directory.parent, directory.name
    if sys.platform == "win32":
        import pywintypes
        import win32con
        import win32file

        if name.endswith((".", " ")) or (root / name).is_reserved():
            raise ValueError("Invalid outputDir")
        for path in (root, directory):
            if create and path != root:
                path.mkdir(exist_ok=True)
            try:
                handle = win32file.CreateFile(
                    str(path),
                    0,
                    win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                    None,
                    win32con.OPEN_EXISTING,
                    win32con.FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
                    None,
                )
                stack.callback(handle.Close)
                attributes = win32file.GetFileInformationByHandle(handle)[0]
            except pywintypes.error as exc:
                raise OSError(str(exc)) from exc
            if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("Cannot use a reparse point as output directory")
        return None

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root_fd = os.open(root, flags)
    stack.callback(os.close, root_fd)
    if create:
        with suppress(FileExistsError):
            os.mkdir(name, mode=0o700, dir_fd=root_fd)
    fd = os.open(name, flags, dir_fd=root_fd)
    stack.callback(os.close, fd)
    return fd
