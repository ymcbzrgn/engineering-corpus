import http.client
import json

import pytest

from engineering_corpus.github import API_VERSION, MALFORMED, RepoLabels, fetch_repo_labels

REPO_URL = "https://api.github.com/repos/pallets/itsdangerous"
# Stands in for a personal access token.
CREDENTIAL = "t0ken"
BODY = {"archived": False, "fork": False, "pushed_at": "2026-10-28T09:00:00Z", "name": "itsdangerous"}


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


def ok(body: dict[str, object]) -> tuple[int, dict[str, str], bytes]:
    return 200, {}, json.dumps(body).encode()


def test_labels_come_from_the_repo_endpoint_with_the_documented_headers() -> None:
    github = FakeGitHub({REPO_URL: ok({**BODY, "archived": True})})
    assert fetch_repo_labels("pallets", "itsdangerous", fetch=github) == (
        RepoLabels(archived=True, pushed_at="2026-10-28T09:00:00Z", fork=False),
        None,
    )
    [(url, headers)] = github.requests
    assert url == REPO_URL
    assert headers["Accept"] == "application/vnd.github+json"
    assert headers["X-GitHub-Api-Version"] == API_VERSION
    assert headers["User-Agent"].startswith("engineering-corpus/")
    assert "Authorization" not in headers


def test_a_fork_is_labelled_with_the_root_of_its_network() -> None:
    # GET /repos/{owner}/{repo} answers `fork`, and for a fork `parent` (what it was forked from) and `source` (the
    # root of the network): a fork of a fork still points at the root, so every fork of one project shares one key.
    body = {
        **BODY,
        "fork": True,
        "parent": {"full_name": "someone/itsdangerous"},
        "source": {"full_name": "Pallets/ItsDangerous"},
    }
    labels, why = fetch_repo_labels(
        "alice", "itsdangerous", fetch=FakeGitHub({REPO_URL.replace("pallets", "alice"): ok(body)})
    )
    assert why is None
    assert labels == RepoLabels(
        archived=False, pushed_at="2026-10-28T09:00:00Z", fork=True, fork_source="github.com/pallets/itsdangerous"
    )


def test_a_fork_whose_root_was_not_sent_is_still_a_fork() -> None:
    github = FakeGitHub({REPO_URL: ok({**BODY, "fork": True})})
    labels, _ = fetch_repo_labels("pallets", "itsdangerous", fetch=github)
    assert labels == RepoLabels(archived=False, pushed_at="2026-10-28T09:00:00Z", fork=True, fork_source=None)


@pytest.mark.parametrize(
    "extra",
    [
        {"private": True},
        # An enterprise's internal repo is private to the enterprise.
        {"private": False, "visibility": "internal"},
        {"visibility": "private"},
    ],
)
def test_a_repo_that_is_not_public_is_labelled_private(extra: dict[str, object]) -> None:
    # Only a token that can read the repo ever gets this answer; without one GitHub says 404.
    labels, why = fetch_repo_labels("pallets", "itsdangerous", fetch=FakeGitHub({REPO_URL: ok({**BODY, **extra})}))
    assert why is None
    assert labels is not None
    assert labels.private is True


def test_a_public_repo_is_not_labelled_private() -> None:
    answers = {REPO_URL: ok({**BODY, "private": False, "visibility": "public"})}
    labels, _ = fetch_repo_labels("pallets", "itsdangerous", fetch=FakeGitHub(answers))
    assert labels is not None
    assert labels.private is False
    # An answer that does not say leaves it public, as the answers of the older fixtures do.
    labels, _ = fetch_repo_labels("pallets", "itsdangerous", fetch=FakeGitHub({REPO_URL: ok(BODY)}))
    assert labels is not None
    assert labels.private is False


def test_a_private_flag_that_is_not_a_boolean_is_a_malformed_answer() -> None:
    github = FakeGitHub({REPO_URL: ok({**BODY, "private": "no"})})
    assert fetch_repo_labels("pallets", "itsdangerous", fetch=github) == (None, MALFORMED)


