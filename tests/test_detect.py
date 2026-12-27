from pathlib import Path
from unittest.mock import patch

import pytest

from monomi.detect import (
    is_akamai_challenge,
    is_bing_challenge,
    is_cloudflare_challenge,
    is_duck_challenge,
    is_fetch_challenge,
    is_google_challenge,
    is_google_challenge_html,
    is_search_challenge,
)
from monomi.engines import ENGINE_ORDER, EngineName
from monomi.engines.common import SearchHtml

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "detect"
NEUTRAL_URL = "https://example.com/page"


def _load_fixture(name: str) -> str:
    return (FIXTURES_DIR / f"{name}.html").read_text(encoding="utf-8")


def test_normal_fixture_is_not_detected_by_any_detector() -> None:
    html = _load_fixture("normal")
    url = "https://example.com/article?q=captcha&mode=challenge&turing=1&path=/sorry/"

    assert not is_cloudflare_challenge(html)
    assert not is_google_challenge_html(html)
    assert not is_google_challenge(url, html)
    assert not is_duck_challenge(url, html)
    assert not is_bing_challenge(url, html)
    assert not is_akamai_challenge(html)
    assert not is_fetch_challenge(html)
    for engine in ENGINE_ORDER:
        assert not is_search_challenge(engine, url, html), f"engine={engine!r}"


def test_cloudflare_fixture_is_detected() -> None:
    html = _load_fixture("cloudflare")

    assert is_cloudflare_challenge(html)


def test_akamai_interstitial_fixture_is_detected() -> None:
    html = _load_fixture("akamai-interstitial")

    assert is_akamai_challenge(html)


@pytest.mark.parametrize(
    "html",
    [
        '<div id="sec-if-cpt-container"><p>Powered and protected by</p></div>',
        '<div id="sec-if-cpt-container"><a href="https://www.akamai.com/privacy">Privacy</a></div>',
        '<DIV ID="SEC-IF-CPT-CONTAINER"><P>POWERED AND PROTECTED BY</P></DIV>',
        (
            '<div class="behavioral-content"><p class="scf-akamai-protected-by">'
            "Powered and protected by</p></div>"
            '<div id="sec-if-cpt-container" role="main" style="display: none"></div>'
        ),
    ],
)
def test_akamai_challenge_requires_interstitial_id_and_branding(html: str) -> None:
    assert is_akamai_challenge(html), f"html={html!r}"
    assert is_fetch_challenge(html)


@pytest.mark.parametrize(
    "html",
    [
        "<p>Powered and protected by</p>",
        '<a href="https://www.akamai.com/privacy">Privacy</a>',
        '<p>Powered and protected by</p><a href="https://www.akamai.com/privacy">Privacy</a>',
        '<div id="sec-if-cpt-container"></div>',
        '<div id="sec-if-cpt-container" role="main" style="display: none"></div>',
        '<div id="sec-cpt-container"><p>Powered and protected by</p></div>',
        '<div class="sec-if-cpt-container"><p>Powered and protected by</p></div>',
        "<div id='sec-if-cpt-container'><p>Powered and protected by</p></div>",
        (
            '<script src="/.well-known/sbsd/8bc546?v=f2eb3a13&amp;t=838980076"></script>'
            '<link rel="stylesheet" href="/BLWLO/b8/xM/fKia/Tr_v_UL/rk/Nzs8bBo5DBA/E1ogV0/JObStX">'
            '<div id="sec-overlay" style="display:none;"><div id="sec-container"></div></div>'
            "<title>Hotels by Hilton</title><main><h1>Hotels by Hilton</h1><p>Book direct.</p></main>"
        ),
    ],
)
def test_akamai_challenge_rejects_branding_or_sensor_without_interstitial_id(html: str) -> None:
    assert not is_akamai_challenge(html), f"html={html!r}"
    assert not is_fetch_challenge(html)


@pytest.mark.parametrize(
    "html",
    [
        '<div id="challenge-running"></div>',
        '<div id="challenge-form"></div>',
        '<div id="challenge-stage"></div>',
        '<p id="challenge-error-text"></p>',
        '<div  id="challenge-running"  ></div>',
        '<DIV ID="CHALLENGE-FORM"></DIV>',
        "<script>const marker = 'id=\"challenge-form\"';</script>",
        "<title>Just a moment...</title>",
        "  <title>Just a moment...</title>  ",
        "<TITLE>JUST A MOMENT...</TITLE>",
        '<script>const t = "<title>Just a moment...</title>";</script>',
    ],
)
def test_cloudflare_challenge_matches_html_markers_and_title(html: str) -> None:
    assert is_cloudflare_challenge(html), f"html={html!r}"
    assert is_search_challenge("bing", NEUTRAL_URL, html)
    assert is_fetch_challenge(html)


