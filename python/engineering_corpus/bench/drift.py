"""Drift between the revision a tool searched and our pin.

searchcode and GitHub search the default branch as it stands; our index and Sourcegraph hold the pinned commit. A
query's relevant files are paths at the pin, so a file renamed or deleted since then cannot be found by its pinned
path. This maps each relevant file from the pin to the tool's revision with `git diff -M` and reports, apart and never
dropped, the queries whose files were renamed, deleted or rewritten in place.

The revision comes from the tool's own answers: searchcode names the commit it searched (`commit_sha`) in every answer.
"""

import argparse
import json
import shutil
import subprocess
import sys
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from engineering_corpus.bench.public import SEARCHCODE, pins_from, searchcode_request
from engineering_corpus.bench.run import load_judged, merged_queries
from engineering_corpus.bench.score import labels
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import scope_of, track_a
from engineering_corpus.evaluate import SeedQuery

DEFAULT_QUERIES = (Path("eval/bakeoff_gate.toml"), Path("eval/bakeoff_turkish_en.toml"))
_KINDS = {"R": "renamed", "D": "deleted", "M": "modified", "T": "modified"}


@dataclass(frozen=True, slots=True)
class Change:
    """One pin-side path in `git diff --name-status`: R (new path given), D, M or T."""

    status: str
    new_path: str | None


@dataclass(frozen=True, slots=True)
class FileDrift:
    path: str
    kind: str
    new_path: str | None


@dataclass(frozen=True, slots=True)
class QueryDrift:
    query_id: str
    # How many relevant files the query has; those not in `changed` are where they were.
    relevant: int
    changed: tuple[FileDrift, ...]


@dataclass(frozen=True, slots=True)
class RepoDrift:
    repo: str
    pin: str
    # The revision the tool searched; None when no recorded answer names one.
    head: str | None
    # "at-pin", "mapped", "head-not-in-clone" (needs a fetch) or "no-head".
    status: str
    queries: tuple[QueryDrift, ...]


def parse_name_status(output: str) -> dict[str, Change]:
    """`git diff -M --name-status -z` by the pin-side path; added files have none and are left out."""
    tokens = output.split("\0")
    changes: dict[str, Change] = {}
    i = 0
    while i + 1 < len(tokens):
        status = tokens[i][:1]
        if status == "R":
            changes[tokens[i + 1]] = Change("R", tokens[i + 2])
            i += 3
            continue
        if status in ("D", "M", "T"):
            changes[tokens[i + 1]] = Change(status, None)
        i += 2
    return changes


def classify(relevant: Collection[str], changes: Mapping[str, Change]) -> tuple[FileDrift, ...]:
    """The relevant files (paths at the pin) that were renamed, deleted or rewritten, in path order."""
    return tuple(
        FileDrift(path, _KINDS[changes[path].status], changes[path].new_path)
        for path in sorted(relevant)
        if path in changes
    )


class GitError(RuntimeError):
    pass


