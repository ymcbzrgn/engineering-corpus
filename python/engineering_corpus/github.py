"""GitHub's REST API: trust labels and a user's stars.

- Trust labels: whether a repo is archived upstream, when it last received a push, and whether it is a fork and of
  what, from one `GET /repos/{owner}/{repo}` per repo at index time. (That endpoint's `fork` is always there; `parent`
  and `source` come with a fork: docs.github.com, "Get a repository", read 2026-11-12.)
- Stars: `GET /users/{login}/starred`, 100 a page, for `corpus stars`.

60 requests an hour per IP without a token, 5,000 with one (docs.github.com, checked 2026-10-30). A renamed or moved
resource answers 301; redirects are followed only inside api.github.com, so a token never leaves it. Every failure comes
back as a reason instead of an exception, sorted the way `github/spec-kit@2a23a84 src/specify_cli/_version.py:109-150`
(MIT) sorts them: rate limited, HTTP status, offline, malformed.
"""

import http.client
import json
import re
import urllib.error
import urllib.request
from base64 import b64decode
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.message import Message
from urllib.parse import quote

from engineering_corpus import __version__
from engineering_corpus.intake import (
    MAX_LICENCE_BYTES,
    RepoSpec,
    SliceConfig,
    filter_repos,
    is_canonical_id,
    is_github_owner,
)
from engineering_corpus.licence import classify_spdx, detect_licence_file

API = "https://api.github.com"
# The newest REST API version; without the header GitHub answers as 2022-11-28.
API_VERSION = "2026-03-10"
TIMEOUT_SECONDS = 10
# A repo's metadata is a few kilobytes; a body far larger is not the answer asked for.
MAX_BODY_BYTES = 1_000_000
# A page of 100 starred repos is a few hundred kilobytes.
MAX_PAGE_BYTES = 8_000_000
# Adds `starred_at` and puts each repo under "repo".
STAR_MEDIA_TYPE = "application/vnd.github.star+json"
PER_PAGE = 100
# 10,000 stars; a longer list is refused rather than cut short.
MAX_PAGES = 100
_NEXT = re.compile(r'<([^>]*)>\s*;\s*rel="next"')
# Stars and sizes past JavaScript's safe integers are not counts a comment should print.
_MAX_COUNT = 2**53
MAX_REDIRECTS = 3
RATE_LIMITED = "rate limited; set GITHUB_TOKEN for 5,000 requests an hour"
REPO_NOT_FOUND = "not found (deleted, private or renamed away)"
REPO_LEGALLY_UNAVAILABLE = "HTTP 451"
MALFORMED = "malformed response"

# (url, request headers) -> (status, response headers with lower-cased names, body)
Fetch = Callable[[str, dict[str, str]], tuple[int, dict[str, str], bytes]]


@dataclass(frozen=True, slots=True)
class StarredRepo:
    owner: str
    name: str
    owner_is_org: bool
    default_branch: str
    # The SPDX id GitHub detected (NOASSERTION when it could not tell), or None when it found no licence.
    licence: str | None
    private: bool
    fork: bool
    archived: bool
    # Shown in the config as comments, to trim by; None when GitHub left them out.
    stars: int | None
    size_kb: int | None
    language: str | None
    starred_at: str | None


