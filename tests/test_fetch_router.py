import os
from pathlib import Path
from typing import Any

import pytest

from stealthweb.fetch.router import X_FUNCTION_PAGES, route_url, validate_fetch_url
from stealthweb.fetch.types import InvalidFetchUrlError


@pytest.mark.parametrize(
    "valid_url",
    [
        "https://example.com",
        "http://example.com/path?query=1#fragment",
        "HTTPS://EXAMPLE.COM/Upper",
        "http://localhost:8080/test",
        "https://[::1]:8443/ipv6",
        "https://user:pass@example.com/auth",
    ],
)
def test_validate_fetch_url_accepts_absolute_http_and_https_urls(valid_url: str) -> None:
    assert validate_fetch_url(valid_url) == valid_url


@pytest.mark.parametrize(
    "invalid_url",
    [
        "",
        "   ",
        " https://example.com",
        "https://example.com ",
        "example.com/path",
        "/relative/path",
        "ftp://example.com/file",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http:example.com",
        "http://",
        "https:///only-path",
        "https://:8080/no-host",
        "https://example.com:abc/bad-port",
        "https://example.com:99999/out-of-range-port",
        "https://[::1/path",
        "http://[not-an-ip]/",
        "https://bad host/path",
        "https://bad\\host/path",
        "https://example.com/\nnewline",
    ],
)
def test_validate_fetch_url_rejects_invalid_urls(invalid_url: str) -> None:
    with pytest.raises(InvalidFetchUrlError):
        validate_fetch_url(invalid_url)


def test_hackernews_preserves_id_as_one_query_value() -> None:
    url = "https://news.ycombinator.com/item?id=a%26b%3Dc%23d"
    route = route_url(url)
    assert route.normalized_url == url
    assert route.params == {"item_id": "a&b=c#d"}


def test_x_function_pages_contains_all_sixteen_spec_names() -> None:
    expected_pages = {
        "home",
        "explore",
        "notifications",
        "messages",
        "settings",
        "search",
        "i",
        "compose",
        "intent",
        "hashtag",
        "about",
        "privacy",
        "tos",
        "login",
        "signup",
        "logout",
    }
    assert X_FUNCTION_PAGES == expected_pages


@pytest.mark.parametrize(
    ("input_url", "expected_normalized_url", "expected_params"),
    [
        (
            "https://www.reddit.com/r/python/comments/1abc23/",
            "https://www.reddit.com/r/python/comments/1abc23/",
            {"subreddit": "python", "post_id": "1abc23"},
        ),
        (
            "http://old.reddit.com/r/Python/comments/1abc23/my_post_slug?sort=top",
            "https://www.reddit.com/r/Python/comments/1abc23/my_post_slug/",
            {"subreddit": "Python", "post_id": "1abc23", "slug": "my_post_slug"},
        ),
        (
            "https://reddit.com/r/rust/comments/abc999/title_slug/comment123/extra",
            "https://www.reddit.com/r/rust/comments/abc999/title_slug/",
            {"subreddit": "rust", "post_id": "abc999", "slug": "title_slug"},
        ),
        (
            "https://www.reddit.com/r/python/comments/1abc23/.rss",
            "https://www.reddit.com/r/python/comments/1abc23/",
            {"subreddit": "python", "post_id": "1abc23"},
        ),
    ],
)
def test_route_url_matches_reddit_posts_and_normalizes_permalink(
    input_url: str,
    expected_normalized_url: str,
    expected_params: dict[str, str],
) -> None:
    route = route_url(input_url)
    assert route.backends == ("reddit",)
    assert route.normalized_url == expected_normalized_url
    assert route.params == expected_params
    assert route.input_url == input_url


@pytest.mark.parametrize(
    ("input_url", "expected_question_id"),
    [
        ("https://stackoverflow.com/questions/123456", "123456"),
        ("https://www.stackoverflow.com/questions/987654/some-slug", "987654"),
        ("http://stackoverflow.com/questions/42/slug/extra/segments#99", "42"),
    ],
)
def test_route_url_matches_stackoverflow_questions(
    input_url: str,
    expected_question_id: str,
) -> None:
    route = route_url(input_url)
    assert route.backends == ("stackoverflow", "camoufox")
    assert route.normalized_url == f"https://stackoverflow.com/questions/{expected_question_id}"
    assert route.params == {"question_id": expected_question_id}