@pytest.mark.parametrize(
    "html",
    [
        "<div id='challenge-running'></div>",
        "<div id=challenge-running></div>",
        '<div id = "challenge-running"></div>',
        "<title>Just a moment... - Blog</title>",
        "<p>&lt;title&gt;Just a moment...&lt;/title&gt;</p>",
        '<title lang="en">Just a moment...</title>',
        "<title> Just a moment... </title>",
        '<div id="my-challenge-form"></div>',
        '<div class="challenge-running"></div>',
    ],
)
def test_cloudflare_challenge_ignores_non_matching_html(html: str) -> None:
    assert not is_cloudflare_challenge(html), f"html={html!r}"
    assert not is_search_challenge("bing", NEUTRAL_URL, html)
    assert not is_fetch_challenge(html)


@pytest.mark.parametrize(
    "path",
    sorted(FIXTURES_DIR.glob("*.html")) + sorted(FIXTURES_DIR.with_name("google").glob("*.html")),
    ids=lambda path: path.name,
)
def test_google_challenge_fixtures(path: Path) -> None:
    html = path.read_text(encoding="utf-8")
    expected = path.name == "google-captcha.html"

    assert is_google_challenge_html(html) is expected
    assert is_google_challenge(NEUTRAL_URL, SearchHtml(html)) is expected


def test_google_challenge_skips_parsing_without_markers() -> None:
    html = '<body><form action="/search"></form></body>'
    with patch("monomi.engines.common.BeautifulSoup") as parse:
        assert not is_fetch_challenge(html)
        assert not is_search_challenge("google", NEUTRAL_URL, SearchHtml(html))
        parse.assert_not_called()


def test_google_bootstrap_shell_is_not_detected() -> None:
    html = _load_fixture("google-bootstrap")
    url = "https://www.google.com/search?q=weather+tokyo"

    assert not is_google_challenge_html(html)
    assert not is_google_challenge(url, html)
    assert not is_search_challenge("google", url, html)
    assert not is_fetch_challenge(html)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.google.com/sorry/",
        "https://www.google.com/sorry/index",
        "https://www.google.com/SORRY/Index",
    ],
)
def test_google_challenge_detects_sorry_url_prefix(url: str) -> None:
    assert is_google_challenge(url, ""), f"url={url!r}"


@pytest.mark.parametrize(
    "url",
    [
        "https://www.google.com/search?q=/sorry/",
        "https://www.google.com/prefix/sorry/index",
    ],
)
def test_google_challenge_ignores_non_prefix_sorry_urls(url: str) -> None:
    assert not is_google_challenge(url, ""), f"url={url!r}"


@pytest.mark.parametrize(
    "html",
    [
        '<form id="captcha-form"></form>',
        '<form method="post" id="captcha-form" action="/index"></form>',
        '<FORM ID="CAPTCHA-FORM"></FORM>',
        '<form id="captcha&#45;form"></form>',
        '<form id="cap&#116;cha-form"></form>',
        '<form action="&sol;sorry&sol;index"></form>',
        '<body onload="captch&#x61;()"></body>',
        '<form action="/sorry/index" method="post"></form>',
        '<FORM ACTION="https://www.google.com/SORRY/index" METHOD="POST"></FORM>',
        "<form action='/sorry/index'></form>",
        '<form method="post" action="/sorry/index"></form>',
        '<form  action="/sorry/index"></form>',
        '<form action="/"></form><form id="plain" action="/sorry/"></form>',
        "<body onload=\"document.getElementById('captcha').focus()\"></body>",
        '<BODY ONLOAD="solveCAPTCHA()"></BODY>',
        "<body onload='captcha()'></body>",
        '<body onload ="captcha()"></body>',
        '<body class="plain" onload="captcha()"></body>',
    ],
)
def test_google_challenge_html_detects_captcha_forms_and_captcha_bodies(html: str) -> None:
    assert is_google_challenge_html(html), f"html={html!r}"
    assert is_search_challenge("google", NEUTRAL_URL, html)
    assert is_fetch_challenge(html)