@dataclass(frozen=True, slots=True)
class RepoLabels:
    archived: bool
    # When the repo last received a push (ISO 8601), as GitHub reports it.
    pushed_at: str | None
    # Whether it is a fork; None when GitHub's answer did not say.
    fork: bool | None = None
    # For a fork, the canonical id of the root of its fork network (`source` in GitHub's answer, not `parent`, so a fork
    # of a fork shares the root's key); None for any other repo, or when GitHub did not send it.
    fork_source: str | None = None
    # Whether it is not public: private, or internal to an enterprise. GitHub says so only to a token that can read the
    # repo; without one it answers 404. False when GitHub's answer did not say.
    private: bool = False
    owner_type: str | None = None
    public_confirmed: bool = False


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Hands every redirect back as its status, so `fetch_repo_labels` decides where a request may go."""

    def redirect_request(  # type: ignore[override]
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> None:
        return None


def _lower(headers: Message) -> dict[str, str]:
    return {name.lower(): value for name, value in headers.items()}


def _fetch(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
    """One GET, without following redirects; an HTTP error comes back as its status."""
    opener = urllib.request.build_opener(_NoRedirects)
    try:
        # Always an https://api.github.com/ URL: fetch_repo_labels builds it or checks the redirect.
        with opener.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            return response.status, _lower(response.headers), response.read(MAX_PAGE_BYTES + 1)
    except urllib.error.HTTPError as error:
        return error.code, _lower(error.headers), b""


def _headers(token: str | None, accept: str = "application/vnd.github+json") -> dict[str, str]:
    headers = {"Accept": accept, "User-Agent": f"engineering-corpus/{__version__}", "X-GitHub-Api-Version": API_VERSION}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _get(
    url: str, headers: dict[str, str], fetch: Fetch
) -> tuple[tuple[int, dict[str, str], bytes] | None, str | None]:
    """GET inside api.github.com: the final answer, or None and the reason when offline, redirected away or rate
    limited."""
    for _ in range(MAX_REDIRECTS + 1):
        try:
            status, answer, body = fetch(url, headers)
        except (OSError, http.client.HTTPException) as error:
            # urllib's URLError is an OSError (no network, DNS, TLS, a timeout); a reply cut short is an HTTPException.
            return None, f"offline: {error!r}"
        if status in (301, 302, 307, 308):
            location = answer.get("location", "")
            if not location.startswith(API + "/"):
                return None, "redirected outside api.github.com"
            url = location
            continue
        if status == 429 or (status == 403 and (answer.get("x-ratelimit-remaining") == "0" or "retry-after" in answer)):
            return None, RATE_LIMITED
        return (status, answer, body), None
    return None, "too many redirects"


def fetch_repo_labels(
    owner: str, name: str, token: str | None = None, *, fetch: Fetch = _fetch
) -> tuple[RepoLabels | None, str | None]:
    """The repo's trust labels and None, or None and the reason they could not be read."""
    url = f"{API}/repos/{quote(owner, safe='')}/{quote(name, safe='')}"
    answer, why = _get(url, _headers(token), fetch)
    if answer is None:
        return None, why
    status, _, body = answer
    if status == 404:
        return None, REPO_NOT_FOUND
    if status == 451:
        return None, REPO_LEGALLY_UNAVAILABLE
    if status != 200:
        return None, f"HTTP {status}"
    return _labels(body)


def fetch_organization_memberships(token: str) -> set[str] | None:
    """Read every active or pending membership of the authenticated user, or fail closed."""
    endpoint = f"{API}/user/memberships/orgs"
    url = f"{endpoint}?per_page={PER_PAGE}"
    headers = _headers(token)
    members = set()
    visited = set()
    try:
        for _ in range(MAX_PAGES):
            if not url.startswith(endpoint + "?") or url in visited:
                return None
            visited.add(url)
            status, response, body = _fetch(url, headers)
            if status != 200 or response.get("x-github-sso") or len(body) > MAX_PAGE_BYTES:
                return None
            if token.startswith(("ghp_", "gho_")):
                scopes = {scope.strip() for scope in response.get("x-oauth-scopes", "").split(",")}
                if not scopes & {"read:org", "write:org", "admin:org"}:
                    return None
            data = json.loads(body)
            if not isinstance(data, list):
                return None
            for membership in data:
                if not isinstance(membership, dict) or membership.get("state") not in ("active", "pending"):
                    return None
                org = membership.get("organization")
                login = org.get("login") if isinstance(org, dict) else None
                if not isinstance(login, str) or not is_github_owner(login):
                    return None
                members.add(login.lower())
            link_header = response.get("link", "")
            link = _NEXT.search(link_header)
            if link is None:
                return None if re.search(r'\brel\s*=\s*"?next\b', link_header) else members
            if not data:
                return None
            url = link.group(1)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return None
    return None


