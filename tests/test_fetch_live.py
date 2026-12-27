from __future__ import annotations

import pytest

from monomi.fetch.runner import execute_fetch

"""Live smoke tests: fetch real sites over the network. Run with -m live."""


@pytest.mark.live
@pytest.mark.parametrize(
    ("url", "expected_backend"),
    [
        pytest.param("https://www.youtube.com/watch?v=jNQXAC9IVRw", "youtube", id="youtube"),
        pytest.param("https://github.com/python/cpython", "github", id="github-repo"),
        pytest.param("https://gitlab.com/gitlab-org/gitlab", "gitlab", id="gitlab-project"),
        pytest.param(
            "https://stackoverflow.com/questions/52704/how-do-i-undo-the-most-recent-commits-in-git",
            "stackoverflow",
            id="stackoverflow-question",
        ),
        pytest.param("https://news.ycombinator.com/item?id=8863", "hackernews", id="hackernews"),
        pytest.param(
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
            "wikipedia",
            id="wikipedia",
        ),
        pytest.param("https://arxiv.org/abs/1706.03762", "arxiv", id="arxiv"),
        pytest.param("https://dev.to/ben/long-live-rails-3p21", "devto", id="devto"),
        pytest.param("https://hnrss.org/frontpage", "rss", id="rss-feed"),
    ],
)
async def test_live_site_backend_returns_parsed_content(url: str, expected_backend: str) -> None:
    response = await execute_fetch(url)

    assert response.backend == expected_backend
    assert response.title is not None
    assert response.body


@pytest.mark.live
async def test_live_camoufox_backend_returns_html() -> None:
    response = await execute_fetch("https://example.com/", html=True)

    assert response.backend == "camoufox"
    assert response.body
