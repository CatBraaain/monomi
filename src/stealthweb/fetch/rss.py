from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from stealthweb.fetch.http import HTTP_REQUEST_TIMEOUT_SEC, fetch_http
from stealthweb.fetch.types import BackendOutcome, RouteMatch, RssNotFeedError

if TYPE_CHECKING:
    from stealthweb.browser.session import BrowserSession

MAX_RSS_ENTRIES = 20

_RSS_ACCEPT_HEADER = (
    "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.1"
)
_XML_LEADING_JUNK = "\ufeff \t\r\n"
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")
_EXCESS_BLANK_LINES_RE = re.compile(r"\n{3,}")
_PUBLISHED_TAGS = ("published", "pubdate", "date")
_CONTENT_TAGS = ("encoded", "content", "description", "summary")
_BLOCK_TAGS = frozenset({"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "ul", "ol"})
_BOLD_TAGS = frozenset({"strong", "b"})
_ITALIC_TAGS = frozenset({"em", "i"})
_STRIKE_TAGS = frozenset({"del", "s", "strike"})
_INLINE_CODE_TAGS = frozenset({"code", "kbd"})


@dataclass(frozen=True)
class _FeedEntry:
    title: str | None
    author: str | None
    published: str | None
    link: str | None
    body_markdown: str


@dataclass(frozen=True)
class _ParsedFeed:
    title: str | None
    entries: tuple[_FeedEntry, ...]


async def fetch_rss(
    route: RouteMatch,
    session: BrowserSession | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> BackendOutcome:
    response = await fetch_http(
        route.input_url,
        headers={"Accept": _RSS_ACCEPT_HEADER},
        timeout_sec=HTTP_REQUEST_TIMEOUT_SEC,
        client=client,
    )
    feed = _parse_feed_xml(response.text)
    if not feed.entries:
        raise RssNotFeedError("feed contains no entries")

    markdown = _render_feed_markdown(route.input_url, feed)
    return BackendOutcome(body=markdown, url=route.input_url)


def _parse_feed_xml(raw_xml: str) -> _ParsedFeed:
    cleaned_xml = raw_xml.lstrip(_XML_LEADING_JUNK)
    if not cleaned_xml:
        raise RssNotFeedError("response body is empty")

    parser = ET.XMLParser(encoding="utf-8")
    try:
        root = ET.fromstring(cleaned_xml.encode("utf-8"), parser=parser)
    except (ET.ParseError, ValueError) as exc:
        raise RssNotFeedError("response is not valid XML") from exc

    root_name = _local_name(root).lower()
    if root_name == "rss":
        return _parse_rss_root(root)
    if root_name == "feed":
        return _parse_atom_root(root)
    if root_name == "rdf":
        return _parse_rdf_root(root)

    raise RssNotFeedError(f"unsupported XML root element: {root_name}")


def _parse_rss_root(root: ET.Element) -> _ParsedFeed:
    channel = _find_child(root, "channel")
    if channel is None:
        raise RssNotFeedError("RSS feed is missing channel element")

    feed_title = _extract_text_title(_find_child(channel, "title"))
    item_elements = _find_children(channel, "item")
    entries = _collect_entries(item_elements)
    return _ParsedFeed(title=feed_title, entries=tuple(entries))


def _parse_atom_root(root: ET.Element) -> _ParsedFeed:
    feed_title = _extract_text_title(_find_child(root, "title"))
    entry_elements = _find_children(root, "entry")
    entries = _collect_entries(entry_elements)
    return _ParsedFeed(title=feed_title, entries=tuple(entries))


def _parse_rdf_root(root: ET.Element) -> _ParsedFeed:
    channel = _find_child(root, "channel")
    feed_title = _extract_text_title(_find_child(channel, "title")) if channel is not None else None
    item_elements = _find_children(root, "item")
    if not item_elements and channel is not None:
        item_elements = _find_children(channel, "item")
    entries = _collect_entries(item_elements)
    return _ParsedFeed(title=feed_title, entries=tuple(entries))


def _collect_entries(elements: list[ET.Element]) -> list[_FeedEntry]:
    entries: list[_FeedEntry] = []
    for element in elements:
        parsed_entry = _parse_entry_element(element)
        if parsed_entry is None:
            continue
        entries.append(parsed_entry)
        if len(entries) >= MAX_RSS_ENTRIES:
            break
    return entries


def _parse_entry_element(element: ET.Element) -> _FeedEntry | None:
    title = _extract_text_title(_find_child(element, "title"))
    author = _extract_entry_author(element)
    published = _extract_entry_published(element)
    link = _extract_entry_link(element)
    body_markdown = _extract_entry_body(element)

    is_empty_entry = title is None and link is None and not body_markdown
    if is_empty_entry:
        return None

    return _FeedEntry(
        title=title,
        author=author,
        published=published,
        link=link,
        body_markdown=body_markdown,
    )


def _extract_text_title(element: ET.Element | None) -> str | None:
    if element is None:
        return None
    title_type = (element.get("type") or "").lower()
    raw_content = _element_markup_or_text(element)
    if title_type in ("html", "xhtml"):
        plain = BeautifulSoup(raw_content, "lxml").get_text(" ", strip=True)
        return _single_line(plain) or None
    return _single_line(raw_content) or None


def _extract_entry_author(element: ET.Element) -> str | None:
    author_el = _find_child(element, "author")
    if author_el is not None:
        name_el = _find_child(author_el, "name")
        if name_el is not None:
            name_text = _single_line("".join(name_el.itertext()))
            if name_text:
                return name_text
        author_text = _single_line("".join(author_el.itertext()))
        if author_text:
            return author_text

    creator_el = _find_child(element, "creator")
    if creator_el is not None:
        creator_text = _single_line("".join(creator_el.itertext()))
        if creator_text:
            return creator_text

    return None


def _extract_entry_published(element: ET.Element) -> str | None:
    for tag_name in _PUBLISHED_TAGS:
        child = _find_child(element, tag_name)
        if child is None:
            continue
        published_text = _single_line("".join(child.itertext()))
        if published_text:
            return published_text
    return None


def _extract_entry_link(element: ET.Element) -> str | None:
    link_elements = _find_children(element, "link")
    fallback_href: str | None = None
    for link_el in link_elements:
        href = (link_el.get("href") or "").strip()
        if not href:
            continue
        rel = (link_el.get("rel") or "alternate").strip().lower()
        if rel == "alternate":
            return href
        if fallback_href is None:
            fallback_href = href

    if fallback_href is not None:
        return fallback_href

    for link_el in link_elements:
        link_text = _single_line("".join(link_el.itertext()))
        if link_text:
            return link_text

    return None


def _extract_entry_body(element: ET.Element) -> str:
    for tag_name in _CONTENT_TAGS:
        child = _find_child(element, tag_name)
        if child is None:
            continue
        raw_content = _element_markup_or_text(child)
        if not raw_content.strip():
            continue
        rendered = _html_to_markdown(raw_content)
        if rendered:
            return rendered
    return ""


def _element_markup_or_text(element: ET.Element) -> str:
    if len(element) > 0:
        inner_parts = [element.text or ""]
        for child in element:
            inner_parts.append(ET.tostring(_clone_without_namespace(child), encoding="unicode"))
        return "".join(inner_parts)
    return element.text or ""


def _clone_without_namespace(element: ET.Element) -> ET.Element:
    clean_attrib = {_strip_namespace(key): attr_val for key, attr_val in element.attrib.items()}
    cloned = ET.Element(_local_name(element), clean_attrib)
    cloned.text = element.text
    cloned.tail = element.tail
    for child in element:
        cloned.append(_clone_without_namespace(child))
    return cloned


def _strip_namespace(name: str) -> str:
    if "}" in name:
        return name.rsplit("}", 1)[1]
    return name


def _render_feed_markdown(feed_url: str, feed: _ParsedFeed) -> str:
    entry_count = len(feed.entries)
    lines = [f"# {feed.title}", ""] if feed.title else []
    lines.extend(
        [
            f"- URL: {feed_url}",
            f"- Entries: {entry_count} retrieved",
            "",
            f"## Entries ({entry_count} retrieved)",
            "",
        ]
    )

    for index, entry in enumerate(feed.entries, start=1):
        if entry.title:
            lines.extend([f"### {index}. {entry.title}", ""])
        meta_lines: list[str] = []
        if entry.author is not None:
            meta_lines.append(f"- Author: {entry.author}")
        if entry.published is not None:
            meta_lines.append(f"- Published: {entry.published}")
        if entry.link is not None:
            meta_lines.append(f"- Link: {entry.link}")
        if meta_lines:
            lines.extend([*meta_lines, ""])
        if entry.body_markdown:
            lines.extend([entry.body_markdown, ""])

    return "\n".join(lines).strip()


def _find_child(parent: ET.Element, local_name_lower: str) -> ET.Element | None:
    for child in parent:
        if _local_name(child).lower() == local_name_lower:
            return child
    return None


def _find_children(parent: ET.Element, local_name_lower: str) -> list[ET.Element]:
    return [child for child in parent if _local_name(child).lower() == local_name_lower]


def _local_name(element: ET.Element) -> str:
    return _strip_namespace(element.tag)


def _html_to_markdown(fragment: str) -> str:
    if not fragment or not fragment.strip():
        return ""
    soup = BeautifulSoup(fragment, "lxml")
    for comment in soup.find_all(string=lambda node: isinstance(node, Comment)):
        comment.extract()
    for ignored_tag in soup.find_all(["script", "style"]):
        ignored_tag.decompose()
    root = soup.body if soup.body is not None else soup
    raw_markdown = _render_children(root, inside_pre=False)
    return _normalize_markdown(raw_markdown)


def _render_children(parent: Tag, *, inside_pre: bool) -> str:
    parts = [_render_node(child, inside_pre=inside_pre) for child in parent.children]
    return "".join(parts)


def _render_node(node: Any, *, inside_pre: bool) -> str:
    if isinstance(node, Comment):
        return ""
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""

    tag_name = node.name.lower()
    if tag_name == "br":
        return "\n"
    if tag_name == "hr":
        return "\n\n---\n\n"
    if tag_name == "pre":
        code_text = _render_children(node, inside_pre=True).strip("\n")
        return f"\n\n```\n{code_text}\n```\n\n" if code_text else ""
    if tag_name == "blockquote":
        quoted_inner = _normalize_markdown(_render_children(node, inside_pre=False))
        if not quoted_inner:
            return ""
        quoted = "\n".join(f"> {line}" if line else ">" for line in quoted_inner.split("\n"))
        return f"\n\n{quoted}\n\n"
    if tag_name == "a":
        return _render_link(node, inside_pre=inside_pre)
    if tag_name == "img":
        return _render_image(node)
    if tag_name == "li":
        item_text = _normalize_markdown(_render_children(node, inside_pre=False))
        return f"\n- {item_text}\n" if item_text else ""

    inner = _render_children(node, inside_pre=inside_pre)
    if tag_name in _INLINE_CODE_TAGS and not inside_pre:
        return f"`{inner}`" if inner else ""
    if tag_name in _BOLD_TAGS:
        return f"**{inner}**" if inner.strip() else inner
    if tag_name in _ITALIC_TAGS:
        return f"*{inner}*" if inner.strip() else inner
    if tag_name in _STRIKE_TAGS:
        return f"~~{inner}~~" if inner.strip() else inner
    if tag_name in _BLOCK_TAGS:
        block_text = inner.strip()
        return f"\n\n{block_text}\n\n" if block_text else ""

    return inner


def _render_link(anchor: Tag, *, inside_pre: bool) -> str:
    raw_href = anchor.get("href")
    href = raw_href.strip() if isinstance(raw_href, str) else ""
    label = _render_children(anchor, inside_pre=inside_pre).strip()
    if not href:
        return label
    if not label or label == href:
        return href
    return f"[{label}]({href})"


def _render_image(image: Tag) -> str:
    raw_src = image.get("src")
    src = raw_src.strip() if isinstance(raw_src, str) else ""
    if not src:
        return ""
    raw_alt = image.get("alt")
    alt = _single_line(raw_alt) if isinstance(raw_alt, str) else ""
    return f"![{alt}]({src})"


def _normalize_markdown(raw_text: str) -> str:
    unix_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    trimmed_lines = "\n".join(line.rstrip() for line in unix_text.split("\n"))
    return _EXCESS_BLANK_LINES_RE.sub("\n\n", trimmed_lines).strip()


def _single_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text).strip()