def _git(git_dir: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise GitError("git is not installed")
    done = subprocess.run(  # noqa: S603
        [git, "--git-dir", str(git_dir), *args], capture_output=True, text=True, check=False, encoding="utf-8"
    )
    if done.returncode:
        raise GitError(done.stderr.strip()[:300])
    return done.stdout


def has_commit(git_dir: Path, sha: str) -> bool:
    try:
        _git(git_dir, "cat-file", "-e", f"{sha}^{{commit}}")
    except GitError:
        return False
    return True


def diff_name_status(git_dir: Path, pin: str, head: str) -> str:
    return _git(git_dir, "diff", "-M", "--name-status", "-z", pin, head)


def _clone_with(clones: Sequence[Path], repo: str, *commits: str) -> Path | None:
    for folder in clones:
        git_dir = folder / f"{repo}.git"
        if all(has_commit(git_dir, commit) for commit in commits):
            return git_dir
    return None


def heads_from_store(store: Store, queries: Sequence[SeedQuery], form: str) -> dict[str, str]:
    """Each repo's searched revision, from searchcode's recorded answers; errors and unasked queries name none."""
    heads: dict[str, str] = {}
    for query in queries:
        try:
            raw = store.get(searchcode_request(query, form))
        except ReplayError as exc:
            if exc.kind != "missing":
                raise
            continue
        texts = raw.get("text") if isinstance(raw, Mapping) else None
        if not isinstance(raw, Mapping) or raw.get("is_error") is not False or not isinstance(texts, list) or not texts:
            continue
        try:
            body = json.loads(texts[0])
        except (TypeError, ValueError):
            continue
        sha = body.get("commit_sha") if isinstance(body, dict) else None
        if not isinstance(sha, str) or not sha:
            continue
        [repo] = scope_of(query)
        if heads.setdefault(repo, sha) != sha:
            raise ValueError(f"{repo}: two revisions in the recorded answers ({heads[repo][:8]}, {sha[:8]})")
    return heads


def drift_report(
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
    pins: Mapping[str, str],
    heads: Mapping[str, str],
    clones: Sequence[Path],
) -> list[RepoDrift]:
    """Per repo, how far the tool's revision is from our pin, and the queries whose relevant files moved there.

    `clones` are folders holding `<repo>.git` (the engine's `data/repos`, or a scratch folder with the fetched head);
    the first that holds both commits is used, and a revision none holds is reported as such, never guessed."""
    relevant = labels(queries, judged, scope_of)
    repos = sorted({repo for q in queries for repo in scope_of(q)})
    missing = [repo for repo in repos if repo not in pins]
    if missing:
        raise ValueError(f"no pinned commit for {missing}")
    report: list[RepoDrift] = []
    for repo in repos:
        pin, head = pins[repo], heads.get(repo)
        if head is None:
            report.append(RepoDrift(repo, pin, None, "no-head", ()))
        elif head == pin:
            report.append(RepoDrift(repo, pin, head, "at-pin", ()))
        elif (git_dir := _clone_with(clones, repo, pin, head)) is None:
            report.append(RepoDrift(repo, pin, head, "head-not-in-clone", ()))
        else:
            changes = parse_name_status(diff_name_status(git_dir, pin, head))
            drifted: list[QueryDrift] = []
            for query in queries:
                if scope_of(query) != [repo]:
                    continue
                paths = {doc.removeprefix(f"{repo}/") for doc in relevant[query.id]}
                if changed := classify(paths, changes):
                    drifted.append(QueryDrift(query.id, len(paths), changed))
            report.append(RepoDrift(repo, pin, head, "mapped", tuple(drifted)))
    return report


def describe(repo: RepoDrift) -> str:
    """One line for a terminal."""
    if repo.head is None:
        return f"{repo.repo}: no recorded answer names a revision"
    if repo.status == "at-pin":
        return f"{repo.repo}: searched at our pin {repo.pin[:8]}, no drift"
    where = f"{repo.repo}: pin {repo.pin[:8]} -> head {repo.head[:8]}"
    if repo.status == "head-not-in-clone":
        return f"{where}: not in the clone, needs a fetch"
    return f"{where}: mapped, {len(repo.queries)} queries with a moved, deleted or rewritten file"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.drift",
        description="map each relevant file from our pin to the revision searchcode searched",
    )
    parser.add_argument("--store", type=Path, required=True, help="the recorded answers (corpus bench --store)")
    parser.add_argument("--queries", type=Path, action="append", help="query files, as corpus bench reads them")
    parser.add_argument("--pins", type=Path, default=Path("bakeoff/corpus.toml"), help="pinned commits")
    parser.add_argument("--judged", type=Path, help="the judge's grades; files graded 2-3 count as relevant too")
    parser.add_argument(
        "--clones",
        type=Path,
        action="append",
        help="folders holding <repo>.git, repeatable, first match wins (default: data/repos)",
    )
    parser.add_argument(
        "--form", choices=["query", "keywords"], default="keywords", help="whose answers name the revision"
    )
    parser.add_argument("--out", type=Path, help="write the report as JSON")
    args = parser.parse_args(argv)
    queries = track_a(merged_queries(args.queries or DEFAULT_QUERIES))
    try:
        heads = heads_from_store(Store(args.store), queries, args.form)
        report = drift_report(
            queries, load_judged(args.judged), pins_from(args.pins), heads, args.clones or [Path("data/repos")]
        )
    except (ReplayError, ValueError, GitError) as exc:
        print(f"corpus: {exc}", file=sys.stderr)
        return 1
    for repo in report:
        print(describe(repo))
    if args.out is not None:
        args.out.write_text(
            json.dumps({"tool": SEARCHCODE, "repos": [asdict(r) for r in report]}, indent=2) + "\n", encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