def test_an_answer_without_the_fork_flag_leaves_it_unknown() -> None:
    body = {key: value for key, value in BODY.items() if key != "fork"}
    labels, _ = fetch_repo_labels("pallets", "itsdangerous", fetch=FakeGitHub({REPO_URL: ok(body)}))
    assert labels == RepoLabels(archived=False, pushed_at="2026-10-28T09:00:00Z", fork=None, fork_source=None)


def test_a_token_goes_only_to_the_api() -> None:
    moved = "https://api.github.com/repositories/2126244"
    github = FakeGitHub({REPO_URL: (301, {"location": moved}, b""), moved: ok(BODY)})
    labels, why = fetch_repo_labels("pallets", "itsdangerous", token=CREDENTIAL, fetch=github)
    assert (labels is not None, why) == (True, None)
    assert [headers["Authorization"] for _, headers in github.requests] == [f"Bearer {CREDENTIAL}"] * 2

    elsewhere = FakeGitHub({REPO_URL: (301, {"location": "https://example.com/steal"}, b"")})
    assert fetch_repo_labels("pallets", "itsdangerous", token=CREDENTIAL, fetch=elsewhere) == (
        None,
        "redirected outside api.github.com",
    )
    assert [url for url, _ in elsewhere.requests] == [REPO_URL]


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ((404, {}, b""), "not found (deleted, private or renamed away)"),
        ((403, {"x-ratelimit-remaining": "0"}, b""), "rate limited; set GITHUB_TOKEN for 5,000 requests an hour"),
        ((429, {}, b""), "rate limited; set GITHUB_TOKEN for 5,000 requests an hour"),
        ((403, {"retry-after": "60"}, b""), "rate limited; set GITHUB_TOKEN for 5,000 requests an hour"),
        # A 403 without the rate-limit signs is something else, such as a repo GitHub blocked.
        ((403, {}, b""), "HTTP 403"),
        ((500, {}, b""), "HTTP 500"),
        ((200, {}, b"not json"), "malformed response"),
        ((200, {}, json.dumps({**BODY, "archived": "no"}).encode()), "malformed response"),
        ((200, {}, json.dumps({**BODY, "fork": "yes"}).encode()), "malformed response"),
        ((200, {}, json.dumps({**BODY, "fork": True, "source": "pallets/x"}).encode()), "malformed response"),
        (
            (200, {}, json.dumps({**BODY, "fork": True, "source": {"full_name": "../etc"}}).encode()),
            "malformed response",
        ),
        ((200, {}, json.dumps({**BODY, "fork": True, "source": {"full_name": 7}}).encode()), "malformed response"),
    ],
)
def test_every_failure_names_its_reason(answer: tuple[int, dict[str, str], bytes], why: str) -> None:
    assert fetch_repo_labels("pallets", "itsdangerous", fetch=FakeGitHub({REPO_URL: answer})) == (None, why)


def test_no_network_is_a_reason_too() -> None:
    labels, why = fetch_repo_labels("pallets", "itsdangerous", fetch=FakeGitHub({}))
    assert labels is None and why is not None and why.startswith("offline: ")


def test_a_redirect_loop_stops() -> None:
    loop = "https://api.github.com/repositories/1"
    github = FakeGitHub({REPO_URL: (301, {"location": loop}, b""), loop: (301, {"location": loop}, b"")})
    assert fetch_repo_labels("pallets", "itsdangerous", fetch=github) == (None, "too many redirects")


def test_a_reply_cut_short_is_a_reason_too() -> None:
    def cut_short(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        raise http.client.IncompleteRead(b'{"archived": ')

    labels, why = fetch_repo_labels("pallets", "itsdangerous", fetch=cut_short)
    assert labels is None and why is not None and why.startswith("offline: ")


@pytest.mark.parametrize("owner_type", ["User", "Organization"])
def test_repo_labels_keep_the_confirmed_visibility_and_owner_type(owner_type: str) -> None:
    github = FakeGitHub({REPO_URL: ok({**BODY, "private": False, "owner": {"type": owner_type}})})
    labels, why = fetch_repo_labels("pallets", "itsdangerous", fetch=github)
    assert why is None
    assert labels is not None and labels.public_confirmed and labels.owner_type == owner_type