def _canonical_public_repo(
    url: str, spec: RepoSpec, token: str, owner_types: tuple[str, ...]
) -> tuple[object, str] | None:
    status, _, body = _fetch(url, _headers(token))
    if status != 200 or len(body) > MAX_BODY_BYTES:
        return None
    repo = json.loads(body)
    if not isinstance(repo, dict):
        return None
    owner = repo.get("owner")
    full_name = repo.get("full_name")
    owner_type = owner.get("type") if isinstance(owner, dict) else None
    if (
        isinstance(owner, dict)
        and isinstance(owner_type, str)
        and owner_type in owner_types
        and isinstance(owner.get("login"), str)
        and owner["login"].lower() == spec.owner.lower()
        and isinstance(full_name, str)
        and f"github.com/{full_name.lower()}" == spec.canonical_id
        and repo.get("private") is False
        and repo.get("visibility", "public") == "public"
    ):
        return repo["license"], owner_type
    return None


def _license_spdx(metadata: object) -> str | None:
    if metadata is None:
        return None
    if isinstance(metadata, dict) and "spdx_id" in metadata:
        spdx = metadata["spdx_id"]
        if spdx is None:
            return None
        if isinstance(spdx, str) and len(spdx) <= MAX_LICENCE_BYTES and re.fullmatch(r"[A-Za-z0-9.+-]+", spdx):
            return spdx
    raise ValueError("invalid GitHub licence metadata")


def _scan_license_response(document: dict[str, object]) -> str | None:
    content = document.get("content")
    if document.get("encoding") != "base64" or not isinstance(content, str):
        return None
    try:
        text = b64decode("".join(content.split()), validate=True).decode()
    except ValueError:
        return None
    return detect_licence_file(text)


# Root names that look like a licence; the first three kinds are also compared blob by blob.
_LICENCE_LIKE = re.compile(r"(licen[cs]e|copying|unlicen[cs]e|notice|copyright)", re.IGNORECASE)
_LICENCE_BLOB = re.compile(r"(licen[cs]e|copying|unlicense)", re.IGNORECASE)
SAME_BLOB_SOURCE = "github-current-same-blob"


def _get_json(url: str, token: str) -> object | None:
    status, _, body = _fetch(url, _headers(token))
    if status != 200 or len(body) > MAX_BODY_BYTES:
        return None
    return json.loads(body)


def _root_entries(url: str, ref: str | None, token: str) -> dict[str, str] | None:
    """Name to blob sha of the files in a repo's root, at `ref` or at the default branch; None when unreadable."""
    listing = _get_json(f"{url}/contents" + (f"?ref={quote(ref, safe='')}" if ref else ""), token)
    if not isinstance(listing, list):
        return None
    entries: dict[str, str] = {}
    for item in listing:
        if not (isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("sha"), str)):
            return None
        if item.get("type") == "file":  # a directory such as REUSE's LICENSES/ has no licence blob to compare
            entries[item["name"]] = item["sha"]
    return entries


