import os
import re
from urllib.parse import SplitResult, parse_qs, unquote, urlencode, urlsplit

from stealthweb.fetch.stackexchange_sites import stackexchange_site
from stealthweb.fetch.types import InvalidFetchUrlError, RouteMatch
from stealthweb.paths import get_twitter_cookies_path

X_FUNCTION_PAGES: frozenset[str] = frozenset(
    {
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
)

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_YOUTUBE_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"})
_X_HOSTS = frozenset(
    {
        "x.com",
        "www.x.com",
        "mobile.x.com",
        "twitter.com",
        "www.twitter.com",
        "mobile.twitter.com",
    }
)
_GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})
_GITHUB_SECTION_KINDS = {
    "issues": "issue",
    "pull": "pull",
    "discussions": "discussion",
}
_GITLAB_TOP_LEVEL_ROUTES = frozenset(
    [
        "-",
        ".well-known",
        "404.html",
        "422.html",
        "500.html",
        "502.html",
        "503.html",
        "admin",
        "api",
        "apple-touch-icon.png",
        "assets",
        "dashboard",
        "deploy.html",
        "explore",
        "favicon.ico",
        "favicon.png",
        "groups",
        "health_check",
        "help",
        "import",
        "jwt",
        "login",
        "o",
        "oauth",
        "profile",
        "projects",
        "public",
        "robots.txt",
        "s",
        "search",
        "sitemap",
        "sitemap.xml",
        "sitemap.xml.gz",
        "slash-command-logo.png",
        "snippets",
        "unsubscribes",
        "uploads",
        "users",
        "v2",
    ]
)
_GITLAB_WILDCARD_ROUTES = frozenset(
    [
        "badges",
        "blame",
        "blob",
        "builds",
        "commits",
        "create",
        "create_dir",
        "edit",
        "files",
        "find_file",
        "new",
        "preview",
        "raw",
        "refs",
        "tree",
        "update",
        "wikis",
    ]
)
_WIKIPEDIA_NON_LANG_SUBDOMAINS = frozenset({"www", "m"})
_TWEET_STATUS_SEGMENTS = frozenset({"status", "statuses"})

_YOUTUBE_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ARXIV_NEW_ID_RE = re.compile(r"^(\d{4}\.\d{4,5})(?:v\d+)?$", re.IGNORECASE)
_ARXIV_OLD_ID_RE = re.compile(
    r"^([a-z-]+(?:\.[A-Za-z-]+)?/\d{7})(?:v\d+)?$",
    re.IGNORECASE,
)

_CONTROL_CHAR_LIMIT = 0x20
_DEL_CHAR_CODE = 0x7F
_REDDIT_MIN_SEGMENTS = 4
_REDDIT_SLUG_INDEX = 4
_SE_MIN_SEGMENTS = 2
_YOUTUBE_SHORTS_MIN_SEGMENTS = 2
_TWEET_MIN_SEGMENTS = 3
_GITHUB_REPO_SEGMENTS = 2
_GITHUB_ITEM_MIN_SEGMENTS = 4
_WIKIPEDIA_HOST_LABELS = 3
_WIKIPEDIA_MIN_SEGMENTS = 2
_ARXIV_NEW_MIN_SEGMENTS = 2
_ARXIV_OLD_MIN_SEGMENTS = 3


def validate_fetch_url(unsafe_url: str) -> str:
    if not unsafe_url or unsafe_url != unsafe_url.strip():
        raise InvalidFetchUrlError("expected an absolute http or https URL")
    if _has_control_char(unsafe_url):
        raise InvalidFetchUrlError("expected an absolute http or https URL")

    try:
        parsed = urlsplit(unsafe_url)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise InvalidFetchUrlError("expected an absolute http or https URL") from exc

    scheme = parsed.scheme.lower()
    has_scheme_separator = unsafe_url[len(parsed.scheme) : len(parsed.scheme) + 3] == "://"
    if scheme not in _ALLOWED_SCHEMES or not has_scheme_separator:
        raise InvalidFetchUrlError("expected an absolute http or https URL")

    if not hostname or _has_invalid_netloc_char(parsed.netloc):
        raise InvalidFetchUrlError("expected an absolute http or https URL")

    return unsafe_url


