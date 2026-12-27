from collections.abc import Callable

from bs4 import BeautifulSoup
from bs4.element import Tag

from monomi.engines.common import (
    EngineName,
    SearchHtml,
    as_search_html,
    normalize_whitespace,
    split_url,
)

_CLOUDFLARE_MARKERS = (
    'id="challenge-running"',
    'id="challenge-form"',
    'id="challenge-stage"',
    'id="challenge-error-text"',
    "<title>just a moment...</title>",
)
_GOOGLE_SORRY_PATH_PREFIX = "/sorry/"
_CAPTCHA_FORM_ID = "captcha-form"
_CAPTCHA_MARKER = "captcha"
_DUCK_PATH_KEYWORDS = ("anomaly", "captcha", "challenge")
_DUCK_TEXT_MARKER = "bots use duckduckgo"
_DUCK_SELECTORS = (
    "form[action*='anomaly' i]",
    "input[name='challenge' i]",
    "div[id*='anomaly' i]",
    "div[class*='captcha' i]",
)
_BING_PATH_KEYWORDS = ("turing", "captcha")
_BING_CAPTCHA_SELECTOR = "div[class~='captcha' i], div[class~='captcha_header' i]"
_STARTPAGE_CAPTCHA_PATH_PREFIX = "/sp/captcha"
_BRAVE_CAPTCHA_PATH_PREFIX = "/captcha"
_BRAVE_TEXT_MARKERS = ("verifying you're not a bot", "switch to traditional captcha")
_AKAMAI_INTERSTITIAL_ID = 'id="sec-if-cpt-container"'
_AKAMAI_BRANDING_MARKERS = ("powered and protected by", "akamai.com/privacy")


def is_cloudflare_challenge(html: str) -> bool:
    lowered = html.lower()
    return any(marker in lowered for marker in _CLOUDFLARE_MARKERS)


def is_google_challenge(url: str, html: str | SearchHtml) -> bool:
    return _url_path(url).startswith(_GOOGLE_SORRY_PATH_PREFIX) or is_google_challenge_html(html)


def is_google_challenge_html(html: str | SearchHtml) -> bool:
    document = as_search_html(html)
    lowered = document.source.lower()
    # Numeric character references and &sol; can hide markers in attributes.
    if (
        _CAPTCHA_MARKER not in lowered
        and _GOOGLE_SORRY_PATH_PREFIX not in lowered
        and "&#" not in lowered
        and "&sol;" not in lowered
    ):
        return False

    soup = document.soup
    forms = soup.find_all("form")
    bodies = soup.find_all("body")
    return any(_is_captcha_form(form) for form in forms) or any(
        _is_captcha_body(body) for body in bodies
    )


def is_duck_challenge(url: str, html: str | SearchHtml) -> bool:
    path = _url_path(url)
    if any(keyword in path for keyword in _DUCK_PATH_KEYWORDS):
        return True
    soup = as_search_html(html).soup
    if any(soup.select_one(selector) is not None for selector in _DUCK_SELECTORS):
        return True
    return _DUCK_TEXT_MARKER in _visible_text(soup).lower()


def is_bing_challenge(url: str, html: str | SearchHtml) -> bool:
    path = _url_path(url)
    if any(keyword in path for keyword in _BING_PATH_KEYWORDS):
        return True
    return as_search_html(html).soup.select_one(_BING_CAPTCHA_SELECTOR) is not None


def is_startpage_challenge(url: str, html: str | SearchHtml) -> bool:
    return _url_path(url).startswith(_STARTPAGE_CAPTCHA_PATH_PREFIX)


def is_brave_challenge(url: str, html: str | SearchHtml) -> bool:
    if _url_path(url).startswith(_BRAVE_CAPTCHA_PATH_PREFIX):
        return True
    text = _visible_text(as_search_html(html).soup).lower()
    return all(marker in text for marker in _BRAVE_TEXT_MARKERS)


def is_akamai_challenge(html: str) -> bool:
    lowered = html.lower()
    if _AKAMAI_INTERSTITIAL_ID not in lowered:
        return False
    return any(marker in lowered for marker in _AKAMAI_BRANDING_MARKERS)


def is_search_challenge(engine: EngineName, url: str, html: str | SearchHtml) -> bool:
    document = as_search_html(html)
    if is_cloudflare_challenge(document.source):
        return True
    return _ENGINE_RULES[engine](url, document)


def is_fetch_challenge(html: str) -> bool:
    return (
        is_cloudflare_challenge(html) or is_google_challenge_html(html) or is_akamai_challenge(html)
    )


_ENGINE_RULES: dict[EngineName, Callable[[str, SearchHtml], bool]] = {
    "google": is_google_challenge,
    "startpage": is_startpage_challenge,
    "duckduckgo": is_duck_challenge,
    "bing": is_bing_challenge,
    "brave": is_brave_challenge,
}


def _url_path(url: str) -> str:
    parts = split_url(url)
    return parts.path.lower() if parts is not None else ""


def _is_captcha_form(form: Tag) -> bool:
    form_id = str(form.get("id") or "").lower()
    action = str(form.get("action") or "").lower()
    return form_id == _CAPTCHA_FORM_ID or _GOOGLE_SORRY_PATH_PREFIX in action


def _is_captcha_body(body: Tag) -> bool:
    return _CAPTCHA_MARKER in str(body.get("onload") or "").lower()


def _visible_text(soup: BeautifulSoup) -> str:
    return normalize_whitespace(soup.get_text())
