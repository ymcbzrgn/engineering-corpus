"""Star sync: a user's public GitHub stars become a slice config that `corpus index` reads, with the excluded-owners
filter applied twice: when the file is written and again when it is indexed."""

import json
import re
from pathlib import Path

import pytest

from engineering_corpus import github
from engineering_corpus.github import MAX_PAGES, RATE_LIMITED, STAR_MEDIA_TYPE, StarredRepo, fetch_stars
from engineering_corpus.intake import load_slice_config
from engineering_corpus.stars import slice_from_stars

LOGIN = "octo-cat"
# Stands in for a personal access token.
CREDENTIAL = "t0ken"


def page_url(page: int, login: str = LOGIN) -> str:
    return f"{github.API}/users/{login}/starred?per_page=100&page={page}&sort=created&direction=desc"


def next_link(page: int) -> dict[str, str]:
    return {"link": f'<{page_url(page)}>; rel="next", <{page_url(9)}>; rel="last"'}


def item(
    owner: str,
    name: str,
    *,
    private: bool = False,
    licence: str | None = "MIT",
    branch: str = "main",
    owner_type: str = "User",
    fork: bool = False,
    archived: bool = False,
    stars: int = 1234,
    size: int = 5734,
    language: str | None = "Python",
    starred_at: str = "2026-10-01T12:00:00Z",
) -> dict[str, object]:
    return {
        "starred_at": starred_at,
        "repo": {
            "name": name,
            "full_name": f"{owner}/{name}",
            "owner": {"login": owner, "type": owner_type},
            "private": private,
            "fork": fork,
            "archived": archived,
            "default_branch": branch,
            "license": None if licence is None else {"key": licence.lower(), "spdx_id": licence},
            "stargazers_count": stars,
            "size": size,
            "language": language,
        },
    }


class FakeGitHub:
    """Answers each URL from a table, and records the requests and their headers."""

    def __init__(self, answers: dict[str, tuple[int, dict[str, str], bytes]]) -> None:
        self.answers = answers
        self.requests: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        self.requests.append((url, headers))
        if url not in self.answers:
            raise OSError("network is unreachable")
        return self.answers[url]


