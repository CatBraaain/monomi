import httpx
import pytest

from stealthserp.fetch.arxiv import fetch_arxiv
from stealthserp.fetch.format import extract_title_from_markdown
from stealthserp.fetch.router import route_url
from stealthserp.fetch.types import BackendFailedError

ARXIV_ATOM_WITH_COMMENT = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <title type="html">ArXiv Query: id_list=2401.12345</title>
  <entry>
    <id>http://arxiv.org/abs/2401.12345v2</id>
    <updated>2024-02-01T12:00:00Z</updated>
    <published>2024-01-23T18:00:00Z</published>
    <title>Attention Is All You
      Need &amp; More</title>
    <summary>  We propose a simple
      network architecture.  </summary>
    <author><name>Alice Smith</name></author>
    <author><name>Bob Jones</name></author>
    <arxiv:comment>15 pages, 4 figures</arxiv:comment>
    <arxiv:primary_category term="cs.CL" scheme="http://arxiv.org/schemas/atom"/>
    <category term="cs.CL" scheme="http://arxiv.org/schemas/atom"/>
    <category term="cs.LG" scheme="http://arxiv.org/schemas/atom"/>
  </entry>
</feed>
"""

ARXIV_ATOM_WITHOUT_COMMENT = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/math.GT/0309136v1</id>
    <updated>2003-09-10T00:00:00Z</updated>
    <published>2003-09-09T00:00:00Z</published>
    <title>Geometric Topology Notes</title>
    <summary>Short abstract.</summary>
    <author><name>Carol Lee</name></author>
    <category term="math.GT"/>
  </entry>
</feed>
"""


async def test_fetch_arxiv_parses_atom_entry_with_comment() -> None:
    seen_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_params.append(dict(request.url.params))
        return httpx.Response(200, text=ARXIV_ATOM_WITH_COMMENT)

    route = route_url("https://arxiv.org/abs/2401.12345v2")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_arxiv(route, client=client)

    assert seen_params == [{"id_list": "2401.12345"}]
    assert outcome.url == "https://arxiv.org/abs/2401.12345"
    assert extract_title_from_markdown(outcome.body) == "Attention Is All You Need & More"
    expected_body = (
        "# Attention Is All You Need & More\n\n"
        "- Authors: Alice Smith, Bob Jones\n"
        "- URL: https://arxiv.org/abs/2401.12345\n"
        "- Published: 2024-01-23T18:00:00Z\n"
        "- Updated: 2024-02-01T12:00:00Z\n"
        "- Categories: cs.CL, cs.LG\n"
        "- Comments: 15 pages, 4 figures\n\n"
        "## Abstract\n\n"
        "We propose a simple network architecture."
    )
    assert outcome.body == expected_body


async def test_fetch_arxiv_omits_comments_when_absent_and_supports_old_id() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=ARXIV_ATOM_WITHOUT_COMMENT)

    route = route_url("https://arxiv.org/abs/math.GT/0309136v1")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_arxiv(route, client=client)

    assert "- Comments:" not in outcome.body
    expected_body = (
        "# Geometric Topology Notes\n\n"
        "- Authors: Carol Lee\n"
        "- URL: https://arxiv.org/abs/math.GT/0309136\n"
        "- Published: 2003-09-09T00:00:00Z\n"
        "- Updated: 2003-09-10T00:00:00Z\n"
        "- Categories: math.GT\n\n"
        "## Abstract\n\n"
        "Short abstract."
    )
    assert outcome.body == expected_body


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (
            "<summary>Summary</summary>",
            "- URL: https://arxiv.org/abs/2401.12345\n\n## Abstract\n\nSummary",
        ),
        (
            "<title>Notes</title>",
            "# Notes\n\n- URL: https://arxiv.org/abs/2401.12345\n\n## Abstract",
        ),
    ],
)
async def test_fetch_arxiv_omits_unavailable_fields(entry: str, expected: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=f"<feed><entry>{entry}</entry></feed>")

    route = route_url("https://arxiv.org/abs/2401.12345")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await fetch_arxiv(route, client=client)

    assert outcome.body == expected


async def test_fetch_arxiv_fails_on_empty_feed() -> None:
    empty_feed = '<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"/>'

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=empty_feed)

    route = route_url("https://arxiv.org/abs/2401.99999")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_arxiv(route, client=client)

    assert "no entry" in exc_info.value.error


async def test_fetch_arxiv_fails_on_api_error_entry() -> None:
    error_feed = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://arxiv.org/api/errors#incorrect_id_format</id>
        <title>Error</title>
        <summary>incorrect id format for 2401.99999</summary>
      </entry>
    </feed>
    """

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=error_feed)

    route = route_url("https://arxiv.org/abs/2401.99999")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BackendFailedError) as exc_info:
            await fetch_arxiv(route, client=client)

    assert exc_info.value.error == "error: incorrect id format for 2401.99999"


async def test_fetch_arxiv_fails_on_malformed_xml_http_error_and_timeout() -> None:
    route = route_url("https://arxiv.org/abs/2401.12345")

    def malformed_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<feed><unclosed>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(malformed_handler)) as client:
        with pytest.raises(BackendFailedError) as xml_exc:
            await fetch_arxiv(route, client=client)
    assert xml_exc.value.error.startswith("error: ")

    def http_error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(http_error_handler)) as client:
        with pytest.raises(BackendFailedError) as http_exc:
            await fetch_arxiv(route, client=client)
    assert http_exc.value.error == "http 503"

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("arxiv timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        with pytest.raises(BackendFailedError) as timeout_exc:
            await fetch_arxiv(route, client=client)
    assert timeout_exc.value.error == "timeout"
