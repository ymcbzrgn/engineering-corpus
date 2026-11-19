"""`corpus stars`: a slice config from a GitHub user's public stars, for `corpus index` to read.

The excluded-owners filter runs twice: private repos and excluded owners are left out of the file, and the file carries
`exclude_owners`, so intake drops those owners again if one is added by hand. No organisation API is called, as intake
promises: organisations are named with `--exclude-owner`, and the file's header lists the ones among the stars.
"""

import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from engineering_corpus.github import StarredRepo
from engineering_corpus.intake import (
    IntakeError,
    RepoSpec,
    filter_repos,
    owner_prefixes,
    parse_github_url,
    validate_branch,
)

# What GitHub's fields may hold to be written at all: they are third-party text, and a comment or a TOML
# string must not be broken out of. Language names as linguist spells them ("C++", "Objective-C", "Ren'Py").
_LANGUAGE = re.compile(r"[A-Za-z0-9 +#._'-]{1,40}")
_SPDX_ID = re.compile(r"[A-Za-z0-9.+-]{1,64}")
_STARRED_AT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z")
# Organisations named in the header, most repos first.
MAX_ORGANISATIONS = 20


@dataclass(frozen=True, slots=True)
class StarReport:
    text: str
    written: int
    # (owner/name, why), in star order.
    skipped: tuple[tuple[str, str], ...]
    # Organisations among the written repos, most repos first: those to exclude if the user works for one.
    organisations: tuple[tuple[str, int], ...]


def slice_from_stars(
    login: str, repos: Sequence[StarredRepo], exclude_owners: Sequence[str], *, now: str
) -> StarReport:
    """The slice config for `repos`, newest star first, with the owner filter applied and its exclusions carried."""
    prefixes = owner_prefixes(exclude_owners)
    kept: list[tuple[RepoSpec, StarredRepo]] = []
    skipped: list[tuple[str, str]] = []
    for repo in repos:
        full = f"{repo.owner}/{repo.name}"
        try:
            owner, name = parse_github_url(f"https://github.com/{full}")
            branch = validate_branch(repo.default_branch)
        except IntakeError as exc:
            skipped.append((full, str(exc)))
            continue
        licence = repo.licence if repo.licence and _SPDX_ID.fullmatch(repo.licence) else None
        spec = RepoSpec(
            url=f"https://github.com/{owner}/{name}",
            owner=owner,
            name=name,
            default_branch=branch,
            licence=licence,
            private=repo.private,
        )
        _, rejected = filter_repos([spec], prefixes)
        if rejected:
            skipped.append((full, rejected[0].reason))
            continue
        kept.append((spec, repo))
    counts = Counter(spec.owner for spec, repo in kept if repo.owner_is_org)
    organisations = tuple(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0].lower())))
    lines = [
        f"# Written by `corpus stars {login}` at {now}, from the account's public stars, newest first.",
        f"# {len(repos)} stars: {len(kept)} repos below, {len(skipped)} skipped.",
        "# Trim it to what you want indexed, then run `corpus index` on this file: each repo is cloned and embedded.",
    ]
    if organisations:
        named = ", ".join(f"{owner} ({count})" for owner, count in organisations[:MAX_ORGANISATIONS])
        more = len(organisations) - MAX_ORGANISATIONS
        lines.append(f"# Organisations here: {named}{f' and {more} more' if more > 0 else ''}.")
    lines += [
        "",
        "# Owners left out, by name prefix and case-insensitive: add the organisations you work for.",
        f"exclude_owners = [{', '.join(json.dumps(prefix) for prefix in prefixes)}]",
    ]
    for spec, repo in kept:
        lines += ["", "[[repos]]"]
        if note := _note(repo):
            lines.append(f"# {note}")
        lines += [f"url = {json.dumps(spec.url)}", f"default_branch = {json.dumps(spec.default_branch)}"]
        if spec.licence:
            lines.append(f"licence = {json.dumps(spec.licence)}")
    return StarReport(
        text="\n".join(lines) + "\n", written=len(kept), skipped=tuple(skipped), organisations=organisations
    )


def _note(repo: StarredRepo) -> str:
    """Stars, size, language, when it was starred, and fork or archived: what a user trims a long list by."""
    parts = []
    if repo.stars is not None:
        parts.append(f"{repo.stars:,} stars")
    if repo.size_kb is not None:
        parts.append(f"{repo.size_kb / 1024:.1f} MB" if repo.size_kb >= 1024 else f"{repo.size_kb} KB")
    if repo.language and _LANGUAGE.fullmatch(repo.language):
        parts.append(repo.language)
    if repo.starred_at and _STARRED_AT.fullmatch(repo.starred_at):
        parts.append(f"starred {repo.starred_at[:10]}")
    if repo.fork:
        parts.append("fork")
    if repo.archived:
        parts.append("archived")
    return ", ".join(parts)