@pytest.mark.parametrize(
    "html",
    [
        '<div id="captcha-form"></div>',
        '<p>&lt;form id="captcha-form"&gt;</p>',
        "<script>const tag = '<form id=\"captcha-form\">';</script>",
        "<div data-html='<form id=\"captcha-form\">'></div>",
        "<div data-html='<form action=\"/sorry/index\"></form>'></div>",
        '<!-- <form id="captcha-form"></form> -->',
        '<form action="/search"><input name="q" value="/sorry/"></form>',
        '<div action="/sorry/index"></div>',
        '<form action="/" data-url="/sorry/"></form>',
        '<!-- <form action="/sorry/index"></form> -->',
        '<div onload="captcha()"></div>',
        '<body class="captcha"></body>',
        '<body onload="start()" class="captcha"></body>',
        "<script>const tag = '<body onload=\"captcha()\">';</script>",
        '<noscript><iframe src="/httpservice/retry/enablejs?sei=abc"></iframe></noscript>',
        '<IFRAME SRC="/HTTPSERVICE/RETRY/ENABLEJS"></IFRAME>',
    ],
)
def test_google_challenge_html_rejects_false_positives(html: str) -> None:
    assert not is_google_challenge_html(html), f"html={html!r}"
    assert not is_search_challenge("google", NEUTRAL_URL, html)
    assert not is_fetch_challenge(html)


def test_duck_anomaly_fixture_is_detected() -> None:
    html = _load_fixture("duck-anomaly")

    assert is_duck_challenge(NEUTRAL_URL, html)


@pytest.mark.parametrize(
    "html",
    [
        '<form action="/anomaly.js"></form>',
        '<FORM ACTION="/ANOMALY.JS"></FORM>',
        '<input name="challenge">',
        '<INPUT NAME="CHALLENGE">',
        '<div id="anomaly-modal"></div>',
        '<DIV ID="ANOMALY-BOX"></DIV>',
        '<div class="captcha-box"></div>',
        '<DIV CLASS="MY-CAPTCHA-WRAPPER"></DIV>',
        "<p>Unfortunately, bots use DuckDuckGo too.</p>",
        "<P>BOTS USE DUCKDUCKGO TOO</P>",
        "<p><b>bots</b> use DuckDuckGo too.</p>",
        "<p>bots\n   use\tDuckDuckGo too.</p>",
        "<p>bots use Duck<b>Duck</b>Go</p>",
        '<input name="chall&#101;nge">',
    ],
)
def test_duck_challenge_detects_html_markers_and_visible_text(html: str) -> None:
    assert is_duck_challenge(NEUTRAL_URL, html), f"html={html!r}"


@pytest.mark.parametrize(
    "url",
    [
        "https://duckduckgo.com/anomaly.js",
        "https://duckduckgo.com/CAPTCHA",
        "https://duckduckgo.com/Challenge/v1",
    ],
)
def test_duck_challenge_detects_path_keywords(url: str) -> None:
    assert is_duck_challenge(url, ""), f"url={url!r}"


@pytest.mark.parametrize(
    "html",
    [
        "<script>const message = 'bots use DuckDuckGo too';</script>",
        "<style>/* bots use DuckDuckGo too */ .a { color: red; }</style>",
        '<p title="bots use DuckDuckGo">Ordinary content</p>',
        "<!-- bots use DuckDuckGo -->",
        '<span class="captcha">Not a div</span>',
        '<input name="challenge-token">',
    ],
)
def test_duck_challenge_rejects_non_matching_html(html: str) -> None:
    assert not is_duck_challenge(NEUTRAL_URL, html), f"html={html!r}"


@pytest.mark.parametrize("engine", ["duckduckgo", "brave"])
def test_text_challenges_ignore_script_and_style_without_removing_them(engine: EngineName) -> None:
    html = SearchHtml(
        "<script>bots use DuckDuckGo</script>"
        "<style>Verifying you're not a bot. Switch to traditional CAPTCHA</style>"
    )

    assert not is_search_challenge(engine, NEUTRAL_URL, html)
    assert html.soup.select_one("script + style") is not None