def _same_blob_evidence(
    url: str, spec: RepoSpec, commit: str, pin_document: dict[str, object], repo_spdx: str, token: str, reviewed: dict
) -> dict[str, object] | None:
    """Re-check, now, the conditions a reviewer accepted for this one (repo, pin); None when any of them fails.

    GitHub names no licence for the pin but names `repo_spdx` today. Accepted only when the licence file is the same
    path and the same blob at the pin and now, the reviewed name and class still hold, the engine's own detector reads
    the pin's file as the class GitHub's name has, and the root's licence-like names (and the licence blobs) are the
    same at the pin and at the default branch's head.
    """
    if reviewed.get("repo_spdx") not in (None, repo_spdx):
        return None
    path_pin, sha_pin = pin_document.get("path"), pin_document.get("sha")
    now = _get_json(f"{url}/license", token)
    if not (isinstance(path_pin, str) and isinstance(sha_pin, str) and isinstance(now, dict)):
        return None
    path_now, sha_now = now.get("path"), now.get("sha")
    if path_now != path_pin or sha_now != sha_pin or _license_spdx(now["license"]) != repo_spdx:
        return None
    detected = _scan_license_response(pin_document)
    detected_class = classify_spdx(detected).licence_class
    if detected_class != classify_spdx(repo_spdx).licence_class:
        return None
    if reviewed.get("class_detected") not in (None, detected_class.value):
        return None
    pin_root, head_root = _root_entries(url, commit, token), _root_entries(url, None, token)
    if pin_root is None or head_root is None:
        return None
    like_pin = sorted(name for name in pin_root if _LICENCE_LIKE.match(name))
    like_head = sorted(name for name in head_root if _LICENCE_LIKE.match(name))
    if like_pin != like_head or any(
        pin_root[name] != head_root[name] for name in like_pin if _LICENCE_BLOB.match(name)
    ):
        return None
    head_ref = quote("heads/" + spec.default_branch, safe="")
    status, _, head_body = _fetch(f"{url}/commits/{head_ref}", _headers(token, "application/vnd.github.sha"))
    if status != 200 or not re.fullmatch(rb"[0-9a-f]{40}", head_body.strip()):
        return None
    return {
        "repo": spec.canonical_id,
        "pin": commit,
        "head": head_body.strip().decode("ascii"),
        "path_pin": path_pin,
        "sha_pin": sha_pin,
        "path_now": path_now,
        "sha_now": sha_now,
        "pin_spdx": "NOASSERTION",
        "repo_spdx": repo_spdx,
        "detected": detected,
        "detected_class": detected_class.value,
        "root_files_pin": like_pin,
        "root_files_head": like_head,
        "checked_at": datetime.now(UTC).isoformat(),
    }


def fetch_hosted_evidence(
    spec: RepoSpec,
    token: str,
    *,
    allow_public_organizations: bool = False,
    licence_admit: Mapping[tuple[str, str], dict] | None = None,
    evidence_out: dict[str, object] | None = None,
) -> tuple[str, str | None, str, str] | None:
    """Check canonical public ownership, resolve the commit, and read the licence at that commit.

    `licence_admit` maps reviewed (canonical id, pin) pairs to their review record; only those pins may take the
    `github-current-same-blob` path, and the proof it needs is stored into `evidence_out`.
    """
    url = f"{API}/repos/{quote(spec.owner, safe='')}/{quote(spec.name, safe='')}"
    owner_types = ("User", "Organization") if allow_public_organizations else ("User",)
    try:
        repo = _canonical_public_repo(url, spec, token, owner_types)
        if repo is None:
            return None
        repo_licence, owner_type = repo
        repo_spdx = _license_spdx(repo_licence)

        ref = spec.commit or f"heads/{spec.default_branch}"
        status, _, body = _fetch(f"{url}/commits/{quote(ref, safe='')}", _headers(token, "application/vnd.github.sha"))
        if status != 200 or not re.fullmatch(rb"[0-9a-f]{40}", body.strip()):
            return None
        commit = body.strip().decode("ascii")
        if spec.commit is not None and spec.commit != commit:
            return None

        status, _, body = _fetch(f"{url}/license?ref={commit}", _headers(token))
        if repo_licence is None and status == 404:
            spdx, source = None, "github-no-licence"
        elif status == 200 and len(body) <= MAX_BODY_BYTES:
            document = json.loads(body)
            if not isinstance(document, dict):
                return None
            pin_spdx = _license_spdx(document["license"])
            if repo_spdx == "NOASSERTION":
                spdx, source = _scan_license_response(document), "licence-file"
                if pin_spdx not in (None, "NOASSERTION") and classify_spdx(pin_spdx) != classify_spdx(spdx):
                    return None
            elif repo_spdx is not None and repo_spdx == pin_spdx:
                spdx, source = pin_spdx, "github"
            elif (
                pin_spdx == "NOASSERTION"
                and repo_spdx is not None
                and licence_admit is not None
                and (spec.canonical_id, commit) in licence_admit
            ):
                proof = _same_blob_evidence(
                    url, spec, commit, document, repo_spdx, token, licence_admit[(spec.canonical_id, commit)]
                )
                if proof is None:
                    return None
                spdx, source = repo_spdx, SAME_BLOB_SOURCE
                if evidence_out is not None:
                    evidence_out.update(proof)
            else:
                return None
        else:
            return None
        current = _canonical_public_repo(url, spec, token, (owner_type,))
        if current is None or _license_spdx(current[0]) != repo_spdx:
            return None
        if source == "github-no-licence" and current[0] is not None:
            return None
        return commit, spdx, source, owner_type
    except (OSError, http.client.HTTPException, KeyError, ValueError, RecursionError):
        return None