def ok(items: list[dict[str, object]], headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    return 200, headers or {}, json.dumps(items).encode()


def starred(owner: str, name: str, **fields: object) -> StarredRepo:
    """The StarredRepo `fetch_stars` makes of `item(owner, name, **fields)`."""
    [repo], why = fetch_stars(LOGIN, fetch=FakeGitHub({page_url(1): ok([item(owner, name, **fields)])}))  # type: ignore[arg-type]
    assert why is None
    return repo


def test_stars_are_listed_page_by_page_newest_first_with_the_star_media_type() -> None:
    gh = FakeGitHub(
        {
            page_url(1): ok([item("pallets", "itsdangerous"), item("burntsushi", "walkdir")], next_link(2)),
            page_url(2): ok([item("fmtlib", "fmt", licence="NOASSERTION")]),
        }
    )
    repos, why = fetch_stars(LOGIN, token=CREDENTIAL, fetch=gh)
    assert why is None
    assert [(r.owner, r.name, r.licence) for r in repos or []] == [
        ("pallets", "itsdangerous", "MIT"),
        ("burntsushi", "walkdir", "MIT"),
        ("fmtlib", "fmt", "NOASSERTION"),
    ]
    assert [url for url, _ in gh.requests] == [page_url(1), page_url(2)]
    for _, headers in gh.requests:
        assert headers["Accept"] == STAR_MEDIA_TYPE
        assert headers["X-GitHub-Api-Version"] == github.API_VERSION
        assert headers["Authorization"] == f"Bearer {CREDENTIAL}"


def test_the_fields_the_filter_needs_are_kept() -> None:
    repo = starred("acme", "tool", private=True, owner_type="Organization", fork=True, archived=True, licence=None)
    assert repo == StarredRepo(
        owner="acme",
        name="tool",
        owner_is_org=True,
        default_branch="main",
        licence=None,
        private=True,
        fork=True,
        archived=True,
        stars=1234,
        size_kb=5734,
        language="Python",
        starred_at="2026-10-01T12:00:00Z",
    )


def test_the_next_page_is_the_one_github_links_to_and_only_inside_the_api() -> None:
    # GitHub's docs say to follow `Link` rather than build page URLs; its links use a numeric user id.
    numeric = f"{github.API}/user/583231/starred?per_page=100&page=2"
    gh = FakeGitHub(
        {page_url(1): ok([item("a", "b")], {"link": f'<{numeric}>; rel="next"'}), numeric: ok([item("c", "d")])}
    )
    repos, why = fetch_stars(LOGIN, token=CREDENTIAL, fetch=gh)
    assert (len(repos or []), why) == (2, None)
    assert [url for url, _ in gh.requests] == [page_url(1), numeric]

    elsewhere = FakeGitHub(
        {page_url(1): ok([item("a", "b")], {"link": '<https://example.com/steal?page=2>; rel="next"'})}
    )
    assert fetch_stars(LOGIN, token=CREDENTIAL, fetch=elsewhere) == (None, "next page outside api.github.com")
    assert [url for url, _ in elsewhere.requests] == [page_url(1)]

    looping = FakeGitHub({page_url(1): ok([item("a", "b")], next_link(1))})
    assert fetch_stars(LOGIN, fetch=looping) == (None, github.MALFORMED)


def test_a_star_added_during_the_listing_is_written_once() -> None:
    # A new star shifts the newest-first list, so the last repo of page 1 comes again at the top of page 2.
    gh = FakeGitHub(
        {
            page_url(1): ok([item("a", "b"), item("c", "d")], next_link(2)),
            page_url(2): ok([item("c", "d"), item("e", "f")]),
        }
    )
    repos, why = fetch_stars(LOGIN, fetch=gh)
    assert why is None
    assert [(r.owner, r.name) for r in repos or []] == [("a", "b"), ("c", "d"), ("e", "f")]


@pytest.mark.parametrize("value", [10**312, -5, 2**53])
def test_numbers_out_of_range_are_left_out_not_trusted(value: int) -> None:
    repo = starred("a", "b", stars=value, size=value)
    assert (repo.stars, repo.size_kb) == (None, None)


@pytest.mark.parametrize(
    ("second_page", "why"),
    [
        ((500, {}, b""), "HTTP 500"),
        ((403, {"x-ratelimit-remaining": "0"}, b""), RATE_LIMITED),
        ((429, {"retry-after": "60"}, b""), RATE_LIMITED),
        ((200, {}, b"not json"), github.MALFORMED),
        ((200, {}, b'{"message": "not a list"}'), github.MALFORMED),
        ((200, {}, json.dumps([{"starred_at": "x", "repo": {"name": "no-owner"}}]).encode()), github.MALFORMED),
        # An empty page that still promises another one is not a list to trust.
        ((200, next_link(3), b"[]"), github.MALFORMED),
    ],
)
def test_one_bad_page_fails_the_whole_list(second_page: tuple[int, dict[str, str], bytes], why: str) -> None:
    # A list cut short would drop stars without a word; the legacy sync moved its checkpoint past a failed page.
    gh = FakeGitHub({page_url(1): ok([item("a", "b")], next_link(2)), page_url(2): second_page})
    assert fetch_stars(LOGIN, fetch=gh) == (None, why)


def test_an_unknown_user_and_no_network_are_reasons() -> None:
    assert fetch_stars(LOGIN, fetch=FakeGitHub({page_url(1): (404, {}, b"")})) == (None, f"no GitHub user {LOGIN!r}")
    repos, why = fetch_stars(LOGIN, fetch=FakeGitHub({}))
    assert repos is None
    assert (why or "").startswith("offline: ")


def test_a_list_longer_than_the_page_cap_is_refused_not_cut_short() -> None:
    answers = {page_url(page): ok([item("a", f"r{page}")], next_link(page + 1)) for page in range(1, MAX_PAGES + 1)}
    repos, why = fetch_stars(LOGIN, fetch=FakeGitHub(answers))
    assert repos is None
    assert f"more than {MAX_PAGES} pages" in (why or "")


@pytest.mark.parametrize("login", ["", "-octocat", "octo/cat", "a" * 40, "octo cat", "octo?x=1"])
def test_an_invalid_login_is_refused_before_any_request(login: str) -> None:
    gh = FakeGitHub({})
    assert fetch_stars(login, fetch=gh) == (None, f"not a GitHub login: {login!r}")
    assert gh.requests == []


def written(tmp_path: Path, text: str):
    path = tmp_path / "stars.toml"
    path.write_text(text, encoding="utf-8")
    return load_slice_config(path)


def test_the_config_round_trips_through_intake(tmp_path: Path) -> None:
    repos = [starred("pallets", "itsdangerous"), starred("fmtlib", "fmt", licence="NOASSERTION", branch="master")]
    report = slice_from_stars(LOGIN, repos, [], now="2026-11-04T18:00:00Z")
    config = written(tmp_path, report.text)
    assert [(s.url, s.default_branch, s.licence) for s in config.repos] == [
        ("https://github.com/pallets/itsdangerous", "main", "MIT"),
        ("https://github.com/fmtlib/fmt", "master", "NOASSERTION"),
    ]
    assert config.exclude_owners == ()
    assert report.written == 2
    assert report.skipped == ()


def test_a_repo_without_a_licence_has_no_licence_key(tmp_path: Path) -> None:
    report = slice_from_stars(LOGIN, [starred("a", "b", licence=None)], [], now="2026-11-04T18:00:00Z")
    [spec] = written(tmp_path, report.text).repos
    assert spec.licence is None
    assert "licence" not in report.text.split("[[repos]]", 1)[1]


def test_private_stars_are_never_written() -> None:
    report = slice_from_stars(
        LOGIN, [starred("me", "secret", private=True), starred("a", "b")], [], now="2026-11-04T18:00:00Z"
    )
    assert "secret" not in report.text
    assert report.written == 1
    assert report.skipped == (("me/secret", "private"),)


def test_excluded_owners_are_left_out_and_carried_into_the_file(tmp_path: Path) -> None:
    # The file carries the exclusions, so intake drops those owners again if one is added by hand.
    repos = [starred("Acme-Corp", "tool", owner_type="Organization"), starred("a", "b")]
    report = slice_from_stars(LOGIN, repos, ["acme"], now="2026-11-04T18:00:00Z")
    config = written(tmp_path, report.text)
    assert [s.url for s in config.repos] == ["https://github.com/a/b"]
    assert config.exclude_owners == ("acme",)
    assert report.skipped == (("Acme-Corp/tool", "excluded owner"),)


def test_an_unsafe_branch_is_skipped_with_its_reason() -> None:
    report = slice_from_stars(LOGIN, [starred("a", "b", branch="-x"), starred("c", "d")], [], now="2026-11-04T18:00Z")
    assert report.written == 1
    [(name, reason)] = report.skipped
    assert name == "a/b"
    assert "unsafe branch name" in reason


def test_the_file_a_user_opens_names_no_decision_id() -> None:
    text = slice_from_stars(LOGIN, [starred("a", "b")], [], now="2026-11-04T18:00:00Z").text
    assert "# Owners left out" in text
    assert re.search(r"\bD-\d{3}\b", text) is None


def test_each_repo_has_a_comment_to_trim_by() -> None:
    repo = starred("a", "b", stars=1234, size=5734, language="C++", fork=True, archived=True)
    text = slice_from_stars(LOGIN, [repo], [], now="2026-11-04T18:00:00Z").text
    assert "# 1,234 stars, 5.6 MB, C++, starred 2026-10-01, fork, archived\n" in text
    small = slice_from_stars(LOGIN, [starred("c", "d", size=40, language=None)], [], now="2026-11-04T18:00:00Z").text
    assert "# 1,234 stars, 40 KB, starred 2026-10-01\n" in small


def test_text_from_github_cannot_break_out_of_a_comment() -> None:
    # The language is GitHub's word, still third-party text: anything but a plain name is left out.
    repo = starred("a", "b", language="Py\nurl = 'https://evil.example'", starred_at="2026-10-01\nx = 1")
    text = slice_from_stars(LOGIN, [repo], [], now="2026-11-04T18:00:00Z").text
    assert "evil" not in text
    assert "x = 1" not in text
    assert "# 1,234 stars, 5.6 MB\n" in text


def test_the_header_says_what_was_done_and_names_the_organisations() -> None:
    repos = [
        starred("big-org", "x", owner_type="Organization"),
        starred("big-org", "y", owner_type="Organization"),
        starred("person", "z"),
        starred("me", "secret", private=True),
    ]
    report = slice_from_stars(LOGIN, repos, [], now="2026-11-04T18:00:00Z")
    assert report.text.startswith(f"# Written by `corpus stars {LOGIN}` at 2026-11-04T18:00:00Z")
    assert "4 stars: 3 repos below, 1 skipped" in report.text
    assert report.organisations == (("big-org", 2),)
