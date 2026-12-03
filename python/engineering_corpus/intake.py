"""Repo intake: load and validate the slice config, then drop what must never enter the corpus.

- Only `https://github.com/<owner>/<repo>` URLs are accepted; the clone sends no credentials (a private repo fails).
- A repo the file marks `private` is dropped, and the registry schema guards it; `corpus index` drops more.
- Owners that start with a configured prefix (case-insensitive) are dropped.
- Intake makes no network calls, so it never touches organisation APIs.
"""

import difflib
import ipaddress
import re
import sqlite3
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from engineering_corpus.licence import classify_spdx
from engineering_corpus.registry import Repo, upsert_repo


class IntakeError(ValueError):
    """Invalid intake input; the message names the offending value."""


# GitHub owners: letters, digits and hyphens, no leading or trailing hyphen, at most 39 characters.
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
# Repo names: letters, digits, '.', '_' and '-', at most 100 characters; '.' and '..' are rejected separately.
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
# A declared licence expression: no real one is longer (licence.rs MAX_EXPRESSION_BYTES). The core parses it by
# recursion, so an unbounded one nests until the process dies.
MAX_LICENCE_BYTES = 120
# A Host header as a client sends it: a DNS name, an IPv4 address or a bracketed IPv6 address, then an optional port.
_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST_HEADER = re.compile(rf"({_HOST_LABEL}(?:\.{_HOST_LABEL})*|\[[0-9a-f:.]+\])(?::([0-9]{{1,5}}))?")
# Branches: a conservative subset of git-check-ref-format. The extra rules live in validate_branch.
_BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,255}")

_TOP_KEYS = frozenset({"exclude_owners", "repos"})
_REPO_KEYS = frozenset({"url", "default_branch", "licence", "licence_overrides", "private", "commit"})
_GLOB = re.compile(r"[*?\[\]]")
# A full commit id, so a pin can never be read as a ref expression or an option.
_COMMIT = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True, slots=True)
class RepoSpec:
    url: str
    owner: str
    name: str
    default_branch: str
    licence: str | None
    private: bool = False
    # Index exactly this commit instead of the branch tip (the bake-off pins every repo).
    commit: str | None = None
    # Reviewed licences by folder or file, for carve-outs only prose names: no matcher can read them.
    licence_overrides: tuple[tuple[str, str], ...] = ()

    @property
    def canonical_id(self) -> str:
        # GitHub owner and repo names are case-insensitive.
        return f"github.com/{self.owner}/{self.name}".lower()


@dataclass(frozen=True, slots=True)
class Rejection:
    spec: RepoSpec
    reason: str


@dataclass(frozen=True, slots=True)
class SliceConfig:
    repos: tuple[RepoSpec, ...]
    exclude_owners: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class IntakeReport:
    accepted: tuple[Repo, ...]
    rejected: tuple[Rejection, ...]


def is_github_owner(value: str) -> bool:
    """True for a valid GitHub user or organisation name."""
    return _OWNER.fullmatch(value) is not None


def is_canonical_id(value: str) -> bool:
    """True for `github.com/<owner>/<name>` in the lowercase form `RepoSpec.canonical_id` produces."""
    host, _, rest = value.partition("/")
    owner, _, name = rest.partition("/")
    return (
        host == "github.com"
        and value == value.lower()
        and bool(_OWNER.fullmatch(owner))
        and bool(_REPO.fullmatch(name))
        and name not in {".", ".."}
    )


def is_local_repo_id(value: str) -> bool:
    return re.fullmatch(r"local/git/[a-z0-9._-]{1,64}-[0-9a-f]{32}", value) is not None


def is_index_repo_id(value: str) -> bool:
    return is_local_repo_id(value) or is_canonical_id(value)


def canonical_guess(value: str) -> str | None:
    """The canonical id a mistyped repo id probably meant: `owner/name`, a GitHub URL (a branch or `.git` is dropped) or
    an id in capitals. None when no reading gives one, or when `value` is one already. A guess is always a canonical
    id, so it is safe to print and to put in a command."""
    text = value.strip().lower()
    for scheme in ("https://", "http://"):
        text = text.removeprefix(scheme)
    segments = text.removeprefix("www.").removeprefix("github.com/").split("/")
    if len(segments) < 2:
        return None
    guess = f"github.com/{segments[0]}/{segments[1].removesuffix('.git')}"
    return guess if guess != value and is_canonical_id(guess) else None