@pytest.mark.parametrize(
    ("hostname", "site"),
    [
        ("meta.stackoverflow.com", "meta.stackoverflow"),
        ("ja.stackoverflow.com", "ja.stackoverflow"),
        ("superuser.com", "superuser"),
        ("mathoverflow.net", "mathoverflow.net"),
        ("unix.stackexchange.com", "unix"),
        ("unix.meta.stackexchange.com", "unix.meta"),
    ],
)
def test_route_url_normalizes_stackexchange_question(hostname: str, site: str) -> None:
    url = f"http://{hostname}/questions/123/slug?x=1#456"
    route = route_url(url)
    assert route.backends == ("stackexchange", "camoufox")
    assert route.normalized_url == f"https://{hostname}/questions/123"
    assert route.params == {"site": site, "question_id": "123"}
    assert route.input_url == url


@pytest.mark.parametrize("project", ["alice/tool", "org/sub-group/team/tool.py"])
@pytest.mark.parametrize(
    ("path_section", "api_section"),
    [
        ("issues", "issues"),
        ("work_items", "issues"),
        ("merge_requests", "merge_requests"),
        (None, None),
    ],
)
def test_route_url_matches_gitlab_project_and_threads(
    project: str, path_section: str | None, api_section: str | None
) -> None:
    path = f"{project}/-/{path_section}/007" if path_section else project
    url = f"https://gitlab.com/{path}/?foo=bar#note_1"
    route = route_url(url)
    assert route.backends == ("gitlab", "camoufox")
    params = {"project": project}
    if api_section:
        params.update(section=api_section, iid="7")
    assert route.params == params
    assert route.input_url == url


def test_route_url_matches_devto_article() -> None:
    url = "https://dev.to/my_org/my-article-2ev8?ref=home"
    route = route_url(url)
    assert route.backends == ("devto", "camoufox")
    assert route.params == {"author": "my_org", "slug": "my-article-2ev8"}
    assert route.input_url == url


@pytest.mark.parametrize(
    ("input_url", "expected_video_id"),
    [
        ("https://youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s", "dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?list=PL1&v=abc_123-XYZ", "abc_123-XYZ"),
        ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/dQw4w9WgXcQ/extra", "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ?si=sharetoken", "dQw4w9WgXcQ"),
    ],
)
def test_route_url_matches_youtube_videos(input_url: str, expected_video_id: str) -> None:
    route = route_url(input_url)
    assert route.backends == ("youtube",)
    assert route.normalized_url == f"https://www.youtube.com/watch?v={expected_video_id}"
    assert route.params == {"video_id": expected_video_id}


