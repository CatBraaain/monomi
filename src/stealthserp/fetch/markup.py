from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from typing import Any

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

_LINE_BREAK_RE = re.compile(r"\r\n|[\r\n\u2028\u2029]")
_EXCESS_BLANK_LINES_RE = re.compile(r"\n{3,}")

IGNORED_HTML_TAGS = frozenset({"script", "style", "noscript"})
_BLOCK_HTML_TAGS = frozenset({"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section"})
_BOLD_HTML_TAGS = frozenset({"strong", "b"})
_ITALIC_HTML_TAGS = frozenset({"em", "i"})
_STRIKE_HTML_TAGS = frozenset({"del", "s", "strike"})
_INLINE_CODE_HTML_TAGS = frozenset({"code", "kbd"})


def html_fragment_to_markdown(raw_html: str) -> str:
    soup = BeautifulSoup(raw_html, "html.parser")
    return html_children_to_markdown(soup.contents)


def html_children_to_markdown(nodes: Iterable[Any]) -> str:
    return _normalize_markdown_whitespace(_render_html_children(nodes))


def _render_html_children(nodes: Iterable[Any]) -> str:
    return "".join(_render_html_node(node) for node in nodes)


def _render_html_node(node: Any) -> str:
    if isinstance(node, Comment):
        return ""
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""

    tag_name = node.name.lower()
    if tag_name in IGNORED_HTML_TAGS:
        return ""
    if tag_name == "br":
        return "\n"
    if tag_name == "hr":
        return "\n\n---\n\n"
    if tag_name == "pre":
        code_text = node.get_text().rstrip("\n")
        fence = "````" if "```" in code_text else "```"
        return f"\n\n{fence}\n{code_text}\n{fence}\n\n"
    if tag_name == "blockquote":
        inner = html_children_to_markdown(node.contents)
        if not inner:
            return ""
        quoted = "\n".join(f"> {line}" if line else ">" for line in inner.split("\n"))
        return f"\n\n{quoted}\n\n"
    if tag_name == "a":
        href = str(node.get("href") or "").strip()
        label = _render_html_children(node.contents).strip()
        if not href:
            return label
        return f"[{label or href}]({href})"
    if tag_name == "img":
        src = str(node.get("src") or "").strip()
        alt = str(node.get("alt") or "").strip()
        return f"![{alt}]({src})" if src else ""
    if tag_name in _BOLD_HTML_TAGS:
        return _wrap_inline(_render_html_children(node.contents), "**")
    if tag_name in _ITALIC_HTML_TAGS:
        return _wrap_inline(_render_html_children(node.contents), "*")
    if tag_name in _STRIKE_HTML_TAGS:
        return _wrap_inline(_render_html_children(node.contents), "~~")
    if tag_name in _INLINE_CODE_HTML_TAGS:
        return _wrap_inline(node.get_text(), "`")
    if tag_name == "li":
        item_text = html_children_to_markdown(node.contents)
        return f"- {item_text}\n" if item_text else ""
    if tag_name in ("ul", "ol"):
        list_text = _render_html_children(node.contents).strip("\n")
        return f"\n\n{list_text}\n\n" if list_text else ""
    if tag_name in _BLOCK_HTML_TAGS:
        inner = _render_html_children(node.contents)
        return f"\n\n{inner}\n\n"
    return _render_html_children(node.contents)


def _wrap_inline(text: str, marker: str) -> str:
    stripped = text.strip()
    if not stripped:
        return text
    return f"{marker}{stripped}{marker}"


def _normalize_markdown_whitespace(text: str) -> str:
    cleaned_lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    joined = "\n".join(cleaned_lines)
    return _EXCESS_BLANK_LINES_RE.sub("\n\n", joined).strip()


def extract_atom_author_name(entry_element: ET.Element) -> str | None:
    for child in entry_element:
        local = xml_local_name(child.tag)
        if local == "author":
            author_name = find_child_text(child, "name")
            if author_name:
                return author_name
        elif local == "name":
            direct_name = element_text(child)
            if direct_name:
                return direct_name
    return None


def find_child_text(parent: ET.Element, local_name: str) -> str | None:
    for child in parent:
        if xml_local_name(child.tag) == local_name:
            return element_text(child)
    return None


def element_text(element: ET.Element) -> str | None:
    raw = "".join(element.itertext()).strip()
    return raw or None


def xml_local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def clean_single_line(text: str) -> str | None:
    cleaned = _LINE_BREAK_RE.sub(" ", text).strip()
    return cleaned or None