def verify_hosted_slice(
    config: SliceConfig,
    token: str | None,
    *,
    resolve: Callable[[str, str, str | None], tuple[RepoLabels | None, str | None]],
) -> tuple[SliceConfig, dict[str, RepoLabels], dict[str, str], dict[str, str]]:
    """Return the verified slice and labels, then confirmed ineligible repos and inconclusive checks."""
    candidates, rejected = filter_repos(config.repos, config.exclude_owners)
    verified = []
    labels_by_repo = {}
    ineligible = {}
    unverified = {}
    rate_limited = False
    for spec in candidates:
        labels, why = (None, RATE_LIMITED) if rate_limited else resolve(spec.owner, spec.name, token)
        if why == REPO_NOT_FOUND:
            ineligible[spec.canonical_id] = "GitHub does not show it publicly (deleted or private)"
        elif why == REPO_LEGALLY_UNAVAILABLE:
            ineligible[spec.canonical_id] = "GitHub reports it as unavailable for legal reasons"
        elif labels is not None and labels.private:
            ineligible[spec.canonical_id] = "GitHub reports it as private or internal"
        elif labels is not None and labels.owner_type and labels.owner_type != "User":
            ineligible[spec.canonical_id] = "GitHub reports it as owned by a non-user account"
        elif labels is not None and labels.public_confirmed and labels.owner_type == "User":
            verified.append(spec)
            labels_by_repo[spec.canonical_id] = labels
        else:
            unverified[spec.canonical_id] = why or "GitHub did not verify that it is public and user-owned"
        rate_limited |= why == RATE_LIMITED
    return (
        replace(config, repos=tuple([*verified, *(item.spec for item in rejected)])),
        labels_by_repo,
        ineligible,
        unverified,
    )


def fetch_stars(
    login: str, token: str | None = None, *, fetch: Fetch = _fetch
) -> tuple[list[StarredRepo] | None, str | None]:
    """Every repo `login` has starred, newest first, and None; or None and why the whole list could not be read.

    Complete or nothing: one failed page fails the list, since a list cut short would drop stars without a word (the
    legacy sync moved its checkpoint past a failed page). The next page is the one GitHub's `Link` header names, as its
    pagination docs say, followed only inside api.github.com and never twice. A star made during the listing shifts the
    list by one, so a repo can come twice: it is kept once.
    """
    if not is_github_owner(login):
        return None, f"not a GitHub login: {login!r}"
    headers = _headers(token, accept=STAR_MEDIA_TYPE)
    repos: dict[tuple[str, str], StarredRepo] = {}
    url = f"{API}/users/{login}/starred?per_page={PER_PAGE}&page=1&sort=created&direction=desc"
    visited: set[str] = set()
    for _ in range(MAX_PAGES):
        visited.add(url)
        answer, why = _get(url, headers, fetch)
        if answer is None:
            return None, why
        status, response_headers, body = answer
        if status == 404:
            return None, f"no GitHub user {login!r}"
        if status != 200:
            return None, f"HTTP {status}"
        starred = _starred(body)
        link = _NEXT.search(response_headers.get("link", ""))
        if starred is None or (link and not starred):
            return None, MALFORMED
        for repo in starred:
            repos.setdefault((repo.owner.lower(), repo.name.lower()), repo)
        if link is None:
            return list(repos.values()), None
        url = link.group(1)
        if not url.startswith(API + "/"):
            return None, "next page outside api.github.com"
        if url in visited:
            return None, MALFORMED
    return None, f"more than {MAX_PAGES} pages of stars ({MAX_PAGES * PER_PAGE:,}); nothing imported"