def parse_github_url(url: str) -> tuple[str, str]:
    """Return (owner, name) for `https://github.com/<owner>/<name>[.git][/]`; raise IntakeError otherwise."""
    parts = urlsplit(url)
    segments = parts.path.removesuffix("/").split("/")
    if (
        parts.scheme != "https"
        or parts.netloc.lower() != "github.com"
        or parts.query
        or parts.fragment
        or len(segments) != 3
        or segments[0] != ""
    ):
        raise IntakeError(f"not a public GitHub repo URL: {url!r}")
    owner, name = segments[1], segments[2].removesuffix(".git")
    if not _OWNER.fullmatch(owner) or not _REPO.fullmatch(name) or name in {".", ".."}:
        raise IntakeError(f"invalid GitHub owner or repo name: {url!r}")
    return owner, name


def validate_allowed_host(value: str) -> str:
    """The Host a client may send to the HTTP server, lower-cased: a name, an IPv4 or [IPv6] address, then an optional
    port. Anything else, a wildcard included, is an error: an entry that matches too much protects nothing."""
    host = value.lower()
    match = _HOST_HEADER.fullmatch(host)
    if match is not None:
        name, port = match.groups()
        valid = len(name) <= 253 and (port is None or 1 <= int(port) <= 65535)
        if valid and name.startswith("["):
            try:
                ipaddress.IPv6Address(name[1:-1])
            except ValueError:
                valid = False
        if valid:
            return host
    raise IntakeError(
        f"not a host name or address: {value[:80]!r}; give it as a client sends it in the Host header, such as "
        "proxy.example or proxy.example:8443, with no scheme, path or wildcard"
    )


def validate_branch(branch: str) -> str:
    """Return the branch name if it is safe to pass to git as an argument; raise IntakeError otherwise."""
    safe = (
        _BRANCH.fullmatch(branch) is not None
        # A leading '-' would be read as a git option.
        and not branch.startswith(("-", "/", "."))
        and not branch.endswith(("/", ".", ".lock"))
        and ".." not in branch
        and "//" not in branch
        and "/." not in branch
        and branch != "HEAD"
    )
    if not safe:
        raise IntakeError(f"unsafe branch name: {branch!r}")
    return branch


# What an owner name can start with: GitHub names are ASCII letters, digits and hyphens, at most 39 characters.
_OWNER_PREFIX = re.compile(r"[A-Za-z0-9-]{1,39}")


def owner_prefixes(values: Iterable[str]) -> tuple[str, ...]:
    """`exclude_owners` entries, checked and lower-cased. An entry no GitHub name can start with is an error, never a
    filter that silently matches nothing: "İ".lower() is "i" plus a combining dot, for one."""
    prefixes: list[str] = []
    for value in values:
        prefix = value.strip()
        if not _OWNER_PREFIX.fullmatch(prefix):
            raise IntakeError(
                f"exclude_owners entry {value!r}: GitHub names use only ASCII letters, digits and hyphens, at most 39; "
                "write the owner as it appears in github.com/<owner>, or the start of it"
            )
        prefixes.append(prefix.lower())
    return tuple(dict.fromkeys(prefixes))


def filter_repos(specs: Sequence[RepoSpec], exclude_owners: Iterable[str]) -> tuple[list[RepoSpec], list[Rejection]]:
    """Split specs into accepted and rejected ones; private repos and excluded owners are rejected."""
    prefixes = owner_prefixes(exclude_owners)
    accepted: list[RepoSpec] = []
    rejected: list[Rejection] = []
    for spec in specs:
        if spec.private:
            rejected.append(Rejection(spec, "private"))
        elif spec.owner.lower().startswith(prefixes):
            rejected.append(Rejection(spec, "excluded owner"))
        else:
            accepted.append(spec)
    return accepted, rejected


def _unknown_keys(where: str, unknown: Iterable[str], known: frozenset[str]) -> IntakeError:
    """The error for keys a file should not have: the key each was probably meant to be, else the keys there are."""
    keys = sorted(unknown)
    hints = []
    for key in keys:
        if close := difflib.get_close_matches(key, sorted(known), n=1):
            hints.append(f"did you mean {close[0]!r} for {key!r}?")
    return IntakeError(
        f"{where}: unknown keys {keys} ({', '.join(hints) or 'known keys: ' + ', '.join(sorted(known))})"
    )


def _check_licence_length(where: str, licence: str) -> None:
    if len(licence.encode()) > MAX_LICENCE_BYTES:
        raise IntakeError(f"{where}: licence must be at most {MAX_LICENCE_BYTES} bytes; no SPDX expression is longer")