@pytest.mark.parametrize(
    ("input_url", "expected_user", "expected_tweet_id"),
    [
        ("https://x.com/alice/status/1234567890", "alice", "1234567890"),
        ("https://www.x.com/alice/statuses/1234567890/photo/1", "alice", "1234567890"),
        ("https://mobile.twitter.com/Bob_42/status/999?s=20", "Bob_42", "999"),
        ("https://twitter.com/www_user/status/777", "www_user", "777"),
        ("https://www.twitter.com/search/status/555", "search", "555"),
    ],
)
def test_route_url_matches_x_tweets(
    input_url: str,
    expected_user: str,
    expected_tweet_id: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("stealthweb.paths.get_cache_dir", lambda: tmp_path)
    route = route_url(input_url)
    assert route.backends == ("fxtwitter", "twifork")
    assert route.normalized_url == f"https://x.com/{expected_user}/status/{expected_tweet_id}"
    assert route.params == {
        "twitter_kind": "tweet",
        "user": expected_user,
        "tweet_id": expected_tweet_id,
    }


def test_x_tweet_tries_public_api_first_when_cookie_stat_is_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("stealthweb.paths.get_cache_dir", lambda: tmp_path)
    cookie_path = tmp_path / "twitter-cookies.json"
    original_stat = os.stat

    def stat_except_cookies(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if path == cookie_path:
            raise PermissionError(13, "Permission denied")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat_except_cookies)
    route = route_url("https://x.com/alice/status/123")
    assert route.backends == ("fxtwitter", "twifork")


@pytest.mark.parametrize(
    ("input_url", "expected_query"),
    [
        ("https://x.com/search?q=python+cli&f=live", "python cli"),
        ("https://twitter.com/search/?q=stealthweb", "stealthweb"),
        ("https://x.com/search?q", ""),
        ("https://x.com/search?q=&q=second", ""),
        ("https://x.com/search?q=+++", "   "),
        ("https://mobile.x.com/search/top?q=camoufox", "camoufox"),
    ],
)
def test_route_url_matches_x_search_and_keeps_input_url(
    input_url: str,
    expected_query: str,
) -> None:
    route = route_url(input_url)
    assert route.backends == ("twifork",)
    assert route.normalized_url == input_url
    assert route.params == {"twitter_kind": "search", "search_query": expected_query}


@pytest.mark.parametrize(
    ("input_url", "expected_user"),
    [
        ("https://x.com/alice", "alice"),
        ("https://twitter.com/alice/", "alice"),
        ("https://mobile.x.com/searching?q=ignored", "searching"),
    ],
)
def test_route_url_matches_x_user_pages_and_keeps_input_url(
    input_url: str,
    expected_user: str,
) -> None:
    route = route_url(input_url)
    assert route.backends == ("twifork",)
    assert route.normalized_url == input_url
    assert route.params == {"twitter_kind": "user", "user": expected_user}


@pytest.mark.parametrize("function_page", sorted(X_FUNCTION_PAGES))
def test_route_url_excludes_x_function_pages_from_user_route(function_page: str) -> None:
    lower_route = route_url(f"https://x.com/{function_page}")
    upper_route = route_url(f"https://x.com/{function_page.upper()}")
    assert lower_route.backends == ("rss", "camoufox")
    assert upper_route.backends == ("rss", "camoufox")


def test_route_url_rejects_multi_segment_x_user_paths() -> None:
    route = route_url("https://x.com/alice/followers")
    assert route.backends == ("rss", "camoufox")


@pytest.mark.parametrize(
    ("input_url", "expected_normalized_url", "expected_params"),
    [
        (
            "https://github.com/octocat/hello-world",
            "https://github.com/octocat/hello-world",
            {"github_kind": "repo", "owner": "octocat", "repo": "hello-world"},
        ),
        (
            "https://www.github.com/octocat/hello-world/?tab=readme",
            "https://github.com/octocat/hello-world",
            {"github_kind": "repo", "owner": "octocat", "repo": "hello-world"},
        ),
        (
            "https://github.com/octocat/hello-world/issues/42",
            "https://github.com/octocat/hello-world/issues/42",
            {
                "github_kind": "issue",
                "owner": "octocat",
                "repo": "hello-world",
                "number": "42",
            },
        ),
        (
            "https://www.github.com/octocat/hello-world/pull/108/files?w=1",
            "https://github.com/octocat/hello-world/pull/108",
            {
                "github_kind": "pull",
                "owner": "octocat",
                "repo": "hello-world",
                "number": "108",
            },
        ),
        (
            "https://github.com/octocat/hello-world/discussions/7/comments",
            "https://github.com/octocat/hello-world/discussions/7",
            {
                "github_kind": "discussion",
                "owner": "octocat",
                "repo": "hello-world",
                "number": "7",
            },
        ),
    ],
)
def test_route_url_matches_github_repos_and_items(
    input_url: str,
    expected_normalized_url: str,
    expected_params: dict[str, str],
) -> None:
    route = route_url(input_url)
    assert route.backends == ("github", "camoufox")
    assert route.normalized_url == expected_normalized_url
    assert route.params == expected_params


@pytest.mark.parametrize(
    "non_matching_github_url",
    [
        "https://github.com/octocat",
        "https://github.com/octocat/hello-world/tree/main",
        "https://github.com/octocat/hello-world/blob/main/README.md",
        "https://github.com/octocat/hello-world/issues",
        "https://github.com/octocat/hello-world/issues/new",
        "https://github.com/octocat/hello-world/issues/0",
    ],
)
def test_route_url_falls_back_for_other_github_paths(non_matching_github_url: str) -> None:
    route = route_url(non_matching_github_url)
    assert route.backends == ("rss", "camoufox")


@pytest.mark.parametrize(
    ("input_url", "expected_item_id"),
    [
        ("https://news.ycombinator.com/item?id=12345678", "12345678"),
        ("http://news.ycombinator.com/item/?id=99&p=2", "99"),
        ("https://news.ycombinator.com/item?id=abc", "abc"),
        ("https://news.ycombinator.com/item?id=", ""),
        ("https://news.ycombinator.com/item?id&id=1", ""),
    ],
)
def test_route_url_matches_hackernews_items(input_url: str, expected_item_id: str) -> None:
    route = route_url(input_url)
    assert route.backends == ("hackernews",)
    assert route.normalized_url == f"https://news.ycombinator.com/item?id={expected_item_id}"
    assert route.params == {"item_id": expected_item_id}


@pytest.mark.parametrize(
    ("input_url", "expected_normalized_url", "expected_params"),
    [
        (
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
            {"lang": "en", "title": "Python_(programming_language)"},
        ),
        (
            "https://ja.wikipedia.org/wiki/%E6%97%A5%E6%9C%AC/extra?oldid=1",
            "https://ja.wikipedia.org/wiki/%E6%97%A5%E6%9C%AC",
            {"lang": "ja", "title": "日本"},
        ),
    ],
)
def test_route_url_matches_wikipedia_articles(
    input_url: str,
    expected_normalized_url: str,
    expected_params: dict[str, str],
) -> None:
    route = route_url(input_url)
    assert route.backends == ("wikipedia",)
    assert route.normalized_url == expected_normalized_url
    assert route.params == expected_params


@pytest.mark.parametrize(
    ("input_url", "expected_arxiv_id"),
    [
        ("https://arxiv.org/abs/2401.12345", "2401.12345"),
        ("https://arxiv.org/abs/2401.12345v2", "2401.12345"),
        ("https://arxiv.org/abs/2401.12345v12/extra", "2401.12345"),
        ("https://arxiv.org/abs/hep-th/9901001v1", "hep-th/9901001"),
        ("https://arxiv.org/abs/math.GT/0309136v3/more", "math.GT/0309136"),
    ],
)
def test_route_url_matches_arxiv_new_and_old_ids(
    input_url: str,
    expected_arxiv_id: str,
) -> None:
    route = route_url(input_url)
    assert route.backends == ("arxiv",)
    assert route.normalized_url == f"https://arxiv.org/abs/{expected_arxiv_id}"
    assert route.params == {"arxiv_id": expected_arxiv_id}


@pytest.mark.parametrize(
    "generic_url",
    [
        "https://example.com/blog/post",
        "https://reddit.com/r//comments/abc",
        "https://reddit.com/r/python//comments/abc",
        "https://stackoverflow.com/questions//123",
        "https://youtube.com/shorts//video",
        "https://youtu.be//video",
        "https://x.com/",
        "https://x.com//alice",
        "https://x.com//status/42",
        "https://x.com/alice//status/42",
        "https://github.com/octocat//repo",
        "https://github.com//repo",
        "https://github.com/octocat//issues/5",
        "https://github.com/octocat/repo/issues//5",
        "https://en.wikipedia.org/wiki//Example",
        "https://arxiv.org/abs/hep-th//9901001",
        "https://notreddit.com/r/python/comments/abc123/",
        "https://www.reddit.com/r/python/comments/not-alnum/",
        "https://stackoverflow.com/questions/tagged/python",
        "https://unknown.stackexchange.com/questions/12345",
        "https://superuser.com/questions/tagged/python",
        "https://gitlab.example.com/org/project",
        "https://gitlab.com/group//project",
        "https://gitlab.com/users/sign_in",
        "https://gitlab.com/explore/projects",
        "https://gitlab.com/api/v4/projects",
        "https://gitlab.com/groups/org/subgroup",
        "https://gitlab.com/group/project/blob/main/README.md",
        "https://gitlab.com/group/project.git",
        "https://gitlab.com/group/../project",
        "https://gitlab.com/group/project.atom",
        "https://gitlab.com/group/project/-/issues.atom",
        "https://gitlab.com/group/project/-/tree/main",
        "https://gitlab.com/group/project/-/issues/0",
        "https://gitlab.com/group/project/-/work_items/0",
        "https://gitlab.com/group/project/-/work_items/3/extra",
        "https://gitlab.com/group/project/-/merge_requests/1/diffs",
        "https://gitlab.com/group/project/-/issues/3/extra",
        "https://gitlab.com/group/project/-/issues/3.atom",
        "https://dev.to/feed/alice",
        "https://dev.to/t/python",
        "https://dev.to/alice",
        "https://dev.to/alice/article/comments",
        "https://dev.to//article",
        "https://dev.to/alice/..",
        "https://www.youtube.com/watch",
        "https://www.youtube.com/channel/UC123",
        "https://x.com/search",
        "https://x.com/alice/status/notanumber",
        "https://news.ycombinator.com/item",
        "https://www.wikipedia.org/wiki/Python",
        "https://en.wikipedia.org/wiki/",
        "https://arxiv.org/pdf/2401.12345",
        "https://arxiv.org/abs/invalid-id",
    ],
)
def test_route_url_falls_back_to_rss_and_camoufox(generic_url: str) -> None:
    route = route_url(generic_url)
    assert route.backends == ("rss", "camoufox")
    assert route.normalized_url == generic_url
    assert route.params == {}
    assert route.input_url == generic_url