def route_url(url: str) -> RouteMatch:
    validated_url = validate_fetch_url(url)
    parsed = urlsplit(validated_url)
    hostname = (parsed.hostname or "").lower()
    segments = parsed.path.removeprefix("/").removesuffix("/").split("/")

    matchers = (
        _match_reddit,
        _match_stackexchange,
        _match_youtube,
        _match_x_tweet,
        _match_x_search,
        _match_x_user,
        _match_github_repo,
        _match_github_item,
        _match_gitlab,
        _match_devto,
        _match_hackernews,
        _match_wikipedia,
        _match_arxiv,
    )
    for matcher in matchers:
        matched = matcher(validated_url, parsed, hostname, segments)
        if matched is not None:
            return matched

    return RouteMatch(
        backends=("rss", "camoufox"),
        normalized_url=validated_url,
        params={},
        input_url=validated_url,
    )


def _match_reddit(
    input_url: str,
    _parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    is_reddit_host = hostname == "reddit.com" or hostname.endswith(".reddit.com")
    if not is_reddit_host or len(segments) < _REDDIT_MIN_SEGMENTS:
        return None
    if segments[0].lower() != "r" or segments[2].lower() != "comments":
        return None

    subreddit = segments[1]
    post_id = segments[3]
    if not subreddit or not _is_ascii_alnum(post_id):
        return None

    slug = (
        segments[_REDDIT_SLUG_INDEX]
        if len(segments) > _REDDIT_SLUG_INDEX and segments[_REDDIT_SLUG_INDEX] not in ("", ".rss")
        else None
    )
    params = {"subreddit": subreddit, "post_id": post_id}
    if slug is not None:
        params["slug"] = slug
        normalized_url = f"https://www.reddit.com/r/{subreddit}/comments/{post_id}/{slug}/"
    else:
        normalized_url = f"https://www.reddit.com/r/{subreddit}/comments/{post_id}/"

    return RouteMatch(
        backends=("reddit",),
        normalized_url=normalized_url,
        params=params,
        input_url=input_url,
    )


def _match_stackexchange(
    input_url: str,
    _parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    if len(segments) < _SE_MIN_SEGMENTS or segments[0] != "questions":
        return None
    question_id = segments[1]
    if not _is_ascii_digits(question_id):
        return None

    host = "stackoverflow.com" if hostname == "www.stackoverflow.com" else hostname
    site = stackexchange_site(host)
    if site is None:
        return None

    params = {"question_id": question_id}
    if site != "stackoverflow":
        params["site"] = site
    return RouteMatch(
        backends=("stackoverflow" if site == "stackoverflow" else "stackexchange", "camoufox"),
        normalized_url=f"https://{host}/questions/{question_id}",
        params=params,
        input_url=input_url,
    )


def _match_youtube(
    input_url: str,
    parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    video_id: str | None = None
    if hostname == "youtu.be":
        if segments:
            video_id = segments[0]
    elif hostname in _YOUTUBE_HOSTS:
        if _has_path_prefix(parsed.path, "/watch"):
            video_id = parse_qs(parsed.query).get("v", [""])[0].strip()
        elif len(segments) >= _YOUTUBE_SHORTS_MIN_SEGMENTS and segments[0] == "shorts":
            video_id = segments[1]

    if video_id is None or not _YOUTUBE_VIDEO_ID_RE.fullmatch(video_id):
        return None

    return RouteMatch(
        backends=("youtube",),
        normalized_url=f"https://www.youtube.com/watch?v={video_id}",
        params={"video_id": video_id},
        input_url=input_url,
    )


def _match_x_tweet(
    input_url: str,
    _parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    if hostname not in _X_HOSTS or len(segments) < _TWEET_MIN_SEGMENTS:
        return None
    if segments[1].lower() not in _TWEET_STATUS_SEGMENTS:
        return None

    user = segments[0]
    tweet_id = segments[2]
    if not user or not _is_ascii_digits(tweet_id):
        return None

    return RouteMatch(
        backends=(
            ("twifork", "fxtwitter")
            if os.path.isfile(get_twitter_cookies_path())
            else ("fxtwitter", "twifork")
        ),
        normalized_url=f"https://x.com/{user}/status/{tweet_id}",
        params={"twitter_kind": "tweet", "user": user, "tweet_id": tweet_id},
        input_url=input_url,
    )


def _match_x_search(
    input_url: str,
    parsed: SplitResult,
    hostname: str,
    _segments: list[str],
) -> RouteMatch | None:
    if hostname not in _X_HOSTS or not _has_path_prefix(parsed.path, "/search"):
        return None

    search_query = _first_query_param(parsed.query, "q")
    if search_query is None:
        return None

    return RouteMatch(
        backends=("twifork",),
        normalized_url=input_url,
        params={"twitter_kind": "search", "search_query": search_query},
        input_url=input_url,
    )


def _match_x_user(
    input_url: str,
    _parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    if hostname not in _X_HOSTS or len(segments) != 1:
        return None

    user = segments[0]
    if not user or user.lower() in X_FUNCTION_PAGES:
        return None

    return RouteMatch(
        backends=("twifork",),
        normalized_url=input_url,
        params={"twitter_kind": "user", "user": user},
        input_url=input_url,
    )


def _match_github_repo(
    input_url: str,
    _parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    if hostname not in _GITHUB_HOSTS or len(segments) != _GITHUB_REPO_SEGMENTS:
        return None

    owner, repo = segments
    if not owner or not repo:
        return None
    return RouteMatch(
        backends=("github", "camoufox"),
        normalized_url=f"https://github.com/{owner}/{repo}",
        params={"github_kind": "repo", "owner": owner, "repo": repo},
        input_url=input_url,
    )


def _match_github_item(
    input_url: str,
    _parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    if hostname not in _GITHUB_HOSTS or len(segments) < _GITHUB_ITEM_MIN_SEGMENTS:
        return None

    owner, repo, section, raw_number = segments[:_GITHUB_ITEM_MIN_SEGMENTS]
    if not owner or not repo:
        return None
    github_kind = _GITHUB_SECTION_KINDS.get(section)
    if github_kind is None or not _is_positive_ascii_int(raw_number):
        return None

    number = str(int(raw_number))
    return RouteMatch(
        backends=("github", "camoufox"),
        normalized_url=f"https://github.com/{owner}/{repo}/{section}/{number}",
        params={
            "github_kind": github_kind,
            "owner": owner,
            "repo": repo,
            "number": number,
        },
        input_url=input_url,
    )


def _match_gitlab(
    input_url: str,
    _parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    if hostname != "gitlab.com" or segments[0].lower() in _GITLAB_TOP_LEVEL_ROUTES:
        return None

    params = {}
    project = segments
    if "-" in segments:
        separator = segments.index("-")
        project = segments[:separator]
        match segments[separator + 1 :]:
            case ["issues" | "work_items" | "merge_requests" as section, iid]:
                if not _is_ascii_digits(iid) or not iid.lstrip("0"):
                    return None
                api_section = "issues" if section == "work_items" else section
                params = {"section": api_section, "iid": iid.lstrip("0")}
            case _:
                return None

    if len(project) < 2 or any(part.lower() in _GITLAB_WILDCARD_ROUTES for part in project[1:]):
        return None
    for part in project:
        if part in {".", ".."} or part.lower().endswith((".atom", ".git")):
            return None
        if not re.fullmatch(r"[A-Za-z0-9_.][A-Za-z0-9_.-]*", part):
            return None

    params["project"] = "/".join(project)
    return RouteMatch(
        backends=("gitlab", "camoufox"),
        normalized_url=input_url,
        params=params,
        input_url=input_url,
    )


def _match_devto(
    input_url: str,
    _parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    if hostname != "dev.to" or len(segments) != 2:
        return None

    author, slug = segments
    if author in {"feed", "t", "tags", "search", "api", "settings", "comments"}:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]+", author) or not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
        return None

    return RouteMatch(
        backends=("devto", "camoufox"),
        normalized_url=input_url,
        params={"author": author, "slug": slug},
        input_url=input_url,
    )


def _match_hackernews(
    input_url: str,
    parsed: SplitResult,
    hostname: str,
    _segments: list[str],
) -> RouteMatch | None:
    if hostname != "news.ycombinator.com" or not _has_path_prefix(parsed.path, "/item"):
        return None

    item_id = _first_query_param(parsed.query, "id")
    if item_id is None:
        return None

    return RouteMatch(
        backends=("hackernews",),
        normalized_url="https://news.ycombinator.com/item?" + urlencode({"id": item_id}),
        params={"item_id": item_id},
        input_url=input_url,
    )


def _match_wikipedia(
    input_url: str,
    _parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    labels = hostname.split(".")
    is_wikipedia_host = (
        len(labels) == _WIKIPEDIA_HOST_LABELS
        and labels[1] == "wikipedia"
        and labels[2] == "org"
        and bool(labels[0])
        and labels[0] not in _WIKIPEDIA_NON_LANG_SUBDOMAINS
    )
    if not is_wikipedia_host or len(segments) < _WIKIPEDIA_MIN_SEGMENTS:
        return None
    if segments[0] != "wiki":
        return None

    lang = labels[0]
    raw_title = segments[1]
    title = unquote(raw_title)
    if not title:
        return None

    return RouteMatch(
        backends=("wikipedia",),
        normalized_url=f"https://{lang}.wikipedia.org/wiki/{raw_title}",
        params={"lang": lang, "title": title},
        input_url=input_url,
    )


def _match_arxiv(
    input_url: str,
    _parsed: SplitResult,
    hostname: str,
    segments: list[str],
) -> RouteMatch | None:
    if hostname != "arxiv.org" or len(segments) < _ARXIV_NEW_MIN_SEGMENTS:
        return None
    if segments[0] != "abs":
        return None

    arxiv_id = _extract_arxiv_id(segments)
    if arxiv_id is None:
        return None

    return RouteMatch(
        backends=("arxiv",),
        normalized_url=f"https://arxiv.org/abs/{arxiv_id}",
        params={"arxiv_id": arxiv_id},
        input_url=input_url,
    )


def _extract_arxiv_id(segments: list[str]) -> str | None:
    new_match = _ARXIV_NEW_ID_RE.fullmatch(segments[1])
    if new_match is not None:
        return new_match.group(1)

    if len(segments) >= _ARXIV_OLD_MIN_SEGMENTS:
        old_candidate = f"{segments[1]}/{segments[2]}"
        old_match = _ARXIV_OLD_ID_RE.fullmatch(old_candidate)
        if old_match is not None:
            return old_match.group(1)

    return None


def _has_control_char(text: str) -> bool:
    return any(ord(ch) < _CONTROL_CHAR_LIMIT or ord(ch) == _DEL_CHAR_CODE for ch in text)


def _has_invalid_netloc_char(netloc: str) -> bool:
    return any(ch.isspace() or ch == "\\" for ch in netloc)


def _has_path_prefix(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(f"{prefix}/")


def _first_query_param(query: str, name: str) -> str | None:
    values = parse_qs(query, keep_blank_values=True).get(name)
    return values[0] if values else None


def _is_ascii_alnum(text: str) -> bool:
    return bool(text) and text.isascii() and text.isalnum()


def _is_ascii_digits(text: str) -> bool:
    return bool(text) and text.isascii() and text.isdigit()


def _is_positive_ascii_int(text: str) -> bool:
    return _is_ascii_digits(text) and int(text) > 0