def test_bing_captcha_fixture_is_detected() -> None:
    html = _load_fixture("bing-captcha")

    assert is_bing_challenge(NEUTRAL_URL, html)


@pytest.mark.parametrize(
    "html",
    [
        '<div class="captcha"></div>',
        '<div class="captcha_header"></div>',
        '<div class="outer CAPTCHA inner"></div>',
        '<DIV CLASS="CAPTCHA_HEADER"></DIV>',
        '<div class="cap&#116;cha"></div>',
    ],
)
def test_bing_challenge_detects_captcha_divs(html: str) -> None:
    assert is_bing_challenge(NEUTRAL_URL, html), f"html={html!r}"


@pytest.mark.parametrize(
    "url",
    [
        "https://www.bing.com/turing",
        "https://www.bing.com/TURING/verify",
        "https://www.bing.com/captcha",
    ],
)
def test_bing_challenge_detects_path_keywords(url: str) -> None:
    assert is_bing_challenge(url, ""), f"url={url!r}"


@pytest.mark.parametrize(
    "html",
    [
        '<div class="captcha-box"></div>',
        '<div class="captcha_header_v2"></div>',
        '<span class="captcha"></span>',
    ],
)
def test_bing_challenge_rejects_non_matching_classes_and_tags(html: str) -> None:
    assert not is_bing_challenge(NEUTRAL_URL, html), f"html={html!r}"


@pytest.mark.parametrize(
    ("engine", "url"),
    [
        ("startpage", "https://www.startpage.com/SP/Captcha/verify"),
        ("brave", "https://search.brave.com/CAPTCHA"),
    ],
)
def test_search_detects_captcha_path_prefix(engine: EngineName, url: str) -> None:
    assert is_search_challenge(engine, url, "")


def test_startpage_waits_during_proof_of_work() -> None:
    url = "https://www.startpage.com/sp/search?query=/sp/captcha"
    assert not is_search_challenge("startpage", url, "<title>Proof of Work</title>")


@pytest.mark.parametrize(
    "html",
    [
        "Verifying you're not a bot",
        "Switch to traditional CAPTCHA",
        "Verifying you're not a bot<script>Switch to traditional CAPTCHA</script>",
        "<style>Verifying you're not a bot</style>Switch to traditional CAPTCHA",
    ],
)
def test_brave_requires_both_markers_in_visible_text(html: str) -> None:
    assert not is_search_challenge("brave", "https://search.brave.com/search?q=/captcha", html)


@pytest.mark.parametrize("engine", ENGINE_ORDER)
def test_search_challenge_always_applies_cloudflare_rule(engine: EngineName) -> None:
    html = _load_fixture("cloudflare")

    assert is_search_challenge(engine, NEUTRAL_URL, html), f"engine={engine!r}"


@pytest.mark.parametrize(
    ("target_engine", "url", "html"),
    [
        ("google", "https://www.google.com/sorry/index", ""),
        ("duckduckgo", NEUTRAL_URL, '<input name="challenge">'),
        ("duckduckgo", "https://duckduckgo.com/anomaly.js", ""),
        ("bing", "https://www.bing.com/turing", ""),
        (
            "brave",
            NEUTRAL_URL,
            "<p>Verifying YOU&#39;RE not a bot</p><button>Switch to traditional CAPTCHA</button>",
        ),
    ],
)
def test_search_challenge_isolates_engine_specific_rules(
    target_engine: EngineName,
    url: str,
    html: str,
) -> None:
    assert is_search_challenge(target_engine, url, html)
    for other_engine in ENGINE_ORDER:
        if other_engine == target_engine:
            continue
        assert not is_search_challenge(other_engine, url, html), (
            f"target={target_engine!r} other={other_engine!r}"
        )


@pytest.mark.parametrize("fixture_name", ["cloudflare", "google-captcha", "akamai-interstitial"])
def test_fetch_challenge_detects_cloudflare_google_and_akamai_html(fixture_name: str) -> None:
    html = _load_fixture(fixture_name)

    assert is_fetch_challenge(html), f"fixture={fixture_name}"


@pytest.mark.parametrize("fixture_name", ["normal", "duck-anomaly", "bing-captcha"])
def test_fetch_challenge_ignores_normal_duck_and_bing_html(fixture_name: str) -> None:
    html = _load_fixture(fixture_name)

    assert not is_fetch_challenge(html), f"fixture={fixture_name}"