def _starred(body: bytes) -> list[StarredRepo] | None:
    if len(body) > MAX_PAGE_BYTES:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    repos = [_starred_repo(entry) for entry in data]
    return None if any(repo is None for repo in repos) else [repo for repo in repos if repo is not None]


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < _MAX_COUNT else None


def _starred_repo(entry: object) -> StarredRepo | None:
    """One `star+json` item; None when a field the filter decides on is missing or of the wrong type."""
    if not isinstance(entry, dict) or not isinstance(repo := entry.get("repo"), dict):
        return None
    owner, licence = repo.get("owner"), repo.get("license")
    if not isinstance(owner, dict):
        return None
    login, name, branch, private = owner.get("login"), repo.get("name"), repo.get("default_branch"), repo.get("private")
    if not (isinstance(login, str) and isinstance(name, str) and isinstance(branch, str) and isinstance(private, bool)):
        return None
    if licence is not None and not isinstance(licence, dict):
        return None
    spdx = licence.get("spdx_id") if licence else None
    if spdx is not None and not isinstance(spdx, str):
        return None
    stars, size, language, starred_at = (
        repo.get("stargazers_count"),
        repo.get("size"),
        repo.get("language"),
        entry.get("starred_at"),
    )
    return StarredRepo(
        owner=login,
        name=name,
        owner_is_org=owner.get("type") == "Organization",
        default_branch=branch,
        licence=spdx,
        # An internal repo is private to its enterprise.
        private=private or repo.get("visibility") not in (None, "public"),
        fork=repo.get("fork") is True,
        archived=repo.get("archived") is True,
        stars=_count(stars),
        size_kb=_count(size),
        language=language if isinstance(language, str) else None,
        starred_at=starred_at if isinstance(starred_at, str) else None,
    )


def _labels(body: bytes) -> tuple[RepoLabels | None, str | None]:
    if len(body) > MAX_BODY_BYTES:
        return None, MALFORMED
    try:
        data = json.loads(body)
    except ValueError:
        # JSONDecodeError and UnicodeDecodeError are both ValueErrors.
        return None, MALFORMED
    if not isinstance(data, dict):
        return None, MALFORMED
    archived, pushed_at = data.get("archived"), data.get("pushed_at")
    if not isinstance(archived, bool) or not (
        pushed_at is None or (isinstance(pushed_at, str) and len(pushed_at) < 64)
    ):
        return None, MALFORMED
    fork = data.get("fork")
    if fork is not None and not isinstance(fork, bool):
        return None, MALFORMED
    source = None
    if fork and data.get("source") is not None:
        full_name = data["source"].get("full_name") if isinstance(data["source"], dict) else None
        source = f"github.com/{full_name.lower()}" if isinstance(full_name, str) else None
        if source is None or not is_canonical_id(source):
            return None, MALFORMED
    private, visibility = data.get("private"), data.get("visibility")
    if private is not None and not isinstance(private, bool):
        return None, MALFORMED
    if visibility not in (None, "public", "private", "internal"):
        return None, MALFORMED
    # An internal repo is private to its enterprise.
    not_public = private is True or visibility in ("private", "internal")
    owner = data.get("owner")
    owner_type = owner.get("type") if isinstance(owner, dict) else None
    return RepoLabels(
        archived=archived,
        pushed_at=pushed_at,
        fork=fork,
        fork_source=source,
        private=not_public,
        owner_type=owner_type if isinstance(owner_type, str) else None,
        public_confirmed=not not_public and (private is False or visibility == "public"),
    ), None
