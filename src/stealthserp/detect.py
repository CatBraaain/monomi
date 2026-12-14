from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from stealthserp.args import EngineName

_CLOUDFLARE_HTML_MARKERS = (
    "<title>just a moment...</title>",
    'id="challenge-running"',
    'id="challenge-form"',
    'id="challenge-stage"',
    'id="challenge-error-text"',
)

_GOOGLE_SORRY_PATH_PREFIX = "/sorry/"
_GOOGLE_CAPTCHA_FORM_ID = "captcha-form"
_GOOGLE_ONLOAD_MARKER = "captcha"
_GOOGLE_ENABLEJS_MARKER = "httpservice/retry/enablejs"
_GOOGLE_RESULTS_MARKERS = ("tf2cxc", "data-hveid=")

_DUCK_PATH_WORDS = ("anomaly", "captcha", "challenge")
_DUCK_ANOMALY_WORD = "anomaly"
_DUCK_CHALLENGE_INPUT_NAME = "challenge"
_DUCK_CAPTCHA_WORD = "captcha"
_DUCK_BOTS_TEXT = "bots use duckduckgo"

_BING_PATH_WORDS = ("turing", "captcha")
_BING_CAPTCHA_CLASSES = frozenset({"captcha", "captcha_header"})


def is_cloudflare_challenge(html: str) -> bool:
    return _has_cloudflare_html_marker(html.lower())


def is_google_challenge_html(html: str) -> bool:
    lowercased_html = html.lower()
    if _has_google_enablejs_retry(lowercased_html):
        return True
    soup = _parse_html(html)
    return _has_google_challenge_element(soup, html)


def is_google_challenge(url: str, html: str) -> bool:
    if _has_google_challenge_url(url):
        return True
    return is_google_challenge_html(html)


def is_duck_challenge(url: str, html: str) -> bool:
    if _has_duck_challenge_url(url):
        return True
    soup = _parse_html(html)
    return _has_duck_challenge_html(soup)


def is_bing_challenge(url: str, html: str) -> bool:
    if _has_bing_challenge_url(url):
        return True
    soup = _parse_html(html)
    return _has_bing_challenge_element(soup)


def is_search_challenge(engine: EngineName, url: str, html: str) -> bool:
    if _has_engine_challenge_url(engine, url):
        return True

    lowercased_html = html.lower()
    if _has_cloudflare_html_marker(lowercased_html):
        return True
    if engine == "google" and _has_google_enablejs_retry(lowercased_html):
        return True

    soup = _parse_html(html)
    match engine:
        case "google":
            return _has_google_challenge_element(soup, html)
        case "duck":
            return _has_duck_challenge_html(soup)
        case "bing":
            return _has_bing_challenge_element(soup)


def is_fetch_challenge(html: str) -> bool:
    lowercased_html = html.lower()
    if _has_cloudflare_html_marker(lowercased_html) or _has_google_enablejs_retry(lowercased_html):
        return True
    soup = _parse_html(html)
    return _has_google_challenge_element(soup, html)


def _parse_html(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _extract_lowercased_path(url: str) -> str:
    return urlsplit(url).path.lower()


def _has_engine_challenge_url(engine: EngineName, url: str) -> bool:
    match engine:
        case "google":
            return _has_google_challenge_url(url)
        case "duck":
            return _has_duck_challenge_url(url)
        case "bing":
            return _has_bing_challenge_url(url)


def _has_cloudflare_html_marker(lowercased_html: str) -> bool:
    return any(marker in lowercased_html for marker in _CLOUDFLARE_HTML_MARKERS)


def _has_google_challenge_url(url: str) -> bool:
    return _extract_lowercased_path(url).startswith(_GOOGLE_SORRY_PATH_PREFIX)


def _has_google_enablejs_retry(lowercased_html: str) -> bool:
    if _GOOGLE_ENABLEJS_MARKER not in lowercased_html:
        return False
    return not any(marker in lowercased_html for marker in _GOOGLE_RESULTS_MARKERS)


def _has_google_challenge_element(soup: BeautifulSoup, html: str) -> bool:
    lines = html.split("\n")
    for form in soup.find_all("form"):
        if _get_attr_text(form, "id").lower() == _GOOGLE_CAPTCHA_FORM_ID:
            return True
        if (
            _starts_with(form, lines, '<form action="')
            and _GOOGLE_SORRY_PATH_PREFIX in _get_attr_text(form, "action").lower()
        ):
            return True
    for body in soup.find_all("body"):
        if (
            _starts_with(body, lines, '<body onload="')
            and _GOOGLE_ONLOAD_MARKER in _get_attr_text(body, "onload").lower()
        ):
            return True
    return False


def _starts_with(tag: Tag, lines: list[str], prefix: str) -> bool:
    if tag.sourceline is None or tag.sourcepos is None:
        return False
    line = lines[tag.sourceline - 1]
    return line[tag.sourcepos : tag.sourcepos + len(prefix)].lower() == prefix


def _has_duck_challenge_url(url: str) -> bool:
    path = _extract_lowercased_path(url)
    return any(word in path for word in _DUCK_PATH_WORDS)


def _has_duck_challenge_html(soup: BeautifulSoup) -> bool:
    if _has_duck_challenge_element(soup):
        return True
    return _DUCK_BOTS_TEXT in _extract_visible_text(soup)


def _has_duck_challenge_element(soup: BeautifulSoup) -> bool:
    for form in soup.find_all("form"):
        if _DUCK_ANOMALY_WORD in _get_attr_text(form, "action").lower():
            return True
    for input_tag in soup.find_all("input"):
        if _get_attr_text(input_tag, "name").lower() == _DUCK_CHALLENGE_INPUT_NAME:
            return True
    for div in soup.find_all("div"):
        if _DUCK_ANOMALY_WORD in _get_attr_text(div, "id").lower():
            return True
        if _DUCK_CAPTCHA_WORD in _get_attr_text(div, "class").lower():
            return True
    return False


def _extract_visible_text(soup: BeautifulSoup) -> str:
    for tag in soup.find_all(["script", "style"]):
        tag.decompose()
    return " ".join(soup.get_text().split()).lower()


def _has_bing_challenge_url(url: str) -> bool:
    path = _extract_lowercased_path(url)
    return any(word in path for word in _BING_PATH_WORDS)


def _has_bing_challenge_element(soup: BeautifulSoup) -> bool:
    for div in soup.find_all("div"):
        if _get_class_tokens(div) & _BING_CAPTCHA_CLASSES:
            return True
    return False


def _get_attr_text(tag: Tag, attr_name: str) -> str:
    value = tag.get(attr_name)
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return " ".join(value)


def _get_class_tokens(tag: Tag) -> set[str]:
    value = tag.get("class")
    if value is None:
        return set()
    if isinstance(value, str):
        return {token.lower() for token in value.split()}
    return {token.lower() for token in value}