def _repo_spec(where: str, raw: dict[str, object]) -> RepoSpec:
    unknown = set(raw) - _REPO_KEYS
    if unknown:
        raise _unknown_keys(where, unknown, _REPO_KEYS)
    url = raw.get("url")
    branch = raw.get("default_branch")
    licence = raw.get("licence")
    private = raw.get("private", False)
    commit = raw.get("commit")
    if not isinstance(url, str):
        raise IntakeError(f"{where}: url must be a string")
    if not isinstance(branch, str):
        raise IntakeError(f"{where}: default_branch must be a string")
    if licence is not None and not isinstance(licence, str):
        raise IntakeError(f"{where}: licence must be a string")
    if licence is not None:
        _check_licence_length(where, licence)
    if not isinstance(private, bool):
        raise IntakeError(f"{where}: private must be true or false")
    if commit is not None and not (isinstance(commit, str) and _COMMIT.fullmatch(commit)):
        raise IntakeError(f"{where}: commit must be a full 40-character lowercase hex id")
    try:
        owner, name = parse_github_url(url)
        validate_branch(branch)
    except IntakeError as exc:
        raise IntakeError(f"{where}: {exc}") from exc
    return RepoSpec(
        url=f"https://github.com/{owner}/{name}",
        owner=owner,
        name=name,
        default_branch=branch,
        licence=licence,
        private=private,
        commit=commit,
        licence_overrides=_licence_overrides(where, raw.get("licence_overrides", {})),
    )


def _licence_overrides(where: str, raw: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(raw, dict):
        raise IntakeError(f"{where}: licence_overrides must be a table of paths to licences")
    overrides: list[tuple[str, str]] = []
    for path, licence in raw.items():
        place = path.rstrip("/")
        # Matched as a plain path prefix, so anything that could never equal a path would fail open without a word.
        parts = place.split("/")
        if place != place.strip() or "\\" in place or _GLOB.search(place) or any(p in ("", ".", "..") for p in parts):
            raise IntakeError(f"{where}: licence_overrides: {path!r} must be a plain path inside the repo")
        if not isinstance(licence, str) or not licence.strip():
            raise IntakeError(f"{where}: licence_overrides: {path!r} needs a licence expression")
        _check_licence_length(f"{where}: licence_overrides: {path!r}", licence)
        overrides.append((place, licence))
    return tuple(overrides)


def load_slice_config(path: Path) -> SliceConfig:
    """Read a slice config (TOML). Unknown keys, bad types, unsafe values and duplicates are errors."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise IntakeError(f"{path}: cannot read: {exc.strerror}") from exc
    return parse_slice_config(text, path)


def parse_slice_config(text: str, path: Path) -> SliceConfig:
    """Parse slice text already read by the caller."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise IntakeError(f"{path}: invalid TOML: {exc}") from exc
    except RecursionError as exc:
        raise IntakeError(f"{path}: nested too deeply; a slice config is a flat list of [[repos]] tables") from exc
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise _unknown_keys(str(path), unknown, _TOP_KEYS)
    exclude = data.get("exclude_owners", [])
    if not isinstance(exclude, list) or not all(isinstance(value, str) for value in exclude):
        raise IntakeError(f"{path}: exclude_owners must be a list of strings")
    raw_repos = data.get("repos", [])
    if not isinstance(raw_repos, list) or not all(isinstance(raw, dict) for raw in raw_repos):
        raise IntakeError(f"{path}: repos must be an array of tables ([[repos]])")
    specs = tuple(_repo_spec(f"{path}: repos[{i}]", raw) for i, raw in enumerate(raw_repos, start=1))
    seen: set[str] = set()
    for spec in specs:
        if spec.canonical_id in seen:
            raise IntakeError(f"{path}: duplicate repo {spec.canonical_id}")
        seen.add(spec.canonical_id)
    return SliceConfig(repos=specs, exclude_owners=owner_prefixes(exclude))


def register_slice(conn: sqlite3.Connection, config: SliceConfig, *, now: str | None = None) -> IntakeReport:
    """Filter the config's repos and upsert the accepted ones, classified from their declared licence."""
    accepted, rejected = filter_repos(config.repos, config.exclude_owners)
    repos: list[Repo] = []
    for spec in accepted:
        licence = classify_spdx(spec.licence)
        repo = Repo(
            canonical_id=spec.canonical_id,
            url=spec.url,
            owner=spec.owner,
            default_branch=spec.default_branch,
            licence_spdx=licence.spdx,
            licence_class=licence.licence_class,
            # Nothing declared and nothing in the files either serves the file as location only: the source is unknown.
            licence_source="config" if spec.licence else "unknown",
        )
        upsert_repo(conn, repo, now=now)
        repos.append(repo)
    return IntakeReport(accepted=tuple(repos), rejected=tuple(rejected))
